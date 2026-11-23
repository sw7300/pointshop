"""Core data types shared by providers and the trip engine."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class Segment:
    """One physical flight."""
    flight_no: str          # e.g. "UA 91"
    origin: str             # IATA airport code
    destination: str
    depart: datetime        # local time at origin
    arrive: datetime        # local time at destination
    carrier: str            # marketing carrier code, e.g. "UA"


@dataclass(frozen=True)
class Offer:
    """A bookable fare for one ticket (one or more segments on a single booking).

    Exactly one way to pay:
      - cash:  cash_usd set, program None
      - award: program + miles set, cash_usd holds the award taxes/fees
    """
    segments: tuple[Segment, ...]
    cabin: str                      # "economy" | "premium" | "business" | "first"
    cash_usd: float                 # fare (cash) or taxes/fees (award)
    program: Optional[str] = None   # loyalty program key, e.g. "united"
    miles: int = 0
    source: str = ""                # which provider produced it
    booking_url: str = ""
    seats_left: Optional[int] = None
    updated_at: Optional[str] = None  # when the price was last checked (cached sources)
    stops_override: Optional[int] = None  # when segments don't list every stop
    ref: Optional[str] = None             # the source's own ID, used to ask it to recheck

    @property
    def stops(self) -> int:
        if self.stops_override is not None:
            return self.stops_override
        return len(self.segments) - 1

    @property
    def is_award(self) -> bool:
        return self.program is not None

    @property
    def origin(self) -> str:
        return self.segments[0].origin

    @property
    def destination(self) -> str:
        return self.segments[-1].destination

    @property
    def depart(self) -> datetime:
        return self.segments[0].depart

    @property
    def arrive(self) -> datetime:
        return self.segments[-1].arrive


@dataclass
class Layover:
    airport: str
    minutes: int
    overnight: bool
    warnings: list[str] = field(default_factory=list)


@dataclass
class Trip:
    """A full itinerary made of one or more separately booked tickets."""
    tickets: list[Offer]
    layovers: list[Layover]
    cash_usd: float = 0.0                       # total money out of pocket
    miles_by_program: dict[str, int] = field(default_factory=dict)
    effective_usd: float = 0.0                  # cash + points valued at your cents-per-point
    payment_type: str = ""                      # "points" | "cash" | "mixed"
    affordable: Optional[bool] = None           # None = no balances given
    funding_plan: list[dict] = field(default_factory=list)
    shortfall: dict[str, int] = field(default_factory=dict)

    @property
    def self_transfers(self) -> int:
        return len(self.tickets) - 1

    def to_dict(self) -> dict:
        def seg(s: Segment) -> dict:
            d = asdict(s)
            d["depart"] = s.depart.isoformat(timespec="minutes")
            d["arrive"] = s.arrive.isoformat(timespec="minutes")
            return d

        return {
            "tickets": [
                {
                    "segments": [seg(s) for s in o.segments],
                    "cabin": o.cabin,
                    "cash_usd": round(o.cash_usd, 2),
                    "program": o.program,
                    "miles": o.miles,
                    "source": o.source,
                    "booking_url": o.booking_url,
                    "seats_left": o.seats_left,
                    "updated_at": o.updated_at,
                    "stops": o.stops,
                    "ref": o.ref,
                }
                for o in self.tickets
            ],
            "layovers": [asdict(l) for l in self.layovers],
            "cash_usd": round(self.cash_usd, 2),
            "miles_by_program": self.miles_by_program,
            "effective_usd": round(self.effective_usd, 2),
            "payment_type": self.payment_type,
            "self_transfers": self.self_transfers,
            "depart": self.tickets[0].depart.isoformat(timespec="minutes"),
            "arrive": self.tickets[-1].arrive.isoformat(timespec="minutes"),
            "affordable": self.affordable,
            "funding_plan": self.funding_plan,
            "shortfall": self.shortfall,
        }
