"""Data sources: parsing each source's answers, caching, limits and fallbacks."""
import io
import json
import unittest
from datetime import date, datetime, timedelta
from enum import Enum
from types import SimpleNamespace as NS
from unittest import mock

import providers.cash as cash
import providers.seatsaero as seatsaero
from providers import googleflights, serpapi
from tests.helpers import DAY, offer


class GoogleFlightsParsingTests(unittest.TestCase):
    def test_to_offers_reads_fli_results(self):
        Airline = Enum("Airline", {"6H": "Israir"})
        Airport = Enum("Airport", {"TLV": "Ben Gurion", "ATH": "Athens"})
        leg = NS(airline=Airline["6H"], flight_number="101", departure_airport=Airport.TLV,
                 arrival_airport=Airport.ATH, departure_datetime=datetime(2027, 3, 1, 8, 0),
                 arrival_datetime=datetime(2027, 3, 1, 10, 15))
        offers = googleflights.to_offers([NS(price=89, legs=[leg]), NS(price=None, legs=[leg])],
                                         "TLV", "ATH", DAY, "economy", "Google Flights")
        [o] = offers
        self.assertEqual(o.segments[0].flight_no, "6H 101")
        self.assertEqual((o.origin, o.destination, o.cash_usd, o.is_award), ("TLV", "ATH", 89.0, False))


class SerpApiParsingTests(unittest.TestCase):
    def test_reads_best_and_other_flights(self):
        body = {"best_flights": [{"price": 142, "flights": [
            {"departure_airport": {"id": "TLV", "time": "2027-03-01 06:10"},
             "arrival_airport": {"id": "ATH", "time": "2027-03-01 08:25"},
             "airline": "Israir", "flight_number": "6H 501"}]}], "other_flights": [{"price": None, "flights": []}]}
        [o] = serpapi.to_offers(body, "TLV", "ATH", DAY, "economy")
        self.assertEqual((o.segments[0].flight_no, o.cash_usd, o.depart.hour), ("6H 501", 142.0, 6))


