"""Persisted intraday orchestration for the current economic rules."""
from __future__ import annotations
import copy
import os
import time
from isleworks.agents import RuleStrategy, build_context
from isleworks.agents.intraday import choose, validate, NOOP
from isleworks.domain import DailyIntent, DayCommit, Plan, ScenarioConfig, WorldState, digest
from isleworks.engine import step_day, _check_resource_events
from isleworks.engine.intraday import IntradayEngine
from isleworks.llm import BudgetExceeded, ModelError
from isleworks.storage import ArchiveError
from isleworks.storage.intraday import IntradayStore, PHASES


def _phase_context(engine, rid, phase, recent):
    context = build_context(engine.config, engine.state, rid, recent_events=recent)
    context.update(phase=phase, offers=list(engine.offers.values()), demands=list(engine.demands.values()),
                   requests=list(engine.requests.values()),
                   settlements=[{"id":e.id,"day":e.day,"kind":e.kind,"actor":e.actor,
                                 "data":{k:v for k,v in e.data.items() if k!="deltas"}}
                                for e in engine.events if e.kind in ("loan_accept", "loan_funding", "loan_accept_failed", "loan_expired", "trade", "trade_failed")])
    me=engine.state.residents[rid]
    has_net=any(n.owner==rid and n.durability>0 for n in engine.state.nets.values())
    shock=50 if engine.config.shock_enabled and 15<=engine.day<=17 else 100
    num=me.fishing_yield*engine.config.fishing_abundance_percent*shock*(6 if has_net else 5)
    context["calculated_facts"]={"unit":"millifish", "fish_per_block":num//50000,
                                  "daily_food_needed":1000,"available_food":me.fish,
                                  "work_capacity":context["private"]["work_capacity"],
                                  "fiber_per_gather": me.fiber_yield,
                                  "net_fiber_cost": 4, "net_progress_needed": 4,
                                  "progress_per_craft": 2 if me.craft_blocks==2 else 1,
                                  "net_yield_multiplier": "1.2", "net_uses": 50,
                                  "full_food_stamina_recovery": 2000, "shortage_stamina_loss_per_unit": 4}
    return context


def _forecast(engine, rid, value):
    intent=DailyIntent(rid,engine.day,tuple(value["labor"]))
    result=step_day(engine.state,(intent,),engine.config,seed=engine.seed)
    consume=next(e for e in result.events if e.kind=="consume" and e.actor==rid)
    food = max(0, engine.state.residents[rid].fish +
               sum(e.data.get("deltas", {}).get(rid, {}).get("fish", 0) for e in result.events if e.kind in ("fish", "consume")))
    own_due = sum(c.due-c.paid for c in engine.state.contracts.values()
                  if c.borrower==rid and c.status=="active" and (c.due_day<=engine.day or consume.data["stamina"]==0))
    return {"food_after_consumption": food,
            "food_after_own_debt": max(0,food-own_due),
            "shortage":consume.data["shortage"], "stamina_after_consumption":consume.data["stamina"],
            "assumptions":"selected labor and own due obligations; excludes uncertain incoming repayments and future trades"}


