"""Pointhop: self-transfer flight search on points, cash, or both.

Run:  python app.py   then open http://127.0.0.1:5050
"""
from __future__ import annotations

import hmac
import os
from dataclasses import replace
from datetime import date

from flask import Flask, Response, jsonify, request, send_from_directory

from engine.airports import AIRPORTS, DEFAULT_HUBS, METROS
from engine.programs import DEFAULT_BONUSES, HIDDEN_BY_DEFAULT, PROGRAMS, TRANSFERS, active_bonuses
from engine.search import SearchParams, best_round_trip, combine, search
from providers.cash import PAID_LOOKUPS_PER_SEARCH, CashProvider, configured as cash_configured
from providers.googleflights import GoogleFlightsProvider
from providers.sample import SampleProvider
from providers.seatsaero import SeatsAeroProvider, key as seats_aero_key, refresh as seats_aero_refresh
from providers.serpapi import key as serpapi_key

app = Flask(__name__, static_folder="static")
# Browsers check for a newer page, script and style sheet every time (an unchanged file
# costs one quick "not modified" reply), so an update never mixes old and new files.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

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


CABINS = ("economy", "premium", "business", "first")
FLEX_DAYS = (0, 1, 3, 7)


class FormError(ValueError):
    """A search form value the page shouldn't have sent; shown to the user as is."""


def _number(b: dict, key: str, default: float) -> float:
    v = b.get(key)
    if v in (None, ""):
        return float(default)
    try:
        return float(v)
    except (TypeError, ValueError):
        raise FormError(f"{key.replace('_', ' ')} should be a number") from None


def _place(b: dict, key: str) -> str:
    v = b.get(key)
    if not isinstance(v, str) or not v.strip():
        raise FormError(f"enter a {key} airport or city")
    return " ".join(v.upper().replace("-", " ").split())


def _day(b: dict, key: str, required: bool = True) -> date | None:
    v = b.get(key)
    if not v and not required:
        return None
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        raise FormError(f"{key.replace('_', ' ')} isn't a valid date") from None


def _pricing(b: dict) -> dict:
    """The settings that decide what a trip costs you: point values, balances,
    transfer bonuses, and the time needed between separate tickets."""
    def mapping(key: str, convert) -> dict:
        raw = b.get(key) or {}
        if not isinstance(raw, dict):
            raise FormError(f"{key} should be a list of programs")
        try:
            return {k: convert(v) for k, v in raw.items() if v not in ("", None)}
        except (TypeError, ValueError):
            raise FormError(f"{key}: every value should be a number") from None

    bonuses = b.get("bonuses")
    return {
        "min_connection_min": int(_number(b, "min_connection_hours", 3) * 60),
        "cpp": mapping("cpp", float),
        "balances": {k: v for k, v in mapping("balances", lambda v: int(float(v))).items() if v},
        "bonuses": [x for x in bonuses if isinstance(x, dict)] if isinstance(bonuses, list) else None,
    }


def _params(b: dict) -> SearchParams:
    """Search settings from the page's form. Raises FormError with a readable message."""
    hubs = b.get("hubs") or []
    if isinstance(hubs, str):
        hubs = hubs.replace(",", " ").split()
    if not isinstance(hubs, list):
        raise FormError("connection cities should be a list of airport codes")
    hidden = b.get("hide_programs")
    flex = int(_number(b, "flex_days", 0))
    return SearchParams(
        origin=_place(b, "origin"),
        destination=_place(b, "destination"),
        depart_date=_day(b, "date"),
        cabin=b["cabin"] if b.get("cabin") in CABINS else "economy",
        max_tickets=max(1, min(3, int(_number(b, "max_tickets", 2)))),
        max_layover_hours=int(_number(b, "max_layover_hours", 24)),
        max_stops_per_ticket=max(0, min(3, int(_number(b, "max_stops_per_ticket", 1)))),
        flex_days=flex if flex in FLEX_DAYS else 0,
        hide_programs=set(hidden) if isinstance(hidden, list) else set(HIDDEN_BY_DEFAULT),
        hubs=[str(h).strip().upper() for h in hubs if str(h).strip()] or None,
        **_pricing(b),
    )


def _cash_limit(b: dict) -> int | None:
    """The page's cap on paid cash-price lookups for this search (None = the default)."""
    try:
        raw = int(b.get("max_cash_lookups") or 0)
    except (TypeError, ValueError):
        return None
    return max(5, min(250, raw)) if raw else None


def _run(params: SearchParams, cash_limit: int | None) -> dict:
    providers = active_providers()
    if cash_limit:
        for prov in providers:
            if hasattr(prov, "limit"):
                prov.limit = cash_limit
    result = search(params, providers)
    result["providers"] = [p.name for p in providers]
    return result


def _json_body() -> dict:
    b = request.get_json(force=True, silent=True)
    if not isinstance(b, dict):
        raise FormError("the request wasn't sent correctly")
    return b


@app.errorhandler(FormError)
def form_error(e: FormError):
    return jsonify({"error": f"Check the search form: {e}"}), 400


@app.post("/api/search")
def api_search():
    b = _json_body()
    params = _params(b)
    return_date = _day(b, "return_date", required=False)
    if params.origin == params.destination:
        raise FormError("origin and destination are the same")
    if return_date and return_date < params.depart_date:
        raise FormError("the return date is before the departure date")

    limit = _cash_limit(b)
    if not return_date:
        return jsonify(_run(params, limit))

    # Round trip: each direction is its own self-transfer search. They run one
    # after the other so airline sites aren't asked twice as fast, and they split
    # the cash lookup limit so a round trip costs no more than a one-way search.
    total = limit or PAID_LOOKUPS_PER_SEARCH
    back_params = replace(params, origin=params.destination, destination=params.origin,
                          depart_date=return_date)
    out = _run(params, total - total // 2)
    back = _run(back_params, total // 2)
    out["return"] = {k: back[k] for k in
                     ("trips", "total_found", "best_by_type", "routes_checked", "requests", "errors", "notes")}
    out["best_pair"] = best_round_trip(out["trips"], back["trips"], params)
    return jsonify(out)


@app.post("/api/pair")
def api_pair():
    """Price one outbound + return choice together (pooled points, timing check)."""
    b = _json_body()
    out, back = b.get("out"), b.get("back")
    if not isinstance(out, dict) or not isinstance(back, dict):
        raise FormError("choose an outbound and a return trip")
    form = b.get("form") if isinstance(b.get("form"), dict) else {}
    s = _pricing(form)
    try:
        return jsonify(combine(out, back, s["min_connection_min"], s["balances"], active_bonuses(s["bonuses"])))
    except (KeyError, TypeError, ValueError):
        raise FormError("those trips couldn't be priced together") from None


@app.post("/api/refresh")
def api_refresh():
    ids = (request.get_json(force=True, silent=True) or {}).get("ids") or []
    if not isinstance(ids, list):
        return jsonify({"ok": False, "message": "Bad request"}), 400
    return jsonify(seats_aero_refresh([str(i) for i in ids][:60]))


if __name__ == "__main__":
    host = os.environ.get("POINTHOP_HOST", "127.0.0.1")
    if host != "127.0.0.1" and not PASSWORD:
        raise SystemExit("Refusing to open Pointhop to other devices without APP_PASSWORD set.")
    app.run(host=host, port=int(os.environ.get("PORT", 5050)), debug=False)
