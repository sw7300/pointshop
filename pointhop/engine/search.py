"""The trip engine: joins separately ticketed flights into self-transfer trips,
paying each ticket with cash or points, and ranks the result by real cost.

A search runs in four steps:
  1. pick the routes to try (direct, and through connection cities),
  2. ask every data source for each leg of those routes,
  3. join legs whose times leave a safe connection, and price each trip,
  4. keep a varied, ranked selection for the page.
"""
from __future__ import annotations

import itertools
import threading
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property

from .airports import AIRPORTS, distance_km, known, pick_hubs
from .models import Layover, Offer, Trip
from .programs import active_bonuses, mile_rate, plan_funding

LookupKey = tuple[str, str, date, str]   # (origin, destination, day, cabin)

PAYMENT_KINDS = ("points", "cash", "mixed")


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
    hubs: list[str] | None = None        # None = choose automatically
    max_hubs: int = 8
    cpp: dict[str, float] = field(default_factory=dict)       # cents per point, by program
    balances: dict[str, int] = field(default_factory=dict)    # programs and card currencies
    limit: int = 250                     # trips returned (the page sorts and filters them)
    per_route: int = 12                  # at most this many trips through the same cities, same payment type

    @cached_property
    def bonus_rates(self) -> dict[tuple[str, str], float]:
        """{(card, program): bonus %} for the bonuses still running."""
        return active_bonuses(self.bonuses)

    def first_days(self) -> list[date]:
        """Days the trip may start on (never before today)."""
        today = date.today()
        days = [self.depart_date + timedelta(days=i) for i in range(-self.flex_days, self.flex_days + 1)]
        return [d for d in days if d >= today] or [self.depart_date]


class OfferCache:
    """Asks every provider once per (origin, destination, date, cabin)."""

    def __init__(self, providers):
        self.providers = providers
        self._cache: dict[LookupKey, list[Offer]] = {}
        self.errors: dict[str, list[str]] = {}   # message -> routes it happened on
        self._lock = threading.Lock()
        self.requests = 0

    def fetch_many(self, keys: Iterable[LookupKey], priority=None) -> None:
        todo = sorted((k for k in set(keys) if k not in self._cache), key=priority or (lambda k: 0))
        jobs = [(k, p) for k in todo for p in self.providers]
        results: dict[LookupKey, list[Offer]] = {k: [] for k in todo}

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

    def get(self, o: str, d: str, day: date, cabin: str) -> list[Offer]:
        return self._cache.get((o, d, day, cabin), [])

    def all_offers(self) -> Iterator[Offer]:
        for offers in self._cache.values():
            yield from offers

    def error_summary(self, limit: int = 10) -> list[str]:
        out = []
        for msg, routes in list(self.errors.items())[:limit]:
            where = routes[0] if len(routes) == 1 else f"{len(routes)} route lookups"
            out.append(f"{msg} ({where})")
        return out


# ---------------------------------------------------------------- pricing

def offer_value(o: Offer, cpp: dict[str, float], bonuses: dict | None = None) -> float:
    """Cost of one ticket in dollars, counting points at what they cost you
    (your value, or the card points needed including any transfer bonus)."""
    if not o.is_award:
        return o.cash_usd
    rate, _ = mile_rate(o.program, cpp, bonuses)
    return o.cash_usd + o.miles * rate / 100


def _price(tickets: list[Offer], layovers: list[Layover], p: SearchParams) -> Trip:
    miles: dict[str, int] = {}
    for o in tickets:
        if o.is_award:
            miles[o.program] = miles.get(o.program, 0) + o.miles
    kinds = {o.is_award for o in tickets}
    trip = Trip(
        tickets=tickets, layovers=layovers,
        cash_usd=sum(o.cash_usd for o in tickets),
        miles_by_program=miles,
        effective_usd=sum(offer_value(o, p.cpp, p.bonus_rates) for o in tickets),
        payment_type="points" if kinds == {True} else "cash" if kinds == {False} else "mixed",
    )
    if p.balances and miles:
        trip.affordable, trip.funding_plan, trip.shortfall = plan_funding(miles, p.balances, p.bonus_rates)
    elif p.balances:
        trip.affordable = True
    return trip


def _duration(t: Trip) -> float:
    """Door-to-door minutes, corrected for time zones where we know them."""
    mins = (t.tickets[-1].arrive - t.tickets[0].depart).total_seconds() / 60
    a, b = t.tickets[0].origin, t.tickets[-1].destination
    if a in AIRPORTS and b in AIRPORTS:
        mins -= (AIRPORTS[b][3] - AIRPORTS[a][3]) * 60
    return mins


def _rank(t: Trip) -> tuple:
    """Trips you can pay for first, then by real cost, then by travel time."""
    return (t.affordable is False, t.effective_usd, _duration(t))


# ---------------------------------------------------------------- routes and legs

