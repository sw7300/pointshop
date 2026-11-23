"""Small airport table used to pick sensible connection cities.

utc_offset is standard time (used only by the sample data generator).
Add rows here to make more hubs available.
"""
import math
from datetime import datetime

AIRPORTS = {
    # code: (city, lat, lon, utc_offset_hours)
    "TLV": ("Tel Aviv", 32.01, 34.89, 2),
    "ATH": ("Athens", 37.94, 23.94, 2),
    "LCA": ("Larnaca", 34.88, 33.63, 2),
    "IST": ("Istanbul", 41.26, 28.74, 3),
    "FCO": ("Rome", 41.80, 12.25, 1),
    "MXP": ("Milan", 45.63, 8.72, 1),
    "VIE": ("Vienna", 48.11, 16.57, 1),
    "BUD": ("Budapest", 47.44, 19.26, 1),
    "WAW": ("Warsaw", 52.17, 20.97, 1),
    "PRG": ("Prague", 50.10, 14.26, 1),
    "MUC": ("Munich", 48.35, 11.79, 1),
    "FRA": ("Frankfurt", 50.03, 8.56, 1),
    "ZRH": ("Zurich", 47.46, 8.55, 1),
    "CDG": ("Paris", 49.01, 2.55, 1),
    "AMS": ("Amsterdam", 52.31, 4.76, 1),
    "BRU": ("Brussels", 50.90, 4.48, 1),
    "CPH": ("Copenhagen", 55.62, 12.65, 1),
    "LHR": ("London", 51.47, -0.45, 0),
    "DUB": ("Dublin", 53.43, -6.27, 0),
    "MAD": ("Madrid", 40.47, -3.56, 1),
    "BCN": ("Barcelona", 41.30, 2.08, 1),
    "LIS": ("Lisbon", 38.77, -9.13, 0),
    "KEF": ("Reykjavik", 63.98, -22.61, 0),
    "DXB": ("Dubai", 25.25, 55.36, 4),
    "AUH": ("Abu Dhabi", 24.43, 54.65, 4),
    "DOH": ("Doha", 25.27, 51.61, 3),
    "BOM": ("Mumbai", 19.09, 72.87, 5.5),
    "DEL": ("Delhi", 28.56, 77.10, 5.5),
    "BKK": ("Bangkok", 13.69, 100.75, 7),
    "SIN": ("Singapore", 1.36, 103.99, 8),
    "HKG": ("Hong Kong", 22.31, 113.91, 8),
    "NRT": ("Tokyo", 35.77, 140.39, 9),
    "ICN": ("Seoul", 37.46, 126.44, 9),
    "JFK": ("New York JFK", 40.64, -73.78, -5),
    "EWR": ("Newark", 40.69, -74.17, -5),
    "BOS": ("Boston", 42.36, -71.01, -5),
    "IAD": ("Washington", 38.95, -77.46, -5),
    "ATL": ("Atlanta", 33.64, -84.43, -5),
    "MIA": ("Miami", 25.79, -80.29, -5),
    "ORD": ("Chicago", 41.97, -87.91, -6),
    "DTW": ("Detroit", 42.21, -83.35, -5),
    "YYZ": ("Toronto", 43.68, -79.63, -5),
    "YUL": ("Montreal", 45.47, -73.74, -5),
    "DEN": ("Denver", 39.86, -104.67, -7),
    "DFW": ("Dallas", 32.90, -97.04, -6),
    "IAH": ("Houston", 29.98, -95.34, -6),
    "LAX": ("Los Angeles", 33.94, -118.41, -8),
    "SFO": ("San Francisco", 37.62, -122.38, -8),
    "SEA": ("Seattle", 47.45, -122.31, -8),
    # Extra airports in multi-airport cities
    "LGA": ("New York LaGuardia", 40.78, -73.87, -5),
    "HPN": ("White Plains", 41.07, -73.71, -5),
    "ISP": ("Long Island Islip", 40.80, -73.10, -5),
    "LGW": ("London Gatwick", 51.15, -0.19, 0),
    "STN": ("London Stansted", 51.89, 0.24, 0),
    "LTN": ("London Luton", 51.87, -0.37, 0),
    "LCY": ("London City", 51.50, 0.05, 0),
    "ORY": ("Paris Orly", 48.73, 2.36, 1),
    "BVA": ("Paris Beauvais", 49.45, 2.11, 1),
    "LIN": ("Milan Linate", 45.45, 9.28, 1),
    "BGY": ("Milan Bergamo", 45.67, 9.70, 1),
    "CIA": ("Rome Ciampino", 41.80, 12.59, 1),
    "SAW": ("Istanbul Sabiha", 40.90, 29.31, 3),
    "DCA": ("Washington National", 38.85, -77.04, -5),
    "BWI": ("Baltimore", 39.18, -76.67, -5),
    "MDW": ("Chicago Midway", 41.79, -87.75, -6),
    "HND": ("Tokyo Haneda", 35.55, 139.78, 9),
    "GMP": ("Seoul Gimpo", 37.56, 126.80, 9),
    "SHJ": ("Sharjah", 25.33, 55.52, 4),
    "DWC": ("Dubai World Central", 24.90, 55.16, 4),
    "BER": ("Berlin", 52.37, 13.50, 1),
    "VKO": ("Moscow Vnukovo", 55.60, 37.27, 3),
    "SVO": ("Moscow Sheremetyevo", 55.97, 37.41, 3),
    # Vacation airports
    "SKG": ("Thessaloniki", 40.52, 22.97, 2),
    "HER": ("Heraklion, Crete", 35.34, 25.18, 2),
    "CHQ": ("Chania, Crete", 35.53, 24.15, 2),
    "RHO": ("Rhodes", 36.41, 28.09, 2),
    "JTR": ("Santorini", 36.40, 25.48, 2),
    "JMK": ("Mykonos", 37.44, 25.35, 2),
    "CFU": ("Corfu", 39.60, 19.91, 2),
    "KGS": ("Kos", 36.79, 27.09, 2),
    "ZTH": ("Zakynthos", 37.75, 20.88, 2),
    "PFO": ("Paphos", 34.72, 32.49, 2),
    "PMI": ("Palma de Mallorca", 39.55, 2.74, 1),
    "IBZ": ("Ibiza", 38.87, 1.37, 1),
    "MAH": ("Menorca", 39.86, 4.22, 1),
    "TFS": ("Tenerife South", 28.04, -16.57, 0),
    "LPA": ("Gran Canaria", 27.93, -15.39, 0),
    "ACE": ("Lanzarote", 28.95, -13.61, 0),
    "FUE": ("Fuerteventura", 28.45, -13.86, 0),
    "SPU": ("Split", 43.54, 16.30, 1),
    "DBV": ("Dubrovnik", 42.56, 18.27, 1),
    "ZAD": ("Zadar", 44.11, 15.35, 1),
    "OPO": ("Porto", 41.24, -8.68, 0),
    "FAO": ("Faro", 37.01, -7.97, 0),
    "FNC": ("Madeira", 32.70, -16.77, 0),
    "AGP": ("Malaga", 36.67, -4.50, 1),
    "ALC": ("Alicante", 38.28, -0.56, 1),
    "SVQ": ("Seville", 37.42, -5.89, 1),
    "CTA": ("Catania, Sicily", 37.47, 15.07, 1),
    "PMO": ("Palermo, Sicily", 38.18, 13.10, 1),
    "CAG": ("Cagliari, Sardinia", 39.25, 9.06, 1),
    "OLB": ("Olbia, Sardinia", 40.90, 9.52, 1),
    "NAP": ("Naples", 40.88, 14.29, 1),
    "AYT": ("Antalya", 36.90, 30.80, 3),
    "DLM": ("Dalaman", 36.71, 28.79, 3),
    "BJV": ("Bodrum", 37.25, 27.66, 3),
    "TGD": ("Podgorica", 42.36, 19.25, 1),
    "TIV": ("Tivat", 42.40, 18.72, 1),
    "TIA": ("Tirana", 41.41, 19.72, 1),
    "BOJ": ("Burgas", 42.57, 27.52, 2),
    "VAR": ("Varna", 43.23, 27.83, 2),
    "TBS": ("Tbilisi", 41.67, 44.95, 4),
    "BUS": ("Batumi", 41.61, 41.60, 4),
}

