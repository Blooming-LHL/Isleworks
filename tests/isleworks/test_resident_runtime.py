import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from isleworks.domain import ScenarioConfig, Net
from isleworks.engine import init_world
from isleworks.engine.intraday import IntradayEngine
from isleworks.llm import ModelGateway
from isleworks.runner import Runner
from isleworks.runner.intraday import _phase_context, _forecast
from isleworks.storage import Store, ArchiveError
from isleworks.storage.intraday import IntradayStore
from isleworks.runtime_config import load_runtime_config, archived_runtime
from isleworks.agents.intraday import NOOP, validate
from isleworks.agents.resident_runtime import observe, reuse_candidate, reuse_metadata


class RuntimeConfigTests(unittest.TestCase):
    def test_defaults_validation_and_explicit_missing_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'config.toml'
            with patch('isleworks.runtime_config.DEFAULT_PATH',path):
                self.assertEqual(load_runtime_config()['source'],'built-in defaults')
            with self.assertRaises(ValueError):load_runtime_config(path)
            for text in ('[agent.decision_reuse]\nlabor_valid_days = true',
                         '[agent.decision_reuse]\nlabor_valid_days = 0',
                         '[agent.decision_reuse]\nlabor_valid_day = 2',
                         '[unknown]\nenabled = true', '[agent]\nbudget = 3',
                         '[agent.budget]\nmax_tokens = 0', '[agent]\ndecision_reuse = []'):
                path.write_text(text)
                with self.subTest(text=text),self.assertRaises(ValueError):load_runtime_config(path)
            path.write_text('[agent.decision_reuse]\nlabor_valid_days = 4')
            value=load_runtime_config(path)
            self.assertEqual(value['decision_reuse']['abstention_valid_days'],2)
            self.assertEqual(archived_runtime({'resident_runtime':value}),value)
            value['decision_reuse']['labor_valid_days']=9
            with self.assertRaises(ValueError):archived_runtime({'resident_runtime':value})


class ResidentRuntimeTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        mode_patch=patch('isleworks.runtime_config.DEFAULT_MODE','staged')
        path_patch=patch('isleworks.runtime_config.DEFAULT_PATH',Path('/nonexistent/isleworks-staged-test.toml'))
        mode_patch.start();path_patch.start()
        self.addCleanup(mode_patch.stop);self.addCleanup(path_patch.stop)
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=Store(self.root/'run.sqlite3')
        self.path=self.root/'config.toml';self.path.write_text('[agent.decision_reuse]\nlabor_valid_days=2')
        self.seen=[]

    def runner(self, *, authorize=True, labor=None, invalid_first=False):
        def requestor(system,user,**kwargs):
            # Injectable transport receives feedback after a newline on correction.
            context=json.JSONDecoder().raw_decode(user)[0];self.seen.append(context)
            choice=copy.deepcopy(NOOP[context['phase']]);choice['allow_reuse']=authorize
            if context['phase']=='labor':
                choice.update(labor=labor or ['fish']*4,goal='reserve',rationale='brief')
                if invalid_first and 'risk_feedback' not in context and user.count('Failed candidate:')==0:
                    choice['labor']=['bad']*4
            return {'usage':{'prompt_tokens':80,'completion_tokens':20,'prompt_cache_hit_tokens':32,'prompt_cache_miss_tokens':48},
                'choices':[{'finish_reason':'tool_calls','message':{'content':None,'tool_calls':[
                {'id':'fixture','type':'function','function':{'name':'submit_decision','arguments':json.dumps(choice)}}]}}]}
        gateway=ModelGateway('http://localhost:1','fixture',requestor=requestor,max_calls=150)
        return Runner(self.store,gateway,config_path=self.path)

    def test_reuse_expiry_resume_frozen_config_and_replay(self):
        runner=self.runner();run=runner.create(ScenarioConfig(days=3,residents=1),mode='llm',review_enabled=False)
        runner.advance(run,max_days=1)
        self.path.write_text('[agent.decision_reuse]\nenabled=false\nlabor_valid_days=1')
        resumed=self.runner();resumed.advance(run)
        stages=IntradayStore(self.store)
        d=[stages.decisions(run,day,'labor')[0] for day in (1,2,3)]
        self.assertEqual([r.status for r in d],['model','reused','model'])
        self.assertEqual(d[1].decision['details']['reuse']['origin_day'],1)
        self.assertEqual(d[1].decision['details']['reuse']['expires_day'],2)
        self.assertEqual(d[2].decision['details']['replan_reason'],'expired')
        self.assertEqual(resumed.replay(run)['verified_days'],3)
        self.assertEqual(resumed.metrics(run)['decision_counts']['reused'],1)
        usage=self.store.model_usage(run)['tokens']
        self.assertEqual(usage['decision_sources']['model_reused'],1)
        self.assertEqual(usage['total_tokens'],usage['calls']*100)
        self.assertNotIn('rationale',json.dumps(usage))

    def test_no_authorization_and_disabled_config_never_reuse(self):
        for authorize,enabled in ((False,True),(True,False)):
            self.path.write_text('[agent.decision_reuse]\nenabled='+str(enabled).lower())
            runner=self.runner(authorize=authorize)
            run=runner.create(ScenarioConfig(days=2,residents=1),mode='llm',review_enabled=False);runner.advance(run)
            self.assertEqual(IntradayStore(self.store).decisions(run,2,'labor')[0].status,'model')

    def test_low_token_budget_prevents_transport_and_falls_back(self):
        self.path.write_text('[agent.budget]\nmax_tokens=1')
        runner=self.runner();run=runner.create(ScenarioConfig(days=1,residents=1),mode='llm',review_enabled=False)
        runner.advance(run)
        self.assertFalse(self.seen)
        self.assertEqual(self.store.model_usage(run)['decision_calls'],0)
        self.assertEqual(IntradayStore(self.store).decisions(run,1,'labor')[0].status,'degraded')

    def test_risk_correction_and_invalid_output_share_stage_budget(self):
        self.path.write_text('[agent.budget]\nmax_stage_calls=2')
        runner=self.runner(invalid_first=True,labor=['rest']*4)
        run=runner.create(ScenarioConfig(days=1,residents=1,initial_fish_units=0),mode='llm',review_enabled=False)
        runner.advance(run)
        calls=[c for c in self.store.calls(run) if c.get('phase')=='labor']
        self.assertEqual(len(calls),2)
        decision=IntradayStore(self.store).decisions(run,1,'labor')[0]
        self.assertEqual(decision.status,'model')  # risky but physically valid choice survives
        self.assertFalse(decision.decision['details']['reconsidered'])
        self.assertEqual(decision.decision['details']['forecast']['shortage'],1000)

    def test_saved_reused_decision_survives_interrupt_without_calls(self):
        runner=self.runner();run=runner.create(ScenarioConfig(days=2,residents=1),mode='llm',review_enabled=False)
        runner.advance(run,max_days=1)
        original=IntradayStore.save_decision
        def interrupt(obj,run_id,day,phase,*args,**kwargs):
            result=original(obj,run_id,day,phase,*args,**kwargs)
            if day==2 and phase=='labor':raise KeyboardInterrupt()
            return result
        with patch.object(IntradayStore,'save_decision',interrupt),self.assertRaises(KeyboardInterrupt):runner.advance(run)
        n=len(self.store.calls(run));runner.advance(run)
        self.assertEqual(len(self.store.calls(run)),n)
        self.assertEqual(runner.replay(run)['verified_days'],2)

    def test_completed_call_recovers_without_resend(self):
        runner=self.runner();run=runner.create(ScenarioConfig(days=1,residents=1),mode='llm',review_enabled=False)
        original=IntradayStore.save_decision;fired=[]
        def interrupt(obj,run_id,day,phase,*args,**kwargs):
            if phase=='labor' and not fired:
                fired.append(True);raise KeyboardInterrupt()
            return original(obj,run_id,day,phase,*args,**kwargs)
        with patch.object(IntradayStore,'save_decision',interrupt),self.assertRaises(KeyboardInterrupt):runner.advance(run)
        n=len(self.store.calls(run));runner.advance(run)
        self.assertEqual(len(self.store.calls(run)),n)

    def context(self,phase='labor'):
        config=ScenarioConfig(days=6,residents=2)
        return _phase_context(IntradayEngine(init_world(config),config),'r1',phase,[])

    def previous(self,ctx,phase='labor',choice=None):
        from types import SimpleNamespace
        value=choice or {**NOOP['labor'],'labor':['fish']*4,'allow_reuse':True}
        config=load_runtime_config(self.path)['decision_reuse']
        return SimpleNamespace(status='model',decision={'choice':value,'details':{'reuse':reuse_metadata(value,ctx,phase,config)}})

    def test_capacity_net_project_debt_and_settlement_invalidate(self):
        config=load_runtime_config(self.path)['decision_reuse'];ctx=self.context();prev=self.previous(ctx)
        for change in ('capacity','net','project','debt','settlement','yield'):
            c=copy.deepcopy(ctx);c['day']=2
            if change=='capacity':c['private']['work_capacity']=3
            if change=='net':c['own_nets']=[{'id':'n','durability':50}]
            if change=='project':c['private']['craft_projects']=[{'id':'p','progress':1}]
            if change=='debt':c['private']['contracts']=[{'status':'active','due_day':2}]
            if change=='settlement':c['settlements']=[{'kind':'trade','actor':'r2','data':{'buyer':'r1'}}]
            if change=='yield':c['calculated_facts']['fish_per_block']=123
            with self.subTest(change=change):self.assertIsNone(reuse_candidate(prev,c,'labor',config)[0])
        c=copy.deepcopy(ctx);c['day']=2;c['self']['fish']+=800
        self.assertIsNotNone(reuse_candidate(prev,c,'labor',config)[0])

    def test_new_board_invalidates_abstention_but_not_labor(self):
        config=load_runtime_config(self.path)['decision_reuse'];ctx=self.context('request')
        old={**NOOP['request'],'allow_reuse':True};prev=self.previous(ctx,'request',old)
        c=copy.deepcopy(ctx);c['day']=2;c['offers']=[{'id':'new','seller':'r2'}]
        self.assertIsNone(reuse_candidate(prev,c,'request',config)[0])
        ctx=self.context('labor');prev=self.previous(ctx)
        c=copy.deepcopy(ctx);c['day']=2;c['offers']=[{'id':'new','seller':'r2'}]
        self.assertIsNotNone(reuse_candidate(prev,c,'labor',config)[0])

    def test_non_noop_transactions_never_reuse(self):
        c=self.context('request');choice={**NOOP['request'],'allow_reuse':True,'action':'request','principal':1000,'rate_bps':100}
        self.assertIsNone(reuse_metadata(choice,c,'request',load_runtime_config(self.path)['decision_reuse']))

    def test_self_loan_is_visible_but_rejected_preflight(self):
        c=self.context('response');c['requests']=[{'id':'own','borrower':'r1'}]
        self.assertEqual(observe(c)['requests'],c['requests'])
        with self.assertRaisesRegex(ValueError,'own loan'):validate('response',{'request_id':'own','allow_reuse':False},c)

    def test_observation_compact_complete_and_private(self):
        c=self.context('request');c['offers']=[{'id':str(i),'seller':'r2','good':'fiber'} for i in range(30)]
        view=observe(c)
        self.assertEqual(len(view['offers']),30)
        self.assertNotIn('rules',view['public']);self.assertNotIn('requests',view['public'])
        self.assertNotIn('config_hash',view);self.assertNotIn('stamina',view['self'])
        self.assertNotIn('fish',view['public']['skills']['r2'])
        self.assertLess(len(json.dumps(view)),len(json.dumps(c)))

    def test_forecast_has_no_side_effects_and_includes_net_breakage(self):
        config=ScenarioConfig(days=2,residents=1);state=init_world(config)
        state.nets['n']=Net('n','r1',1);engine=IntradayEngine(state,config)
        before=engine.state.state_hash
        value={'labor':['fish']*4}
        result=_forecast(engine,'r1',value)
        self.assertEqual(engine.state.state_hash,before)
        self.assertEqual(engine.state.nets['n'].durability,1)
        # 80% * 750 = 600, first net use 720, subsequent uses 600.
        self.assertEqual(result['food_after_consumption'],2520)

    def test_new_food_shortfall_replans_instead_of_reusing(self):
        runner=self.runner(labor=['rest']*4)
        run=runner.create(ScenarioConfig(days=2,residents=1),mode='llm',review_enabled=False)
        runner.advance(run)
        record=IntradayStore(self.store).decisions(run,2,'labor')[0]
        self.assertEqual(record.status,'model')
        self.assertEqual(record.decision['details']['replan_reason'],'shortage_risk')
        self.assertEqual(record.decision['details']['forecast']['shortage'],1000)
        self.assertTrue(record.decision['details']['reconsidered'])

    def test_forecast_never_exposes_counterparty_balance(self):
        from isleworks.domain import LoanContract
        config=ScenarioConfig(days=6,residents=2);state=init_world(config)
        # Lender can observe public debt terms, but not the borrower's cash.
        state.day=3
        state.contracts['c']=LoanContract('c','req','r1','r2',1000,0,0,1000,1,4)
        results=[]
        for cash in (0,9000):
            clone=state.clone();clone.residents['r2'].fish=cash
            engine=IntradayEngine(clone,config)
            results.append(_forecast(engine,'r1',{'labor':['fish']*4}))
        self.assertEqual(results[0],results[1])

    def test_old_protocol_cannot_silently_resume(self):
        runner=self.runner();run=runner.create(ScenarioConfig(days=1,residents=1),mode='llm',review_enabled=False)
        with self.store.connect() as db:
            row=db.execute('SELECT metadata FROM runs WHERE id=?',(run,)).fetchone()
            metadata=json.loads(row[0]);metadata.pop('resident_runtime')
            db.execute('UPDATE runs SET metadata=? WHERE id=?',(json.dumps(metadata),run))
        with self.assertRaises(ArchiveError):runner.advance(run)
        self.assertFalse(self.seen)

    def test_missing_usage_is_not_claimed_free(self):
        from isleworks.analysis.usage import summarize_usage
        value=summarize_usage([{'purpose':'decision','status':'pending'},
            {'purpose':'review','status':'completed','usage':{'prompt_tokens':7,'completion_tokens':3}}])
        self.assertEqual(value['missing_usage_calls'],1)
        self.assertEqual(value['uncertain_calls'],1)
        self.assertEqual(value['total_tokens'],10)


if __name__=='__main__':unittest.main()
