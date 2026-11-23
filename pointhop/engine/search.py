"""The trip engine: joins separately ticketed flights into self-transfer trips,
paying each ticket with cash or points, and ranks the result by real cost."""
from __future__ import annotations

import itertools
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .airports import pick_hubs, distance_km, known, AIRPORTS
from .models import Layover, Offer, Trip
from .programs import PROGRAMS, active_bonuses, mile_rate, plan_funding


@dataclass
class SearchParams:
    origin: str
    destination: str
    depart_date: date
    cabin: str = "economy"
    max_tickets: int = 2                 # 1 = direct tickets only, 2 = one self-transfer, 3 = two
    min_connection_min: int = 180        # separate tickets need time to re-check bags
    max_layover_hours: int = 24
    max_stops_per_ticket: int = 1        # a ticket with more stops than this is left out
    hide_programs: set[str] = field(default_factory=set)  # award programs to leave out
    flex_days: int = 0                   # also try leaving this many days before/after
    bonuses: list[dict] | None = None    # transfer bonuses; None = the built-in current ones

    def active_bonuses(self) -> dict:
        if not hasattr(self, "_bonus_cache"):
            object.__setattr__(self, "_bonus_cache", active_bonuses(self.bonuses))
        return self._bonus_cache

    def first_days(self) -> list[date]:
        """Days the trip may start on (never before today)."""
        today = date.today()
        days = [self.depart_date + timedelta(days=i) for i in range(-self.flex_days, self.flex_days + 1)]
        return [d for d in days if d >= today] or [self.depart_date]
    hubs: list[str] | None = None        # None = choose automatically
    max_hubs: int = 8
    cpp: dict[str, float] = field(default_factory=dict)       # cents per point, by program
    balances: dict[str, int] = field(default_factory=dict)    # programs and card currencies
    limit: int = 250                     # trips returned (the page sorts and filters them)
    per_route: int = 12                  # at most this many trips through the same cities, same payment type


class OfferCache:
    """Asks every provider once per (origin, destination, date, cabin)."""

    def __init__(self, providers):
        self.providers = providers
        self._cache: dict[tuple, list[Offer]] = {}
        self.errors: dict[str, list[str]] = {}   # message -> routes it happened on
        self._lock = threading.Lock()
        self.requests = 0

    def fetch_many(self, keys: set[tuple], priority=None) -> None:
        todo = sorted((k for k in keys if k not in self._cache), key=priority or (lambda k: 0))
        jobs = [(k, p) for k in todo for p in self.providers]
        results: dict[tuple, list[Offer]] = {k: [] for k in todo}

        def run(job):
            (o, d, day, cabin), provider = job
            try:
                return job[0], provider.search(o, d, day, cabin)
            except Exception as e:  # one broken airline shouldn't sink the search
                with self._lock:
                    self.errors.setdefault(f"{provider.name}: {e}", []).append(f"{o}-{d} {day}")
                return job[0], []

        # Real airline providers set their own pace; keep this pool small.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for key, offers in pool.map(run, jobs):
                results[key].extend(offers)
        self.requests += len(jobs)
        self._cache.update(results)

    def get(self, o, d, day, cabin) -> list[Offer]:
        return self._cache.get((o, d, day, cabin), [])


def offer_value(o: Offer, cpp: dict[str, float], bonuses: dict | None = None) -> float:
    """Cost of one ticket in dollars, counting points at what they cost you
    (your value, or the card points needed including any transfer bonus)."""
    if not o.is_award:
        return o.cash_usd
    rate, _ = mile_rate(o.program, cpp, bonuses)
    return o.cash_usd + o.miles * rate / 100


