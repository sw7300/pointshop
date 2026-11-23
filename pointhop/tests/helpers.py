"""Small builders shared by the tests."""
from __future__ import annotations

from datetime import date, datetime

from engine.models import Offer, Segment

DAY = date(2027, 3, 1)


def offer(o, d, dep, arr, cash, program=None, miles=0, flight="XX 1") -> Offer:
    """A one-flight ticket: cash when `program` is None, otherwise an award."""
    seg = Segment(flight, o, d, datetime.fromisoformat(dep), datetime.fromisoformat(arr), flight[:2])
    return Offer(segments=(seg,), cabin="economy", cash_usd=cash, program=program, miles=miles, source="test")


class FakeProvider:
    """Returns the given offers that match the route and day exactly."""
    name = "fake"

    def __init__(self, offers):
        self.offers = offers

    def search(self, o, d, day, cabin):
        return [x for x in self.offers if x.origin == o and x.destination == d and x.depart.date() == day]


def of_type(result: dict, payment_type: str) -> list[dict]:
    return [t for t in result["trips"] if t["payment_type"] == payment_type]
