"""Made-up but realistic flights, cash fares and award prices.

Lets you use and test the whole app before any real airline is connected.
The same search always returns the same sample results.
"""
from __future__ import annotations

import hashlib
import random
from datetime import date, datetime, timedelta
from urllib.parse import quote

from engine.airports import AIRPORTS, airports_in, distance_km
from engine.models import Offer, Segment
from engine.programs import PROGRAMS

# carrier: (name, kind, award programs that can book it)
CARRIERS = {
    "UA": ("United", "full", ["united"]),
    "LH": ("Lufthansa", "full", ["united"]),
    "TK": ("Turkish", "full", ["united"]),
    "A3": ("Aegean", "full", ["united"]),
    "LX": ("Swiss", "full", ["united"]),
    "DL": ("Delta", "full", ["delta", "virgin", "flyingblue"]),
    "AF": ("Air France", "full", ["flyingblue", "delta", "virgin"]),
    "KL": ("KLM", "full", ["flyingblue", "delta", "virgin"]),
    "VS": ("Virgin Atlantic", "full", ["virgin", "delta", "flyingblue"]),
    "LY": ("El Al", "full", []),
    "BA": ("British Airways", "full", []),
    "EK": ("Emirates", "full", []),
    "W6": ("Wizz Air", "lowcost", []),
    "FR": ("Ryanair", "lowcost", []),
    "U2": ("easyJet", "lowcost", []),
}

CABIN_CASH = {"economy": 1.0, "premium": 1.8, "business": 4.2, "first": 7.0}
CABIN_MILES = {"economy": 1.0, "premium": 1.6, "business": 2.6, "first": 3.8}


def _rng(*parts) -> random.Random:
    seed = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return random.Random(int(seed[:16], 16))


def _saver_miles(km: float) -> int:
    if km < 1200:
        return 12_500
    if km < 3000:
        return 22_500
    if km < 6000:
        return 30_000
    if km < 9000:
        return 45_000
    return 60_000


def _cash_link(o: str, d: str, day: date) -> str:
    return "https://www.google.com/travel/flights?q=" + quote(f"one way flights from {o} to {d} on {day.isoformat()}")


class SampleProvider:
    name = "Sample data"

    def __init__(self, include_cash: bool = True, include_awards: bool = True):
        # When a real source is connected, sample data only fills the other half.
        self.include_cash = include_cash
        self.include_awards = include_awards
        if not include_cash:
            self.name = "Sample award prices"
        elif not include_awards:
            self.name = "Sample cash prices"

    def search(self, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
        out = []
        for o in airports_in(origin):
            for d in airports_in(destination):
                out += self._search_pair(o, d, day, cabin)
        return out

    def _search_pair(self, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
        if origin not in AIRPORTS or destination not in AIRPORTS or origin == destination:
            return []
        km = distance_km(origin, destination)
        r = _rng(origin, destination, day.isoformat())

        pool = [c for c, (_, kind, _) in CARRIERS.items() if kind == "full" or km < 3500]
        carriers = r.sample(pool, k=min(len(pool), r.randint(2, 5)))
        if cabin != "economy":
            carriers = [c for c in carriers if CARRIERS[c][1] == "full"]

        tz_shift = AIRPORTS[destination][3] - AIRPORTS[origin][3]
        hours = km / 800 + 0.6
        offers: list[Offer] = []

        for c in carriers:
            cname, kind, programs = CARRIERS[c]
            for _ in range(r.randint(1, 3)):
                dep = datetime.combine(day, datetime.min.time()) + timedelta(
                    hours=r.randint(6, 23), minutes=r.choice([0, 10, 25, 40, 55]))
                arr = dep + timedelta(hours=hours + tz_shift)
                seg = Segment(flight_no=f"{c} {r.randint(10, 989)}", origin=origin, destination=destination,
                              depart=dep, arrive=arr, carrier=c)

                # Cash fare
                per_km = 0.045 if kind == "lowcost" else 0.085
                fare = (35 + km * per_km) * CABIN_CASH[cabin] * r.uniform(0.65, 1.7)
                if self.include_cash:
                    offers.append(Offer(segments=(seg,), cabin=cabin, cash_usd=round(fare, 2),
                                        source=f"{self.name} (cash)", booking_url=_cash_link(origin, destination, day)))

                # Award prices in each program that can book this flight
                for prog in (programs if self.include_awards else []):
                    if r.random() > 0.55:  # award seats are often not released
                        continue
                    base = _saver_miles(km) * CABIN_MILES[cabin]
                    if prog == "delta":
                        base *= r.uniform(1.1, 2.4)   # dynamic pricing
                    elif r.random() < 0.3:
                        base *= r.uniform(1.3, 2.0)   # saver gone, higher level
                    taxes = {
                        "united": r.uniform(6, 70),
                        "delta": r.uniform(6, 90),
                        "flyingblue": r.uniform(40, 260),
                        "virgin": r.uniform(6, 60) if c == "DL" else r.uniform(120, 420),
                    }[prog]
                    offers.append(Offer(
                        segments=(seg,), cabin=cabin, cash_usd=round(taxes, 2), program=prog,
                        miles=int(round(base / 500) * 500), source=f"{self.name} ({PROGRAMS[prog]['name']})",
                        booking_url=PROGRAMS[prog]["book_url"], seats_left=r.randint(1, 6),
                    ))
        return offers
