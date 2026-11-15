import unittest

from isleworks.analysis import build_metrics
from isleworks.domain import ScenarioConfig


class V02StatisticsTest(unittest.TestCase):
    def test_credit_metrics_are_event_based_and_rates_are_null_without_funding(self):
        state = {"day": 2, "residents": {"r1": {"fish": 0, "fiber": 0, "active": True, "stamina": 4000}},
                 "nets": {}, "craft_projects": {"r1": {"progress": 2}}}
        events = [{"id": "e1", "day": 1, "kind": "consume", "actor": "r1", "data": {"amount": 1000, "shortage": 0}},
                  {"id": "e2", "day": 2, "kind": "loan_request", "actor": "r1", "data": {"principal": 3000, "rate_bps": 800}}]
        result = build_metrics(ScenarioConfig.v02(days=2), state, state, events)["metrics"]
        self.assertEqual(result["loan_applications"], 1)
        self.assertEqual(result["application_principal"], 3000)
        self.assertIsNone(result["funding_rate_bps"])
        self.assertEqual(result["shortage_free_days"], 2)
        self.assertEqual(result["craft_progress"], 2)
        self.assertEqual(result["weak_resident_days"], 0)

    def test_financial_events_do_not_change_food_stock(self):
        state = {"day": 1, "residents": {"r1": {"fish": 1000, "fiber": 0, "active": True}}, "nets": {}}
        events = [{"id": "e1", "day": 1, "kind": "loan_funding", "actor": "r1",
                   "data": {"principal": 5000, "rate_bps": 0, "deltas": {}}}]
        result = build_metrics(ScenarioConfig.v02(days=1), state, state, events)
        self.assertEqual(result["metrics"]["final_food"], 1000)


if __name__ == "__main__":
    unittest.main()