def advance_intraday(runner, run_id, *, max_days=None, cancel=None, delay=0):
    store=runner.store;run=store.run(run_id)
    if run["status"] in ("completed","collapsed","error"):
        if run["status"]!="error":runner.finalize_reports(run_id)
        return run
    config=ScenarioConfig.from_dict(run["config"])
    if config.config_hash!=run["config_hash"]: raise ArchiveError("Archived config hash mismatch")
    if run["mode"]=="llm":runner.validate_model_identity(run)
    from isleworks.runtime_config import archived_runtime
    from isleworks.agents.resident_runtime import last_memory, reuse_candidate, reuse_metadata
    try:
        runtime = archived_runtime(run["metadata"])
    except ValueError as exc:
        raise ArchiveError(str(exc)) from exc
    reuse_config = runtime["decision_reuse"]
    daily_mode = runtime["decision_mode"]=="daily_base" and run["mode"]=="llm"
    stage_store=IntradayStore(store)
    _claim_or_recover(store,run_id); completed=0
    if run["mode"]=="llm":
        calls=[c for c in store.calls(run_id) if c.get("purpose")=="decision"]
        runner.gateway.attempts=len(calls)
        runner.gateway.max_calls=min(runner.gateway.max_calls,run["metadata"]["decision_call_limit"])
        runner.gateway.on_record=lambda r:store.save_call(run_id,r)
        if any(c.get("status")=="pending" or c.get("uncertain") or c.get("fatal") for c in calls):
            store.disable_model_channel(run_id,{"stage":"transport","code":"uncertain_call","message":"No automatic resend"})
        def gate():
            calls_now=store.calls(run_id)
            # A conservative character-based estimate is a guard, not a tokenizer or billing claim.
            reported=sum(value for c in calls_now if c.get("purpose")=="decision" for key in ("prompt_tokens","completion_tokens") if type(value:=(c.get("usage") or {}).get(key)) is int and value>=0)
            if reported + getattr(runner.gateway,"request_token_estimate",runner.gateway.input_chars+runner.gateway.output_tokens) > runtime["budget"]["max_tokens"]:
                raise BudgetExceeded("Resident token budget exhausted or remaining estimate insufficient")
            if store.run(run_id)["metadata"].get("channel_disabled"):
                raise ModelError("Model channel unavailable",error_detail={"code":"channel_disabled","stage":"transport","message":"No automatic resend"})
        runner.gateway.decision_gate=gate
    try:
        while True:
            day_record=store.day(run_id);start=WorldState.from_dict(day_record["state"])
            # A crash may occur after the day archive commits but before its
            # phase marker. Complete that idempotent marker before advancing.
            tail=stage_store.last_phase(run_id)
            if tail is not None and tail.phase=="labor" and tail.day==start.day:
                stage_store.save_phase(run_id,tail.day,"day_commit",tail.payload,
                                       before_hash=tail.before_hash,after_hash=tail.after_hash)
            if not any(r.active for r in start.residents.values()):store.set_status(run_id,"collapsed");break
            if start.day>=config.days:store.set_status(run_id,"completed");break
            if (max_days is not None and completed>=max_days) or (cancel is not None and cancel.is_set()):store.set_status(run_id,"paused");break
            day=start.day+1
            existing=stage_store.last_phase(run_id)
            if existing is not None and existing.day==day:
                engine=IntradayEngine.from_dict(existing.payload["engine"])
                if existing.before_hash != start.state_hash or existing.after_hash != engine.state.state_hash or engine.config.config_hash != config.config_hash:
                    raise ArchiveError("Intraday stage state hash mismatch")
            else: engine=IntradayEngine(start,config,run["seed"])
            recent=store.archive(run_id)["events"][-300:]
            for phase in PHASES:
                if stage_store.phase(run_id,day,phase) is not None:continue
                if phase in ("announcement","request","response","purchase","labor"):
                    saved={d.resident_id:d for d in stage_store.decisions(run_id,day,phase)}
                    choices={}
                    for rid in sorted(k for k,v in engine.state.residents.items() if v.active):
                        if run["mode"] == "llm":
                            base_gate = gate
                            def phase_gate(resident=rid, stage=phase, today=day):
                                base_gate()
                                n=sum(c.get("purpose")=="decision" and c.get("day")==today and c.get("phase")==stage and c.get("resident_id")==resident for c in store.calls(run_id))
                                if n>=runtime["budget"]["max_stage_calls"]: raise BudgetExceeded("Resident stage request budget exhausted")
                            runner.gateway.decision_gate=phase_gate
                        ctx=_phase_context(engine,rid,phase,recent)
                        ctx["decision_policy"] = dict(reuse_config)
                        if daily_mode:
                            from isleworks.agents.daily_decisions import action_facts
                            ctx["action_facts"] = action_facts(ctx)
                            ctx["decision_policy"] = {"mode":"daily_base","cross_day_reuse":False,"conditional_purchase":True}
                        previous = last_memory(stage_store,run_id,day,phase,rid)
                        if previous is not None and previous.status in ("model", "reused"):
                            old = previous.decision["choice"]
                            ctx["memory"] = {k:old[k] for k in ("goal","rationale","labor") if k in old}
                        h=digest(ctx)
                        if rid in saved:
                            record=saved[rid]
                            if record.context_hash!=h:raise ArchiveError("Intraday decision context mismatch")
                            choices[rid]=record.decision["choice"];continue
                        skipped=(phase=="request" and (not config.credit_enabled or day+3>config.days)) or (phase=="response" and not engine.requests) or (phase=="purchase" and not engine.offers)
                        value=copy.deepcopy(NOOP[phase]);status="skipped" if skipped else "rule"
                        info={}
                        if daily_mode:
                            value,status,info = _daily_phase(runner,stage_store,engine,run_id,rid,phase,ctx,runtime,gate,skipped)
                        elif not skipped and run["mode"]=="rules" and phase=="labor":
                            plan=RuleStrategy().plan(ctx); intent=plan.for_day(day)
                            value={"labor":list(intent.labor),"goal":plan.goal,"rationale":plan.rationale,"allow_reuse":False}
                        elif not skipped and run["mode"]=="rules":
                            from isleworks.agents.intraday_rules import choose_rule
                            value=validate(phase,{**choose_rule(phase,ctx),"allow_reuse":False},ctx)
                        elif not skipped and run["mode"]=="llm":
                            previous_calls=[c for c in store.calls(run_id) if c.get("purpose")=="decision" and c.get("context_hash")==h and c.get("resident_id")==rid and c.get("day")==day and c.get("phase")==phase]
                            try:
                                reused, reason = reuse_candidate(previous,ctx,phase,reuse_config)
                                info["replan_reason"] = reason
                                if reused is not None:
                                    try:
                                        validate(phase,reused,ctx)
                                        if phase == "labor" and _forecast(engine,rid,reused)["shortage"]:
                                            reused=None;info["replan_reason"]="shortage_risk"
                                    except (ValueError,KeyError,TypeError):
                                        reused=None;info["replan_reason"]="precondition_changed"
                                successes=[c for c in previous_calls if c.get("status")=="completed"]
                                if reused is not None:
                                    value=reused
                                elif successes:
                                    value=validate(phase,max(successes,key=lambda c:c.get("attempt",0))["response"],ctx)
                                elif previous_calls:
                                    raise ModelError("Interrupted decision; no automatic resend",error_detail=previous_calls[-1].get("error_detail") or {"code":"uncertain_call"})
                                else:
                                    value=choose(runner.gateway,phase,ctx,trace={"resident_id":rid,"day":day,"context_hash":h})
                                status="reused" if reused is not None else "model"
                                if phase=="labor":
                                    forecast=_forecast(engine,rid,value); info["forecast"]=forecast
                                    if forecast["shortage"] and status != "reused":
                                        correction={**ctx,"previous_choice":value,"risk_feedback":forecast}
                                        correction_hash=digest(correction)
                                        try:
                                            prior=[c for c in store.calls(run_id) if c.get("purpose")=="decision" and c.get("context_hash")==correction_hash and c.get("resident_id")==rid and c.get("day")==day and c.get("phase")==phase]
                                            complete=[c for c in prior if c.get("status")=="completed"]
                                            if complete:
                                                candidate=validate(phase,max(complete,key=lambda c:c.get("attempt",0))["response"],correction)
                                            elif prior:
                                                raise ModelError("Interrupted risk reassessment; no automatic resend")
                                            else:
                                                candidate=choose(runner.gateway,phase,correction,trace={"resident_id":rid,"day":day,"context_hash":correction_hash})
                                            value=candidate;info["reconsidered"]=True;info["forecast_after"]=_forecast(engine,rid,value)
                                        except (BudgetExceeded,ModelError,ValueError,KeyError,TypeError) as exc:
                                            info["reconsidered"]=False
                                            info["reconsider_failure"]={"reason":type(exc).__name__,"detail":getattr(exc,"error_detail",None)}
                                            if isinstance(exc,ModelError) and exc.fatal:
                                                store.disable_model_channel(run_id,{"code":"model_fatal","stage":"transport"})
                            except (BudgetExceeded,ModelError,ValueError,KeyError,TypeError) as exc:
                                if isinstance(exc,ModelError) and exc.fatal:store.disable_model_channel(run_id,{"code":"model_fatal","stage":"transport"})
                                status="degraded"; info["failure"]={"reason":type(exc).__name__,"detail":getattr(exc,"error_detail",None)}
                        source = info.get("source") or {"model":"model_new", "reused":"model_reused", "rule":"rule", "skipped":"skipped", "degraded":"fallback", "derived":"daily_base"}[status]
                        info["source"] = source
                        if not daily_mode and status in ("model", "reused"):
                            info["reuse"] = reuse_metadata(value,ctx,phase,reuse_config,previous if status=="reused" else None)
                        stored={"choice":value,"details":info};stage_store.save_decision(run_id,day,phase,rid,h,stored,status=status);choices[rid]=value
                    if phase=="announcement":engine.announce(choices)
                    elif phase=="request":engine.request_loans({rid:(v if v["action"]=="request" else None) for rid,v in choices.items()})
                    elif phase=="response":engine.publish_responses({rid:v["request_id"] for rid,v in choices.items()})
                    elif phase=="purchase":pass
                elif phase=="loan_settlement":
                    responses=stage_store.decisions(run_id,day,"response")
                    engine.settle_loans({d.resident_id:d.decision["choice"]["request_id"] for d in responses})
                elif phase=="trade_settlement":
                    purchases=stage_store.decisions(run_id,day,"purchase")
                    engine.settle_purchases({d.resident_id:d.decision["choice"]["buys"] for d in purchases})
                elif phase=="day_commit":
                    decisions=stage_store.decisions(run_id,day,"labor");plans={};intents=[]
                    for d in decisions:
                        v=d.decision["choice"];intent=DailyIntent(d.resident_id,day,tuple(v["labor"]));intents.append(intent)
                        plan=Plan(f"intraday-{day}-{d.resident_id}",d.resident_id,day,v["goal"],(intent,),v["rationale"],"intraday")
                        plans[d.resident_id]=plan
                        old=store.decision(run_id,day,d.resident_id,d.context_hash)
                        if old is None:store.save_decision(run_id,day,d.resident_id,d.context_hash,plan,status="degraded" if d.status=="degraded" else "reused" if d.status=="reused" else "ok",source="fallback_rest" if d.status=="degraded" else "reused_plan" if d.status=="reused" else "daily_base" if d.status=="derived" else "model" if d.status=="model" else "rule_baseline")
                    result=step_day(engine.state,tuple(intents),config,seed=run["seed"])
                    events=tuple(engine.events)+result.events
                    _check_resource_events(start,result.state,events)
                    commit=DayCommit(start.state_hash,result.state,events,result.intents)
                    store.commit(run_id,commit,plans)
                stage_store.save_phase(run_id,day,phase,{"engine":engine.to_dict()},before_hash=start.state_hash,after_hash=engine.state.state_hash)
            completed+=1
            if delay:time.sleep(min(delay,2))
    except KeyboardInterrupt:
        store.set_status(run_id,"paused","Interrupted; inspect any pending model requests");raise
    except Exception as exc:
        store.set_status(run_id,"error",type(exc).__name__);raise
    final=store.run(run_id)
    if final["status"] in ("completed","collapsed"):runner.finalize_reports(run_id)
    return final