def _paths(p: SearchParams) -> list[list[str]]:
    """Every chain of airports to try: direct, and through one or two connection cities."""
    paths = [[p.origin, p.destination]]
    hubs = p.hubs or pick_hubs(p.origin, p.destination, p.max_hubs)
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


def _leg_days(first_days: list[date], leg_index: int) -> list[date]:
    """Days a leg may leave on: the trip's start days, plus one more per earlier
    leg (an overnight connection rolls the trip into the next day)."""
    return list(dict.fromkeys(day + timedelta(days=extra)
                              for day in first_days for extra in range(leg_index + 1)))


def _lookups(paths: list[list[str]], first_days: list[date], cabin: str) -> set[LookupKey]:
    return {(o, d, day, cabin)
            for path in paths
            for i, (o, d) in enumerate(itertools.pairwise(path))
            for day in _leg_days(first_days, i)}


def _leg_offers(cache: OfferCache, o: str, d: str, leg_index: int,
                first_days: list[date], p: SearchParams) -> list[Offer]:
    """The cheapest few usable tickets for one leg (per day when dates are
    flexible), so the number of combinations stays manageable."""
    offers = [x for day in _leg_days(first_days, leg_index) for x in cache.get(o, d, day, p.cabin)
              if x.stops <= p.max_stops_per_ticket and x.program not in p.hide_programs]
    offers.sort(key=lambda x: offer_value(x, p.cpp, p.bonus_rates))
    cap = 40 if p.flex_days == 0 else 12
    keep, per_day = [], {}
    for x in offers:
        k = x.depart.date()
        if per_day.get(k, 0) < cap:
            per_day[k] = per_day.get(k, 0) + 1
            keep.append(x)
    return keep


def _layover(a: Offer, b: Offer, p: SearchParams) -> Layover | None:
    """The connection between two tickets, or None if it's too short, too long,
    or needs a change of airport (not supported yet)."""
    if a.destination != b.origin:
        return None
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


def _join(legs: list[list[Offer]], p: SearchParams) -> Iterator[Trip]:
    """Every chain of one ticket per leg with workable connections, priced."""
    def extend(chosen: list[Offer], lays: list[Layover]) -> Iterator[Trip]:
        if len(chosen) == len(legs):
            yield _price(chosen, lays, p)
            return
        for nxt in legs[len(chosen)]:
            lay = _layover(chosen[-1], nxt, p)
            if lay:
                yield from extend([*chosen, nxt], [*lays, lay])

    for first in legs[0]:
        yield from extend([first], [])


def _trips_on(path: list[str], cache: OfferCache, first_days: list[date], p: SearchParams) -> Iterator[Trip]:
    legs = [_leg_offers(cache, o, d, i, first_days, p) for i, (o, d) in enumerate(itertools.pairwise(path))]
    if not all(legs):
        return
    # The first ticket must leave within the chosen dates.
    legs[0] = [o for o in legs[0] if first_days[0] <= o.depart.date() <= first_days[-1]]
    yield from _join(legs, p)


# ---------------------------------------------------------------- choosing what to show

def _spread(trips: list[Trip], limit: int, p: SearchParams) -> list[Trip]:
    """A spread of routes instead of many near-copies of the cheapest one."""
    per_route: dict[tuple, int] = {}
    shown = []
    for t in trips:
        route = (tuple(o.destination for o in t.tickets), t.payment_type,
                 t.tickets[0].depart.date() if p.flex_days else None)
        if per_route.get(route, 0) >= p.per_route:
            continue
        per_route[route] = per_route.get(route, 0) + 1
        shown.append(t)
        if len(shown) >= limit:
            break
    return shown


