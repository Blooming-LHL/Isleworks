import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from isleworks.domain import ScenarioConfig,digest
from isleworks.llm import ModelGateway
from isleworks.runner import Runner
from isleworks.storage import Store,ArchiveError
from isleworks.storage.intraday import IntradayStore,PHASES
from isleworks.agents.intraday import NOOP
from isleworks.agents.daily_decisions import default_base,conditional_purchases,validate_daily


class DailyBaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=Store(self.root/'db.sqlite3');self.seen=[]
        self.config=self.root/'config.toml'
        self.config.write_text('[agent]\ndecision_mode="daily_base"\n')

    def runner(self,policy=None,max_calls=200):
        def requestor(system,user,**kwargs):
            c=json.JSONDecoder().raw_decode(user)[0];self.seen.append(c)
            if c['phase']=='daily_base':
                value=default_base();value['fallback_labor'].update(labor=['fish']*4,use_if_unchanged=True,goal='reserve',rationale='fish')
                value['market_attention']['borrowing']='on_new_market_or_food_risk'
            else:
                value=copy.deepcopy(NOOP[c['phase']])
                if c['phase']=='request' and 'conditional_buys' in system:value['conditional_buys']=[]
                if c['phase']=='labor':value.update(labor=['fish']*4,goal='reserve',rationale='fish')
            if policy:value=policy(c,value)
            return {'usage':{'prompt_tokens':100,'completion_tokens':20},'choices':[{'finish_reason':'tool_calls','message':{'content':None,
                'tool_calls':[{'id':'fixture','type':'function','function':{'name':'submit_decision','arguments':json.dumps(value)}}]}}]}
        return Runner(self.store,ModelGateway('http://localhost:1','fixture',requestor=requestor,max_calls=max_calls),config_path=self.config)

    def test_quiet_day_one_call_per_resident_and_no_duplicate_costs(self):
        runner=self.runner();run=runner.create(ScenarioConfig(days=5,residents=6,fishing_abundance_percent=60),mode='llm',review_enabled=False)
        runner.advance(run)
        self.assertEqual(len(self.seen),30)
        self.assertTrue(all(c['phase']=='daily_base' for c in self.seen))
        usage=self.store.model_usage(run);self.assertEqual(usage['tokens']['total_tokens'],3600)
        detail=self.store.decision_token_usage(run,limit=100)
        self.assertEqual(detail['summary']['known_total_tokens'],3600)
        self.assertTrue(any(r['source_decision'] and r['phase']=='labor' and r['call_count']==0 for r in detail['rows']))
        self.assertEqual(runner.replay(run)['verified_days'],5)
        self.assertEqual(runner.metrics(run)['metrics']['shortage'],0)
        self.assertTrue(all('action_facts' in c for c in self.seen))

    def test_staged_comparison_without_cross_day_reuse_uses_72_calls(self):
        self.config.write_text('[agent]\ndecision_mode="staged"\n[agent.decision_reuse]\nenabled=false\n')
        runner=self.runner();run=runner.create(ScenarioConfig(days=5,residents=6,fishing_abundance_percent=60),mode='llm',review_enabled=False)
        runner.advance(run)
        self.assertEqual(len(self.seen),72)
        self.assertEqual(self.store.model_usage(run)['decision_calls'],72)
        self.assertEqual(runner.replay(run)['verified_days'],5)

    def test_explicit_borrowing_attention_preserves_consumption_finance(self):
        def policy(c,v):
            if c['phase']=='daily_base':v['market_attention']['borrowing']='always'
            return v
        runner=self.runner(policy);run=runner.create(ScenarioConfig(days=5,residents=1),mode='llm',review_enabled=False)
        runner.advance(run,max_days=1)
        self.assertEqual([c['phase'] for c in self.seen],['daily_base','request'])

    def trade_policy(self,fund=True):
        def policy(c,v):
            day,rid,phase=c['day'],c['resident_id'],c['phase']
            if phase=='daily_base' and day==1:
                if rid=='r3':v['fallback_labor']['labor']=['gather']*4
                if rid=='r2':v['fallback_labor']['labor']=['rest']*4
            if phase=='daily_base' and day==2 and rid=='r3':
                v['announcement']['sells']=[{'good':'fiber','quantity':2,'price':500,'net_ids':[]}]
            if phase=='request' and day==2 and rid=='r2':
                v.update(action='request',principal=1000,rate_bps=500,purpose='fiber',conditional_buys=[
                    {'offer_id':c['offers'][0]['id'],'quantity':2,'max_price':500,'requires_own_loan_funding':True}])
            if phase=='response' and day==2 and rid=='r1' and fund:v['request_id']=c['requests'][0]['id']
            return v
        return policy

    def test_borrow_then_conditional_purchase_then_replan_actual_assets(self):
        runner=self.runner(self.trade_policy());run=runner.create(ScenarioConfig(days=5,residents=3),mode='llm',review_enabled=False)
        runner.advance(run,max_days=2)
        events=self.store.archive(run)['events']
        self.assertEqual(sum(e['kind']=='loan_funding' for e in events),1)
        self.assertEqual(sum(e['kind']=='trade' for e in events),1)
        self.assertFalse(any(c['day']==2 and c['resident_id']=='r2' and c['phase']=='purchase' for c in self.seen))
        labor=next(c for c in self.seen if c['day']==2 and c['resident_id']=='r2' and c['phase']=='labor')
        self.assertEqual(labor['self']['fish'],0);self.assertEqual(labor['self']['fiber'],2)
        record=next(r for r in IntradayStore(self.store).decisions(run,2,'purchase') if r.resident_id=='r2')
        self.assertEqual(record.decision['details']['authorization_results'][0]['result'],'submitted')
        self.assertEqual(runner.replay(run)['verified_days'],2)
        # Every base sees the same pre-announcement board; only request sees today's full announcements.
        self.assertTrue(all(not c['offers'] for c in self.seen if c['phase']=='daily_base'))

    def test_unfunded_authorization_does_not_spend_or_fall_back_to_new_purchase(self):
        runner=self.runner(self.trade_policy(fund=False));run=runner.create(ScenarioConfig(days=5,residents=3),mode='llm',review_enabled=False)
        runner.advance(run,max_days=2)
        events=self.store.archive(run)['events']
        self.assertFalse(any(e['kind']=='trade' for e in events))
        record=next(r for r in IntradayStore(self.store).decisions(run,2,'purchase') if r.resident_id=='r2')
        self.assertEqual(record.decision['details']['authorization_results'][0]['result'],'loan_not_funded')
        self.assertEqual(record.decision['choice']['buys'],[])

    def test_conditional_preflight_limits_and_no_state_mutation(self):
        c={'resident_id':'r1','self':{'fish':1000},'requests':[], 'offers':[{'id':'x','seller':'r2','price':500,'remaining':2,'status':'open'}]}
        item={'offer_id':'x','quantity':2,'max_price':500,'requires_own_loan_funding':False}
        before=copy.deepcopy(c)
        value,results=conditional_purchases({'conditional_buys':[item,item]},c)
        self.assertEqual(len(value['buys']),1);self.assertEqual(results[1]['result'],'duplicate_authorization');self.assertEqual(c,before)
        for key,val,reason in [('max_price',400,'price_limit'),('quantity',3,'insufficient_supply'),('requires_own_loan_funding',True,'loan_not_funded')]:
            with self.subTest(key=key):
                _,r=conditional_purchases({'conditional_buys':[{**item,key:val}]},c);self.assertEqual(r[0]['result'],reason)
        low=copy.deepcopy(c);low['self']['fish']=0
        self.assertEqual(conditional_purchases({'conditional_buys':[item]},low)[1][0]['result'],'insufficient_funds')

    def test_base_recovery_before_and_after_decision_save_no_resend(self):
        original=IntradayStore.save_decision
        for after in (False,True):
            with self.subTest(after=after):
                runner=self.runner();run=runner.create(ScenarioConfig(days=1,residents=1),mode='llm',review_enabled=False);fired=[]
                def crash(obj,run_id,day,phase,*args,**kwargs):
                    if phase=='daily_base' and not fired:
                        fired.append(True)
                        if after:original(obj,run_id,day,phase,*args,**kwargs)
                        raise KeyboardInterrupt()
                    return original(obj,run_id,day,phase,*args,**kwargs)
                with patch.object(IntradayStore,'save_decision',crash),self.assertRaises(KeyboardInterrupt):runner.advance(run)
                n=len(self.store.calls(run));runner.advance(run)
                self.assertEqual(len(self.store.calls(run)),n);self.assertEqual(runner.replay(run)['verified_days'],1)

    def test_each_economic_phase_recovery_replays_without_duplicate_trade(self):
        original=IntradayStore.save_phase
        for phase in ('loan_settlement','trade_settlement','labor','day_commit'):
            with self.subTest(phase=phase):
                runner=self.runner(self.trade_policy());run=runner.create(ScenarioConfig(days=5,residents=3),mode='llm',review_enabled=False);fired=[]
                def crash(obj,run_id,day,name,*args,**kwargs):
                    r=original(obj,run_id,day,name,*args,**kwargs)
                    if day==2 and name==phase and not fired:fired.append(True);raise KeyboardInterrupt()
                    return r
                with patch.object(IntradayStore,'save_phase',crash),self.assertRaises(KeyboardInterrupt):runner.advance(run,max_days=2)
                runner.advance(run,max_days=1)
                events=self.store.archive(run)['events']
                self.assertEqual(sum(e['kind']=='loan_funding' for e in events),1)
                self.assertEqual(sum(e['kind']=='trade' for e in events),1)
                runner.replay(run)

    def test_invalid_combined_base_never_partially_publishes_and_budget_is_shared(self):
        self.config.write_text('[agent]\ndecision_mode="daily_base"\n[agent.budget]\nmax_stage_calls=2\n')
        def invalid(c,v):
            if c['phase']=='daily_base':v['fallback_labor']['labor']=['bad']*4
            return v
        runner=self.runner(invalid,max_calls=2);run=runner.create(ScenarioConfig(days=1,residents=1),mode='llm',review_enabled=False);runner.advance(run)
        self.assertEqual(len(self.seen),2)
        record=IntradayStore(self.store).decisions(run,1,'daily_base')[0];self.assertEqual(record.status,'degraded')
        self.assertFalse(any(e['kind']=='market_offer' for e in self.store.archive(run)['events']))
        self.assertEqual(runner.metrics(run)['decision_sources']['fallback_resident_days'],1)

    def test_use_if_unchanged_false_forces_labor_review(self):
        def policy(c,v):
            if c['phase']=='daily_base':v['fallback_labor']['use_if_unchanged']=False
            return v
        runner=self.runner(policy);run=runner.create(ScenarioConfig(days=1,residents=1),mode='llm',review_enabled=False);runner.advance(run)
        self.assertEqual([c['phase'] for c in self.seen],['daily_base','labor'])

    def test_conditional_contract_rejects_fabricated_funding_and_self_purchase(self):
        from isleworks.engine import init_world
        from isleworks.engine.intraday import IntradayEngine
        from isleworks.runner.intraday import _phase_context
        config=ScenarioConfig(days=5,residents=2)
        ctx=_phase_context(IntradayEngine(init_world(config),config),'r1','request',[])
        ctx['offers']=[{'id':'own','seller':'r1','price':100,'quantity':1,'remaining':1,'status':'open'}]
        value={**NOOP['request'],'conditional_buys':[{'offer_id':'own','quantity':1,'max_price':100,'requires_own_loan_funding':True}]}
        with self.assertRaisesRegex(ValueError,'current loan'):validate_daily('request',value,ctx)
        value['conditional_buys'][0]['requires_own_loan_funding']=False
        with self.assertRaisesRegex(ValueError,'own offer'):validate_daily('request',value,ctx)

    def test_positive_model_order_is_not_silently_reused_as_base_action(self):
        # The default base has no cross-day transaction authority, regardless of staged reuse configuration.
        runner=self.runner();run=runner.create(ScenarioConfig(days=2,residents=1),mode='llm',review_enabled=False)
        runner.advance(run)
        rows=IntradayStore(self.store).decisions(run,2,'daily_base')
        self.assertEqual(rows[0].status,'model')
        self.assertEqual(len([c for c in self.seen if c['phase']=='daily_base']),2)

    def test_protocol_frozen_config_and_old_version_resume_rejected(self):
        runner=self.runner();run=runner.create(ScenarioConfig(days=2,residents=1),mode='llm',review_enabled=False);runner.advance(run,max_days=1)
        self.config.write_text('[agent]\ndecision_mode="staged"')
        runner.advance(run);self.assertEqual(len(self.seen),2)
        old=runner.create(ScenarioConfig(days=1,residents=1),mode='llm',review_enabled=False)
        with self.store.connect() as db:
            m=json.loads(db.execute('select metadata from runs where id=?',(old,)).fetchone()[0]);m['resident_runtime']['version']='resident-runtime-v1'
            db.execute('update runs set metadata=? where id=?',(json.dumps(m),old))
        with self.assertRaises(ArchiveError):runner.advance(old)


if __name__=='__main__':unittest.main()
