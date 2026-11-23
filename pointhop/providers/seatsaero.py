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
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

from engine.airports import AIRPORTS
from engine.models import Offer, Segment
from engine.programs import PROGRAMS, SEATS_AERO_SOURCES
from providers.base import Blocked

API = "https://seats.aero/partnerapi/search"

# Rough rates for award taxes charged in other currencies (good enough to rank trips).
TO_USD = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "CAD": 0.72, "AUD": 0.65, "ILS": 0.27,
          "SGD": 0.75, "CHF": 1.12, "AED": 0.27, "QAR": 0.27, "TRY": 0.03, "MXN": 0.055,
          "JPY": 0.0067, "BRL": 0.18, "": 1.0}


def key() -> str:
    return os.environ.get("SEATS_AERO_KEY", "").strip()


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "")).replace(tzinfo=None)


def _local_times(segments: list[dict], total_minutes: int | None) -> bool:
    """seats.aero's time format doesn't say whether times are local or UTC.
    Check against the trip's real duration: if arrival minus departure already
    equals the flight time across different time zones, the times are UTC."""
    if not segments or not total_minutes:
        return True
    a, b = segments[0].get("OriginAirport"), segments[-1].get("DestinationAirport")
    if a not in AIRPORTS or b not in AIRPORTS:
        return True
    shift = (AIRPORTS[b][3] - AIRPORTS[a][3]) * 60
    if abs(shift) < 60:
        return True
    naive = (_parse_time(segments[-1]["ArrivesAt"]) - _parse_time(segments[0]["DepartsAt"])).total_seconds() / 60
    return abs(naive - total_minutes) > 30  # differs by the time-zone gap -> local times


def _to_local(t: datetime, airport: str, utc: bool) -> datetime:
    if utc and airport in AIRPORTS:
        return t + timedelta(hours=AIRPORTS[airport][3])
    return t


def to_offers(data: list[dict], cabin: str, wanted_days: set[date]) -> list[Offer]:
    """Turn seats.aero search results (with include_trips) into Offers."""
    offers, seen = [], set()
    for avail in data or []:
        program = SEATS_AERO_SOURCES.get(avail.get("Source", ""))
        if not program:
            continue  # a program you can't earn or transfer into
        for trip in avail.get("AvailabilityTrips") or []:
            if (trip.get("Cabin") or "").lower() != cabin or not trip.get("MileageCost"):
                continue
            segs_raw = sorted(trip.get("AvailabilitySegments") or [], key=lambda s: s.get("Order", 0))
            if not segs_raw or trip.get("ID") in seen:
                continue
            seen.add(trip.get("ID"))
            local = _local_times(segs_raw, trip.get("TotalDuration"))
            segs = tuple(
                Segment(
                    flight_no=s.get("FlightNumber", "").replace(" ", "")[:2] + " " + s.get("FlightNumber", "").replace(" ", "")[2:],
                    origin=s["OriginAirport"], destination=s["DestinationAirport"],
                    depart=_to_local(_parse_time(s["DepartsAt"]), s["OriginAirport"], not local),
                    arrive=_to_local(_parse_time(s["ArrivesAt"]), s["DestinationAirport"], not local),
                    carrier=s.get("FlightNumber", "")[:2],
                )
                for s in segs_raw
            )
            if segs[0].depart.date() not in wanted_days:
                continue
            taxes = (trip.get("TotalTaxes") or 0) / 100 * TO_USD.get((trip.get("TaxesCurrency") or "").upper(), 1.0)
            offers.append(Offer(
                segments=segs, cabin=cabin, cash_usd=round(taxes, 2), program=program,
                miles=int(trip["MileageCost"]), source="seats.aero",
                booking_url=PROGRAMS[program]["book_url"], seats_left=trip.get("RemainingSeats") or None,
                updated_at=trip.get("UpdatedAt") or avail.get("UpdatedAt"),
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
                first = max(day - timedelta(days=1), date.today())
                days = {first + timedelta(days=i) for i in range(4)} | {day}
                params = {
                    "origin_airport": origin, "destination_airport": destination,
                    "start_date": min(days).isoformat(), "end_date": max(days).isoformat(),
                    "cabins": cabin, "include_trips": "true", "take": 500,
                }
                data, pages = [], 0
                while True:
                    body = self._get(params)
                    data += body.get("data") or []
                    pages += 1
                    if not body.get("hasMore") or pages >= 3:
                        break
                    params["cursor"] = body.get("cursor")
                    params["skip"] = len(data)
                offers = offers + to_offers(data, cabin, days - covered)
                self._cache[k] = (covered | days, offers)
        return [o for o in offers if o.depart.date() == day]