def _claim_or_recover(store,run_id):
    """Claim exclusively; reclaim only a provably dead prior owner process."""
    import json
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT status,metadata FROM runs WHERE id=?",(run_id,)).fetchone()
        if row is None:raise ArchiveError("Unknown run")
        metadata=json.loads(row["metadata"])
        if row["status"]=="running":
            pid=metadata.get("intraday_owner_pid")
            if type(pid) is not int or pid<=0 or pid==os.getpid():raise ArchiveError("Run is already active or owner is unknown")
            try:os.kill(pid,0)
            except ProcessLookupError:pass
            except PermissionError:raise ArchiveError("Run owner may still be active") from None
            else:raise ArchiveError("Run owner is still active")
        elif row["status"] not in ("ready","paused"):
            raise ArchiveError("Run is terminal")
        metadata["intraday_owner_pid"]=os.getpid()
        db.execute("UPDATE runs SET status='running',error=NULL,metadata=? WHERE id=?",(json.dumps(metadata,sort_keys=True,separators=(',',':')),run_id))


def pause_orphaned(store,run_id):
    """Expose a dead owner's interrupted run as resumable; never steal live work."""
    import json
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT status,metadata FROM runs WHERE id=?",(run_id,)).fetchone()
        if row is None or row["status"]!="running":return False
        metadata=json.loads(row["metadata"]);pid=metadata.get("intraday_owner_pid")
        if type(pid) is not int or pid<=0 or pid==os.getpid():return False
        try:os.kill(pid,0)
        except ProcessLookupError:
            db.execute("UPDATE runs SET status='paused',error=? WHERE id=?",("Interrupted process; resume from saved stage",run_id));return True
        except PermissionError:return False
        return False