# Real time-zone rules (summer time included). AIRPORTS' fixed offsets are the fallback.
_TZ_GROUPS = {
    "Asia/Jerusalem": "TLV", "Europe/Athens": "ATH SKG HER CHQ RHO JTR JMK CFU KGS ZTH",
    "Asia/Nicosia": "LCA PFO", "Europe/Istanbul": "IST SAW AYT DLM BJV",
    "Europe/Rome": "FCO MXP LIN BGY CIA CTA PMO CAG OLB NAP", "Europe/Vienna": "VIE",
    "Europe/Budapest": "BUD", "Europe/Warsaw": "WAW", "Europe/Prague": "PRG",
    "Europe/Berlin": "MUC FRA BER", "Europe/Zurich": "ZRH", "Europe/Paris": "CDG ORY BVA",
    "Europe/Amsterdam": "AMS", "Europe/Brussels": "BRU", "Europe/Copenhagen": "CPH",
    "Europe/London": "LHR LGW STN LTN LCY", "Europe/Dublin": "DUB",
    "Europe/Madrid": "MAD BCN PMI IBZ MAH AGP ALC SVQ", "Atlantic/Canary": "TFS LPA ACE FUE",
    "Europe/Lisbon": "LIS OPO FAO", "Atlantic/Madeira": "FNC", "Atlantic/Reykjavik": "KEF",
    "Asia/Dubai": "DXB AUH SHJ DWC", "Asia/Qatar": "DOH", "Asia/Kolkata": "BOM DEL",
    "Asia/Bangkok": "BKK", "Asia/Singapore": "SIN", "Asia/Hong_Kong": "HKG",
    "Asia/Tokyo": "NRT HND", "Asia/Seoul": "ICN GMP",
    "America/New_York": "JFK EWR BOS IAD ATL MIA DTW LGA HPN ISP DCA BWI",
    "America/Toronto": "YYZ YUL", "America/Chicago": "ORD MDW DFW IAH", "America/Denver": "DEN",
    "America/Los_Angeles": "LAX SFO SEA", "Europe/Zagreb": "SPU DBV ZAD",
    "Europe/Podgorica": "TGD TIV", "Europe/Tirane": "TIA", "Europe/Sofia": "BOJ VAR",
    "Asia/Tbilisi": "TBS BUS", "Europe/Moscow": "VKO SVO",
}
TIMEZONES = {code: tz for tz, codes in _TZ_GROUPS.items() for code in codes.split()}


