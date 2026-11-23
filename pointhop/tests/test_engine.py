"""The trip engine: joining tickets, connections, pricing, ranking, and funding."""
import unittest
from datetime import datetime, timedelta
from itertools import pairwise

from engine.airports import airports_in, pick_hubs
from engine.models import Offer, Segment
from engine.programs import active_bonuses, mile_rate, plan_funding
from engine.search import SearchParams, _layover, search
from tests.helpers import DAY, FakeProvider, of_type, offer


def one_ticket(offers, **kw):
    return search(SearchParams("TLV", "EWR", DAY, max_tickets=1, **kw), [FakeProvider(offers)])


class JoiningTests(unittest.TestCase):
    def run_search(self, offers, **kw):
        return search(SearchParams("TLV", "EWR", DAY, hubs=["ATH"], **kw), [FakeProvider(offers)])

    def test_mixed_trip_beats_cash_and_points(self):
        offers = [
            offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 900),                       # cash direct
            offer("TLV", "ATH", "2027-03-01T08:00", "2027-03-01T10:00", 60),                        # cheap cash hop
            offer("TLV", "ATH", "2027-03-01T08:00", "2027-03-01T10:00", 40, "united", 12500),
            offer("ATH", "EWR", "2027-03-01T15:00", "2027-03-01T19:00", 50, "united", 30000, "UA 1"),
        ]
        r = self.run_search(offers, cpp={"united": 1.2})
        best = r["trips"][0]
        self.assertEqual(best["payment_type"], "mixed")              # $60 cash + 30k miles + $50
        self.assertAlmostEqual(best["effective_usd"], 60 + 50 + 360)
        self.assertEqual(r["best_by_type"]["points"], 40 + 150 + 50 + 360)
        self.assertEqual(r["best_by_type"]["cash"], 900)

    def test_connection_too_short_is_rejected(self):
        offers = [
            offer("TLV", "ATH", "2027-03-01T08:00", "2027-03-01T10:00", 60),
            offer("ATH", "EWR", "2027-03-01T11:30", "2027-03-01T16:00", 300),   # only 90 min later
        ]
        self.assertEqual(self.run_search(offers)["total_found"], 0)

    def test_overnight_connection_next_day(self):
        offers = [
            offer("TLV", "ATH", "2027-03-01T20:00", "2027-03-01T22:00", 60),
            offer("ATH", "EWR", "2027-03-02T09:00", "2027-03-02T13:00", 300),
        ]
        trip = of_type(self.run_search(offers), "cash")[0]
        self.assertTrue(trip["layovers"][0]["overnight"])
        self.assertEqual(trip["layovers"][0]["minutes"], 11 * 60)

    def test_first_flight_must_leave_on_search_date(self):
        offers = [offer("TLV", "EWR", "2027-03-02T10:00", "2027-03-02T15:00", 500)]
        self.assertEqual(self.run_search(offers)["total_found"], 0)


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
                return [x for x in self.offers if x.origin in airports_in(o)
                        and x.destination in airports_in(d) and x.depart.date() == day]

        r = search(SearchParams("TLV", "NYC", DAY, hubs=["ATH"]), [CityAware(offers)])
        ends = sorted(t["tickets"][-1]["segments"][-1]["destination"] for t in r["trips"])
        self.assertEqual(ends, ["EWR", "JFK", "LGA"])

    def test_no_airport_change_inside_a_self_transfer(self):
        a = offer("TLV", "SAW", "2027-03-01T08:00", "2027-03-01T10:00", 60)
        b = offer("IST", "JFK", "2027-03-01T15:00", "2027-03-01T19:00", 300)
        self.assertIsNone(_layover(a, b, SearchParams("TLV", "JFK", DAY)))

    def test_hubs_skip_airports_in_the_destination_city(self):
        hubs = pick_hubs("TLV", "NYC", max_hubs=40)
        self.assertNotIn("JFK", hubs)
        self.assertNotIn("EWR", hubs)


class FilterTests(unittest.TestCase):
    def test_tickets_with_more_than_one_stop_are_left_out(self):
        def with_stops(stops, price):
            segs, t = [], datetime(2027, 3, 1, 6, 0)
            path = ["TLV", *["ATH", "FCO", "LIS"][:stops], "EWR"]
            for a, b in pairwise(path):
                segs.append(Segment(f"XX {len(segs)}", a, b, t, t + timedelta(hours=2), "XX"))
                t += timedelta(hours=3)
            return Offer(segments=tuple(segs), cabin="economy", cash_usd=price, source="t")

        offers = [with_stops(0, 900), with_stops(1, 600), with_stops(2, 300)]
        self.assertEqual(sorted(t["cash_usd"] for t in one_ticket(offers)["trips"]), [600, 900])
        self.assertEqual([t["cash_usd"] for t in one_ticket(offers, max_stops_per_ticket=0)["trips"]], [900])

    def test_hidden_programs_are_left_out(self):
        offers = [offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 20, "smiles", 10000),
                  offer("TLV", "EWR", "2027-03-01T11:00", "2027-03-01T16:00", 50, "united", 30000)]
        r = one_ticket(offers, hide_programs={"smiles"})
        self.assertEqual([t["tickets"][0]["program"] for t in r["trips"]], ["united"])


