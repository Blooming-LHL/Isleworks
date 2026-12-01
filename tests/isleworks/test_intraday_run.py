import json
import tempfile
import unittest
from pathlib import Path
from isleworks.domain import ScenarioConfig
from isleworks.llm import ModelGateway
from isleworks.runner import Runner
from isleworks.storage import Store
from isleworks.storage.intraday import IntradayStore


class IntradayRunTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        mode_patch=patch('isleworks.runtime_config.DEFAULT_MODE','staged')
        path_patch=patch('isleworks.runtime_config.DEFAULT_PATH',Path('/nonexistent/isleworks-staged-test.toml'))
        mode_patch.start();path_patch.start()
        self.addCleanup(mode_patch.stop);self.addCleanup(path_patch.stop)

    def test_interrupt_at_stage_boundary_is_resumable(self):
        from unittest.mock import patch
        from isleworks.storage.intraday import PHASES
        original = IntradayStore.save_phase
        for phase in PHASES:
            for interrupt_after in (False, True):
                with self.subTest(phase=phase, interrupt_after=interrupt_after), tempfile.TemporaryDirectory() as tmp:
                    store=Store(Path(tmp)/"run.sqlite3"); runner=Runner(store)
                    rid=runner.create(ScenarioConfig(days=1,residents=2),review_enabled=False)
                    fired=[False]
                    def interrupted(obj,run_id,day,name,payload,**kwargs):
                        if name==phase and not fired[0]:
                            fired[0]=True
                            if interrupt_after:original(obj,run_id,day,name,payload,**kwargs)
                            raise KeyboardInterrupt()
                        return original(obj,run_id,day,name,payload,**kwargs)
                    with patch.object(IntradayStore,"save_phase",interrupted):
                        with self.assertRaises(KeyboardInterrupt): runner.advance(rid)
                    self.assertEqual(store.run(rid)["status"],"paused")
                    self.assertEqual(runner.advance(rid)["status"],"completed")
                    self.assertEqual(runner.replay(rid)["verified_days"],1)

    def test_diagnostics_reports_stage_degradation_without_private_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/"run.sqlite3");runner=Runner(store)
            rid=runner.create(ScenarioConfig(days=1,residents=1),review_enabled=False)
            stages=IntradayStore(store)
            stages.save_decision(rid,1,"announcement","r1","ctx",{"choice":{"private":"not displayed"},"details":{"failure":{"reason":"budget"}}},status="degraded")
            report=runner.diagnostics(rid)
            self.assertEqual(report["degraded_decisions"][0]["phase"],"announcement")
            self.assertFalse(report["degraded_decisions"][0]["committed"])
            self.assertNotIn("not displayed",json.dumps(report))

    def test_risk_forecast_and_invalid_crafting(self):
        from isleworks.domain import Net
        from isleworks.engine import init_world
        from isleworks.engine.intraday import IntradayEngine
        from isleworks.runner.intraday import _forecast, _phase_context
        from isleworks.agents.intraday import validate
        config=ScenarioConfig(days=5,residents=3,initial_fish_units=0,fishing_abundance_percent=40)
        state=init_world(config);state.residents["r3"].stamina=2000
        state.nets["n"]=Net("n","r3",50)
        engine=IntradayEngine(state,config)
        context=_phase_context(engine,"r3","labor",[])
        value={"labor":["fish","fish","fish","rest"],"goal":"fish","rationale":"test","allow_reuse":False}
        self.assertEqual(_forecast(engine,"r3",value)["shortage"],280)
        validate("labor",value,context)  # known shortage remains a valid choice
        value["labor"]=["craft","fish","fish","rest"]
        with self.assertRaises(ValueError):validate("labor",value,context)

    def test_models_see_offers_borrow_buy_then_plan(self):
        history=[]
        def requestor(system,user,**kwargs):
            c=json.loads(user);phase=c["phase"];rid=c["resident_id"];day=c["day"]
            history.append((day,phase,rid,c))
            value={"announcement":{"sells":[],"buys":[]},"request":{"action":"none","principal":0,"rate_bps":0,"purpose":""},"response":{"request_id":""},"purchase":{"buys":[]},"labor":{"labor":["rest"]*4,"goal":"rest","rationale":"test","allow_reuse":False}}[phase]
            if day==1 and phase=="labor" and rid=="r1":value.update(labor=["fish"]*4)
            if day==1 and phase=="labor" and rid=="r3":value.update(labor=["gather"]*4)
            if day==2 and phase=="announcement" and rid=="r3":value["sells"]=[{"good":"fiber","quantity":2,"price":600,"net_ids":[]}]
            if day==2 and phase=="request" and rid=="r2":
                assert c["offers"] and c["offers"][0]["seller"]=="r3"
                value={"action":"request","principal":1200,"rate_bps":800,"purpose":"fiber"}
            if day==2 and phase=="response" and rid=="r1":value["request_id"]=c["requests"][0]["id"]
            if day==2 and phase=="purchase" and rid=="r2":
                assert c["self"]["fish"]==1200
                value["buys"]=[{"offer_id":c["offers"][0]["id"],"quantity":2,"max_price":600}]
            if day==2 and phase=="labor" and rid=="r2":
                assert c["self"]["fish"]==0 and c["self"]["fiber"]==2
                value.update(labor=["fish"]*4)
            value["allow_reuse"]=False
            return {"choices":[{"finish_reason":"tool_calls","message":{"content":None,"tool_calls":[{"id":"fixture","type":"function","function":{"name":"submit_decision","arguments":json.dumps(value)}}]}}]}
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/"run.sqlite3")
            gateway=ModelGateway("http://localhost:1","fixture",max_calls=120,requestor=requestor,thinking=False)
            runner=Runner(store,gateway);rid=runner.create(ScenarioConfig(days=5,residents=3),mode="llm",review_enabled=False)
            from unittest.mock import patch
            original_save=IntradayStore.save_phase
            interrupted=[False]
            def crash_after_loan(obj,run_id,day,name,payload,**kwargs):
                result=original_save(obj,run_id,day,name,payload,**kwargs)
                if day==2 and name=="loan_settlement" and not interrupted[0]:
                    interrupted[0]=True
                    raise KeyboardInterrupt()
                return result
            with patch.object(IntradayStore,"save_phase",crash_after_loan):
                with self.assertRaises(KeyboardInterrupt):runner.advance(rid,max_days=2)
            self.assertEqual(store.day(rid)["state"]["day"],1)
            self.assertEqual(runner.advance(rid,max_days=1)["status"],"paused")
            archive=store.archive(rid);events=archive["events"]
            self.assertEqual(sum(e["kind"]=="loan_funding" for e in events),1)
            self.assertEqual(sum(e["kind"]=="trade" for e in events),1)
            facts=runner.metrics(rid)["metrics"]
            self.assertEqual(facts["loan_responses"],1)
            self.assertEqual(facts["loan_fundings"],1)
            from isleworks.interfaces.server import intraday_projection
            historical=intraday_projection(store,store.run(rid),1,2)
            self.assertTrue(historical["historical"])
            self.assertEqual(historical["day"],1)
            self.assertNotIn("state",historical)
            self.assertEqual(store.day(rid)["state"]["residents"]["r2"]["fiber"],2)
            self.assertEqual(IntradayStore(store).last_phase(rid).phase,"day_commit")
            self.assertTrue(any(x[1]=="purchase" and x[2]=="r2" for x in history))
            self.assertTrue(any(x[1]=="labor" and x[2]=="r2" and x[0]==2 for x in history))
            visible=[x[3] for x in history if x[0]==2 and x[1]=="request"]
            self.assertEqual({c["resident_id"] for c in visible},{"r1","r2","r3"})
            self.assertTrue(all(c["offers"][0]["seller"]=="r3" for c in visible))
            self.assertTrue(all("fish" not in skill for c in visible for skill in c["public"]["skills"].values()))
            self.assertEqual(runner.replay(rid)["verified_days"],2)
            from unittest.mock import patch
            from isleworks.agents.intraday import SCHEMAS
            from isleworks.storage import ArchiveError
            schema = dict(SCHEMAS["announcement"])
            schema["description"] = "changed"
            with patch.dict(SCHEMAS, {"announcement": schema}):
                with self.assertRaises(ArchiveError): runner.validate_model_identity(store.run(rid))
            self.assertEqual(runner.advance(rid,max_days=1)["status"],"paused")
            self.assertEqual(sum(e["kind"]=="loan_funding" for e in store.archive(rid)["events"]),1)

if __name__=="__main__":unittest.main()