def _select(trips: list[Trip], p: SearchParams) -> list[Trip]:
    """Up to p.limit ranked trips, where every kind of trip gets its own share so
    cheap cash fares can't crowd out the points trips (the page's tabs filter this list)."""
    kinds = [
        [t for t in trips if t.payment_type == "points" and not t.self_transfers],
        [t for t in trips if t.payment_type == "points" and t.self_transfers],
        [t for t in trips if t.payment_type == "mixed"],
        [t for t in trips if t.payment_type == "cash"],
    ]
    chosen: dict[int, Trip] = {}
    for subset in kinds:
        for t in _spread(subset, p.limit // 2, p):
            chosen[id(t)] = t
    for t in _spread(trips, p.limit, p):
        chosen.setdefault(id(t), t)
    return sorted(chosen.values(), key=_rank)


# ---------------------------------------------------------------- points vs cash

def _flight_key(o: Offer) -> tuple:
    return tuple(seg.flight_no.replace(" ", "").upper() for seg in o.segments)


def _cash_index(cache: OfferCache) -> dict:
    """Cheapest cash fare per exact flight(s), and per route and day (nonstops only),
    from everything fetched."""
    by_flight: dict[tuple, float] = {}
    by_route: dict[tuple, float] = {}
    for o in cache.all_offers():
        if o.is_award:
            continue
        fk = _flight_key(o)
        by_flight[fk] = min(by_flight.get(fk, o.cash_usd), o.cash_usd)
        if o.stops == 0:
            rk = (o.origin, o.destination, o.depart.date())
            by_route[rk] = min(by_route.get(rk, o.cash_usd), o.cash_usd)
    return {"flight": by_flight, "route": by_route}


def _with_points_value(d: dict, trip: Trip, idx: dict, p: SearchParams) -> dict:
    """Add what each points ticket would cost in cash and what the points are worth on it.

    The same flight in cash is the fair comparison; when that isn't found we fall back
    to the cheapest nonstop cash fare on the same route that day (marked as such).
    """
    worth_total = taxes_total = value_at_your_rate = 0.0
    miles_total = 0
    complete = True
    for o, td in zip(trip.tickets, d["tickets"], strict=True):
        if not o.is_award:
            continue
        rate, via = mile_rate(o.program, p.cpp, p.bonus_rates)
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
        value_at_your_rate += o.miles * rate / 100
    if miles_total:
        d["points_value"] = {
            "cpp": round((worth_total - taxes_total) / miles_total * 100, 2),
            "your_cpp": round(value_at_your_rate / miles_total * 100, 2),
            "cash_for_points_tickets": round(worth_total, 2),
            "savings": round(worth_total - taxes_total - value_at_your_rate, 2),
            "complete": complete,
        }
    return d


# ---------------------------------------------------------------- the search

def search(p: SearchParams, providers) -> dict:
    cache = OfferCache(providers)
    paths = _paths(p)
    first_days = p.first_days()

    # Sources that can fetch a date range in one go (seats.aero) get the whole
    # window up front; a trip may roll into a later day at each connection.
    for prov in providers:
        if hasattr(prov, "set_window"):
            prov.set_window(first_days[0], first_days[-1] + timedelta(days=p.max_tickets))

    def priority(k: LookupKey):
        """The chosen date and the direct route first, so any per-search limit
        on lookups is spent where it matters most."""
        o, d, day, _ = k
        return (abs((day - p.depart_date).days), 0 if (o, d) == (p.origin, p.destination) else 1)

    cache.fetch_many(_lookups(paths, first_days, p.cabin), priority)

    trips = [t for path in paths for t in _trips_on(path, cache, first_days, p)]
    trips.sort(key=_rank)

    best = {}
    for kind in PAYMENT_KINDS:
        cheapest = next((t for t in trips if t.payment_type == kind), None)
        if cheapest:
            best[kind] = round(cheapest.effective_usd, 2)

    idx = _cash_index(cache)
    shown = [_with_points_value({**t.to_dict(), "travel_minutes": round(_duration(t))}, t, idx, p)
             for t in _select(trips, p)]

    return {
        "trips": shown,
        "total_found": len(trips),
        "best_by_type": best,
        "routes_checked": [" → ".join(x) for x in paths],
        "requests": cache.requests,
        "errors": cache.error_summary(),
        "notes": [n for prov in providers for n in getattr(prov, "notes", [])],
    }


# ---------------------------------------------------------------- round trips

def combine(out: dict, back: dict, min_gap_min: int,
            balances: dict[str, int], bonus_rates: dict | None) -> dict:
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
        "fits": leave - arrive >= timedelta(minutes=min_gap_min),
        "affordable": None, "funding_plan": [], "shortfall": {},
    }
    if balances:
        if miles:
            pair["affordable"], pair["funding_plan"], pair["shortfall"] = plan_funding(miles, balances, bonus_rates)
        else:
            pair["affordable"] = True
    return pair


def best_round_trip(outs: list[dict], backs: list[dict], p: SearchParams,
                    top: int = 60, max_checks: int = 2000) -> dict | None:
    """The cheapest outbound + return pair where the return leaves after you land.

    With balances given, the cheapest pair your points can pay for wins; if none
    can, the cheapest pair overall is returned (flagged as not affordable).
    """
    def cheapest(trips: list[dict]) -> list[int]:
        return sorted(range(len(trips)), key=lambda i: trips[i]["effective_usd"])[:top]

    candidates = sorted(itertools.product(cheapest(outs), cheapest(backs)),
                        key=lambda ij: outs[ij[0]]["effective_usd"] + backs[ij[1]]["effective_usd"])
    fallback = None
    unaffordable = 0
    for i, j in candidates:
        pair = combine(outs[i], backs[j], p.min_connection_min, p.balances, p.bonus_rates)
        if not pair["fits"]:
            continue
        pair.update({"out": i, "back": j})
        if pair["affordable"] is not False:
            return pair
        fallback = fallback or pair
        unaffordable += 1
        if unaffordable >= max_checks:
            break
    return fallback
