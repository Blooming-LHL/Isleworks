"""Independent v0.2 integration checks.

These tests deliberately exercise the public seams (config, engine, Runner,
archive and observer projection) without a provider or network.
"""

import tempfile
import json
import threading
import unittest
import urllib.request
from pathlib import Path

from isleworks.agents import build_context
from isleworks.domain import CreditIntent, DailyIntent, LoanContract, ScenarioConfig, digest
from isleworks.engine import init_world, step_day
from isleworks.engine.preconditions import validate_today
from isleworks.interfaces.cli import scenario
from isleworks.interfaces.server import credit_projection, observer_resident
from isleworks.interfaces.server import make_server
from isleworks.llm import ModelGateway
from isleworks.runner import Runner
from isleworks.storage import Store


class V02IntegrationTests(unittest.TestCase):
    def test_cli_defaults_to_v03_but_legacy_versions_are_explicit(self):
        self.assertEqual(scenario("baseline").rules_version, "0.3.0")
        self.assertEqual(scenario("baseline", "0.2.0").rules_version, "0.2.0")
        with self.assertRaises(ValueError):
            scenario("baseline", "0.1.0")

    def test_v02_precondition_is_executable(self):
        config = ScenarioConfig.v02(residents=1)
        state = init_world(config)
        context = build_context(config, state, "r1")
        # Regression guard: this used to raise UnboundLocalError (rules was
        # assigned only after the v0.2 branch).
        plan = __import__("isleworks.agents", fromlist=["RuleStrategy"]).RuleStrategy().plan(context)
        result = validate_today(plan, context)
        self.assertEqual(result["day"], 1)

    def test_30_day_rule_baseline_conserves_resources_and_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp + "/run.sqlite3")
            runner = Runner(store)
            run_id = runner.create(ScenarioConfig.v02(credit_enabled=False), seed=17,
                                   review_enabled=False)
            result = runner.advance(run_id)
            self.assertIn(result["status"], ("completed", "collapsed"))
            metrics = runner.metrics(run_id)
            self.assertEqual(metrics["run_status"], result["status"])
            replay = runner.replay(run_id)
            self.assertEqual(replay["verified_days"], 30, replay)
            self.assertEqual(replay["state_hash"], store.day(run_id)["state_hash"])
            self.assertGreater(metrics["metrics"]["nets_made"], 0)
            self.assertEqual(metrics["metrics"]["invalid_actions"], 0)
            self.assertEqual(metrics["metrics"]["final_active"], 6)

            credit_run = runner.create(ScenarioConfig.v02(credit_enabled=True), seed=17,
                                       review_enabled=False)
            credit_result = runner.advance(credit_run)
            credit_metrics = runner.metrics(credit_run)["metrics"]
            self.assertIn(credit_result["status"], ("completed", "collapsed"))
            self.assertGreater(credit_metrics["nets_made"], 0)
            self.assertEqual(credit_metrics["final_active"], 6)

    def test_credit_enabled_replay_survives_archive_key_order_and_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner=Runner(Store(tmp+"/credit.sqlite3"))
            rid=runner.create(ScenarioConfig.v02(), seed=0, review_enabled=False)
            runner.advance(rid,max_days=11)
            runner.advance(rid)
            self.assertEqual(runner.replay(rid)["verified_days"],30)
            self.assertEqual(runner.metrics(rid)["metrics"]["invalid_actions"],0)

    def test_v02_engine_shock_no_nets_and_conservation(self):
        config = ScenarioConfig.v02(residents=1, initial_fish_units=1000,
                                    nets_enabled=False, shock_enabled=True)
        state = init_world(config)
        before = state.residents["r1"].fish
        commit = step_day(state, (DailyIntent("r1", 1),), config)
        fish_events = sum(e.data.get("deltas", {}).get("r1", {}).get("fish", 0)
                          for e in commit.events)
        self.assertEqual(commit.state.residents["r1"].fish - before, fish_events)
        self.assertEqual(commit.state.day, 1)

    def test_contract_floor_interest_and_full_repayment(self):
        config = ScenarioConfig.v02(residents=2, initial_fish_units=7000)
        state = init_world(config)
        first = step_day(state, (DailyIntent("r1", 1, credit=CreditIntent("request", 1001, 999)),
                                 DailyIntent("r2", 1)), config)
        request = next(iter(first.state.loan_requests))
        self.assertEqual(first.state.loan_requests[request].interest, 99)
        state = first.state
        for day in range(2, 6):
            accept = CreditIntent("accept", request_id=request) if day == 2 else CreditIntent()
            state = step_day(state, (DailyIntent("r1", day), DailyIntent("r2", day, credit=accept)), config).state
        contract = next(iter(state.contracts.values()))
        self.assertEqual((contract.interest, contract.due, contract.status), (99, 1100, "repaid"))
        self.assertEqual(contract.recovered_principal, 1001)
        self.assertEqual(contract.recovered_interest, 99)

    def test_contract_shortfall_and_contention_are_deterministic(self):
        config = ScenarioConfig.v02(residents=3, initial_fish_units=3000)
        state = init_world(config)
        first = step_day(state, (DailyIntent("r1", 1, credit=CreditIntent("request", 900, 0)),
                                 DailyIntent("r2", 1), DailyIntent("r3", 1)), config).state
        request = next(iter(first.loan_requests))
        intents = (DailyIntent("r1", 2), DailyIntent("r2", 2, credit=CreditIntent("accept", request_id=request)),
                   DailyIntent("r3", 2, credit=CreditIntent("accept", request_id=request)))
        a = step_day(first, intents, config, seed=5).state
        b = step_day(first, tuple(reversed(intents)), config, seed=5).state
        self.assertEqual(a.to_dict(), b.to_dict())
        self.assertEqual(len(a.contracts), 1)

    def test_contract_partial_repayment_records_unrecovered_amount(self):
        config = ScenarioConfig.v02(residents=2, initial_fish_units=3000)
        state = init_world(config)
        state = step_day(state, (DailyIntent("r1", 1, credit=CreditIntent("request", 1000, 1000)),
                                 DailyIntent("r2", 1)), config).state
        request = next(iter(state.loan_requests))
        state = step_day(state, (DailyIntent("r1", 2),
                                 DailyIntent("r2", 2, credit=CreditIntent("accept", request_id=request))), config).state
        # Isolate settlement from production: leave exactly 0.4 fish before
        # due-day consumption, so 0.4 of the 1.1 fish promise is recovered.
        state = step_day(state, (DailyIntent("r1", 3), DailyIntent("r2", 3)), config).state
        state = step_day(state, (DailyIntent("r1", 4), DailyIntent("r2", 4)), config).state
        state.residents["r1"].fish = 1400
        state = step_day(state, (DailyIntent("r1", 5), DailyIntent("r2", 5)), config).state
        contract = next(iter(state.contracts.values()))
        self.assertEqual(contract.status, "defaulted")
        self.assertEqual((contract.paid, contract.recovered_principal,
                          contract.recovered_interest), (400, 400, 0))
        self.assertEqual((contract.unpaid_principal, contract.unpaid_interest), (600, 100))

    def test_request_context_exposes_derived_interest_and_due(self):
        config = ScenarioConfig.v02(residents=2, initial_fish_units=3000)
        state = step_day(init_world(config),
                         (DailyIntent("r1", 1, credit=CreditIntent("request", 1001, 999, purpose="tools")),
                          DailyIntent("r2", 1)), config).state
        context = build_context(config, state, "r2")
        request = context["public"]["requests"][0]
        self.assertEqual((request["interest"], request["due"]), (99, 1100))

    def test_fake_llm_bad_type_falls_back_and_world_continues(self):
        def bad(*args, **kwargs):
            return {"choices": [{"message": {"content": 42}, "finish_reason": "stop"}]}
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "run.sqlite3")
            gateway = ModelGateway("http://localhost:1", "fixture", max_calls=12,
                                   decision_mode="json_object", requestor=bad)
            runner = Runner(store, gateway)
            run_id = runner.create(ScenarioConfig.v02(days=1), mode="llm", review_enabled=False)
            self.assertEqual(runner.advance(run_id)["status"], "completed")
            self.assertEqual(store.day(run_id)["state"]["day"], 1)
            self.assertGreater(runner.metrics(run_id)["decision_sources"]["fallback_resident_days"], 0)

    def test_http_observer_exposes_credit_stamina_projects_and_history_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "run.sqlite3")
            runner = Runner(store)
            run_id = runner.create(ScenarioConfig.v02(days=2), seed=3, review_enabled=False)
            runner.advance(run_id)
            server = make_server(store, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with urllib.request.urlopen(base + f"/api/runs/{run_id}/observer?day=1") as response:
                historical = json.load(response)
            self.assertEqual(historical["state"]["day"], 1)
            self.assertIn("credit", historical)
            self.assertIn("craft_projects", historical["state"])
            self.assertIsNone(historical["facts_report"])
            resident = next(iter(historical["state"]["residents"].values()))
            self.assertIn("stamina", resident)

    def test_credit_rejects_disabled_self_lend_and_horizon(self):
        disabled = ScenarioConfig.v02(residents=2, credit_enabled=False)
        commit = step_day(init_world(disabled),
                          (DailyIntent("r1", 1, credit=CreditIntent("request", 1, 0)), DailyIntent("r2", 1)), disabled)
        self.assertIn("credit_disabled", [e.data.get("reason") for e in commit.events])
        short = ScenarioConfig.v02(residents=2, days=3)
        commit = step_day(init_world(short),
                          (DailyIntent("r1", 1, credit=CreditIntent("request", 1, 0)), DailyIntent("r2", 1)), short)
        self.assertIn("invalid_horizon_or_inactive", [e.data.get("reason") for e in commit.events])
        day27 = ScenarioConfig.v02(residents=2, days=30)
        state = init_world(day27)
        for day in range(1, 27):
            state = step_day(state, (DailyIntent("r1", day, ("fish",)*4), DailyIntent("r2", day, ("fish",)*4)), day27).state
        commit = step_day(state, (DailyIntent("r1", 27, credit=CreditIntent("request", 1, 0)),
                                  DailyIntent("r2", 27)), day27)
        self.assertEqual(commit.state.loan_requests, {})

    def test_closed_contract_cannot_open_same_day_replacement_request(self):
        config = ScenarioConfig.v02(residents=2, initial_fish_units=3000)
        state = init_world(config)
        contract = LoanContract("loan-old", "req-old", "r2", "r1", 1000, 0, 0, 1000, 1, 4,
                                status="active")
        state.contracts[contract.id] = contract
        state.day = 3
        state.residents["r1"].fish = 2000
        state.residents["r2"].fish = 2000
        commit = step_day(state, (DailyIntent("r1", 4, credit=CreditIntent("request", 1, 0)),
                                  DailyIntent("r2", 4)), config)
        self.assertEqual(commit.state.contracts[contract.id].status, "repaid")
        self.assertFalse(any(q.borrower == "r1" and q.status == "open"
                             for q in commit.state.loan_requests.values()))

    def test_failed_acceptance_is_actor_visible_without_moving_funds(self):
        config = ScenarioConfig.v02(residents=2, initial_fish_units=2000)
        state = step_day(init_world(config), (DailyIntent("r1",1,credit=CreditIntent("request",1500,800)), DailyIntent("r2",1)), config).state
        request_id = next(iter(state.loan_requests))
        commit = step_day(state, (DailyIntent("r1",2), DailyIntent("r2",2,credit=CreditIntent("accept",request_id=request_id))), config)
        failures = [e for e in commit.events if e.kind == "loan_accept_failed"]
        self.assertEqual(len(failures),1)
        self.assertEqual(failures[0].actor,"r2")
        self.assertEqual(failures[0].data["reason"],"insufficient_available_fish")
        self.assertEqual(commit.state.contracts,{})
        self.assertEqual(sum(r.fish for r in commit.state.residents.values()),0)

    def test_fake_llm_uses_v02_schema_and_completes_credit_round_trip(self):
        import json
        from isleworks.llm import ModelGateway
        seen_quotes=[]
        def fake(system,user,**kwargs):
            observation=json.loads(user)
            day,rid=observation["day"],observation["resident_id"]
            credit={"action":"none","principal":0,"rate_bps":0,"request_id":"","purpose":""}
            if day==1 and rid=="r3":credit.update(action="request",principal=750,rate_bps=375,purpose="offline contract test")
            if day==2 and rid=="r1":
                quote=next(r for r in observation["public"]["requests"] if r["borrower"]=="r3")
                seen_quotes.append((quote["interest"],quote["due"]))
                credit.update(action="accept",request_id=quote["id"])
            decision={"goal":"offline test","rationale":"test choices, no real model","days":[{"labor":["fish"]*4,"orders":[],"credit":credit}]}
            return {"choices":[{"finish_reason":"tool_calls","message":{"content":None,"tool_calls":[{"id":f"offline-{rid}-{day}","type":"function","function":{"name":"submit_decision","arguments":json.dumps(decision)}}]}}]}
        with tempfile.TemporaryDirectory() as tmp:
            gateway=ModelGateway("https://api.deepseek.com/chat/completions","fixture-model",requestor=fake)
            runner=Runner(Store(tmp+"/fake.sqlite3"),gateway=gateway)
            rid=runner.create(ScenarioConfig.v02(days=6,initial_fish_units=10000),mode="llm",review_enabled=False)
            runner.advance(rid,max_days=2);runner.advance(rid)
            self.assertEqual(seen_quotes,[(28,778)])
            contract=next(iter(runner.store.day(rid)["state"]["contracts"].values()))
            self.assertEqual((contract["status"],contract["paid"]),("repaid",778))
            self.assertEqual(runner.metrics(rid)["decision_counts"]["degraded"],0)
            self.assertEqual(runner.replay(rid)["verified_days"],6)

    def test_old_archive_shape_and_hash_remain_stable(self):
        legacy = ScenarioConfig.v01()
        state = init_world(legacy)
        self.assertEqual(state.rules_version, "0.1.0")
        self.assertNotIn("stamina", state.to_dict()["residents"]["r1"])
        self.assertNotIn("credit_enabled", legacy.to_dict())
        self.assertEqual(legacy.config_hash, "22d60c92c80012b0877e88d98312f596d1286b72f78692f860bb6ce164306423")
        self.assertEqual(state.state_hash, "49423cc88479341faac4c2e39d14d8e986dea046914e19cd8d6bda0bd662baaf")

    def test_observer_projection_exposes_v02_capacity_and_only_public_credit(self):
        config = ScenarioConfig.v02(residents=2, initial_fish_units=3000)
        state = init_world(config)
        state.residents["r1"].stamina = 4000
        projected = observer_resident(state.to_dict()["residents"]["r1"], "0.2.0")
        self.assertEqual(projected["labor_capacity"], 3)
        self.assertNotIn("fish", credit_projection(state.to_dict()))


if __name__ == "__main__":
    unittest.main()