def _layover(a: Offer, b: Offer, p: SearchParams) -> Layover | None:
    if a.destination != b.origin:
        return None  # arriving and leaving from different airports in one city isn't supported yet
    minutes = int((b.depart - a.arrive).total_seconds() // 60)
    if minutes < p.min_connection_min or minutes > p.max_layover_hours * 60:
        return None
    overnight = b.depart.date() != a.arrive.date()
    warnings = ["Separate tickets: collect bags, check in again, and go through security."]
    if minutes < 240:
        warnings.append("Short for a self-transfer; a delay on the first flight could make you miss the second.")
    if overnight:
        warnings.append("Overnight connection; you may need a hotel and an entry visa for this country.")
    return Layover(airport=a.destination, minutes=minutes, overnight=overnight, warnings=warnings)


def _paths(p: SearchParams) -> list[list[str]]:
    paths = [[p.origin, p.destination]]
    hubs = p.hubs if p.hubs else pick_hubs(p.origin, p.destination, p.max_hubs)
    if p.max_tickets >= 2:
        paths += [[p.origin, h, p.destination] for h in hubs]
    if p.max_tickets >= 3 and known(p.origin) and known(p.destination):
        usable = [h for h in hubs if h in AIRPORTS]
        direct = distance_km(p.origin, p.destination) or 1
        for h1, h2 in itertools.permutations(usable, 2):
            # Keep only paths that keep moving toward the destination.
            if distance_km(p.origin, h1) >= distance_km(p.origin, h2):
                continue
            total = distance_km(p.origin, h1) + distance_km(h1, h2) + distance_km(h2, p.destination)
            if total / direct <= 1.4:
                paths.append([p.origin, h1, h2, p.destination])
    return paths


def _price(trip_offers: list[Offer], layovers: list[Layover], p: SearchParams) -> Trip:
    cash = sum(o.cash_usd for o in trip_offers)
    miles: dict[str, int] = {}
    for o in trip_offers:
        if o.is_award:
            miles[o.program] = miles.get(o.program, 0) + o.miles
    kinds = {o.is_award for o in trip_offers}
    payment = "points" if kinds == {True} else "cash" if kinds == {False} else "mixed"
    trip = Trip(
        tickets=trip_offers, layovers=layovers, cash_usd=cash, miles_by_program=miles,
        effective_usd=sum(offer_value(o, p.cpp, p.active_bonuses()) for o in trip_offers), payment_type=payment,
    )
    if p.balances and miles:
        trip.affordable, trip.funding_plan, trip.shortfall = plan_funding(miles, p.balances, p.active_bonuses())
    elif p.balances:
        trip.affordable = True
    return trip


def _flight_key(o: Offer) -> tuple:
    return tuple(seg.flight_no.replace(" ", "").upper() for seg in o.segments)


def _cash_index(cache: "OfferCache") -> dict:
    """Cheapest cash fare per exact flight(s) and per route and day, from everything fetched."""
    by_flight: dict[tuple, float] = {}
    by_route: dict[tuple, float] = {}
    for offers in cache._cache.values():
        for o in offers:
            if o.is_award:
                continue
            fk = _flight_key(o)
            by_flight[fk] = min(by_flight.get(fk, 1e12), o.cash_usd)
            rk = (o.origin, o.destination, o.depart.date())
            if o.stops == 0:
                by_route[rk] = min(by_route.get(rk, 1e12), o.cash_usd)
    return {"flight": by_flight, "route": by_route}


def _with_points_value(d: dict, trip: Trip, idx: dict, p: SearchParams) -> dict:
    """Add what each points ticket would cost in cash and what the points are worth on it.

    Same flight in cash is the fair comparison; when that isn't found we fall back
    to the cheapest nonstop cash fare on the same route that day (marked as such).
    """
    worth_total = taxes_total = 0.0
    miles_total = 0
    value_at_your_rate = 0.0
    complete = True
    for o, td in zip(trip.tickets, d["tickets"]):
        if not o.is_award:
            continue
        _, via = mile_rate(o.program, p.cpp, p.active_bonuses())
        if via and via["bonus"]:
            td["bonus"] = {"card": via["card"], "pct": via["bonus"]}
        cash = idx["flight"].get(_flight_key(o))
        same = cash is not None
        if cash is None and o.stops == 0:
            cash = idx["route"].get((o.origin, o.destination, o.depart.date()))
        if cash is None:
            complete = False
            continue
        cpp = (cash - o.cash_usd) / o.miles * 100 if o.miles else None
        td.update({"cash_equiv": round(cash, 2), "cash_equiv_same_flight": same,
                   "cpp_achieved": round(cpp, 2) if cpp is not None else None})
        worth_total += cash
        taxes_total += o.cash_usd
        miles_total += o.miles
        rate, _ = mile_rate(o.program, p.cpp, p.active_bonuses())
        value_at_your_rate += o.miles * rate / 100
    if miles_total:
        cpp = (worth_total - taxes_total) / miles_total * 100
        your = value_at_your_rate / miles_total * 100
        d["points_value"] = {
            "cpp": round(cpp, 2), "your_cpp": round(your, 2),
            "cash_for_points_tickets": round(worth_total, 2),
            "savings": round(worth_total - taxes_total - value_at_your_rate, 2),
            "complete": complete,
        }
    return d


def search(p: SearchParams, providers) -> dict:
    cache = OfferCache(providers)
    paths = _paths(p)
    max_days = p.max_tickets  # a trip may roll into later days at each connection

    first_days = p.first_days()
    start, end = first_days[0], first_days[-1]
    # Sources that can fetch a date range in one go (seats.aero) get the whole window up front.
    for prov in providers:
        if hasattr(prov, "set_window"):
            prov.set_window(start, end + timedelta(days=max_days))

    keys = set()
    for path in paths:
        for i, (o, d) in enumerate(zip(path, path[1:])):
            for day in first_days:
                for extra in range(0, min(i, max_days) + 1):
                    keys.add((o, d, day + timedelta(days=extra), p.cabin))

    def priority(k):
        """Ask about the chosen date and the direct route first, so any per-search
        limit on lookups is spent where it matters most."""
        o, d, day, _ = k
        return (abs((day - p.depart_date).days), 0 if (o, d) == (p.origin, p.destination) else 1)

    cache.fetch_many(keys, priority)

    def leg_offers(o, d, leg_index):
        out = []
        seen_days = set()
        for day in first_days:
            for extra in range(0, leg_index + 1):
                dd = day + timedelta(days=extra)
                if dd not in seen_days:
                    seen_days.add(dd)
                    out += cache.get(o, d, dd, p.cabin)
        # Keep the cheapest few per leg (per day when dates are flexible) so the
        # combinations stay manageable.
        out = [x for x in out if x.stops <= p.max_stops_per_ticket and x.program not in p.hide_programs]
        out.sort(key=lambda x: offer_value(x, p.cpp, p.active_bonuses()))
        keep, per_day = [], {}
        cap = 40 if p.flex_days == 0 else 12
        for x in out:
            k = x.depart.date()
            if per_day.get(k, 0) < cap:
                per_day[k] = per_day.get(k, 0) + 1
                keep.append(x)
        return keep

    trips: list[Trip] = []
    for path in paths:
        legs = [leg_offers(o, d, i) for i, (o, d) in enumerate(zip(path, path[1:]))]
        if not all(legs):
            continue
        # First leg must leave within the chosen dates.
        legs[0] = [o for o in legs[0] if start <= o.depart.date() <= end]

        def extend(chosen: list[Offer], lays: list[Layover], i: int):
            if i == len(legs):
                trips.append(_price(list(chosen), list(lays), p))
                return
            for nxt in legs[i]:
                lay = _layover(chosen[-1], nxt, p)
                if lay:
                    extend(chosen + [nxt], lays + [lay], i + 1)

        for first in legs[0]:
            extend([first], [], 1)

    def duration(t: Trip) -> float:
        """Door-to-door minutes, corrected for time zones where we know them."""
        mins = (t.tickets[-1].arrive - t.tickets[0].depart).total_seconds() / 60
        a, b = t.tickets[0].origin, t.tickets[-1].destination
        if a in AIRPORTS and b in AIRPORTS:
            mins -= (AIRPORTS[b][3] - AIRPORTS[a][3]) * 60
        return mins

    # Trips you can pay for first, then by real cost.
    trips.sort(key=lambda t: (t.affordable is False, t.effective_usd, duration(t)))

    def spread(subset: list[Trip], limit: int) -> list[Trip]:
        """A spread of routes instead of many near-copies of the cheapest one."""
        per_route: dict[tuple, int] = {}
        shown = []
        for t in subset:
            route = (tuple(o.destination for o in t.tickets), t.payment_type,
                     t.tickets[0].depart.date() if p.flex_days else None)
            if per_route.get(route, 0) >= p.per_route:
                continue
            per_route[route] = per_route.get(route, 0) + 1
            shown.append(t)
            if len(shown) >= limit:
                break
        return shown

    kinds = {
        "points": [t for t in trips if t.payment_type == "points" and not t.self_transfers],
        "points2": [t for t in trips if t.payment_type == "points" and t.self_transfers],
        "mixed": [t for t in trips if t.payment_type == "mixed"],
        "cash": [t for t in trips if t.payment_type == "cash"],
    }
    # Every kind of trip gets its own share, so cheap cash fares can't crowd out
    # the points trips (each tab on the page filters this one list).
    chosen: dict[int, Trip] = {}
    for subset in kinds.values():
        for t in spread(subset, p.limit // 2):
            chosen[id(t)] = t
    for t in spread(trips, p.limit):
        chosen.setdefault(id(t), t)
    combined = sorted(chosen.values(), key=lambda t: (t.affordable is False, t.effective_usd, duration(t)))
    cash_index = _cash_index(cache)
    as_dict = {id(t): _with_points_value({**t.to_dict(), "travel_minutes": round(duration(t))}, t, cash_index, p)
               for t in combined}

    by_type = {"all": [as_dict[id(t)] for t in combined]}
    best = {}
    for kind in ("points", "cash", "mixed"):
        subset = [t for t in trips if t.payment_type == kind]
        by_type[kind] = [as_dict[id(t)] for t in combined if t.payment_type == kind]
        if subset:
            best[kind] = round(subset[0].effective_usd, 2)

    return {
        "trips_by_type": by_type,
        "total_found": len(trips),
        "best_by_type": best,
        "routes_checked": [" → ".join(x) for x in paths],
        "requests": cache.requests,
        "errors": [msg + (f" ({routes[0]})" if len(routes) == 1 else f" ({len(routes)} route lookups)")
                   for msg, routes in list(cache.errors.items())[:10]],
        "notes": [n for prov in providers for n in getattr(prov, "notes", [])],
    }


def combine(out: dict, back: dict, p: SearchParams) -> dict:
    """One outbound and one return trip (as returned by `search`) priced together.

    Points are pooled across both directions, so the balance check runs on the
    combined miles: two trips that each fit your balances may not fit together.
    """
    miles: dict[str, int] = dict(out["miles_by_program"])
    for k, v in back["miles_by_program"].items():
        miles[k] = miles.get(k, 0) + v
    arrive = datetime.fromisoformat(out["arrive"])
    leave = datetime.fromisoformat(back["depart"])
    pair = {
        "cash_usd": round(out["cash_usd"] + back["cash_usd"], 2),
        "effective_usd": round(out["effective_usd"] + back["effective_usd"], 2),
        "miles_by_program": miles,
        "nights": (leave.date() - arrive.date()).days,
        "hours_there": round((leave - arrive).total_seconds() / 3600, 1),
        "fits": leave - arrive >= timedelta(minutes=p.min_connection_min),
        "affordable": None, "funding_plan": [], "shortfall": {},
    }
    if p.balances:
        if miles:
            pair["affordable"], pair["funding_plan"], pair["shortfall"] = plan_funding(
                miles, p.balances, p.active_bonuses())
        else:
            pair["affordable"] = True
    return pair


def best_round_trip(outs: list[dict], backs: list[dict], p: SearchParams,
                    top: int = 60, max_checks: int = 2000) -> dict | None:
    """The cheapest outbound + return pair where the return leaves after you land.

    With balances given, the cheapest pair your points can pay for wins; if none
    can, the cheapest pair overall is returned (flagged as not affordable).
    """
    o_idx = sorted(range(len(outs)), key=lambda i: outs[i]["effective_usd"])[:top]
    b_idx = sorted(range(len(backs)), key=lambda j: backs[j]["effective_usd"])[:top]
    candidates = sorted(((i, j) for i in o_idx for j in b_idx),
                        key=lambda ij: outs[ij[0]]["effective_usd"] + backs[ij[1]]["effective_usd"])
    fallback = None
    checks = 0
    for i, j in candidates:
        pair = combine(outs[i], backs[j], p)
        if not pair["fits"]:
            continue
        pair.update({"out": i, "back": j})
        if pair["affordable"] is not False:
            return pair
        fallback = fallback or pair
        checks += 1
        if checks >= max_checks:
            break
    return fallback