class FlexibleDateTests(unittest.TestCase):
    def test_finds_trips_on_nearby_days(self):
        offers = [offer("TLV", "EWR", "2027-02-26T10:00", "2027-02-26T15:00", 400),
                  offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 900),
                  offer("TLV", "EWR", "2027-03-05T10:00", "2027-03-05T15:00", 300)]
        prices = lambda **kw: sorted(t["cash_usd"] for t in one_ticket(offers, **kw)["trips"])
        self.assertEqual(prices(), [900])
        self.assertEqual(prices(flex_days=3), [400, 900])
        self.assertEqual(prices(flex_days=7), [300, 400, 900])


class PointsValueTests(unittest.TestCase):
    def test_compares_points_ticket_with_same_flight_in_cash(self):
        offers = [
            offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 900, flight="UA 91"),
            offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 60, "united", 40000, flight="UA 91"),
            offer("TLV", "EWR", "2027-03-01T23:00", "2027-03-02T04:00", 500, flight="LY 1"),
        ]
        [trip] = of_type(one_ticket(offers, cpp={"united": 1.2}), "points")
        tk = trip["tickets"][0]
        self.assertEqual((tk["cash_equiv"], tk["cash_equiv_same_flight"]), (900, True))
        self.assertAlmostEqual(tk["cpp_achieved"], 2.1)              # (900 - 60) / 40000
        pv = trip["points_value"]
        self.assertEqual((pv["cpp"], pv["your_cpp"], pv["savings"]), (2.1, 1.2, 360.0))  # 840 - 480

    def test_falls_back_to_cheapest_nonstop_that_day(self):
        offers = [offer("TLV", "EWR", "2027-03-01T23:00", "2027-03-02T04:00", 500, flight="LY 1"),
                  offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 60, "united", 40000, flight="UA 91")]
        [trip] = of_type(one_ticket(offers), "points")
        self.assertEqual((trip["tickets"][0]["cash_equiv"], trip["tickets"][0]["cash_equiv_same_flight"]), (500, False))


class FundingTests(unittest.TestCase):
    def test_uses_program_balance_then_transfers(self):
        ok, plan, _ = plan_funding({"united": 40000}, {"united": 15000, "chase": 50000})
        self.assertTrue(ok)
        self.assertEqual(plan[0], {"use": "united", "points": 15000, "into": "united"})
        self.assertEqual((plan[1]["use"], plan[1]["points"]), ("chase", 25000))

    def test_saves_chase_for_united(self):
        # Flying Blue can come from Capital One; United only from Chase.
        ok, plan, _ = plan_funding({"flyingblue": 20000, "united": 30000}, {"chase": 30000, "capitalone": 20000})
        self.assertTrue(ok)
        self.assertIn({"use": "capitalone", "points": 20000, "into": "flyingblue", "receives": 20000}, plan)

    def test_programs_no_card_reaches_are_short(self):
        for program in ("delta", "american"):
            ok, _, short = plan_funding({program: 20000}, {"chase": 100000})
            self.assertFalse(ok)
            self.assertEqual(short, {program: 20000})


class TransferBonusTests(unittest.TestCase):
    B = ({"card": "capitalone", "program": "flyingblue", "bonus": 20, "ends": "2099-01-01"},
         {"card": "chase", "program": "united", "bonus": 50, "ends": "2000-01-01"})   # expired

    def test_active_bonuses_drop_expired(self):
        self.assertEqual(active_bonuses(self.B), {("capitalone", "flyingblue"): 20})

    def test_bonus_makes_miles_cheaper(self):
        rate, via = mile_rate("flyingblue", {}, active_bonuses(self.B))
        self.assertAlmostEqual(rate, 1.5 / 1.2)                  # card value 1.5¢, 1,000 -> 1,200
        self.assertEqual(via, {"card": "capitalone", "bonus": 20})
        self.assertAlmostEqual(mile_rate("flyingblue", {}, {})[0], 1.5)
        self.assertEqual(mile_rate("flyingblue", {"flyingblue": 1.1}, active_bonuses(self.B))[0], 1.1)  # your value wins
        self.assertEqual(mile_rate("delta", {}, {})[0], 1.1)    # no card reaches Delta: program default

    def test_funding_uses_the_bonus_card_first(self):
        ok, plan, _ = plan_funding({"flyingblue": 24000}, {"chase": 50000, "capitalone": 50000}, active_bonuses(self.B))
        self.assertTrue(ok)
        self.assertEqual(plan, [{"use": "capitalone", "points": 20000, "into": "flyingblue", "receives": 24000, "bonus": 20}])

    def test_bonus_changes_ranking(self):
        offers = [offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 50, "flyingblue", 40000, flight="AF 1"),
                  offer("TLV", "EWR", "2027-03-01T11:00", "2027-03-01T16:00", 50, "united", 36000, flight="UA 1")]
        first = lambda r: r["trips"][0]["tickets"][0]["program"]
        self.assertEqual(first(one_ticket(offers, bonuses=[])), "united")               # 36k x 1.5¢ beats 40k x 1.5¢
        self.assertEqual(first(one_ticket(offers, bonuses=list(self.B))), "flyingblue")  # 40k x 1.25¢ = $500 beats $540


if __name__ == "__main__":
    unittest.main()
