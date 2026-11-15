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
                                  "work_capacity":context["private"]["work_capacity"]}
    return context


def _forecast(engine, rid, value):
    intent=DailyIntent(rid,engine.day,tuple(value["labor"]))
    result=step_day(engine.state,(intent,),engine.config,seed=engine.seed)
    consume=next(e for e in result.events if e.kind=="consume" and e.actor==rid)
    before=engine.state.residents[rid].fish
    fish=before+sum(e.data.get("deltas",{}).get(rid,{}).get("fish",0) for e in result.events if e.kind in ("fish","consume") and e.actor==rid)
    return {"food_after_consumption":fish,"shortage":consume.data["shortage"],
            "stamina_after_consumption":consume.data["stamina"],"assumptions":"current holdings and selected labor; no future trades"}


def advance_intraday(runner, run_id, *, max_days=None, cancel=None, delay=0):
    store=runner.store;run=store.run(run_id)
    if run["status"] in ("completed","collapsed","error"):
        if run["status"]!="error":runner.finalize_reports(run_id)
        return run
    config=ScenarioConfig.from_dict(run["config"])
    if config.config_hash!=run["config_hash"]: raise ArchiveError("Archived config hash mismatch")
    if run["mode"]=="llm":runner.validate_model_identity(run)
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
                        ctx=_phase_context(engine,rid,phase,recent); h=digest(ctx)
                        if rid in saved:
                            record=saved[rid]
                            if record.context_hash!=h:raise ArchiveError("Intraday decision context mismatch")
                            choices[rid]=record.decision["choice"];continue
                        skipped=(phase=="request" and (not config.credit_enabled or day+3>config.days)) or (phase=="response" and not engine.requests) or (phase=="purchase" and not engine.offers)
                        value=copy.deepcopy(NOOP[phase]);status="skipped" if skipped else "rule"
                        info={}
                        if not skipped and run["mode"]=="rules" and phase=="labor":
                            plan=RuleStrategy().plan(ctx); intent=plan.for_day(day)
                            value={"labor":list(intent.labor),"goal":plan.goal,"rationale":plan.rationale,"expected_food_after_consumption":0}
                            value["expected_food_after_consumption"]=_forecast(engine,rid,value)["food_after_consumption"]
                        elif not skipped and run["mode"]=="rules":
                            from isleworks.agents.intraday_rules import choose_rule
                            value=validate(phase,choose_rule(phase,ctx),ctx)
                        elif not skipped and run["mode"]=="llm":
                            previous=[c for c in store.calls(run_id) if c.get("purpose")=="decision" and c.get("context_hash")==h and c.get("resident_id")==rid and c.get("day")==day and c.get("phase")==phase]
                            try:
                                successes=[c for c in previous if c.get("status")=="completed"]
                                if successes:
                                    value=validate(phase,max(successes,key=lambda c:c.get("attempt",0))["response"],ctx)
                                elif previous:
                                    raise ModelError("Interrupted decision; no automatic resend",error_detail=previous[-1].get("error_detail") or {"code":"uncertain_call"})
                                else:
                                    value=choose(runner.gateway,phase,ctx,trace={"resident_id":rid,"day":day,"context_hash":h})
                                status="model"
                                if phase=="labor":
                                    forecast=_forecast(engine,rid,value); info["forecast"]=forecast
                                    mismatch=forecast["food_after_consumption"]!=value["expected_food_after_consumption"]
                                    if mismatch or forecast["shortage"]:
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
                        if old is None:store.save_decision(run_id,day,d.resident_id,d.context_hash,plan,status="degraded" if d.status=="degraded" else "ok",source="fallback_rest" if d.status=="degraded" else "model" if d.status=="model" else "rule_baseline")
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
