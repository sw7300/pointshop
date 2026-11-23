"""Loyalty programs, transferable card currencies, and default point values.

Transfer ratios checked November 2026. Card issuers change partners and
ratios from time to time, so check before you transfer.
"""
import math

# Airline programs whose award seats the tool can price.
# key: our name for the program; seats_aero: that program's code at seats.aero.
def _p(short, name, cpp, url, seats_aero, unit="miles"):
    return {"short": short, "name": name, "unit": unit, "default_cpp": cpp,
            "book_url": url, "seats_aero": seats_aero}


PROGRAMS = {
    "united": _p("United", "United MileagePlus", 1.2, "https://www.united.com/en/us/book-flight/united-reservations", "united"),
    "delta": _p("Delta", "Delta SkyMiles", 1.1, "https://www.delta.com/flight-search/book-a-flight", "delta"),
    "virgin": _p("Virgin Atlantic", "Virgin Atlantic Flying Club", 1.3, "https://www.virginatlantic.com/en-US/flying-club/reward-flights", "virginatlantic", "points"),
    "flyingblue": _p("Flying Blue", "Air France-KLM Flying Blue", 1.2, "https://wwws.airfrance.us/search/reward-flights", "flyingblue"),
    "aeroplan": _p("Aeroplan", "Air Canada Aeroplan", 1.4, "https://www.aircanada.com/aeroplan/redeem", "aeroplan", "points"),
    "singapore": _p("KrisFlyer", "Singapore Airlines KrisFlyer", 1.3, "https://www.singaporeair.com/en_UK/us/ppsclub-krisflyer/use-miles/redeem-flights/", "singapore"),
    "jetblue": _p("JetBlue", "JetBlue TrueBlue", 1.3, "https://www.jetblue.com/booking/flights", "jetblue", "points"),
    "lifemiles": _p("LifeMiles", "Avianca LifeMiles", 1.4, "https://www.lifemiles.com/fly/find", "lifemiles"),
    "turkish": _p("Turkish", "Turkish Miles&Smiles", 1.3, "https://www.turkishairlines.com/en-int/miles-and-smiles/award-ticket/", "turkish"),
    "etihad": _p("Etihad", "Etihad Guest", 1.2, "https://www.etihad.com/en/etihadguest/spend-miles", "etihad"),
    "emirates": _p("Emirates", "Emirates Skywards", 1.1, "https://www.emirates.com/us/english/skywards/", "emirates"),
    "qatar": _p("Qatar", "Qatar Airways Privilege Club", 1.3, "https://www.qatarairways.com/en/Privilege-Club/redeem-avios.html", "qatar", "Avios"),
    "finnair": _p("Finnair", "Finnair Plus", 1.2, "https://www.finnair.com/en/finnair-plus/use-avios", "finnair", "Avios"),
    "qantas": _p("Qantas", "Qantas Frequent Flyer", 1.2, "https://www.qantas.com/au/en/frequent-flyer/use-points/flights.html", "qantas", "points"),
    "aeromexico": _p("Aeromexico", "Aeromexico Rewards", 1.0, "https://aeromexico.com/en-us/aeromexico-rewards", "aeromexico", "points"),
    "copa": _p("Copa", "Copa ConnectMiles", 1.0, "https://www.copaair.com/en-us/connectmiles/", "copa"),
    # Programs Chase and Capital One don't transfer to (shown so you see every option)
    "american": _p("American", "American AAdvantage", 1.4, "https://www.aa.com/booking/find-flights", "american"),
    "alaska": _p("Alaska", "Alaska Atmos Rewards", 1.4, "https://www.alaskaair.com/search", "alaska", "points"),
    "lufthansa": _p("Lufthansa", "Lufthansa Miles & More", 1.1, "https://www.miles-and-more.com/", "lufthansa"),
    "eurobonus": _p("EuroBonus", "SAS EuroBonus", 1.1, "https://www.flysas.com/en/eurobonus/", "eurobonus", "points"),
    "velocity": _p("Velocity", "Virgin Australia Velocity", 1.0, "https://www.virginaustralia.com/au/en/velocity/", "velocity", "points"),
    "smiles": _p("Smiles", "GOL Smiles", 0.8, "https://www.smiles.com.br/", "smiles"),
    "azul": _p("Azul", "Azul Fidelidade", 0.8, "https://www.voeazul.com.br/", "azul", "points"),
    "ethiopian": _p("Ethiopian", "Ethiopian ShebaMiles", 1.0, "https://www.ethiopianairlines.com/shebamiles", "ethiopian"),
    "saudia": _p("Saudia", "Saudia AlFursan", 1.0, "https://www.saudia.com/alfursan", "saudia"),
}

# Programs left out of results unless you switch them back on in settings.
HIDDEN_BY_DEFAULT = ["smiles"]

# seats.aero program code -> our program key
SEATS_AERO_SOURCES = {v["seats_aero"]: k for k, v in PROGRAMS.items()}

# Card currencies and the programs they move into: {currency: {program: ratio}}
# ratio = airline miles received per 1 card point.
TRANSFERS = {
    "chase": {"name": "Chase Ultimate Rewards",
              "partners": {"united": 1.0, "flyingblue": 1.0, "virgin": 1.0, "aeroplan": 1.0,
                           "singapore": 1.0, "jetblue": 1.0}},
    "capitalone": {"name": "Capital One miles",
                   "partners": {"flyingblue": 1.0, "virgin": 1.0, "aeroplan": 1.0, "singapore": 1.0,
                                "lifemiles": 1.0, "turkish": 1.0, "etihad": 1.0, "qatar": 1.0,
                                "finnair": 1.0, "qantas": 1.0, "aeromexico": 1.0,
                                "emirates": 0.75, "jetblue": 0.6, "copa": 0.75}},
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
