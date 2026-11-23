import unittest
from datetime import date, datetime

from engine.models import Offer, Segment
from engine.programs import plan_funding
from engine.search import SearchParams, search


def offer(o, d, dep, arr, cash, program=None, miles=0, flight="XX 1"):
    seg = Segment(flight, o, d, datetime.fromisoformat(dep), datetime.fromisoformat(arr), flight[:2])
    return Offer(segments=(seg,), cabin="economy", cash_usd=cash, program=program, miles=miles, source="test")


class FakeProvider:
    name = "fake"

    def __init__(self, offers):
        self.offers = offers

    def search(self, o, d, day, cabin):
        return [x for x in self.offers if x.origin == o and x.destination == d and x.depart.date() == day]


DAY = date(2027, 3, 1)


class EngineTests(unittest.TestCase):
    def run_search(self, offers, **kw):
        p = SearchParams("TLV", "EWR", DAY, hubs=["ATH"], **kw)
        return search(p, [FakeProvider(offers)])

    def test_mixed_trip_beats_cash_and_points(self):
        offers = [
            offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 900),                       # cash direct
            offer("TLV", "ATH", "2027-03-01T08:00", "2027-03-01T10:00", 60),                        # cheap cash hop
            offer("TLV", "ATH", "2027-03-01T08:00", "2027-03-01T10:00", 40, "united", 12500),
            offer("ATH", "EWR", "2027-03-01T15:00", "2027-03-01T19:00", 50, "united", 30000, "UA 1"),
        ]
        r = self.run_search(offers, cpp={"united": 1.2})
        best = r["trips_by_type"]["all"][0]
        self.assertEqual(best["payment_type"], "mixed")              # $60 cash + 30k miles + $50
        self.assertAlmostEqual(best["effective_usd"], 60 + 50 + 360)
        self.assertEqual(r["best_by_type"]["points"], 40 + 150 + 50 + 360)
        self.assertEqual(r["best_by_type"]["cash"], 900)

    def test_connection_too_short_is_rejected(self):
        offers = [
            offer("TLV", "ATH", "2027-03-01T08:00", "2027-03-01T10:00", 60),
            offer("ATH", "EWR", "2027-03-01T11:30", "2027-03-01T16:00", 300),   # only 90 min later
        ]
        r = self.run_search(offers)
        self.assertEqual(r["total_found"], 0)

    def test_overnight_connection_next_day(self):
        offers = [
            offer("TLV", "ATH", "2027-03-01T20:00", "2027-03-01T22:00", 60),
            offer("ATH", "EWR", "2027-03-02T09:00", "2027-03-02T13:00", 300),
        ]
        r = self.run_search(offers)
        trip = r["trips_by_type"]["cash"][0]
        self.assertTrue(trip["layovers"][0]["overnight"])
        self.assertEqual(trip["layovers"][0]["minutes"], 11 * 60)

    def test_first_flight_must_leave_on_search_date(self):
        offers = [offer("TLV", "EWR", "2027-03-02T10:00", "2027-03-02T15:00", 500)]
        self.assertEqual(self.run_search(offers)["total_found"], 0)


class FundingTests(unittest.TestCase):
    def test_uses_program_balance_then_transfers(self):
        ok, plan, short = plan_funding({"united": 40000}, {"united": 15000, "chase": 50000})
        self.assertTrue(ok)
        self.assertEqual(plan[0], {"use": "united", "points": 15000, "into": "united"})
        self.assertEqual(plan[1]["use"], "chase")
        self.assertEqual(plan[1]["points"], 25000)

    def test_saves_chase_for_united(self):
        # Flying Blue can come from Capital One; United only from Chase.
        ok, plan, _ = plan_funding({"flyingblue": 20000, "united": 30000}, {"chase": 30000, "capitalone": 20000})
        self.assertTrue(ok)
        self.assertIn({"use": "capitalone", "points": 20000, "into": "flyingblue", "receives": 20000}, plan)

    def test_delta_cannot_come_from_chase(self):
        ok, _, short = plan_funding({"delta": 20000}, {"chase": 100000})
        self.assertFalse(ok)
        self.assertEqual(short, {"delta": 20000})


if __name__ == "__main__":
    unittest.main()