def utc_offset_hours(airport: str, when: datetime) -> float | None:
    """Hours ahead of UTC at `airport` around `when` (summer time included)."""
    tz = TIMEZONES.get(airport)
    if tz:
        try:
            from zoneinfo import ZoneInfo
            off = when.replace(tzinfo=ZoneInfo(tz)).utcoffset()
            if off is not None:
                return off.total_seconds() / 3600
        except Exception:
            pass
    if airport in AIRPORTS:
        return AIRPORTS[airport][3]
    return None


# City codes that search every airport in that city at once.
# The first airport is used for distances.
METROS = {
    "NYC": ("New York (all airports)", ["JFK", "EWR", "LGA", "HPN", "ISP"]),
    "LON": ("London (all airports)", ["LHR", "LGW", "STN", "LTN", "LCY"]),
    "PAR": ("Paris (all airports)", ["CDG", "ORY", "BVA"]),
    "MIL": ("Milan (all airports)", ["MXP", "LIN", "BGY"]),
    "ROM": ("Rome (all airports)", ["FCO", "CIA"]),
    "IST": ("Istanbul (all airports)", ["IST", "SAW"]),
    "WAS": ("Washington (all airports)", ["IAD", "DCA", "BWI"]),
    "CHI": ("Chicago (all airports)", ["ORD", "MDW"]),
    "TYO": ("Tokyo (all airports)", ["NRT", "HND"]),
    "SEL": ("Seoul (all airports)", ["ICN", "GMP"]),
    "DXB": ("Dubai (all airports)", ["DXB", "DWC", "SHJ"]),
    "MOW": ("Moscow (all airports)", ["SVO", "VKO"]),
    # Vacation areas (type the name, e.g. "Greek islands")
    "GREEK ISLANDS": ("Crete, Rhodes, Santorini, Mykonos, Corfu, Kos, Zakynthos",
                      ["HER", "CHQ", "RHO", "JTR", "JMK", "CFU", "KGS", "ZTH"]),
    "GREECE": ("Athens, Thessaloniki and the islands",
               ["ATH", "SKG", "HER", "CHQ", "RHO", "JTR", "JMK", "CFU", "KGS", "ZTH"]),
    "CYPRUS": ("Larnaca and Paphos", ["LCA", "PFO"]),
    "BALEARICS": ("Mallorca, Ibiza, Menorca", ["PMI", "IBZ", "MAH"]),
    "CANARY ISLANDS": ("Tenerife, Gran Canaria, Lanzarote, Fuerteventura", ["TFS", "LPA", "ACE", "FUE"]),
    "SOUTHERN SPAIN": ("Malaga, Alicante, Seville", ["AGP", "ALC", "SVQ"]),
    "PORTUGAL": ("Lisbon, Porto, Faro, Madeira", ["LIS", "OPO", "FAO", "FNC"]),
    "CROATIA COAST": ("Split, Dubrovnik, Zadar", ["SPU", "DBV", "ZAD"]),
    "ITALIAN ISLANDS": ("Sicily and Sardinia", ["CTA", "PMO", "CAG", "OLB"]),
    "SOUTHERN ITALY": ("Naples, Sicily", ["NAP", "CTA", "PMO"]),
    "TURKISH RIVIERA": ("Antalya, Dalaman, Bodrum", ["AYT", "DLM", "BJV"]),
    "MONTENEGRO ALBANIA": ("Podgorica, Tivat, Tirana", ["TGD", "TIV", "TIA"]),
    "BULGARIA COAST": ("Burgas and Varna", ["BOJ", "VAR"]),
    "GEORGIA": ("Tbilisi and Batumi", ["TBS", "BUS"]),
}


