"""Pointhop: self-transfer flight search on points, cash, or both.

Run:  python app.py   then open http://127.0.0.1:5050
"""
from __future__ import annotations

import hmac
import os
from datetime import date

from flask import Flask, Response, jsonify, request, send_from_directory

from engine.airports import AIRPORTS, DEFAULT_HUBS, METROS
from engine.programs import DEFAULT_BONUSES, HIDDEN_BY_DEFAULT, PROGRAMS, TRANSFERS
from engine.search import SearchParams, search
from providers.cash import CashProvider, configured as cash_configured
from providers.googleflights import GoogleFlightsProvider
from providers.serpapi import key as serpapi_key
from providers.sample import SampleProvider
from providers.seatsaero import SeatsAeroProvider, key as seats_aero_key, refresh as seats_aero_refresh

app = Flask(__name__, static_folder="static")

# When APP_PASSWORD is set (phone mode and Render), every page asks for it.
# Your browser shows a login box; the username can be anything.
PASSWORD = os.environ.get("APP_PASSWORD", "")


@app.before_request
def require_password():
    if not PASSWORD:
        return None
    auth = request.authorization
    if auth and auth.password and hmac.compare_digest(auth.password, PASSWORD):
        return None
    return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="Pointhop"'})

# Which data sources to use.
#   google        real cash fares from Google Flights: free route first, SerpApi (SERPAPI_KEY) as backup
#   seatsaero     real award prices from your seats.aero key (SEATS_AERO_KEY setting)
#   sample-awards made-up award prices, clearly labeled
#   sample        made-up cash and award prices
# Default: whichever real sources are set up, with sample data filling any gap.
AVAILABLE = {
    "sample": lambda: SampleProvider(include_cash=True),
    "sample-awards": lambda: SampleProvider(include_cash=False),
    "sample-cash": lambda: SampleProvider(include_awards=False),
    "google": CashProvider,         # free Google Flights route, SerpApi as backup
    "google-direct": GoogleFlightsProvider,
    "seatsaero": SeatsAeroProvider,
}


def default_providers() -> str:
    cash = cash_configured()
    awards = bool(seats_aero_key())
    if not cash and not awards:
        return "sample"
    return ",".join(["google" if cash else "sample-cash", "seatsaero" if awards else "sample-awards"])


def active_providers():
    names = os.environ.get("POINTHOP_PROVIDERS", default_providers()).split(",")
    # New instances per search, so caches, pacing and "blocked" state reset each time.
    return [AVAILABLE[n.strip()]() for n in names if n.strip() in AVAILABLE]


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/meta")
def meta():
    return jsonify({
        "programs": PROGRAMS,
        "transfers": TRANSFERS,
        "hidden_by_default": HIDDEN_BY_DEFAULT,
        "default_bonuses": DEFAULT_BONUSES,
        "cash_via_serpapi": bool(serpapi_key()),
        "airports": {**{k: v[0] for k, v in sorted(METROS.items())},
                     **{k: v[0] for k, v in sorted(AIRPORTS.items()) if k not in METROS}},
        "default_hubs": DEFAULT_HUBS,
        "providers": [p.name for p in active_providers()],
    })


@app.post("/api/search")
def api_search():
    b = request.get_json(force=True)
    try:
        origin = " ".join(b["origin"].upper().replace("-", " ").split())
        destination = " ".join(b["destination"].upper().replace("-", " ").split())
        params = SearchParams(
            origin=origin,
            destination=destination,
            depart_date=date.fromisoformat(b["date"]),
            cabin=b.get("cabin", "economy"),
            max_tickets=max(1, min(3, int(b.get("max_tickets", 2)))),
            min_connection_min=int(float(b.get("min_connection_hours", 3)) * 60),
            max_layover_hours=int(b.get("max_layover_hours", 24)),
            max_stops_per_ticket=max(0, min(3, int(b.get("max_stops_per_ticket", 1)))),
            flex_days=int(b.get("flex_days", 0)) if int(b.get("flex_days", 0)) in (0, 1, 3, 7) else 0,
            bonuses=[x for x in b["bonuses"] if isinstance(x, dict)] if isinstance(b.get("bonuses"), list) else None,
            hide_programs=set(b["hide_programs"]) if isinstance(b.get("hide_programs"), list) else set(HIDDEN_BY_DEFAULT),
            hubs=[h.strip().upper() for h in b.get("hubs", []) if h.strip()] or None,
            cpp={k: float(v) for k, v in (b.get("cpp") or {}).items() if v not in ("", None)},
            balances={k: int(v) for k, v in (b.get("balances") or {}).items() if v not in ("", None, 0)},
        )
    except (KeyError, ValueError) as e:
        return jsonify({"error": f"Check the search form: {e}"}), 400
    if origin == destination:
        return jsonify({"error": "Origin and destination are the same."}), 400

    providers = active_providers()
    try:
        limit = int(b.get("max_cash_lookups") or 0)
    except ValueError:
        limit = 0
    for prov in providers:
        if limit and hasattr(prov, "limit"):
            prov.limit = max(5, min(250, limit))
    result = search(params, providers)
    # The page builds the payment-type tabs itself from the full list.
    result["trips"] = result.pop("trips_by_type")["all"]
    result["providers"] = [p.name for p in providers]
    return jsonify(result)


@app.post("/api/refresh")
def api_refresh():
    ids = (request.get_json(force=True) or {}).get("ids") or []
    if not isinstance(ids, list):
        return jsonify({"ok": False, "message": "Bad request"}), 400
    return jsonify(seats_aero_refresh([str(i) for i in ids][:60]))


if __name__ == "__main__":
    host = os.environ.get("POINTHOP_HOST", "127.0.0.1")
    if host != "127.0.0.1" and not PASSWORD:
        raise SystemExit("Refusing to open Pointhop to other devices without APP_PASSWORD set.")
    app.run(host=host, port=int(os.environ.get("PORT", 5050)), debug=False)