class GoogleFlightsParsingTests(unittest.TestCase):
    def test_to_offers_reads_fli_results(self):
        from types import SimpleNamespace as NS
        from enum import Enum
        from providers.googleflights import to_offers

        Airline = Enum("Airline", {"6H": "Israir"})
        Airport = Enum("Airport", {"TLV": "Ben Gurion", "ATH": "Athens"})
        leg = NS(airline=Airline["6H"], flight_number="101", departure_airport=Airport.TLV,
                 arrival_airport=Airport.ATH, departure_datetime=datetime(2027, 3, 1, 8, 0),
                 arrival_datetime=datetime(2027, 3, 1, 10, 15))
        offers = to_offers([NS(price=89, legs=[leg]), NS(price=None, legs=[leg])], "TLV", "ATH", DAY, "economy", "Google Flights")
        self.assertEqual(len(offers), 1)
        o = offers[0]
        self.assertEqual(o.segments[0].flight_no, "6H 101")
        self.assertEqual((o.origin, o.destination, o.cash_usd, o.is_award), ("TLV", "ATH", 89.0, False))


class SeatsAeroParsingTests(unittest.TestCase):
    def avail(self, source, depart, arrive, duration, cabin="economy", miles=30000, taxes=5600, cur="USD"):
        return {"ID": "a1", "Source": source, "Date": depart[:10], "AvailabilityTrips": [{
            "ID": f"t-{source}-{depart}", "Cabin": cabin, "MileageCost": miles, "TotalTaxes": taxes,
            "TaxesCurrency": cur, "RemainingSeats": 4, "TotalDuration": duration, "UpdatedAt": "2026-11-23T10:00:00Z",
            "AvailabilitySegments": [{"FlightNumber": "UA91", "OriginAirport": "TLV", "DestinationAirport": "EWR",
                                      "DepartsAt": depart, "ArrivesAt": arrive, "Order": 0}]}]}

    def test_reads_trip_and_converts_taxes_from_cents(self):
        from providers.seatsaero import to_offers
        data = [self.avail("united", "2027-03-01T00:30:00Z", "2027-03-01T05:45:00Z", 735)]  # local times
        [o] = to_offers(data, "economy", {DAY})
        self.assertEqual((o.program, o.miles, o.cash_usd, o.seats_left), ("united", 30000, 56.0, 4))
        self.assertEqual(o.segments[0].flight_no, "UA 91")
        self.assertEqual(o.depart, datetime(2027, 3, 1, 0, 30))   # left as local time

    def test_utc_times_are_moved_to_local(self):
        from providers.seatsaero import to_offers
        # 12h15m flight given in UTC: 22:30Z dep (00:30 TLV next day), 10:45Z arr (05:45 EWR)
        data = [self.avail("united", "2027-02-28T22:30:00Z", "2027-03-01T10:45:00Z", 735)]
        [o] = to_offers(data, "economy", {DAY})
        self.assertEqual(o.depart, datetime(2027, 3, 1, 0, 30))
        self.assertEqual(o.arrive, datetime(2027, 3, 1, 5, 45))

    def test_keeps_every_program_skips_wrong_cabin_and_converts_currency(self):
        from providers.seatsaero import to_offers
        data = [self.avail("american", "2027-03-01T00:30:00Z", "2027-03-01T05:45:00Z", 735),
                self.avail("aeroplan", "2027-03-01T00:30:00Z", "2027-03-01T05:45:00Z", 735, cabin="business"),
                self.avail("virginatlantic", "2027-03-01T00:30:00Z", "2027-03-01T05:45:00Z", 735, taxes=10000, cur="GBP"),
                self.avail("newprogram", "2027-03-01T00:30:00Z", "2027-03-01T05:45:00Z", 735)]
        offers = {o.program: o for o in to_offers(data, "economy", {DAY})}
        self.assertEqual(sorted(offers), ["american", "newprogram", "virgin"])
        self.assertAlmostEqual(offers["virgin"].cash_usd, 127.0)

    def test_programs_without_a_transfer_path_are_flagged_when_balances_given(self):
        ok, _, short = plan_funding({"american": 30000}, {"chase": 100000})
        self.assertFalse(ok)
        self.assertEqual(short, {"american": 30000})


