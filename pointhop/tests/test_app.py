"""The web API: form handling, settings, and round trips."""
import unittest
from typing import ClassVar
from unittest import mock

import app
from tests.helpers import FakeProvider, offer


class FakeCash:
    """Stands in for the cash provider and records the lookup limit it was given."""
    name = "cash"
    limits: ClassVar[list[int]] = []

    def __init__(self):
        self.limit = 40
        self.notes = []

    def search(self, *a):
        FakeCash.limits.append(self.limit)
        return []


def post_with_fake_cash(body: dict) -> list[int]:
    FakeCash.limits = []
    with mock.patch.dict(app.AVAILABLE, {"google": FakeCash}), \
            mock.patch.dict("os.environ", {"POINTHOP_PROVIDERS": "google"}):
        app.app.test_client().post("/api/search", json=body)
    return FakeCash.limits


class MetaTests(unittest.TestCase):
    def test_smiles_is_hidden_unless_told_otherwise(self):
        self.assertIn("smiles", app.app.test_client().get("/api/meta").get_json()["hidden_by_default"])


class CashLimitTests(unittest.TestCase):
    def test_page_setting_sets_the_limit(self):
        limits = post_with_fake_cash({"origin": "TLV", "destination": "ATH", "date": "2030-01-10",
                                      "max_tickets": 1, "max_cash_lookups": "15"})
        self.assertEqual(set(limits), {15})

    def test_round_trip_splits_the_limit_between_directions(self):
        limits = post_with_fake_cash({"origin": "TLV", "destination": "ATH", "date": "2030-01-10",
                                      "return_date": "2030-01-17", "max_tickets": 1, "max_cash_lookups": "15"})
        self.assertEqual(sorted(set(limits)), [7, 8])


class RoundTripTests(unittest.TestCase):
    OFFERS = (
        offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 500, flight="UA 1"),
        offer("TLV", "EWR", "2027-03-01T12:00", "2027-03-01T17:00", 30, "united", 40000, "UA 3"),
        offer("EWR", "TLV", "2027-03-08T18:00", "2027-03-09T11:00", 450, flight="UA 2"),
        offer("EWR", "TLV", "2027-03-08T20:00", "2027-03-09T13:00", 30, "united", 40000, "UA 4"),
    )

    def post(self, body, offers=None):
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
        offers = (offer("TLV", "EWR", "2027-03-01T10:00", "2027-03-01T15:00", 500),
                  offer("EWR", "TLV", "2027-03-01T16:00", "2027-03-02T09:00", 100),   # only 1h after landing
                  offer("EWR", "TLV", "2027-03-01T22:00", "2027-03-02T15:00", 300))
        r = self.post(self.body(return_date="2027-03-01"), offers).get_json()
        self.assertEqual(r["return"]["trips"][r["best_pair"]["back"]]["cash_usd"], 300)

    def test_return_before_departure_is_refused(self):
        self.assertEqual(self.post(self.body(return_date="2027-02-20")).status_code, 400)

    def test_one_way_has_no_return(self):
        self.assertNotIn("return", self.post(self.body(return_date="")).get_json())

    def test_pair_endpoint_prices_a_chosen_pair(self):
        r = self.post(self.body()).get_json()
        out = next(t for t in r["trips"] if t["payment_type"] == "points")
        back = next(t for t in r["return"]["trips"] if t["payment_type"] == "points")
        res = app.app.test_client().post("/api/pair", json={"out": out, "back": back,
                                                            "form": {"balances": {"united": 50000}}}).get_json()
        self.assertEqual(res["miles_by_program"], {"united": 80000})
        self.assertFalse(res["affordable"])
        self.assertEqual(res["shortfall"], {"united": 30000})


class FormErrorTests(unittest.TestCase):
    def post(self, body):
        with mock.patch.object(app, "active_providers", lambda: [FakeProvider([])]):
            return app.app.test_client().post("/api/search", json=body)

    def test_bad_values_give_a_message_not_a_crash(self):
        good = {"origin": "TLV", "destination": "EWR", "date": "2027-03-01"}
        self.assertEqual(self.post(good).status_code, 200)
        for bad in ({"max_tickets": "two"}, {"hubs": 5}, {"date": None}, {"origin": None},
                    {"balances": {"united": "lots"}}, {"cpp": ["united"]}, {"return_date": "soon"}):
            res = self.post({**good, **bad})
            self.assertEqual(res.status_code, 400, bad)
            self.assertIn("Check the search form", res.get_json()["error"])

    def test_body_that_is_not_an_object(self):
        res = app.app.test_client().post("/api/search", data="[1, 2]", content_type="application/json")
        self.assertEqual(res.status_code, 400)

    def test_same_origin_and_destination(self):
        res = self.post({"origin": "nyc", "destination": "NYC", "date": "2027-03-01"})
        self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