def airports_in(code: str) -> list[str]:
    """The airports a code stands for: a city or area's airports, or the airport itself."""
    code = " ".join(code.upper().replace("-", " ").replace("_", " ").split())
    if code in METROS:
        return list(METROS[code][1])
    return [code]


def primary(code: str) -> str:
    return airports_in(code)[0]


def known(code: str) -> bool:
    return primary(code) in AIRPORTS


def same_place(airport: str, code: str) -> bool:
    return airport in airports_in(code)

# Hubs worth trying as self-transfer points (big airports with lots of cheap
# and award-friendly departures).
DEFAULT_HUBS = [
    "ATH", "LCA", "IST", "FCO", "MXP", "VIE", "BUD", "WAW", "MUC", "FRA", "ZRH",
    "CDG", "AMS", "BRU", "CPH", "LHR", "DUB", "MAD", "BCN", "LIS", "KEF",
    "DXB", "AUH", "DOH", "JFK", "EWR", "BOS", "IAD", "ATL", "ORD", "DTW", "YYZ",
    "MIA", "DFW", "DEN", "LAX", "SFO",
]


def distance_km(a: str, b: str) -> float:
    _, lat1, lon1, _ = AIRPORTS[primary(a)]
    _, lat2, lon2, _ = AIRPORTS[primary(b)]
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def pick_hubs(origin: str, destination: str, max_hubs: int = 8, max_detour: float = 1.35,
              candidates: list[str] | None = None) -> list[str]:
    """Connection cities that don't add too much distance, best first."""
    if not known(origin) or not known(destination):
        return []
    direct = distance_km(origin, destination) or 1
    if direct < 2500:
        # On short trips a bigger detour is normal (e.g. reaching Greek islands through Athens).
        max_detour = max(max_detour, 1.8)
    scored = []
    for h in candidates or DEFAULT_HUBS:
        if same_place(h, origin) or same_place(h, destination) or h not in AIRPORTS:
            continue
        detour = (distance_km(origin, h) + distance_km(h, destination)) / direct
        # Skip hubs that are basically on top of either end.
        if detour <= max_detour and distance_km(origin, h) > 250 and distance_km(h, destination) > 250:
            scored.append((detour, h))
    scored.sort()
    return [h for _, h in scored[:max_hubs]]
