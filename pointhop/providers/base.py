"""What every data source (airline award search, cash fare source) implements.

To add an airline: make a class with a `name` and a `search` method that
returns Offer objects for ONE ticket from origin to destination on that date.
The engine does all the joining, pricing and ranking.
"""
from __future__ import annotations

import threading
import time
from datetime import date
from typing import Protocol
from urllib.parse import quote

from engine.models import Offer


class Provider(Protocol):
    name: str

    def search(self, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
        ...


def google_flights_link(origin: str, destination: str, day: date) -> str:
    """A Google Flights search for this one-way flight, for the Book link."""
    return "https://www.google.com/travel/flights?q=" + quote(
        f"one way flights from {origin} to {destination} on {day.isoformat()}")


class Blocked(Exception):
    """Raised when a site refuses or challenges us (CAPTCHA, 403, bot wall).

    We never try to get around it; the provider just stops for this run.
    """


class Polite:
    """Spaces out requests to one site so searches look like a person's, not a crawler's."""

    def __init__(self, min_gap_seconds: float = 4.0):
        self.min_gap = min_gap_seconds
        self._last = 0.0
        self._lock = threading.Lock()
        self.blocked = False

    def wait(self) -> None:
        if self.blocked:
            raise Blocked("site blocked an earlier request in this search; skipping")
        with self._lock:
            gap = time.monotonic() - self._last
            if gap < self.min_gap:
                time.sleep(self.min_gap - gap)
            self._last = time.monotonic()