def replay_intraday(runner,run_id):
    """Recompute completed stages and verify each saved day without a model."""
    store=runner.store;archive=store.archive(run_id);run=archive["run"]
    config=ScenarioConfig.from_dict(run["config"]);stage_store=IntradayStore(store)
    from isleworks.engine import init_world
    state=init_world(config)
    if state.state_hash!=archive["days"][0]["state_hash"]:raise ArchiveError("Initial state mismatch")
    for saved in archive["days"][1:]:
        day=state.day+1;engine=IntradayEngine(state,config,run["seed"])
        phases=("announcement","request","response","loan_settlement","purchase","trade_settlement","labor")
        for phase in phases:
            records=stage_store.decisions(run_id,day,phase) if phase in ("announcement","request","response","purchase","labor") else []
            choices={r.resident_id:r.decision["choice"] for r in records}
            if phase=="announcement":engine.announce(choices)
            elif phase=="request":engine.request_loans({k:(v if v["action"]=="request" else None) for k,v in choices.items()})
            elif phase=="response":engine.publish_responses({k:v["request_id"] for k,v in choices.items()})
            elif phase=="loan_settlement":engine.settle_loans({r.resident_id:r.decision["choice"]["request_id"] for r in stage_store.decisions(run_id,day,"response")})
            elif phase=="trade_settlement":engine.settle_purchases({r.resident_id:r.decision["choice"]["buys"] for r in stage_store.decisions(run_id,day,"purchase")})
            record=stage_store.phase(run_id,day,phase)
            if record is None or digest(record.payload["engine"])!=digest(engine.to_dict()):raise ArchiveError(f"Intraday replay mismatch on day {day}, phase {phase}")
        intents=tuple(DailyIntent.from_dict(i) for i in saved["intents"])
        computed=step_day(engine.state,intents,config,seed=run["seed"])
        commit=DayCommit(state.state_hash,computed.state,tuple(engine.events)+computed.events,computed.intents)
        if digest(commit.to_dict())!=digest({k:saved[k] for k in ("before_hash","state","state_hash","events","intents")}):raise ArchiveError(f"Replay mismatch on day {day}")
        state=computed.state
    return {"run_id":run_id,"verified_days":state.day,"state_hash":state.state_hash,"model_calls":0}


