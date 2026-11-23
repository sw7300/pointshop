"""Real cash fares, using whichever Google Flights route works where Pointhop runs.

1. The free Fli tool talks to Google Flights directly. Works from a home
   connection (your Mac); Google refuses it from cloud servers like Render.
2. SerpApi fetches the same Google Flights results and works anywhere, but its
   free plan is limited (250 searches a month).

Once Google refuses the free route, Pointhop skips it for an hour and uses
SerpApi, so searches don't waste time on requests that will fail. Results are
kept for 6 hours so repeat searches cost nothing.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import date

from engine.models import Offer
from providers import googleflights, serpapi
from providers.base import Blocked

CACHE_HOURS = 6
SKIP_FREE_ROUTE_MINUTES = 60
# Most SerpApi lookups one search may use (saved results don't count). Change with
# the SERPAPI_MAX_PER_SEARCH setting.
PAID_LOOKUPS_PER_SEARCH = int(os.environ.get("SERPAPI_MAX_PER_SEARCH", "40"))

# Render's servers are always refused by Google, so don't try the free route there.
ON_CLOUD = os.environ.get("RENDER", "").lower() == "true" or os.environ.get("POINTHOP_SKIP_FREE_ROUTE") == "1"
MAX_CACHED = 3000

_cache: dict[tuple, tuple[float, list[Offer]]] = {}
_lock = threading.Lock()
_free_route_blocked_until = 0.0


def configured() -> bool:
    return (googleflights.available() and not ON_CLOUD) or bool(serpapi.key())


class CashProvider:
    name = "Google Flights"

    def __init__(self):
        self.free = googleflights.GoogleFlightsProvider() if googleflights.available() and not ON_CLOUD else None
        self.paid = serpapi.SerpApiProvider() if serpapi.key() else None
        self.notes: list[str] = []
        self.paid_calls = 0
        self.limit = PAID_LOOKUPS_PER_SEARCH  # the page can set this per search
        self.skipped = 0
        self._count_lock = threading.Lock()

    def search(self, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
        global _free_route_blocked_until
        k = (origin, destination, day, cabin)
        with _lock:
            hit = _cache.get(k)
        if hit and time.time() - hit[0] < CACHE_HOURS * 3600:
            return hit[1]

        offers = None
        error = None
        if self.free and time.time() > _free_route_blocked_until:
            try:
                offers = self.free.search(origin, destination, day, cabin)
            except Exception as e:  # 429 / blocked / changed API
                error = e
                if "429" in str(e) or isinstance(e, Blocked):
                    _free_route_blocked_until = time.time() + SKIP_FREE_ROUTE_MINUTES * 60
                    self._note("Google refused direct requests from this server, so cash prices "
                               "are coming through SerpApi." if self.paid else
                               "Google refused direct requests from this server. Add a SERPAPI_KEY "
                               "setting, or run Pointhop on your Mac, to get cash prices.")
        if offers is None and self.paid:
            with self._count_lock:
                over = self.paid_calls >= self.limit
                if over:
                    self.skipped += 1
                else:
                    self.paid_calls += 1
            if over:
                self._note_limit()
                return []
            offers = self.paid.search(origin, destination, day, cabin)
        if offers is None:
            raise error or Blocked("no cash price source is set up")

        with _lock:
            _cache[k] = (time.time(), offers)
            if len(_cache) > MAX_CACHED:  # drop the oldest saved results
                for old in sorted(_cache, key=lambda x: _cache[x][0])[: len(_cache) - MAX_CACHED]:
                    del _cache[old]
        return offers

    def _note_limit(self) -> None:
        text = (f"Cash prices: used this search's limit of {self.limit} SerpApi lookups, "
                "so some days or connection cities have no cash prices (the dates closest to yours were "
                "checked first). Searching the same thing again within 6 hours is free. "
                "You can raise the limit under Points & settings.")
        if text not in self.notes:
            self.notes.append(text)

    def _note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)
