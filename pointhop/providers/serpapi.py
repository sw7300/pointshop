"""Cash fares from Google Flights through SerpApi (serpapi.com).

Used when Google refuses requests from the server directly (as it does on
Render). Needs a SerpApi key in the SERPAPI_KEY setting. The free plan has
250 searches a month; SerpApi serves repeats within an hour from its cache for
free, and Pointhop keeps its own 6-hour cache on top of that.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from urllib.parse import quote

from engine.airports import airports_in
from engine.models import Offer, Segment
from providers.base import Blocked

API = "https://serpapi.com/search.json"
CLASS = {"economy": 1, "premium": 2, "business": 3, "first": 4}


def key() -> str:
    return os.environ.get("SERPAPI_KEY", "").strip()


def _link(o: str, d: str, day: date) -> str:
    return "https://www.google.com/travel/flights?q=" + quote(f"one way flights from {o} to {d} on {day.isoformat()}")


def to_offers(body: dict, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
    offers = []
    for item in (body.get("best_flights") or []) + (body.get("other_flights") or []):
        price, flights = item.get("price"), item.get("flights") or []
        if not price or not flights:
            continue
        try:
            segs = tuple(
                Segment(
                    flight_no=f.get("flight_number") or f.get("airline", "?"),
                    origin=f["departure_airport"]["id"],
                    destination=f["arrival_airport"]["id"],
                    depart=datetime.strptime(f["departure_airport"]["time"], "%Y-%m-%d %H:%M"),
                    arrive=datetime.strptime(f["arrival_airport"]["time"], "%Y-%m-%d %H:%M"),
                    carrier=(f.get("flight_number") or "??")[:2],
                )
                for f in flights
            )
        except (KeyError, ValueError):
            continue
        offers.append(Offer(segments=segs, cabin=cabin, cash_usd=float(price),
                            source="Google Flights (SerpApi)", booking_url=_link(origin, destination, day)))
    return offers


class SerpApiProvider:
    name = "Google Flights via SerpApi"

    def __init__(self, api_key: str | None = None):
        self.key = api_key or key()
        self.blocked = None

    def search(self, origin: str, destination: str, day: date, cabin: str) -> list[Offer]:
        if self.blocked:
            raise Blocked(self.blocked)
        params = {"engine": "google_flights", "departure_id": ",".join(airports_in(origin)),
                  "arrival_id": ",".join(airports_in(destination)),
                  "outbound_date": day.isoformat(), "type": 2, "travel_class": CLASS.get(cabin, 1),
                  "currency": "USD", "hl": "en", "gl": "us", "api_key": self.key}
        try:
            with urllib.request.urlopen(API + "?" + urllib.parse.urlencode(params), timeout=40) as r:
                body = json.load(r)
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get("error", "")
            except Exception:
                msg = ""
            if e.code in (401, 403) or "run out" in msg.lower() or "invalid api key" in msg.lower():
                self.blocked = f"SerpApi: {msg or 'key rejected'}"
                raise Blocked(self.blocked)
            raise RuntimeError(f"SerpApi answered {e.code} {msg}".strip())
        if body.get("error"):
            if "no results" in body["error"].lower():
                return []
            raise RuntimeError(f"SerpApi: {body['error']}")
        return to_offers(body, origin, destination, day, cabin)
