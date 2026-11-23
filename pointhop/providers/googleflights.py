"""Real cash fares from Google Flights, using the open-source Fli library
(github.com/punitarani/fli). Covers most airlines Google Flights lists,
including low-cost and regional ones such as Israir and Arkia.

Fli talks to Google Flights' internal API, which is unofficial: it can break
when Google changes things, and Google may refuse requests from cloud servers.
"""
from __future__ import annotations

from datetime import date, datetime
from urllib.parse import quote

from engine.airports import airports_in
from engine.models import Offer, Segment
from providers.base import Blocked, Polite

SEAT = {"economy": "ECONOMY", "premium": "PREMIUM_ECONOMY", "business": "BUSINESS", "first": "FIRST"}


def available() -> bool:
    try:
        import fli.search  # noqa: F401
        return True
    except Exception:  # missing or broken install: fall back to sample data
        return False


def _code(enum_value) -> str:
    """Fli airline/airport enums are named by IATA code; fall back to the value."""
    return getattr(enum_value, "name", None) or str(getattr(enum_value, "value", enum_value))


def _dt(value) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def _link(o: str, d: str, day: date) -> str:
    return "https://www.google.com/travel/flights?q=" + quote(f"one way flights from {o} to {d} on {day.isoformat()}")


def to_offers(results, origin: str, destination: str, day: date, cabin: str, source: str) -> list[Offer]:
    """Turn Fli results into Offers. Kept separate so it can be tested without the network."""
    offers = []
    for f in results or []:
        price = getattr(f, "price", None)
        legs = getattr(f, "legs", None) or []
        if not price or not legs:
            continue
        segs = tuple(
            Segment(
                flight_no=f"{_code(l.airline)} {l.flight_number}",
                origin=_code(l.departure_airport),
                destination=_code(l.arrival_airport),
                depart=_dt(l.departure_datetime),
                arrive=_dt(l.arrival_datetime),
                carrier=_code(l.airline),
            )
            for l in legs
        )
        offers.append(Offer(segments=segs, cabin=cabin, cash_usd=float(price), source=source,
                            booking_url=_link(origin, destination, day)))
    return offers


class GoogleFlightsProvider:
    name = "Google Flights"

    def __init__(self):
        self.pace = Polite(min_gap_seconds=0.7)
        self.failures = 0

    def search(self, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
        from fli.models import (Airport, FlightSearchFilters, FlightSegment, MaxStops,
                                PassengerInfo, SeatType, SortBy)
        from fli.search import SearchFlights

        dep = [[Airport[a], 0] for a in airports_in(origin) if a in Airport.__members__]
        arr = [[Airport[a], 0] for a in airports_in(destination) if a in Airport.__members__]
        if not dep or not arr:
            return []  # airports Fli doesn't know

        self.pace.wait()
        filters = FlightSearchFilters(
            passenger_info=PassengerInfo(adults=1),
            flight_segments=[FlightSegment(departure_airport=dep, arrival_airport=arr,
                                           travel_date=day.isoformat())],
            seat_type=getattr(SeatType, SEAT.get(cabin, "ECONOMY")),
            stops=MaxStops.ANY,
            sort_by=SortBy.CHEAPEST,
        )
        try:
            results = SearchFlights().search(filters)
        except Exception as e:
            self.failures += 1
            if self.failures >= 3:
                # Several failures in one search usually means Google is refusing us.
                self.pace.blocked = True
                raise Blocked(f"Google Flights stopped answering ({e}); skipping the rest of this search")
            raise
        return to_offers(results, origin, destination, day, cabin, self.name)