class CashFallbackTests(unittest.TestCase):
    def test_serpapi_parsing(self):
        from providers.serpapi import to_offers
        body = {"best_flights": [{"price": 142, "flights": [
            {"departure_airport": {"id": "TLV", "time": "2027-03-01 06:10"},
             "arrival_airport": {"id": "ATH", "time": "2027-03-01 08:25"},
             "airline": "Israir", "flight_number": "6H 501"}]}], "other_flights": [{"price": None, "flights": []}]}
        [o] = to_offers(body, "TLV", "ATH", DAY, "economy")
        self.assertEqual((o.segments[0].flight_no, o.cash_usd, o.depart.hour), ("6H 501", 142.0, 6))

    def test_uses_serpapi_after_google_refuses_and_caches(self):
        import providers.cash as cash

        class Refused:
            calls = 0
            def search(self, *a):
                Refused.calls += 1
                raise RuntimeError("Google Flights returned an error response (HTTP 429).")

        class Paid:
            calls = 0
            def search(self, o, d, day, cabin):
                Paid.calls += 1
                return [offer(o, d, "2027-03-01T06:00", "2027-03-01T08:00", 99)]

        cash._cache.clear(); cash._free_route_blocked_until = 0
        p = cash.CashProvider(); p.free, p.paid = Refused(), Paid()
        self.assertEqual(p.search("TLV", "ATH", DAY, "economy")[0].cash_usd, 99)
        p.search("TLV", "ATH", DAY, "economy")          # cached: no new calls
        p.search("TLV", "LCA", DAY, "economy")          # free route skipped for an hour
        self.assertEqual((Refused.calls, Paid.calls), (1, 2))
        self.assertIn("SerpApi", p.notes[0])
        cash._free_route_blocked_until = 0


class SeatsAeroNotesTests(unittest.TestCase):
    def test_counts_explain_empty_results(self):
        from providers.seatsaero import SeatsAeroProvider
        p = SeatsAeroProvider("k")
        p._get = lambda params: {"data": [
            {"Source": "american", "AvailabilityTrips": []},
            {"Source": "united", "AvailabilityTrips": []},
            {"Source": "delta", "AvailabilityTrips": [{"ID": "x", "Cabin": "business", "MileageCost": 90000}]}]}
        self.assertEqual(p.search("TLV", "JFK", date(2030, 3, 1), "economy"), [])
        note = p.notes[0]
        for text in ["3 award listings", "2 without flight details", "1 trips in a different cabin", "0 usable"]:
            self.assertIn(text, note)


class CityCodeTests(unittest.TestCase):
    def test_nyc_finds_flights_into_any_new_york_airport(self):
        offers = [
            offer("TLV", "JFK", "2027-03-01T10:00", "2027-03-01T15:00", 900),
            offer("TLV", "EWR", "2027-03-01T11:00", "2027-03-01T16:00", 700),
            offer("TLV", "ATH", "2027-03-01T08:00", "2027-03-01T10:00", 60),
            offer("ATH", "LGA", "2027-03-01T15:00", "2027-03-01T19:00", 300),
        ]

        class CityAware(FakeProvider):
            def search(self, o, d, day, cabin):
                from engine.airports import airports_in
                return [x for x in self.offers if x.origin in airports_in(o)
                        and x.destination in airports_in(d) and x.depart.date() == day]

        r = search(SearchParams("TLV", "NYC", DAY, hubs=["ATH"]), [CityAware(offers)])
        ends = sorted(t["tickets"][-1]["segments"][-1]["destination"] for t in r["trips_by_type"]["all"])
        self.assertEqual(ends, ["EWR", "JFK", "LGA"])

    def test_no_airport_change_inside_a_self_transfer(self):
        from engine.search import _layover
        a = offer("TLV", "SAW", "2027-03-01T08:00", "2027-03-01T10:00", 60)
        b = offer("IST", "JFK", "2027-03-01T15:00", "2027-03-01T19:00", 300)
        self.assertIsNone(_layover(a, b, SearchParams("TLV", "JFK", DAY)))

    def test_hubs_skip_airports_in_the_destination_city(self):
        from engine.airports import pick_hubs
        hubs = pick_hubs("TLV", "NYC", max_hubs=40)
        self.assertNotIn("JFK", hubs)
        self.assertNotIn("EWR", hubs)


