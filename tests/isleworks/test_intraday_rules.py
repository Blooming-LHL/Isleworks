import unittest

from isleworks.agents.intraday import validate
from isleworks.agents.intraday_rules import choose_rule


def context(*, fish=2_000, fiber=0, offers=None, requests=None, own_nets=None):
    return {
        "resident_id": "r1",
        "day": 1,
        "self": {"id": "r1", "fish": fish, "fiber": fiber, "active": True},
        "own_nets": own_nets or [],
        "public": {"rules": {"rules_version": "0.3.0", "days": 30, "credit_enabled": True}},
        "private": {"contracts": [], "work_capacity": 4},
        "offers": offers or [],
        "demands": [],
        "requests": requests or [],
    }


class IntradayRulePolicyTests(unittest.TestCase):
    def test_announcement_offers_surplus_fiber_and_interests_in_inputs(self):
        ctx = context(fish=2_000, fiber=8)
        choice = choose_rule("announcement", ctx)

        self.assertEqual(choice["sells"], [{"good": "fiber", "quantity": 4, "price": 500, "net_ids": []}])
        # A quantity of zero would be illegal; the policy therefore does not
        # publish the redundant demand when its reserve is already satisfied.
        self.assertEqual(choice["buys"], [])
        validate("announcement", choice, ctx)

    def test_request_is_optional_and_triggered_by_visible_useful_offer(self):
        offer = {"id": "offer-1", "seller": "r2", "good": "fiber", "quantity": 2,
                 "remaining": 2, "price": 500, "net_ids": [], "status": "open"}
        ctx = context(fish=300, fiber=0, offers=[offer])
        choice = choose_rule("request", ctx)

        self.assertEqual(choice, {"action": "request", "principal": 1_200,
                                  "rate_bps": 500, "purpose": "购买纤维以支持生产", "allow_reuse": False})
        validate("request", choice, ctx)

    def test_request_does_not_borrow_without_visible_opportunity(self):
        choice = choose_rule("request", context(fish=0, fiber=0))
        self.assertEqual(choice, {"action": "none", "principal": 0, "rate_bps": 0, "purpose": "", "allow_reuse": False})
        validate("request", choice, context(fish=0, fiber=0))

    def test_response_accepts_only_a_visible_affordable_request(self):
        request = {"id": "req-1", "borrower": "r2", "principal": 1_000,
                   "rate_bps": 500, "purpose": "buy fiber", "status": "open"}
        ctx = context(fish=2_500, requests=[request])
        choice = choose_rule("response", ctx)

        self.assertEqual(choice, {"request_id": "req-1", "allow_reuse": False})
        validate("response", choice, ctx)

    def test_purchase_uses_only_visible_affordable_offer(self):
        offer = {"id": "offer-1", "seller": "r2", "good": "fiber", "quantity": 1,
                 "remaining": 1, "price": 500, "net_ids": [], "status": "open"}
        ctx = context(fish=1_800, fiber=0, offers=[offer])
        choice = choose_rule("purchase", ctx)

        self.assertEqual(choice, {"buys": [{"offer_id": "offer-1", "quantity": 1, "max_price": 500}], "allow_reuse": False})
        validate("purchase", choice, ctx)

    def test_purchase_preserves_food_reserve(self):
        offer = {"id": "offer-1", "seller": "r2", "good": "fiber", "quantity": 1,
                 "remaining": 1, "price": 500, "net_ids": [], "status": "open"}
        choice = choose_rule("purchase", context(fish=1_200, fiber=0, offers=[offer]))
        self.assertEqual(choice, {"buys": [], "allow_reuse": False})


if __name__ == "__main__":
    unittest.main()