def _ask_daily(runner,run_id,phase,context,runtime,root_gate):
    """Recover a completed request, or perform a bounded new model request."""
    from isleworks.agents.daily_decisions import choose_daily, validate_daily
    store=runner.store;day=context['day'];rid=context['resident_id'];h=digest(context)
    calls=[c for c in store.calls(run_id) if c.get('purpose')=='decision' and c.get('phase')==phase and
           c.get('resident_id')==rid and c.get('day')==day and c.get('context_hash')==h]
    complete=[c for c in calls if c.get('status')=='completed']
    if complete:return validate_daily(phase,max(complete,key=lambda c:c.get('attempt',0))['response'],context)
    if calls:raise ModelError('Interrupted daily decision; no automatic resend',error_detail=calls[-1].get('error_detail'))
    def gate():
        root_gate()
        n=sum(c.get('purpose')=='decision' and c.get('phase')==phase and c.get('day')==day and
              c.get('resident_id')==rid for c in store.calls(run_id))
        if n>=runtime['budget']['max_stage_calls']:raise BudgetExceeded('Resident stage request budget exhausted')
    runner.gateway.decision_gate=gate
    return choose_daily(runner.gateway,phase,context,trace={'day':day,'resident_id':rid,'context_hash':h})


def _daily_phase(runner,stages,engine,run_id,rid,phase,ctx,runtime,root_gate,skipped):
    """Compile today's authorizations into the existing economic phase records."""
    from isleworks.agents.daily_decisions import (default_base,labor_choice,fallback_reason,
        eligible_request,eligible_response,conditional_purchases)
    from isleworks.agents.resident_runtime import context_guard
    day=ctx['day']
    no=copy.deepcopy(NOOP[phase]);info={}
    def ask(current=ctx):
        return _ask_daily(runner,run_id,phase,current,runtime,root_gate)
    def fail(exc):
        if isinstance(exc,ModelError) and exc.fatal:
            runner.store.disable_model_channel(run_id,{'code':'model_fatal','stage':'transport'})
        return {'reason':type(exc).__name__,'detail':getattr(exc,'error_detail',None)}
    records=stages.decisions(run_id,day,'daily_base')
    base_record=next((d for d in records if d.resident_id==rid),None)
    if phase=='announcement':
        base_ctx={**ctx,'phase':'daily_base'};h=digest(base_ctx)
        if base_record is not None and base_record.context_hash!=h:raise ArchiveError('Daily base context mismatch')
        if base_record is None:
            base=default_base();status='model';details={'source':'model_new','labor_guard':context_guard(ctx,'labor')}
            try:base=_ask_daily(runner,run_id,'daily_base',base_ctx,runtime,root_gate)
            except (BudgetExceeded,ModelError,ValueError,KeyError,TypeError) as exc:
                status='degraded';details.update(source='fallback',failure=fail(exc))
            base_record=stages.save_decision(run_id,day,'daily_base',rid,h,{'choice':base,'details':details},status=status)
        source={'day':day,'resident_id':rid,'phase':'daily_base'}
        return {**base_record.decision['choice']['announcement'],'allow_reuse':False},'derived',{'source':'daily_base','source_decision':source}
    if base_record is None:raise ArchiveError('Missing daily base decision')
    base=base_record.decision['choice']
    if skipped:return no,'skipped',{'replan_reason':'empty_or_disabled_stage'}
    try:
        if phase=='request':
            needed,reason=eligible_request(ctx,base)
            info['replan_reason']=reason
            if not needed:return {**no,'conditional_buys':[]},'derived',{**info,'source':'authorized_noop'}
            return ask(),'model',info
        if phase=='response':
            if not eligible_response(ctx):return no,'skipped',{'replan_reason':'no_eligible_request'}
            return ask(),'model',{'replan_reason':'new_request'}
        if phase=='purchase':
            request=next((r for r in stages.decisions(run_id,day,'request') if r.resident_id==rid),None)
            request_value=request.decision['choice'] if request else {}
            if request_value.get('conditional_buys'):
                value,results=conditional_purchases(request_value,ctx)
                return value,'derived',{'source':'conditional_authorization','authorization_results':results,
                    'source_decision':{'day':day,'resident_id':rid,'phase':'request'}}
            valid=any(o.get('status')=='open' and o['seller']!=rid and o.get('remaining',0)>0 and o['price']<=ctx['self']['fish'] for o in ctx['offers'])
            if not valid:return no,'skipped',{'replan_reason':'no_affordable_offer'}
            return ask(),'model',{'replan_reason':'new_offer'}
        value=labor_choice(base)
        forecast=_forecast(engine,rid,value)
        reason=fallback_reason(base_record,ctx,forecast)
        if reason is None:
            try:validate('labor',value,ctx)
            except (ValueError,KeyError,TypeError):reason='precondition_changed'
        if reason is None:
            validate('labor',value,ctx)
            return value,'derived',{'source':'daily_base','forecast':forecast,'replan_reason':'fallback_valid',
                'source_decision':{'day':day,'resident_id':rid,'phase':'daily_base'}}
        info['replan_reason']=reason
        current=ctx
        if reason=='shortage_risk':current={**ctx,'previous_choice':value,'risk_feedback':forecast}
        value=ask(current)
        info['forecast']=_forecast(engine,rid,value)
        if info['forecast']['shortage'] and 'risk_feedback' not in current:
            try:
                value=ask({**ctx,'previous_choice':value,'risk_feedback':info['forecast']})
                info.update(reconsidered=True,forecast_after=_forecast(engine,rid,value))
            except (BudgetExceeded,ModelError,ValueError,KeyError,TypeError) as exc:
                info.update(reconsidered=False,reconsider_failure=fail(exc))
        return value,'model',info
    except (BudgetExceeded,ModelError,ValueError,KeyError,TypeError) as exc:
        return no,'degraded',{**info,'failure':fail(exc)}