class SeatsAeroTripLevelTests(unittest.TestCase):
    def test_uses_trip_level_times_when_segments_missing(self):
        from providers.seatsaero import to_offers
        data = [{"Source": "delta", "Route": {"OriginAirport": "TLV", "DestinationAirport": "JFK"},
                 "AvailabilityTrips": [{"ID": "t1", "Cabin": "economy", "MileageCost": 45000, "TotalTaxes": 8900,
                                        "TaxesCurrency": "USD", "TotalDuration": 710, "Stops": 0, "Carriers": "DL",
                                        "FlightNumbers": "DL235", "DepartsAt": "2027-03-01T00:05:00Z",
                                        "ArrivesAt": "2027-03-01T04:55:00Z", "AvailabilitySegments": None}]}]
        stats = {}
        [o] = to_offers(data, "economy", {DAY}, stats)
        self.assertEqual((o.origin, o.destination, o.program, o.miles, o.cash_usd), ("TLV", "JFK", "delta", 45000, 89.0))
        self.assertEqual((o.segments[0].flight_no, o.depart.hour), ("DL 235", 0))


class StopsTests(unittest.TestCase):
    def test_tickets_with_more_than_one_stop_are_left_out(self):
        def multi(stops, price):
            segs, t = [], datetime(2027, 3, 1, 6, 0)
            path = ["TLV"] + ["ATH", "FCO", "LIS"][:stops] + ["EWR"]
            for a, b in zip(path, path[1:]):
                segs.append(Segment(f"XX {len(segs)}", a, b, t, t + timedelta(hours=2), "XX"))
                t += timedelta(hours=3)
            return Offer(segments=tuple(segs), cabin="economy", cash_usd=price, source="t")
        from datetime import timedelta
        offers = [multi(0, 900), multi(1, 600), multi(2, 300)]
        r = search(SearchParams("TLV", "EWR", DAY, max_tickets=1), [FakeProvider(offers)])
        self.assertEqual(sorted(t["cash_usd"] for t in r["trips_by_type"]["all"]), [600, 900])
        r = search(SearchParams("TLV", "EWR", DAY, max_tickets=1, max_stops_per_ticket=0), [FakeProvider(offers)])
        self.assertEqual([t["cash_usd"] for t in r["trips_by_type"]["all"]], [900])

    def test_seats_aero_trip_level_stops_count(self):
        from providers.seatsaero import to_offers
        data = [{"Source": "united", "Route": {"OriginAirport": "TLV", "DestinationAirport": "JFK"},
                 "AvailabilityTrips": [{"ID": "t2", "Cabin": "economy", "MileageCost": 40000, "TotalTaxes": 5600,
                                        "TaxesCurrency": "USD", "TotalDuration": 1000, "Stops": 2,
                                        "FlightNumbers": "UA1, UA2, UA3", "DepartsAt": "2027-03-01T06:00:00Z",
                                        "ArrivesAt": "2027-03-01T18:40:00Z"}]}]
        [o] = to_offers(data, "economy", {DAY})
        self.assertEqual(o.stops, 2)


class HiddenProgramTests(unittest.TestCase):
    def test_hidden_programs_are_left_out(self):
        offers = [offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 20, "smiles", 10000),
                  offer("TLV", "EWR", "2027-03-01T11:00", "2027-03-01T16:00", 50, "united", 30000)]
        r = search(SearchParams("TLV", "EWR", DAY, max_tickets=1, hide_programs={"smiles"}), [FakeProvider(offers)])
        self.assertEqual([t["tickets"][0]["program"] for t in r["trips_by_type"]["all"]], ["united"])

    def test_app_hides_smiles_unless_told_otherwise(self):
        import app
        c = app.app.test_client()
        self.assertIn("smiles", c.get("/api/meta").get_json()["hidden_by_default"])


