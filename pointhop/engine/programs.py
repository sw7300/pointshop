"""Loyalty programs, transferable card currencies, and default point values.

Transfer ratios checked November 2026. Card issuers change partners and
ratios from time to time, so check before you transfer.
"""
import math

# Airline programs whose award seats the tool can price.
PROGRAMS = {
    "united": {"short": "United", "name": "United MileagePlus", "unit": "miles", "default_cpp": 1.2,
               "book_url": "https://www.united.com/en/us/book-flight/united-reservations"},
    "delta": {"short": "Delta", "name": "Delta SkyMiles", "unit": "miles", "default_cpp": 1.1,
              "book_url": "https://www.delta.com/flight-search/book-a-flight"},
    "virgin": {"short": "Virgin Atlantic", "name": "Virgin Atlantic Flying Club", "unit": "points", "default_cpp": 1.3,
               "book_url": "https://www.virginatlantic.com/en-US/flying-club/reward-flights"},
    "flyingblue": {"short": "Flying Blue", "name": "Air France-KLM Flying Blue", "unit": "miles", "default_cpp": 1.2,
                   "book_url": "https://wwws.airfrance.us/search/reward-flights"},
}

# Card currencies and the programs they move into: {currency: {program: ratio}}
# ratio = airline miles received per 1 card point.
TRANSFERS = {
    "chase": {"name": "Chase Ultimate Rewards",
              "partners": {"united": 1.0, "flyingblue": 1.0, "virgin": 1.0}},
    "capitalone": {"name": "Capital One miles",
                   "partners": {"flyingblue": 1.0, "virgin": 1.0}},
}


def plan_funding(needed: dict[str, int], balances: dict[str, int]) -> tuple[bool, list[dict], dict[str, int]]:
    """Work out whether `needed` airline miles can be covered by `balances`.

    `balances` may contain airline programs and card currencies. Airline miles
    already in the program are used first; the rest comes from card transfers,
    preferring the currency that can reach the fewest programs (so the flexible
    one stays available for programs only it can reach).

    Returns (affordable, plan steps, shortfall by program).
    """
    remaining = {k: int(v) for k, v in balances.items() if v}
    plan: list[dict] = []
    shortfall: dict[str, int] = {}

    # Programs reachable by fewer currencies get funded first.
    def reach(program: str) -> int:
        return sum(1 for c in TRANSFERS.values() if program in c["partners"])

    for program in sorted(needed, key=reach):
        need = needed[program]
        have = min(remaining.get(program, 0), need)
        if have:
            plan.append({"use": program, "points": have, "into": program})
            remaining[program] -= have
            need -= have

        sources = [c for c, info in TRANSFERS.items() if program in info["partners"] and remaining.get(c, 0) > 0]
        sources.sort(key=lambda c: len(TRANSFERS[c]["partners"]))
        for cur in sources:
            if need <= 0:
                break
            ratio = TRANSFERS[cur]["partners"][program]
            card_pts_needed = math.ceil(need / ratio)
            # Transfers go in 1,000-point blocks, so round the transfer up.
            card_pts_needed = math.ceil(card_pts_needed / 1000) * 1000
            take = min(remaining[cur], card_pts_needed)
            got = int(take * ratio)
            plan.append({"use": cur, "points": take, "into": program, "receives": got})
            remaining[cur] -= take
            need -= got
        if need > 0:
            shortfall[program] = need

    return (not shortfall), plan, shortfall
