import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from isleworks.interfaces.server import make_server
from isleworks.llm import ModelGateway
from isleworks.storage import Store


class WebModelModeTest(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        mode_patch=patch('isleworks.runtime_config.DEFAULT_MODE','staged')
        path_patch=patch('isleworks.runtime_config.DEFAULT_PATH',Path('/nonexistent/isleworks-staged-test.toml'))
        mode_patch.start();path_patch.start()
        self.addCleanup(mode_patch.stop);self.addCleanup(path_patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "runs.sqlite3")
        self.factories = []
        self.fixture_model = "fixture-model"
        self.hold_requests = None
        self.request_started = threading.Event()
        self.addCleanup(self.tmp.cleanup)

        def factory(*, max_calls=180):
            calls = []

            def requestor(system, user, **kwargs):
                calls.append(kwargs)
                self.request_started.set()
                if self.hold_requests is not None:
                    if not self.hold_requests.wait(5):
                        raise RuntimeError("Test did not release model transport")
                observation = json.loads(user)
                # v0.3 asks for a strict, phase-specific object.  Keep this
                # fixture deliberately interaction-free while returning the
                # exact schema for every phase that is actually modelled.
                phase = observation["phase"]
                decisions = {
                    "announcement": {"sells": [], "buys": []},
                    "request": {"action": "none", "principal": 0,
                                 "rate_bps": 0, "purpose": ""},
                    "response": {"request_id": ""},
                    "purchase": {"buys": []},
                    "labor": {"labor": ["rest"] * 4, "goal": "rest",
                               "rationale": "offline model fixture",
                               "allow_reuse": False},
                }
                decision = {**decisions[phase], "allow_reuse": False}
                call_id = (f"fixture-{observation['resident_id']}-"
                           f"{observation['day']}-{phase}")
                return {"choices": [{"finish_reason": "tool_calls",
                    "message": {"content": None, "tool_calls": [{
                        "id": call_id, "type": "function",
                        "function": {"name": "submit_decision",
                                      "arguments": json.dumps(decision)}}]}}]}

            gateway = ModelGateway("http://localhost:1", self.fixture_model,
                                   "fixture-key", max_calls=max_calls,
                                   requestor=requestor, thinking=False,
                                   decision_mode="tool_strict")
            self.factories.append((gateway, calls))
            return gateway

        self.factory = factory

    def server(self, **kwargs):
        server = make_server(self.store, 0, decision_factory=self.factory, **kwargs)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def close():
            server.shutdown();server.server_close();thread.join(2)
        self.addCleanup(close)
        return server

    def request(self, server, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=4)
        headers = {"Host": f"127.0.0.1:{server.server_address[1]}"}
        if token:
            headers.update({"X-Isleworks-Token": token, "Content-Type": "application/json"})
        conn.request(method, path, json.dumps(body or {}) if method == "POST" else None, headers)
        response = conn.getresponse()
        payload = json.loads(response.read())
        conn.close()
        return response.status, payload

    def token(self, server):
        status, payload = self.request(server, "GET", "/api/session")
        self.assertEqual(status, 200)
        return payload["token"]

    def wait_status(self, run_id, expected, timeout=4):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.store.run(run_id)["status"] == expected:
                return
            time.sleep(.02)
        self.fail(f"run did not reach {expected}: {self.store.run(run_id)['status']}")

    def test_llm_launch_requires_literal_consent_and_preserves_budget(self):
        server = self.server()
        token = self.token(server)
        status, payload = self.request(server, "POST", "/api/runs",
                                       {"mode": "llm", "rules_version": "0.3.0", "days": 1,
                                        "max_calls": 12}, token)
        self.assertEqual(status, 409)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.factories, [])
        status, payload = self.request(server, "POST", "/api/runs",
                                       {"mode": "llm", "rules_version": "0.3.0", "days": 1,
                                        "max_calls": 12, "allow_paid": True}, token)
        self.assertEqual(status, 200)
        run_id = payload["run_id"]
        self.wait_status(run_id, "completed")
        self.assertEqual(self.store.run(run_id)["metadata"]["decision_call_limit"], 12)
        self.assertEqual(self.store.model_usage(run_id)["decision_calls"], 12)
        self.assertTrue(all(d["source"] == "model" for d in self.store.archive(run_id)["decisions"]))

    def test_invalid_limits_and_days_are_rejected_without_factory(self):
        server = self.server()
        token = self.token(server)
        for body in ({"days": True}, {"days": 31}, {"max_calls": False},
                     {"mode": "llm", "allow_paid": True, "max_calls": "3"},
                     {"mode": "llm", "allow_paid": True, "max_calls": 0}):
            status, _ = self.request(server, "POST", "/api/runs", body, token)
            self.assertEqual(status, 409)
        self.assertEqual(self.factories, [])

    def test_configuration_failure_happens_before_archive_and_is_safe(self):
        def bad_factory(*, max_calls=180):
            raise ValueError("secret-api-key endpoint=https://private.example")
        server = make_server(self.store, 0, decision_factory=bad_factory)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(lambda:(server.shutdown(),server.server_close(),thread.join(2)))
        token = self.token(server)
        status, payload = self.request(server, "POST", "/api/runs",
                                       {"mode": "llm", "allow_paid": True}, token)
        self.assertEqual(status, 409)
        self.assertNotIn("secret-api-key", json.dumps(payload))
        self.assertEqual(self.store.list_runs(), [])

    def test_get_and_pause_never_construct_gateway(self):
        server = self.server()
        token = self.token(server)
        self.request(server, "GET", "/api/runs")
        self.assertEqual(self.factories, [])
        status, payload = self.request(server, "POST", "/api/runs",
                                       {"days": 30}, token)
        self.assertEqual(status, 200)
        self.assertEqual(self.factories, [])
        self.assertEqual(self.request(server, "POST", f"/api/runs/{payload['run_id']}/pause", {}, token)[0], 200)
        self.assertEqual(self.factories, [])

    def test_model_pause_step_resume_preserves_original_budget_and_identity(self):
        self.hold_requests=threading.Event()
        self.addCleanup(self.hold_requests.set)
        server=self.server();token=self.token(server)
        status,result=self.request(server,"POST","/api/runs",{"mode":"llm","days":3,"max_calls":8,"allow_paid":True},token)
        self.assertEqual(status,200);rid=result["run_id"]
        try:
            self.assertTrue(self.request_started.wait(3))
            self.assertEqual(self.request(server,"POST",f"/api/runs/{rid}/step",{"allow_paid":True},token)[0],409)
            self.assertEqual(len(self.factories),1)
            self.assertEqual(self.request(server,"POST",f"/api/runs/{rid}/pause",{},token)[0],200)
        finally:
            self.hold_requests.set()
        self.wait_status(rid,"paused")
        self.assertEqual(self.store.day(rid)["state"]["day"],1)
        self.assertEqual(self.store.model_usage(rid)["decision_calls"],8)
        before=len(self.factories)
        self.assertEqual(self.request(server,"POST",f"/api/runs/{rid}/resume",{},token)[0],409)
        self.assertEqual(len(self.factories),before)
        self.fixture_model="different-model"
        self.assertEqual(self.request(server,"POST",f"/api/runs/{rid}/resume",{"allow_paid":True},token)[0],409)
        self.assertEqual(self.store.model_usage(rid)["decision_calls"],8)
        self.fixture_model="fixture-model"
        self.assertEqual(self.request(server,"POST",f"/api/runs/{rid}/step",{"allow_paid":True,"max_calls":180},token)[0],409)
        self.assertEqual(self.request(server,"POST",f"/api/runs/{rid}/step",{"allow_paid":True},token)[0],200)
        # The old paused status may remain visible until the new worker claims
        # the run. Wait for both the new day and its paused state.
        deadline = time.time() + 4
        while time.time() < deadline:
            if self.store.day(rid)["state"]["day"] == 2 and self.store.run(rid)["status"] == "paused":
                break
            time.sleep(.02)
        else:
            self.fail("step did not commit day 2 and pause")
        self.assertEqual(self.store.model_usage(rid)["decision_calls"],8)
        # The HTTP handler reports the paused archive before the worker thread
        # has necessarily exited.  Wait for that short hand-off rather than
        # treating the transient "already active" response as a budget error.
        deadline = time.time() + 3
        while True:
            status, _ = self.request(server, "POST", f"/api/runs/{rid}/resume",
                                     {"allow_paid": True}, token)
            if status == 200:
                break
            self.assertEqual(status, 409)
            if time.time() >= deadline:
                self.fail("run remained unavailable for resume")
            time.sleep(.02)
        self.wait_status(rid,"completed")
        self.assertEqual(self.store.model_usage(rid)["decision_calls"],8)
        self.assertEqual(self.store.model_usage(rid)["decision_remaining"],0)
        self.assertEqual(self.store.run(rid)["metadata"]["decision_call_limit"],8)
        before=len(self.factories)
        self.assertEqual(self.request(server,"POST",f"/api/runs/{rid}/resume",{"allow_paid":True},token)[0],409)
        self.assertEqual(len(self.factories),before)
        self.assertEqual(self.store.day(rid)["state"]["day"],3)

    def test_observer_usage_is_read_only_and_does_not_expose_credentials(self):
        server=self.server();token=self.token(server)
        _,result=self.request(server,"POST","/api/runs",{"mode":"llm","days":1,"max_calls":12,"allow_paid":True},token)
        rid=result["run_id"];self.wait_status(rid,"completed")
        before=len(self.factories)
        status,payload=self.request(server,"GET",f"/api/runs/{rid}/observer")
        self.assertEqual(status,200)
        self.assertEqual(payload["model_usage"]["decision_calls"],12)
        self.assertEqual(payload["model_usage"]["decision_remaining"],0)
        self.assertEqual(len(self.factories),before)
        self.assertNotIn("fixture-key",json.dumps(payload))

    def test_factory_cannot_expand_requested_budget(self):
        from isleworks.interfaces.server import Manager
        original=self.factory
        def oversized(*,max_calls):return original(max_calls=180)
        manager=Manager(self.store,decision_factory=oversized)
        self.assertEqual(manager.model_gateway(3).max_calls,3)

    def test_world_parameters_validate_and_archive(self):
        server = self.server()
        token = self.token(server)
        _, session = self.request(server, "GET", "/api/session")
        self.assertEqual(session["world_presets"]["no-nets"]["nets_enabled"], False)
        invalid = [{"initial_fish_units": True}, {"initial_fish_units": -1},
                   {"initial_fish_units": 100001}, {"initial_fish_units": 1.2},
                   {"fishing_abundance_percent": 70}, {"fishing_abundance_percent": 60.0},
                   {"credit_enabled": 1}, {"unknown": True}]
        for params in invalid:
            status, _ = self.request(server, "POST", "/api/runs",
                                     {"mode":"llm", "allow_paid":True, "world_params":params}, token)
            self.assertEqual(status, 409, params)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.factories, [])
        status, _ = self.request(server, "POST", "/api/runs",
                                 {"rules_version":"0.2.0", "world_params":{}}, token)
        self.assertEqual(status, 409)
        params = {"initial_fish_units":1250, "fishing_abundance_percent":60,
                  "nets_enabled":True, "shock_enabled":False, "credit_enabled":False}
        status, payload = self.request(server, "POST", "/api/runs",
                                       {"scenario":"no-nets", "days":1, "world_params":params}, token)
        self.assertEqual(status, 200)
        run_id = payload["run_id"]
        self.wait_status(run_id, "completed")
        config = self.store.run(run_id)["config"]
        for key, value in params.items():
            self.assertEqual(config[key], value)
        self.assertEqual(self.store.day(run_id, 0)["state"]["residents"]["r1"]["fish"], 1250)
        _, detail = self.request(server, "GET", f"/api/runs/{run_id}/observer?day=0")
        self.assertEqual(detail["run"]["config"]["fishing_abundance_percent"],60)
        self.assertEqual(self.request(server, "POST", f"/api/runs/{run_id}/step", {"world_params":params}, token)[0],409)

    def test_usage_counts_are_bounded_and_duplicate_ids_update(self):
        from isleworks.domain import ScenarioConfig
        from isleworks.runner import Runner
        run_id = Runner(self.store).create(ScenarioConfig.v02(days=1), review_enabled=False)
        self.store.set_status(run_id, "paused")
        self.store.save_call(run_id, {"id": "same", "purpose": "decision", "status": "pending"})
        self.store.save_call(run_id, {"id": "same", "purpose": "decision", "status": "error"})
        usage = self.store.model_usage(run_id)
        self.assertEqual(usage["decision_calls"], 1)
        self.assertEqual(usage["decision_remaining"], 0)


if __name__ == "__main__":
    unittest.main()