class SeatsAeroRefreshTests(unittest.TestCase):
    def test_refresh_polls_until_complete(self):
        import io, json as _json
        from unittest import mock
        import providers.seatsaero as sa
        replies = iter([{"complete": False, "counts": {"queued": 2}}, {"complete": True, "counts": {"succeeded": 2}, "quota": 48}])
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append(_json.loads(req.data))
            return io.BytesIO(_json.dumps(next(replies)).encode())

        with mock.patch.object(sa.urllib.request, "urlopen", fake_urlopen), mock.patch.object(sa.time, "sleep", lambda s: None):
            res = sa.refresh(["a", "b", "a"], api_key="k")
        self.assertTrue(res["ok"] and res["complete"])
        self.assertEqual(calls[0], {"availability_ids": ["a", "b"]})
        self.assertIn("48", res["message"])

    def test_refresh_without_key(self):
        import providers.seatsaero as sa
        self.assertFalse(sa.refresh(["a"], api_key="")["ok"] if sa.key() == "" else False)


class PointsValueTests(unittest.TestCase):
    def test_compares_points_ticket_with_same_flight_in_cash(self):
        offers = [
            offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 900, flight="UA 91"),
            offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 60, "united", 40000, flight="UA 91"),
            offer("TLV", "EWR", "2027-03-01T23:00", "2027-03-02T04:00", 500, flight="LY 1"),
        ]
        r = search(SearchParams("TLV", "EWR", DAY, max_tickets=1, cpp={"united": 1.2}), [FakeProvider(offers)])
        [trip] = [t for t in r["trips_by_type"]["all"] if t["payment_type"] == "points"]
        tk = trip["tickets"][0]
        self.assertEqual((tk["cash_equiv"], tk["cash_equiv_same_flight"]), (900, True))
        self.assertAlmostEqual(tk["cpp_achieved"], 2.1)              # (900 - 60) / 40000
        pv = trip["points_value"]
        self.assertEqual((pv["cpp"], pv["your_cpp"], pv["savings"]), (2.1, 1.2, 360.0))  # 840 - 480

    def test_falls_back_to_cheapest_nonstop_that_day(self):
        offers = [offer("TLV", "EWR", "2027-03-01T23:00", "2027-03-02T04:00", 500, flight="LY 1"),
                  offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 60, "united", 40000, flight="UA 91")]
        r = search(SearchParams("TLV", "EWR", DAY, max_tickets=1), [FakeProvider(offers)])
        [trip] = [t for t in r["trips_by_type"]["all"] if t["payment_type"] == "points"]
        self.assertEqual((trip["tickets"][0]["cash_equiv"], trip["tickets"][0]["cash_equiv_same_flight"]), (500, False))


class FlexibleDateTests(unittest.TestCase):
    def test_finds_trips_on_nearby_days(self):
        offers = [offer("TLV", "EWR", "2027-02-26T10:00", "2027-02-26T15:00", 400),
                  offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 900),
                  offer("TLV", "EWR", "2027-03-05T10:00", "2027-03-05T15:00", 300)]
        exact = search(SearchParams("TLV", "EWR", DAY, max_tickets=1), [FakeProvider(offers)])
        flex3 = search(SearchParams("TLV", "EWR", DAY, max_tickets=1, flex_days=3), [FakeProvider(offers)])
        flex7 = search(SearchParams("TLV", "EWR", DAY, max_tickets=1, flex_days=7), [FakeProvider(offers)])
        self.assertEqual([t["cash_usd"] for t in exact["trips_by_type"]["all"]], [900])
        self.assertEqual(sorted(t["cash_usd"] for t in flex3["trips_by_type"]["all"]), [400, 900])
        self.assertEqual(sorted(t["cash_usd"] for t in flex7["trips_by_type"]["all"]), [300, 400, 900])

    def test_cash_lookups_are_capped_per_search(self):
        import providers.cash as cash

        class Paid:
            calls = 0
            def search(self, o, d, day, cabin):
                Paid.calls += 1
                return []

        cash._cache.clear(); cash._free_route_blocked_until = 0
        p = cash.CashProvider(); p.free, p.paid = None, Paid()
        for i in range(cash.PAID_LOOKUPS_PER_SEARCH + 5):
            p.search("TLV", "ATH", date(2030, 1, 1) + __import__("datetime").timedelta(days=i), "economy")
        self.assertEqual(Paid.calls, cash.PAID_LOOKUPS_PER_SEARCH)
        self.assertIn("limit", p.notes[0])

    def test_seats_aero_uses_one_lookup_for_the_whole_window(self):
        from datetime import timedelta
        from providers.seatsaero import SeatsAeroProvider
        prov = SeatsAeroProvider("k")
        calls = []
        prov._get = lambda params: calls.append((params["start_date"], params["end_date"])) or {"data": []}
        start = date.today() + timedelta(days=30)
        prov.set_window(start - timedelta(days=7), start + timedelta(days=9))
        for i in range(-7, 10):
            prov.search("TLV", "LHR", start + timedelta(days=i), "economy")
        self.assertEqual(len(calls), 1)


