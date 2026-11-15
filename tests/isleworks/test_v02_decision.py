import unittest

from isleworks.agents import RuleStrategy, build_context, needs_replan, protocol_for_rules
from isleworks.agents.decision import StructuredDecisionError, V02_DECISION_SCHEMA, prepare_decision
from isleworks.domain import ScenarioConfig
from isleworks.engine import init_world


class DecisionV02Test(unittest.TestCase):
    def setUp(self):
        self.config = ScenarioConfig.v02(days=3)
        self.state = init_world(self.config)

    def test_strict_credit_schema_and_metadata(self):
        protocol = protocol_for_rules(self.config.rules_version)
        self.assertIs(protocol["schema"], V02_DECISION_SCHEMA)
        credit = V02_DECISION_SCHEMA["properties"]["days"]["items"]["properties"]["credit"]
        self.assertEqual(set(credit["required"]), {"action", "principal", "rate_bps", "request_id", "purpose"})
        self.assertFalse(credit["additionalProperties"])

    def test_local_credit_validation(self):
        context = {"resident_id": "r1", "day": 1, "rules_version": "0.2.0",
                   "public": {"rules": {"rules_version": "0.2.0", "days": 3}},
                   "self": {"fish": 1000, "fiber": 0}}
        credit = {"action": "none", "principal": 0, "rate_bps": 0, "request_id": "", "purpose": ""}
        raw = {"goal": "x", "rationale": "y", "days": [{"labor": ["fish"] * 4, "orders": [], "credit": credit}]}
        prepare_decision(raw, context)
        with self.assertRaises(StructuredDecisionError):
            prepare_decision({**raw, "days": [{**raw["days"][0], "credit": {**credit, "extra": 1}}]}, context)
        with self.assertRaises(StructuredDecisionError):
            prepare_decision({**raw, "days": [{**raw["days"][0], "credit": {**credit, "principal": -1}}]}, context)

    def test_private_context_and_replan(self):
        context = build_context(self.config, self.state, "r1")
        self.assertIn("private", context)
        self.assertNotIn("contracts", context["public"])
        plan = RuleStrategy().plan(context)
        context["recent_events"] = [{"day": 0, "kind": "net_completed", "actor": "r1"}]
        self.assertTrue(needs_replan(plan, context))


if __name__ == "__main__":
    unittest.main()