class CashProviderTests(unittest.TestCase):
    def setUp(self):
        # The cash provider keeps a module-wide cache and "Google refused us" timer; isolate each test.
        patches = [mock.patch.object(cash, "_cache", {}), mock.patch.object(cash, "_free_route_blocked_until", 0.0)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_uses_serpapi_after_google_refuses_and_caches(self):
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

        p = cash.CashProvider()
        p.free, p.paid = Refused(), Paid()
        self.assertEqual(p.search("TLV", "ATH", DAY, "economy")[0].cash_usd, 99)
        p.search("TLV", "ATH", DAY, "economy")          # cached: no new calls
        p.search("TLV", "LCA", DAY, "economy")          # free route skipped for an hour
        self.assertEqual((Refused.calls, Paid.calls), (1, 2))
        self.assertIn("SerpApi", p.notes[0])

    def test_paid_lookups_are_capped_per_search(self):
        class Paid:
            calls = 0

            def search(self, o, d, day, cabin):
                Paid.calls += 1
                return []

        p = cash.CashProvider()
        p.free, p.paid = None, Paid()
        for i in range(p.limit + 5):
            p.search("TLV", "ATH", date(2030, 1, 1) + timedelta(days=i), "economy")
        self.assertEqual(Paid.calls, p.limit)
        self.assertIn("limit", p.notes[0])


class SeatsAeroParsingTests(unittest.TestCase):
    def avail(self, source, depart, arrive, duration, cabin="economy", miles=30000, taxes=5600, cur="USD"):
        return {"ID": "a1", "Source": source, "Date": depart[:10], "AvailabilityTrips": [{
            "ID": f"t-{source}-{depart}", "Cabin": cabin, "MileageCost": miles, "TotalTaxes": taxes,
            "TaxesCurrency": cur, "RemainingSeats": 4, "TotalDuration": duration, "UpdatedAt": "2026-11-23T10:00:00Z",
            "AvailabilitySegments": [{"FlightNumber": "UA91", "OriginAirport": "TLV", "DestinationAirport": "EWR",
                                      "DepartsAt": depart, "ArrivesAt": arrive, "Order": 0}]}]}

    def test_reads_trip_and_converts_taxes_from_cents(self):
        data = [self.avail("united", "2027-03-01T00:30:00Z", "2027-03-01T05:45:00Z", 735)]  # local times
        [o] = seatsaero.to_offers(data, "economy", {DAY})
        self.assertEqual((o.program, o.miles, o.cash_usd, o.seats_left), ("united", 30000, 56.0, 4))
        self.assertEqual(o.segments[0].flight_no, "UA 91")
        self.assertEqual(o.depart, datetime(2027, 3, 1, 0, 30))   # left as local time

    def test_utc_times_are_moved_to_local(self):
        # 12h15m flight given in UTC: 22:30Z dep (00:30 TLV next day), 10:45Z arr (05:45 EWR)
        data = [self.avail("united", "2027-02-28T22:30:00Z", "2027-03-01T10:45:00Z", 735)]
        [o] = seatsaero.to_offers(data, "economy", {DAY})
        self.assertEqual(o.depart, datetime(2027, 3, 1, 0, 30))
        self.assertEqual(o.arrive, datetime(2027, 3, 1, 5, 45))

    def test_keeps_every_program_skips_wrong_cabin_and_converts_currency(self):
        times = ("2027-03-01T00:30:00Z", "2027-03-01T05:45:00Z", 735)
        data = [self.avail("american", *times),
                self.avail("aeroplan", *times, cabin="business"),
                self.avail("virginatlantic", *times, taxes=10000, cur="GBP"),
                self.avail("newprogram", *times)]
        offers = {o.program: o for o in seatsaero.to_offers(data, "economy", {DAY})}
        self.assertEqual(sorted(offers), ["american", "newprogram", "virgin"])
        self.assertAlmostEqual(offers["virgin"].cash_usd, 127.0)

    def test_uses_trip_level_times_when_segments_missing(self):
        data = [{"Source": "delta", "Route": {"OriginAirport": "TLV", "DestinationAirport": "JFK"},
                 "AvailabilityTrips": [{"ID": "t1", "Cabin": "economy", "MileageCost": 45000, "TotalTaxes": 8900,
                                        "TaxesCurrency": "USD", "TotalDuration": 710, "Stops": 0, "Carriers": "DL",
                                        "FlightNumbers": "DL235", "DepartsAt": "2027-03-01T00:05:00Z",
                                        "ArrivesAt": "2027-03-01T04:55:00Z", "AvailabilitySegments": None}]}]
        [o] = seatsaero.to_offers(data, "economy", {DAY}, {})
        self.assertEqual((o.origin, o.destination, o.program, o.miles, o.cash_usd), ("TLV", "JFK", "delta", 45000, 89.0))
        self.assertEqual((o.segments[0].flight_no, o.depart.hour), ("DL 235", 0))

    def test_trip_level_stops_count(self):
        data = [{"Source": "united", "Route": {"OriginAirport": "TLV", "DestinationAirport": "JFK"},
                 "AvailabilityTrips": [{"ID": "t2", "Cabin": "economy", "MileageCost": 40000, "TotalTaxes": 5600,
                                        "TaxesCurrency": "USD", "TotalDuration": 1000, "Stops": 2,
                                        "FlightNumbers": "UA1, UA2, UA3", "DepartsAt": "2027-03-01T06:00:00Z",
                                        "ArrivesAt": "2027-03-01T18:40:00Z"}]}]
        [o] = seatsaero.to_offers(data, "economy", {DAY})
        self.assertEqual(o.stops, 2)


class SeatsAeroProviderTests(unittest.TestCase):
    def test_counts_explain_empty_results(self):
        p = seatsaero.SeatsAeroProvider("k")
        p._get = lambda params: {"data": [
            {"Source": "american", "AvailabilityTrips": []},
            {"Source": "united", "AvailabilityTrips": []},
            {"Source": "delta", "AvailabilityTrips": [{"ID": "x", "Cabin": "business", "MileageCost": 90000}]}]}
        self.assertEqual(p.search("TLV", "JFK", date(2030, 3, 1), "economy"), [])
        note = p.notes[0]
        for text in ["3 award listings", "2 without flight details", "1 trips in a different cabin", "0 usable"]:
            self.assertIn(text, note)

    def test_uses_one_lookup_for_the_whole_window(self):
        prov = seatsaero.SeatsAeroProvider("k")
        calls = []
        prov._get = lambda params: calls.append((params["start_date"], params["end_date"])) or {"data": []}
        start = date.today() + timedelta(days=30)
        prov.set_window(start - timedelta(days=7), start + timedelta(days=9))
        for i in range(-7, 10):
            prov.search("TLV", "LHR", start + timedelta(days=i), "economy")
        self.assertEqual(len(calls), 1)


class SeatsAeroRefreshTests(unittest.TestCase):
    def test_refresh_polls_until_complete(self):
        replies = iter([{"complete": False, "counts": {"queued": 2}},
                        {"complete": True, "counts": {"succeeded": 2}, "quota": 48}])
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append(json.loads(req.data))
            return io.BytesIO(json.dumps(next(replies)).encode())

        with mock.patch.object(seatsaero.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(seatsaero.time, "sleep", lambda s: None):
            res = seatsaero.refresh(["a", "b", "a"], api_key="k")
        self.assertTrue(res["ok"] and res["complete"])
        self.assertEqual(calls[0], {"availability_ids": ["a", "b"]})
        self.assertIn("48", res["message"])

    def test_refresh_without_key(self):
        with mock.patch.dict("os.environ", {"SEATS_AERO_KEY": ""}):
            self.assertFalse(seatsaero.refresh(["a"])["ok"])


if __name__ == "__main__":
    unittest.main()