class CashLimitSettingTests(unittest.TestCase):
    def test_page_setting_sets_the_limit(self):
        import app
        from unittest import mock
        seen = {}

        class FakeCash:
            name = "Google Flights"
            def __init__(self):
                self.limit = 40
                self.notes = []
            def search(self, *a):
                seen["limit"] = self.limit
                return []

        with mock.patch.dict(app.AVAILABLE, {"google": FakeCash}), mock.patch.dict("os.environ", {"POINTHOP_PROVIDERS": "google"}):
            app.app.test_client().post("/api/search", json={"origin": "TLV", "destination": "ATH", "date": "2030-01-10",
                                                            "max_tickets": 1, "max_cash_lookups": "15"})
        self.assertEqual(seen["limit"], 15)


class TransferBonusTests(unittest.TestCase):
    B = [{"card": "capitalone", "program": "flyingblue", "bonus": 20, "ends": "2099-01-01"},
         {"card": "chase", "program": "united", "bonus": 50, "ends": "2000-01-01"}]   # expired

    def test_active_bonuses_drop_expired(self):
        from engine.programs import active_bonuses
        self.assertEqual(active_bonuses(self.B), {("capitalone", "flyingblue"): 20})

    def test_bonus_makes_miles_cheaper(self):
        from engine.programs import active_bonuses, mile_rate
        rate, via = mile_rate("flyingblue", {}, active_bonuses(self.B))
        self.assertAlmostEqual(rate, 1.5 / 1.2)                  # card value 1.5¢, 1,000 -> 1,200
        self.assertEqual(via, {"card": "capitalone", "bonus": 20})
        self.assertAlmostEqual(mile_rate("flyingblue", {}, {})[0], 1.5)
        self.assertEqual(mile_rate("flyingblue", {"flyingblue": 1.1}, active_bonuses(self.B))[0], 1.1)  # your value wins
        self.assertEqual(mile_rate("delta", {}, {})[0], 1.1)    # no card reaches Delta: program default

    def test_funding_uses_the_bonus_card_first(self):
        from engine.programs import active_bonuses
        ok, plan, _ = plan_funding({"flyingblue": 24000}, {"chase": 50000, "capitalone": 50000}, active_bonuses(self.B))
        self.assertTrue(ok)
        self.assertEqual(plan, [{"use": "capitalone", "points": 20000, "into": "flyingblue", "receives": 24000, "bonus": 20}])

    def test_bonus_changes_ranking(self):
        offers = [offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 50, "flyingblue", 40000, flight="AF 1"),
                  offer("TLV", "EWR", "2027-03-01T11:00", "2027-03-01T16:00", 50, "united", 36000, flight="UA 1")]
        plain = search(SearchParams("TLV", "EWR", DAY, max_tickets=1, bonuses=[]), [FakeProvider(offers)])
        boosted = search(SearchParams("TLV", "EWR", DAY, max_tickets=1, bonuses=self.B), [FakeProvider(offers)])
        first = lambda r: r["trips_by_type"]["all"][0]["tickets"][0]["program"]
        self.assertEqual(first(plain), "united")       # 36k × 1.5¢ beats 40k × 1.5¢
        self.assertEqual(first(boosted), "flyingblue")  # 40k × 1.25¢ = $500 beats 36k × 1.5¢ = $540


