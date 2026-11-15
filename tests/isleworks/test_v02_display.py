import unittest
import json
import shutil
import subprocess
from pathlib import Path


class V02DisplayTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is optional for browser-script unit tests")
    def test_actual_bootstrap_renders_body_projects_and_lookup_by_id(self):
        root=Path(__file__).resolve().parents[2]
        person=lambda rid,stamina: {"id":rid,"name":rid,"specialty":"forager","fish":1000,"fiber":0,"hunger":0,"active":True,"stamina":stamina,"labor_capacity":4 if stamina>=5000 else 3}
        run={"id":"test-run","day":6,"status":"completed","mode":"rules","config":{"days":6,"name":"fixture","rules_version":"0.2.0"}}
        detail={"run":run,"state":{"day":2,"residents":{"r1":person("r1",10000),"r3":person("r3",4000)},"craft_projects":{"r3":{"progress":2,"invested_fiber":4}}},"plans":{},"metrics":{"metrics":{},"daily":{}},"credit":{"requests":[{"id":"q1","borrower":"r3","principal":1500,"rate_bps":800,"interest":120,"due":1620,"status":"open","request_day":1,"expires_day":2}],"contracts":[]}}
        extra={"resident":person("r99",8000),"craft_project":{"progress":1,"invested_fiber":4},"plan":None}
        web=root/"src/isleworks/interfaces/web"
        data={"html":(web/"index.html").read_text(),"app":(web/"app.js").read_text(),"detail":detail,"extra":extra}
        result=subprocess.run([shutil.which("node"),str(Path(__file__).with_name("v02_observer_dom.cjs"))],input=json.dumps(data),text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_observer_contains_stamina_project_and_credit_surfaces(self):
        root = Path(__file__).resolve().parents[2] / "src/isleworks/interfaces/web"
        app = (root / "app.js").read_text()
        page = (root / "index.html").read_text()
        self.assertIn("renderCredit", app)
        self.assertIn("decorateResidents", app)
        self.assertIn("stamina", app)
        self.assertIn("craft_project", app)
        self.assertIn("renderIntraday", app)
        self.assertIn("credit", page)
        self.assertIn("market-public", page)
        self.assertIn("intraday-phase", page)
        self.assertIn("no-credit", page)

    @unittest.skipUnless(shutil.which("node"), "Node is optional for browser-script unit tests")
    def test_model_mode_launch_consent_budget_and_actions(self):
        root = Path(__file__).resolve().parents[2]
        web = root / "src/isleworks/interfaces/web"
        run = {"id": "model-run", "day": 0, "status": "paused", "mode": "llm",
               "config": {"days": 7, "max_calls": 84, "rules_version": "0.2.0", "model_name": "fixture-model"}}
        detail = {"run": run, "state": {"day": 0, "residents": {}}, "plans": {},
                  "metrics": {"metrics": {}, "daily": {}},
                  "intraday": {"day": 0, "phase": "loan_requests", "status": "open",
                                "offers": [{"id": "o1", "seller": "r1", "good": "fiber", "quantity": 2, "price": 1}],
                                "requests": [{"id": "q1", "borrower": "r2", "principal": 1500, "rate_bps": 800, "purpose": "net"}],
                                "events": [{"day": 0, "kind": "loan_request", "actor": "r2"}]},
                  "model_usage": {"decision_calls": 3, "decision_limit": 84,
                                   "decision_remaining": 81, "review_calls": 1, "review_limit": 2}}
        for automatic_review in (False, True):
            data = {"flow": "model", "automatic_review": automatic_review,
                    "html": (web / "index.html").read_text(),
                    "app": (web / "app.js").read_text(), "detail": detail}
            result = subprocess.run([shutil.which("node"), str(Path(__file__).with_name("v02_observer_dom.cjs"))],
                                    input=json.dumps(data), text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

        data["fail_launch"] = True
        result = subprocess.run([shutil.which("node"), str(Path(__file__).with_name("v02_observer_dom.cjs"))],
                                input=json.dumps(data), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
