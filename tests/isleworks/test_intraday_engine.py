import unittest

from isleworks.domain import Net, ScenarioConfig
from isleworks.engine import init_world
from isleworks.engine.intraday import IntradayEngine


class IntradayEngineTests(unittest.TestCase):
    def setUp(self):
        self.config = ScenarioConfig(residents=3, initial_fish_units=3000)
        state = init_world(self.config)
        state.nets["net-r1"] = Net("net-r1", "r1", 50)
        state.validate()
        self.state = state

    def test_loan_then_purchase_is_atomic_and_conserves_fish(self):
        engine = IntradayEngine(self.state, self.config, seed=7)
        engine.announce({"r1": {"sells": [{"good": "net", "quantity": 1, "price": 1000, "net_ids": ["net-r1"]}]}})
        engine.request_loans({"r2": {"principal": 1000, "rate_bps": 800, "purpose": "buy net"}})
        engine.settle_loans({"r1": "loan-1-r2"})
        engine.settle_purchases({"r2": [{"offer_id": "offer-1-r1-0", "quantity": 1, "max_price": 1000}]})
        self.assertEqual(engine.state.residents["r1"].fish, 3000)
        self.assertEqual(engine.state.residents["r2"].fish, 3000)
        self.assertEqual(engine.state.nets["net-r1"].owner, "r2")
        self.assertEqual(engine.state.day, 0)
        self.assertEqual(sum(r.fish for r in engine.state.residents.values()), 9000)
        self.assertTrue(any(e.kind == "loan_funding" for e in engine.events))
        self.assertTrue(any(e.kind == "trade" for e in engine.events))

    def test_competing_lenders_are_deterministic_and_self_actions_fail(self):
        def run(seed):
            engine = IntradayEngine(self.state, self.config, seed=seed)
            engine.announce({})
            engine.request_loans({"r2": {"principal": 500, "rate_bps": 100, "purpose": "food"}})
            engine.settle_loans({"r1": "loan-1-r2", "r3": "loan-1-r2", "r2": "loan-1-r2"})
            return engine

        first, second = run(19), run(19)
        self.assertEqual([e.to_dict() for e in first.events], [e.to_dict() for e in second.events])
        self.assertEqual(len(first.state.contracts), 1)
        self.assertTrue(any(e.kind == "loan_accept_failed" for e in first.events))

    def test_serialization_restores_phase_and_reservations(self):
        engine = IntradayEngine(self.state, self.config, seed=3)
        engine.announce({"r1": {"sells": [{"good": "net", "quantity": 1, "price": 900, "net_ids": ["net-r1"]}]}})
        restored = IntradayEngine.from_dict(engine.to_dict())
        restored.request_loans({"r2": {"principal": 900, "rate_bps": 500, "purpose": "tool"}})
        restored.settle_loans({"r1": "loan-1-r2"})
        restored.settle_purchases({"r2": [{"offer_id": "offer-1-r1-0", "quantity": 1, "max_price": 900}]})
        self.assertEqual(restored.state.nets["net-r1"].owner, "r2")
        self.assertEqual(restored.state.day, 0)

    def test_fiber_delta_and_multi_net_offer_can_be_filled_in_batches(self):
        self.state.residents["r1"].fiber = 2
        self.state.nets["net-r1-2"] = Net("net-r1-2", "r1", 50)
        self.state.validate()
        engine = IntradayEngine(self.state, self.config, seed=5)
        engine.announce({"r1": {"sells": [
            {"good": "fiber", "quantity": 2, "price": 10},
            {"good": "net", "quantity": 2, "price": 100, "net_ids": ["net-r1", "net-r1-2"]},
        ]}})
        engine.request_loans({})
        engine.settle_loans({})
        engine.settle_purchases({
            "r2": [{"offer_id": "offer-1-r1-0", "quantity": 1, "max_price": 10},
                   {"offer_id": "offer-1-r1-1", "quantity": 1, "max_price": 100}],
            "r3": [{"offer_id": "offer-1-r1-0", "quantity": 1, "max_price": 10},
                   {"offer_id": "offer-1-r1-1", "quantity": 1, "max_price": 100}],
        })
        fiber_trade = next(e for e in engine.events if e.kind == "trade" and e.data["good"] == "fiber")
        self.assertEqual(fiber_trade.data["deltas"]["r2"]["fiber"], 1)
        self.assertEqual(fiber_trade.data["deltas"]["r1"]["fiber"], -1)
        self.assertEqual(engine.state.residents["r1"].fiber, 0)
        self.assertEqual(engine.state.nets["net-r1"].owner, "r2")
        self.assertEqual(engine.state.nets["net-r1-2"].owner, "r3")


if __name__ == "__main__":
    unittest.main()
