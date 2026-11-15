"""Deterministic, clone-before-commit Isleworks world engine."""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from isleworks.domain import (DailyIntent, DayCommit, Event, Net, Resident,
                              ScenarioConfig, WorldState, digest, NET_FIBER_COST,
                              LATEST_RULES_VERSION, V02_NET_DURABILITY, CraftProject,
                              LoanContract)
from isleworks.market import match_orders
from isleworks.engine.ledger import apply_trade, change_inventory
from isleworks.credit import build_request
import hashlib


def init_world(config: ScenarioConfig) -> WorldState:
    config = _config(config)
    specialties = ("fisher", "fisher", "forager", "forager", "crafter", "crafter")
    residents = {f"r{i+1}": Resident(f"r{i+1}", f"Resident {i+1}", specialties[i % 6], config.initial_fish_units)
                 for i in range(config.residents)}
    state = WorldState(residents=residents, rules_version=config.rules_version)
    state.validate()
    return state


def step_day(state: WorldState, intents: Iterable[DailyIntent], config: ScenarioConfig,
             seed: int = 42) -> DayCommit:
    config = _config(config)
    if config.rules_version == "0.1.0":
        raise ValueError("0.1.0 仅支持历史归档只读查看，不支持执行")
    if state.rules_version != config.rules_version:
        raise ValueError("state/config rules version mismatch")
    return _step_day_v02(state, intents, config, seed)


def _config(config: ScenarioConfig) -> ScenarioConfig:
    if not isinstance(config, ScenarioConfig): raise TypeError("config must be ScenarioConfig")
    return config


def _validate_intents(state: WorldState, intents: tuple[DailyIntent, ...]) -> None:
    owners = set(state.residents)
    seen: set[str] = set()
    order_ids: set[str] = set()
    for intent in intents:
        if intent.resident_id not in owners: raise ValueError("Unknown intent resident")
        if intent.day != state.day + 1: raise ValueError("Intent day mismatch")
        if intent.resident_id in seen: raise ValueError("Duplicate resident intent")
        seen.add(intent.resident_id)
        for order in intent.orders:
            if order.id in order_ids: raise ValueError("Duplicate order id")
            order_ids.add(order.id)



def _check_resource_events(before: WorldState, after: WorldState, events: list[Event]) -> None:
    totals: dict[str, dict[str, int]] = defaultdict(lambda: {"fish": 0, "fiber": 0})
    for event in events:
        for rid, delta in event.data.get("deltas", {}).items():
            totals[rid]["fish"] += delta.get("fish", 0)
            totals[rid]["fiber"] += delta.get("fiber", 0)
    for rid, resident in after.residents.items():
        old = before.residents[rid]
        if resident.fish - old.fish != totals[rid]["fish"] or resident.fiber - old.fiber != totals[rid]["fiber"]:
            raise ValueError("resource event ledger mismatch")