class RoundTripTests(unittest.TestCase):
    OFFERS = [
        offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 500, flight="UA 1"),
        offer("TLV", "EWR", "2027-03-01T12:00", "2027-03-01T17:00", 30, "united", 40000, "UA 3"),
        offer("EWR", "TLV", "2027-03-08T18:00", "2027-03-09T11:00", 450, flight="UA 2"),
        offer("EWR", "TLV", "2027-03-08T20:00", "2027-03-09T13:00", 30, "united", 40000, "UA 4"),
    ]

    def post(self, body, offers=None):
        import app
        from unittest import mock
        prov = FakeProvider(offers or self.OFFERS)
        with mock.patch.object(app, "active_providers", lambda: [prov]):
            return app.app.test_client().post("/api/search", json=body)

    def body(self, **kw):
        return {"origin": "TLV", "destination": "EWR", "date": "2027-03-01", "return_date": "2027-03-08",
                "max_tickets": 1, "cpp": {"united": 1.2}, **kw}

    def test_searches_both_directions_and_picks_cheapest_pair(self):
        r = self.post(self.body()).get_json()
        self.assertEqual({t["tickets"][0]["segments"][0]["origin"] for t in r["trips"]}, {"TLV"})
        self.assertEqual({t["tickets"][0]["segments"][0]["origin"] for t in r["return"]["trips"]}, {"EWR"})
        best = r["best_pair"]
        self.assertEqual(best["effective_usd"], 450 + 500)       # cash both ways beats 2 x (30 + $480 of miles)
        self.assertEqual(best["nights"], 7)
        self.assertEqual(r["trips"][best["out"]]["cash_usd"], 500)
        self.assertEqual(r["return"]["trips"][best["back"]]["cash_usd"], 450)

    def test_points_are_pooled_across_both_directions(self):
        # 50k United covers one 40k award but not two, so the best affordable pair
        # uses points one way only, even though each award alone is "affordable".
        r = self.post(self.body(cpp={"united": 0.5}, balances={"united": 50000})).get_json()
        self.assertTrue(r["trips"][0]["affordable"] and r["return"]["trips"][0]["affordable"])
        best = r["best_pair"]
        self.assertTrue(best["affordable"])
        self.assertEqual(best["miles_by_program"], {"united": 40000})

    def test_return_must_leave_after_you_land(self):
        offers = [offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 500),
                  offer("EWR", "TLV", "2027-03-01T16:00", "2027-03-02T09:00", 100),   # only 1h after landing
                  offer("EWR", "TLV", "2027-03-01T22:00", "2027-03-02T15:00", 300)]
        r = self.post(self.body(return_date="2027-03-01"), offers).get_json()
        self.assertEqual(r["return"]["trips"][r["best_pair"]["back"]]["cash_usd"], 300)

    def test_return_before_departure_is_refused(self):
        res = self.post(self.body(return_date="2027-02-20"))
        self.assertEqual(res.status_code, 400)

    def test_one_way_has_no_return(self):
        r = self.post(self.body(return_date="")).get_json()
        self.assertNotIn("return", r)

    def test_cash_lookup_limit_is_split_between_directions(self):
        import app
        from unittest import mock
        limits = []

        class FakeCash:
            name = "cash"
            notes = []
            def __init__(self):
                self.limit = 40
            def search(self, *a):
                limits.append(self.limit)
                return []

        with mock.patch.dict(app.AVAILABLE, {"google": FakeCash}), mock.patch.dict("os.environ", {"POINTHOP_PROVIDERS": "google"}):
            app.app.test_client().post("/api/search", json=self.body(max_cash_lookups="15"))
        self.assertEqual(sorted(set(limits)), [7, 8])

    def test_pair_endpoint_prices_a_chosen_pair(self):
        import app
        r = self.post(self.body()).get_json()
        out = r["trips"][[t["payment_type"] for t in r["trips"]].index("points")]
        back = r["return"]["trips"][[t["payment_type"] for t in r["return"]["trips"]].index("points")]
        res = app.app.test_client().post("/api/pair", json={"out": out, "back": back,
                                                            "form": {"balances": {"united": 50000}}}).get_json()
        self.assertEqual(res["miles_by_program"], {"united": 80000})
        self.assertFalse(res["affordable"])
        self.assertEqual(res["shortfall"], {"united": 30000})

    def test_bad_form_values_give_a_message_not_a_crash(self):
        for bad in ({"max_tickets": "two"}, {"hubs": 5}, {"date": None}, {"origin": None}):
            res = self.post(self.body(return_date="", **bad))
            self.assertEqual(res.status_code, 400, bad)
