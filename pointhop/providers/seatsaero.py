"""Real award prices from your seats.aero Pro API key.

Uses seats.aero's cached search, which covers routes they track (mostly
nonstop flights) across many programs. Pro keys allow about 1,000 calls a day
for personal, non-commercial use. Set the key in the SEATS_AERO_KEY setting.

Data is cached by seats.aero, so a price can be hours old: always confirm on
the airline's site before transferring points.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

from engine.airports import airports_in, utc_offset_hours
from engine.models import Offer, Segment
from engine.programs import PROGRAMS, SEATS_AERO_SOURCES
from providers.base import Blocked

API = "https://seats.aero/partnerapi/search"
REFRESH_API = "https://seats.aero/partnerapi/refresh"

# Rough rates for award taxes charged in other currencies (good enough to rank trips).
TO_USD = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "CAD": 0.72, "AUD": 0.65, "ILS": 0.27,
          "SGD": 0.75, "CHF": 1.12, "AED": 0.27, "QAR": 0.27, "TRY": 0.03, "MXN": 0.055,
          "JPY": 0.0067, "BRL": 0.18, "": 1.0}


def key() -> str:
    return os.environ.get("SEATS_AERO_KEY", "").strip()


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "")).replace(tzinfo=None)


def _utc_vote(segments: list[dict], total_minutes: int | None) -> bool | None:
    """seats.aero's time format doesn't say whether times are local or UTC.
    A trip across time zones tells us: if arrival minus departure already equals
    the real flight time, the times are UTC; if it's off by the time-zone gap,
    they're local. Returns True (UTC), False (local) or None (can't tell)."""
    if not segments or not total_minutes:
        return None
    a, b = segments[0].get("OriginAirport"), segments[-1].get("DestinationAirport")
    try:
        dep, arr = _parse_time(segments[0]["DepartsAt"]), _parse_time(segments[-1]["ArrivesAt"])
    except (KeyError, ValueError):
        return None
    oa, ob = utc_offset_hours(a, dep), utc_offset_hours(b, arr)
    if oa is None or ob is None or abs(ob - oa) < 1:
        return None
    naive = (arr - dep).total_seconds() / 60
    as_local = naive - (ob - oa) * 60
    if abs(naive - total_minutes) <= 30 and abs(as_local - total_minutes) > 30:
        return True
    if abs(as_local - total_minutes) <= 30 and abs(naive - total_minutes) > 30:
        return False
    return None


def _to_local(t: datetime, airport: str, utc: bool) -> datetime:
    if utc:
        off = utc_offset_hours(airport, t)
        if off is not None:
            return t + timedelta(hours=off)
    return t


def _flight_no(raw: str) -> str:
    """'UA90' -> 'UA 90'; 'UA90, LH400' -> 'UA 90, LH 400'."""
    parts = [p.replace(" ", "") for p in str(raw).split(",") if p.strip()]
    return ", ".join(p[:2] + " " + p[2:] for p in parts) or "?"


def _segments_from_trip(trip: dict, avail: dict) -> list[dict]:
    """Build one segment for the whole trip from trip-level fields."""
    route = avail.get("Route") or {}
    origin = trip.get("OriginAirport") or route.get("OriginAirport")
    dest = trip.get("DestinationAirport") or route.get("DestinationAirport")
    if not (origin and dest and trip.get("DepartsAt") and trip.get("ArrivesAt")):
        return []
    return [{"OriginAirport": origin, "DestinationAirport": dest,
             "DepartsAt": trip["DepartsAt"], "ArrivesAt": trip["ArrivesAt"],
             "FlightNumber": trip.get("FlightNumbers") or "",
             "Carrier": (trip.get("Carriers") or "").split(",")[0].strip()}]


def to_offers(data: list[dict], cabin: str, wanted_days: set[date], stats: dict | None = None) -> list[Offer]:
    """Turn seats.aero search results (with include_trips) into Offers.
    `stats` (optional) counts where results drop out, to explain empty searches."""
    stats = stats if stats is not None else {}
    bump = lambda k, n=1: stats.__setitem__(k, stats.get(k, 0) + n)
    offers, seen = [], set()

    # Decide local vs UTC once for the whole response, from every trip that can tell.
    votes = []
    for avail in data or []:
        for trip in avail.get("AvailabilityTrips") or []:
            segs = sorted(trip.get("AvailabilitySegments") or [], key=lambda s: s.get("Order", 0)) \
                or _segments_from_trip(trip, avail)
            v = _utc_vote(segs, trip.get("TotalDuration"))
            if v is not None:
                votes.append(v)
    times_are_utc = bool(votes) and sum(votes) > len(votes) / 2
    if votes:
        stats["times_utc" if times_are_utc else "times_local"] = stats.get("times_utc" if times_are_utc else "times_local", 0) + 1
    for avail in data or []:
        bump("listings")
        source = avail.get("Source", "")
        if not source:
            continue
        # Every program is shown; ones we don't know yet keep seats.aero's name.
        program = SEATS_AERO_SOURCES.get(source, source)
        trips = avail.get("AvailabilityTrips") or []
        if not trips:
            bump("no_trips")
        for trip in trips:
            bump("trips")
            if (trip.get("Cabin") or "").lower() != cabin or not trip.get("MileageCost"):
                bump("other_cabin")
                continue
            tid = trip.get("ID")
            if tid:
                if tid in seen:
                    continue
                seen.add(tid)
            segs_raw = sorted(trip.get("AvailabilitySegments") or [], key=lambda s: s.get("Order", 0))
            if not segs_raw:
                # Search results often leave out the flight-by-flight list; the trip
                # itself still has its times and flight numbers, and the listing has the route.
                segs_raw = _segments_from_trip(trip, avail)
                if not segs_raw:
                    bump("no_flight_details")
                    continue
            segs = tuple(
                Segment(
                    flight_no=_flight_no(s.get("FlightNumber", "")),
                    origin=s["OriginAirport"], destination=s["DestinationAirport"],
                    depart=_to_local(_parse_time(s["DepartsAt"]), s["OriginAirport"], times_are_utc),
                    arrive=_to_local(_parse_time(s["ArrivesAt"]), s["DestinationAirport"], times_are_utc),
                    carrier=s.get("Carrier") or s.get("FlightNumber", "")[:2],
                )
                for s in segs_raw
            )
            if segs[0].depart.date() not in wanted_days:
                bump("other_dates")
                continue
            taxes = (trip.get("TotalTaxes") or 0) / 100 * TO_USD.get((trip.get("TaxesCurrency") or "").upper(), 1.0)
            stops = trip.get("Stops")
            offers.append(Offer(
                segments=segs, cabin=cabin, cash_usd=round(taxes, 2), program=program,
                stops_override=int(stops) if isinstance(stops, int) and len(segs) == 1 else None,
                miles=int(trip["MileageCost"]), source="seats.aero",
                booking_url=PROGRAMS.get(program, {}).get("book_url", "https://seats.aero/"), seats_left=trip.get("RemainingSeats") or None,
                updated_at=trip.get("UpdatedAt") or avail.get("UpdatedAt"),
                ref=avail.get("ID"),
            ))
    return offers


class SeatsAeroProvider:
    name = "seats.aero"

    def __init__(self, api_key: str | None = None):
        self.key = api_key or key()
        self._cache: dict[tuple, tuple[set, list[Offer]]] = {}
        self._lock = threading.Lock()
        self._locks: dict[tuple, threading.Lock] = {}
        self.blocked = None
        self.stats: dict = {}
        self.calls = 0
        self.window: tuple[date, date] | None = None

    def set_window(self, start: date, end: date) -> None:
        """The engine's whole date range, so each route needs just one lookup."""
        self.window = (max(start, date.today()), end)

    @property
    def notes(self) -> list[str]:
        s = self.stats
        if not self.calls:
            return []
        parts = [f"seats.aero: {self.calls} route lookups returned {s.get('listings', 0)} award listings"]
        if s.get("listings"):
            detail = []
            for k, label in [("no_trips", "without flight details"),
                             ("no_flight_details", "trips without flight times"),
                             ("other_cabin", "trips in a different cabin"),
                             ("other_dates", "trips on other dates")]:
                if s.get(k):
                    detail.append(f"{s[k]} {label}")
            if detail:
                parts.append("(" + ", ".join(detail) + ")")
            parts.append(f"→ {s.get('offers', 0)} usable prices.")
        else:
            parts.append("for these routes and dates.")
        return [" ".join(parts)]

    def _get(self, params: dict) -> dict:
        req = urllib.request.Request(API + "?" + urllib.parse.urlencode(params),
                                     headers={"Partner-Authorization": self.key, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                self.blocked = "seats.aero didn't accept the API key; check SEATS_AERO_KEY"
            elif e.code == 429:
                self.blocked = "seats.aero daily API limit reached; try again tomorrow"
            else:
                raise RuntimeError(f"seats.aero answered {e.code}")
            raise Blocked(self.blocked)

    def search(self, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
        if self.blocked:
            raise Blocked(self.blocked)
        # One call covers a few days around the requested one (later legs of a
        # self-transfer trip need the next days), so each route costs one call.
        k = (origin, destination, cabin)
        with self._lock:
            lock = self._locks.setdefault(k, threading.Lock())
        with lock:
            covered, offers = self._cache.get(k, (set(), []))
            if day not in covered:
                if self.window and self.window[0] <= day <= self.window[1]:
                    a, b = self.window
                    days = {a + timedelta(days=i) for i in range((b - a).days + 1)}
                else:
                    first = max(day - timedelta(days=1), date.today())
                    days = {first + timedelta(days=i) for i in range(4)} | {day}
                params = {
                    "origin_airport": ",".join(airports_in(origin)),
                    "destination_airport": ",".join(airports_in(destination)),
                    "start_date": min(days).isoformat(), "end_date": max(days).isoformat(),
                    "cabins": cabin, "include_trips": "true", "take": 500,
                }
                data, pages = [], 0
                while True:
                    body = self._get(params)
                    self.calls += 1
                    data += body.get("data") or []
                    pages += 1
                    if not body.get("hasMore") or pages >= 3:
                        break
                    params["cursor"] = body.get("cursor")
                    params["skip"] = len(data)
                new = to_offers(data, cabin, days - covered, self.stats)
                self.stats["offers"] = self.stats.get("offers", 0) + len(new)
                offers = offers + new
                self._cache[k] = (covered | days, offers)
        return [o for o in offers if o.depart.date() == day]


def refresh(ids: list[str], api_key: str | None = None, wait_seconds: int = 75) -> dict:
    """Ask seats.aero to recheck these listings live, and wait until they're done.

    Costs one credit from your daily refresh quota per listing actually queued;
    fresh ones and ones already refreshing are free. Returns a short summary.
    """
    k = api_key or key()
    ids = [i for i in dict.fromkeys(ids) if i][:250]
    if not k:
        return {"ok": False, "message": "No seats.aero key is set up."}
    if not ids:
        return {"ok": False, "message": "No points prices to refresh."}

    def post() -> dict:
        req = urllib.request.Request(
            REFRESH_API, data=json.dumps({"availability_ids": ids}).encode(), method="POST",
            headers={"Partner-Authorization": k, "Content-Type": "application/json", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.load(r)

    deadline = time.time() + wait_seconds
    try:
        body = post()  # queues stale items; repeating the call only polls (free)
        while not body.get("complete") and time.time() < deadline:
            time.sleep(4)
            body = post()
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode()[:200]
        except Exception:
            detail = ""
        return {"ok": False, "message": f"seats.aero refused the refresh ({e.code}). {detail}".strip()}

    counts = body.get("counts") or {}
    quota = body.get("quota")
    done = bool(body.get("complete"))
    parts = []
    if counts:
        parts.append(", ".join(f"{v} {k.replace('_', ' ')}" for k, v in counts.items() if v))
    if quota is not None:
        parts.append(f"refresh credits left today: {quota if not isinstance(quota, dict) else quota.get('remaining', quota)}")
    msg = ("Rechecked. " if done else "Still rechecking some prices; search again in a minute. ") + "; ".join(parts)
    return {"ok": True, "complete": done, "message": msg.strip(), "counts": counts, "quota": quota}