def _step_day_v02(state: WorldState, intents: Iterable[DailyIntent], config: ScenarioConfig, seed: int) -> DayCommit:
    before = state.state_hash; work = state.clone(); work.validate(); day = work.day + 1
    if day > config.days: raise ValueError("world has reached configured day limit")
    supplied = tuple(intents); _validate_intents(work, supplied)
    by_owner = {i.resident_id: i for i in supplied}
    intents = tuple(by_owner.get(rid, DailyIntent(rid, day)) for rid in sorted(work.residents))
    events: list[Event] = []
    def emit(kind, actor, data):
        work.event_seq += 1; events.append(Event(f"e{work.event_seq}", day, kind, actor, data))
    # Preserve the v0.1 day-start market phase under the new rules.
    trades, rejected = match_orders(work, intents, day, seed)
    order_owners = {o.id: i.resident_id for i in intents for o in i.orders}
    for oid in rejected:
        emit("invalid_action", order_owners.get(oid), {"order_id": oid, "reason":"reservation_or_ownership", "deltas":{order_owners.get(oid):{"fish":0,"fiber":0}} if order_owners.get(oid) else {}})
    for trade in trades:
        apply_trade(work, trade)
        deltas = {trade.buyer:{"fish":-trade.quantity*trade.price}, trade.seller:{"fish":trade.quantity*trade.price}}
        if trade.good == "fiber": deltas[trade.buyer]["fiber"] = trade.quantity; deltas[trade.seller]["fiber"] = -trade.quantity
        emit("trade", trade.buyer, {"good":trade.good,"quantity":trade.quantity,"price":trade.price,"seller":trade.seller,"deltas":deltas})
    day_start_participants = {rid for c in work.contracts.values() if c.status == "active" for rid in (c.lender, c.borrower)}
    for request in sorted(work.loan_requests.values(), key=lambda r: r.id):
        if request.status == "open" and request.expires_day < day:
            request.status = "expired"
            emit("loan_expired", request.borrower, {"request_id": request.id})
    # Requests are published for the following day, and only one request per actor.
    for intent in intents:
        ci = intent.credit
        if ci is None: continue
        if ci.action == "request":
            if not config.credit_enabled:
                emit("invalid_action", intent.resident_id, {"action":"request","reason":"credit_disabled","deltas":{intent.resident_id:{"fish":0,"fiber":0}}}); continue
            if intent.resident_id in day_start_participants:
                emit("invalid_action", intent.resident_id, {"action":"request","reason":"active_contract","deltas":{}})
                continue
            req = build_request(intent.resident_id, day, ci)
            if day + 4 > config.days or not work.residents[intent.resident_id].active:
                emit("invalid_action", intent.resident_id, {"action":"request","reason":"invalid_horizon_or_inactive","deltas":{intent.resident_id:{"fish":0,"fiber":0}}}); continue
            if any(q.borrower == intent.resident_id and q.status == "open" for q in work.loan_requests.values()):
                emit("invalid_action", intent.resident_id, {"action":"request","reason":"outstanding_request","deltas":{intent.resident_id:{"fish":0,"fiber":0}}}); continue
            work.loan_requests[req.id] = req
            emit("loan_request", intent.resident_id, {"request_id": req.id, "principal": req.principal, "rate_bps": req.rate_bps, "interest": req.interest, "due": req.due})
        elif ci.action == "withdraw":
            req = work.loan_requests.get(ci.request_id)
            if req and req.borrower == intent.resident_id and req.request_day == day - 1 and req.status == "open":
                req.status = "withdrawn"; emit("loan_withdraw", intent.resident_id, {"request_id": req.id})
    # Existing contracts settle after production/consumption below.
    for intent in intents:
        r = work.residents[intent.resident_id]
        if not r.active: continue
        cap = 4 if r.stamina >= 5000 else (3 if r.stamina > 0 else 0)
        used = 0; idx = 0
        while idx < 4:
            action = intent.labor[idx]
            if action == "rest": emit("rest", r.id, {"deltas": {r.id: {"fish":0,"fiber":0}}}); idx += 1; continue
            if used >= cap:
                emit("labor_not_executed", r.id, {"action": action, "reason":"stamina_workcap", "deltas": {r.id:{"fish":0,"fiber":0}}}); idx += 1; continue
            if action == "fish":
                net = next((n for n in sorted(work.nets.values(), key=lambda n:n.id) if n.owner == r.id and n.durability > 0), None)
                shock = 50 if config.shock_enabled and 15 <= day <= 17 else 100
                numerator = r.fishing_yield * config.fishing_abundance_percent * shock
                if net:
                    numerator *= 6
                    if numerator % 5: raise ValueError("fishing yield is not exactly representable in millifish")
                    numerator //= 5; net.durability -= 1
                    emit("net_wear", r.id, {"net_id":net.id,"durability":net.durability,"deltas":{r.id:{"fish":0,"fiber":0}}})
                    if net.durability == 0: emit("net_broken", r.id, {"net_id":net.id,"deltas":{r.id:{"fish":0,"fiber":0}}})
                amount = numerator // 10000; change_inventory(work, r.id, fish=amount)
                emit("fish", r.id, {"deltas": {r.id:{"fish":amount,"fiber":0}}}); used += 1
            elif action == "gather":
                amount = r.fiber_yield; change_inventory(work, r.id, fiber=amount)
                emit("gather", r.id, {"deltas": {r.id:{"fish":0,"fiber":amount}}}); used += 1
            elif action == "craft":
                if not config.nets_enabled:
                    emit("invalid_action", r.id, {"action":"craft","reason":"craft_disabled","deltas":{r.id:{"fish":0,"fiber":0}}}); idx += 1; continue
                project = next((p for p in work.craft_projects.values() if p.owner == r.id), None)
                if project is None:
                    if r.fiber < NET_FIBER_COST:
                        emit("invalid_action", r.id, {"action":"craft","reason":"needs_four_fiber","deltas":{r.id:{"fish":0,"fiber":0}}}); idx += 1; continue
                    change_inventory(work, r.id, fiber=-NET_FIBER_COST)
                    pid = f"craft-{r.id}-{day}-{idx}"; project = CraftProject(pid, r.id, 0, NET_FIBER_COST); work.craft_projects[r.id] = project
                    emit("craft_started", r.id, {"project_id":pid,"deltas":{r.id:{"fish":0,"fiber":-NET_FIBER_COST}}})
                gain = 2 if r.specialty == "crafter" else 1; project.progress += gain; used += 1
                emit("craft_block", r.id, {"project_id":project.id,"progress":project.progress,"gain":gain,"blocks":1,"deltas":{r.id:{"fish":0,"fiber":0}}})
                if project.progress >= 4:
                    nid = f"net-{r.id}-{day}-{idx}"; work.nets[nid] = Net(nid, r.id, V02_NET_DURABILITY); del work.craft_projects[r.id]
                    emit("net_completed", r.id, {"net_id":nid,"deltas":{r.id:{"fish":0,"fiber":0}}})
            idx += 1
    # Consumption and stamina update; no forecast blocks labor.
    for rid in sorted(work.residents):
        r = work.residents[rid]
        if not r.active: continue
        consumed = min(r.fish, 1000); change_inventory(work, rid, fish=-consumed); shortage = 1000-consumed
        stamina_before = r.stamina
        r.stamina = min(10000, r.stamina + 2000) if shortage == 0 else max(0, r.stamina - 4*shortage)
        emit("consume", rid, {"amount":consumed,"shortage":shortage,"stamina_before":stamina_before,"stamina":r.stamina,"deltas":{rid:{"fish":-consumed,"fiber":0}}})
        if r.stamina == 0:
            r.active = False; emit("exit", rid, {"reason":"stamina","deltas":{rid:{"fish":0,"fiber":0}}})
    # Repayment before new funding. Borrower exit settles and lender exit freezes
    # funds naturally by leaving the contract outstanding.
    from isleworks.engine.ledger import issue_loan, apply_loan_settlements
    snapshot = {rid: r.fish for rid, r in work.residents.items()}
    plans = []
    for c in sorted(work.contracts.values(), key=lambda c:c.id):
        if c.status == "active" and (day >= c.due_day or not work.residents[c.borrower].active):
            amount = min(snapshot[c.borrower], c.due - c.paid)
            principal_paid = min(amount, c.principal - c.recovered_principal); interest_paid = amount - principal_paid
            plans.append((c, principal_paid, interest_paid))
    apply_loan_settlements(work, plans)
    closed_today = set()
    for c, p, i in plans:
        total = p + i
        closed_today.update((c.borrower, c.lender))
        emit("loan_repayment", c.borrower, {"contract_id":c.id,"lender":c.lender,"principal":p,"interest":i,"status":c.status,"unpaid_principal":c.unpaid_principal,"unpaid_interest":c.unpaid_interest,"deltas":{c.borrower:{"fish":-total},c.lender:{"fish":total}}})
    # Deterministic seeded contention; withdrawn/expired requests never fund.
    for req in work.loan_requests.values():
        if req.status == "open" and req.expires_day < day:
            req.status = "expired"
    accepts = [(i.resident_id, i.credit.request_id) for i in intents if config.credit_enabled and i.credit and i.credit.action == "accept" and i.credit.request_id]
    for rid, reqid in sorted(accepts, key=lambda x: hashlib.sha256(f"{seed}:{day}:{x[0]}:{x[1]}".encode()).hexdigest()):
        req = work.loan_requests.get(reqid)
        reason = None
        if req is None or req.status != "open":
            reason = "request_unavailable"
        elif req.request_day != day - 1 or req.expires_day < day:
            reason = "request_expired_or_not_yet_visible"
        elif day + 3 > config.days:
            reason = "maturity_after_horizon"
        elif rid == req.borrower:
            reason = "self_loan"
        elif rid in closed_today or req.borrower in closed_today:
            reason = "contract_closed_today"
        elif not work.residents[rid].active or not work.residents[req.borrower].active:
            reason = "inactive_participant"
        elif work.residents[rid].fish < req.principal:
            reason = "insufficient_available_fish"
        elif any(c.status == "active" and (c.lender in (rid, req.borrower) or c.borrower in (rid, req.borrower)) for c in work.contracts.values()):
            reason = "participant_has_active_contract"
        if reason is not None:
            emit("loan_accept_failed", rid, {"request_id":reqid,"reason":reason,"deltas":{}})
            continue
        cid = f"loan-{req.id}"; c = LoanContract(cid, req.id, rid, req.borrower, req.principal, req.rate_bps, req.interest, req.due, day, day+3)
        issue_loan(work, c); req.status = "funded"
        emit("loan_funding", rid, {"contract_id":cid,"request_id":req.id,"borrower":req.borrower,"principal":req.principal,"rate_bps":req.rate_bps,"interest":req.interest,"due":req.due,"deltas":{rid:{"fish":-req.principal},req.borrower:{"fish":req.principal}}})
    for request in sorted(work.loan_requests.values(), key=lambda r: r.id):
        if request.status == "open" and request.expires_day <= day:
            request.status = "expired"
            emit("loan_expired", request.borrower, {"request_id":request.id})
    work.day = day; work.validate(); _check_resource_events(state, work, events)
    return DayCommit(before, work, tuple(events), tuple(sorted(intents, key=lambda i:i.resident_id)))
