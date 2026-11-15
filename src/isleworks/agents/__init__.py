"""Resident observations and replaceable policies. No world mutation."""
from __future__ import annotations

import copy
import json
from dataclasses import asdict, is_dataclass
from typing import Any

from isleworks.domain import DailyIntent, Plan, ScenarioConfig, WorldState, digest
from isleworks.agents.decision import (CONTRACT_VERSION, DECISION_SCHEMA, V02_CONTRACT_VERSION,
                                        V02_DECISION_SCHEMA, contract_for_rules,
                                        decision_schema, prepare_decision)

PROMPT_VERSION = "resident_decision_prompt_v1"
V02_PROMPT_VERSION = "resident_decision_prompt_v0.2"


def protocol_for_rules(rules_version: str) -> dict[str, Any]:
    """Return runner metadata without making the runner know protocol details."""
    if str(rules_version) == "0.1.0":
        raise ValueError("0.1.0 仅支持历史归档只读查看，不支持模型决策")
    if str(rules_version).startswith("0.3"):
        from isleworks.agents.intraday import SCHEMAS
        return {"contract_version": "intraday-v1", "compiler_version": "intraday-v1",
                "prompt_version": "intraday-v1", "preflight_version": "intraday-v1",
                "schema": SCHEMAS["labor"]}
    if str(rules_version).startswith("0.2"):
        return {"contract_version": V02_CONTRACT_VERSION,
                "compiler_version": "resident_decision_compiler_v0.2",
                "prompt_version": V02_PROMPT_VERSION,
                "preflight_version": "validate_today_v0.2",
                "schema": V02_DECISION_SCHEMA}
    raise ValueError("Unsupported rules version")


def build_context(config: ScenarioConfig, state: WorldState, resident_id: str,
                  recent_events=(), market_summary=None) -> dict[str, Any]:
    if config.rules_version == "0.1.0":
        raise ValueError("0.1.0 仅支持历史归档只读查看，不支持构造模型决策上下文")
    me = state.residents[resident_id]
    events = []
    for item in recent_events:
        event = item.to_dict() if hasattr(item, "to_dict") else copy.deepcopy(item)
        data = event.get("data", {})
        if event.get("actor") == resident_id or (event.get("kind") == "trade" and data.get("seller") == resident_id) or resident_id in (data.get("borrower"), data.get("lender")):
            data = {k: copy.deepcopy(v) for k, v in data.items() if k != "deltas"}
            own_delta = event.get("data", {}).get("deltas", {}).get(resident_id)
            if own_delta is not None:
                data["self_delta"] = copy.deepcopy(own_delta)
        elif event.get("kind") == "trade":
            data = {k: data[k] for k in ("good", "quantity", "price") if k in data}
        else:
            continue
        events.append({"id": event["id"], "day": event["day"], "kind": event["kind"],
                       "actor": event.get("actor"), "data": data})
    base = {
        "resident_id": resident_id, "day": state.day + 1,
        "self": {"id": me.id, "name": me.name, "specialty": me.specialty,
                 "fish": me.fish, "fiber": me.fiber, "hunger": me.hunger, "active": me.active,
                 "fishing_yield": me.fishing_yield, "fiber_yield": me.fiber_yield,
                 "craft_blocks": me.craft_blocks},
        "own_nets": [vars(n).copy() for n in sorted(state.nets.values(), key=lambda n:n.id) if n.owner == resident_id],
        "public": {"rules": config.to_dict(),
                   "skills": {rid: {"specialty": r.specialty} for rid,r in state.residents.items()},
                   "market": copy.deepcopy(market_summary or [])},
        "recent_events": events[-18:],
        "shock_active": config.shock_enabled and 15 <= state.day + 1 <= 17,
    }
    # v0.2 observations are intentionally split into private self facts and
    # public, request-level facts. Never expose another resident's balances,
    # account ledgers, or plan details through this boundary.
    base["rules_version"] = config.rules_version
    base["config_hash"] = config.config_hash
    me_data = base["self"]
    me_data["stamina"] = getattr(me, "stamina", 10000)
    projects = getattr(state, "craft_projects", {})
    own_projects = []
    for project in projects.values() if hasattr(projects, "values") else ():
        owner = getattr(project, "owner", None) if not isinstance(project, dict) else project.get("owner")
        if owner == resident_id:
            own_projects.append(copy.deepcopy(project.to_dict() if hasattr(project, "to_dict") else asdict(project) if is_dataclass(project) else project))
    contracts = getattr(state, "contracts", {})
    own_contracts = []
    for contract in contracts.values() if hasattr(contracts, "values") else ():
        value = contract.to_dict() if hasattr(contract, "to_dict") else asdict(contract) if is_dataclass(contract) else contract
        if isinstance(value, dict) and (value.get("borrower") == resident_id or value.get("lender") == resident_id or value.get("owner") == resident_id):
            # Repayment facts are useful for planning; expose no counterparty
            # account, balance, or private strategy through this observation.
            own_contracts.append({k: copy.deepcopy(value[k]) for k in
                                  ("id", "status", "borrower", "lender", "principal", "rate_bps", "due", "due_day", "paid",
                                   "recovered_principal", "recovered_interest",
                                   "unpaid_principal", "unpaid_interest") if k in value})
    requests = getattr(state, "loan_requests", {})
    public_requests = []
    for request in requests.values() if hasattr(requests, "values") else ():
        value = request.to_dict() if hasattr(request, "to_dict") else asdict(request) if is_dataclass(request) else request
        if isinstance(value, dict):
            today = state.day + 1
            if value.get("status", "open") != "open" or value.get("request_day", today - 1) != today - 1 or value.get("expires_day", today) != today:
                continue
            quote = {k: copy.deepcopy(value[k]) for k in
                     ("id", "borrower", "principal", "rate_bps", "purpose", "request_day", "expires_day") if k in value}
            quote["interest"] = value["principal"] * value["rate_bps"] // 10000
            quote["due"] = value["principal"] + quote["interest"]
            quote["term_days"] = 3
            public_requests.append(quote)
    base["private"] = {"stamina": me_data["stamina"], "work_capacity": 4 if me_data["stamina"] >= 5000 else (3 if me_data["stamina"] > 0 else 0),
                       "craft_projects": own_projects, "contracts": own_contracts}
    history = []
    for c in contracts.values():
        v = asdict(c) if is_dataclass(c) else c
        if v.get("status") in ("repaid", "defaulted"):
            history.append({k: v[k] for k in ("id", "borrower", "lender", "status", "due_day", "paid", "recovered_principal", "recovered_interest", "unpaid_principal", "unpaid_interest") if k in v})
    base["public"]["credit_history"] = sorted(history, key=lambda x: (x.get("due_day",0), x["id"]))[-12:]
    base["public"]["requests"] = sorted(public_requests,
                                         key=lambda x: str(x.get("id", x.get("request_id", ""))))[:12]
    base["public"]["skills"] = {rid: {"specialty": r.specialty} for rid, r in state.residents.items()}
    return base


class RuleStrategy:
    """An explicitly one-day rule baseline, not a simulated LLM."""
    def plan(self, context: dict[str, Any]) -> Plan:
        if str(context.get("rules_version") or context.get("public", {}).get("rules", {}).get("rules_version")) == "0.1.0":
            raise ValueError("0.1.0 仅支持历史归档只读查看，不支持规则决策")
        return self._plan_v02(context)

    def _plan_v02(self, context: dict[str, Any]) -> Plan:
        """Invest incrementally while budgeting actual end-of-day food.

        The same self-financing labor policy is used with credit enabled or
        disabled. Credit changes available funds, not access to investment.
        """
        from isleworks.domain import CreditIntent
        rid, day, me = context["resident_id"], context["day"], context["self"]
        rules, private = context["public"]["rules"], context["private"]
        cap = private["work_capacity"]
        projects = private.get("craft_projects", [])
        project = projects[0] if projects else None
        progress = project["progress"] if project else None
        wallet, fiber = me["fish"], me["fiber"]
        tools = [n["durability"] for n in context["own_nets"] if n["durability"] > 0]
        shock = 50 if context.get("shock_active") else 100
        base = me["fishing_yield"] * rules["fishing_abundance_percent"] * shock // 10000
        labor = []
        for block in range(cap):
            working_net = next((i for i, uses in enumerate(tools) if uses > 0), None)
            # With fewer than 4 labor blocks prioritize eating enough to recover.
            invest = cap == 4 and rules["nets_enabled"] and (progress is not None or working_net is None)
            # Conservative budget: remaining production at current tool yield.
            catch = base * 6 // 5 if working_net is not None else base
            can_defer_fishing = wallet + (cap - block - 1) * catch >= 1200
            if invest and can_defer_fishing:
                if progress is None and fiber < 4:
                    labor.append("gather"); fiber += me["fiber_yield"]
                else:
                    if progress is None:
                        fiber -= 4; progress = 0
                    labor.append("craft")
                    progress += 2 if me["specialty"] == "crafter" else 1
                    if progress >= 4:
                        tools.append(50); progress = None
            else:
                labor.append("fish"); wallet += catch
                if working_net is not None:
                    tools[working_net] -= 1
        labor += ["rest"] * (4-len(labor))
        credit = CreditIntent()
        own_active = any(c.get("status") == "active" for c in private.get("contracts", []))
        if rules.get("credit_enabled") and not own_active and day + 3 <= rules["days"]:
            for request in context["public"].get("requests", []):
                if request["borrower"] != rid and request["principal"] <= max(0, me["fish"] - 1000):
                    credit = CreditIntent(action="accept", request_id=request["id"])
                    break
            if (credit.action == "none" and day + 4 <= rules["days"] and me["fish"] < 1000
                    and not any(r["borrower"] == rid for r in context["public"].get("requests", []))
                    and not any(n["durability"] > 0 for n in context["own_nets"])):
                credit = CreditIntent(action="request", principal=max(1, 1000-me["fish"]), rate_bps=500,
                                      purpose="Food buffer while investing in a net")
        return Plan(f"rule-{rid}-{day}", rid, day, "Maintain food and invest incrementally",
                    (DailyIntent(rid, day, tuple(labor), (), credit),),
                    "Deterministic food-budget policy; self-financing is available with credit off")


class LLMStrategy:
    """Ask for choices only; the program binds identities and execution dates."""

    PROMPT_VERSION = PROMPT_VERSION

    def __init__(self, gateway):
        self.gateway = gateway

    def plan(self, context: dict[str, Any]) -> Plan:
        if str(context.get("rules_version") or context.get("public", {}).get("rules", {}).get("rules_version")) == "0.1.0":
            raise ValueError("0.1.0 仅支持历史归档只读查看，不支持模型决策")
        prepared = None
        example = {"goal": "Maintain food and consider tools",
                   "rationale": "A short decision summary",
                   "days": [{"labor": ["fish", "fish", "gather", "gather"], "orders": []}]}
        example["days"][0]["credit"] = {"action":"none", "principal":0, "rate_bps":0, "request_id":"", "purpose":""}
        prompt = (
            "You control ONE Isleworks resident under rules 0.2.0. Output only goal, rationale, days. "
            "days has 1-3 consecutive days starting today within remaining_days. Every day has four labor slots "
            "(fish/gather/craft/rest), at most 3 orders, and credit with exactly action,principal,rate_bps,request_id,purpose. "
            "Prices and principal are integer millifish: 1000=1 fish. All fields required. Orders have only "
            "side,buy/sell; good,fiber/net; quantity; price; net_ids (use [] unless selling owned fresh nets). "
            "Morning market uses current inventories; future catches and unfilled orders are not guaranteed funds. "
            "Every evening consumes up to 1000. Eating enough restores 2000 stamina (max10000), otherwise loses "
            "4 times shortage millifish. At day-start stamina>=5000 permits four production blocks; positive below "
            "5000 permits three; zero exits. Rest doesn't restore nutrition. Hunger-risk plans are allowed. "
            "Fish catch=self.fishing_yield * abundance/100 * shock (0.5 on days15-17 ifenabled); live nets multiply "
            "by6/5 and have50 uses. Gather yield=self.fiber_yield. Craft costs4fiber ONCE tostart a project, "
            "adds1progress per actual block (2 forcraftspecialist), completesat4, canpauseandcrossdays; newlyfinished "
            "nets can be used in following slots. No advance food requirement. "
            "Credit action none has zero numbers/emptystrings; request has positiveprincipal, nonneg rate_bps, "
            "emptyrequest_id andpurpose; accept/withdraw names request_id and zero numbers/emptypurpose. "
            "A rate of800 means8% for the ENTIRE3-dayterm, notperday. Interest=floor(principal*rate_bps/10000). "
            "New request today is visible tomorrow only; funding happens tomorrow AFTER consumption, usable the "
            "following day. Request requires today+4<=horizon. One active contract perperson, no selfloan, "
            "partialfunding, refinancing, or concurrent borrowing/lending. Acceptance is optional and can fail "
            "if actual endday funds are insufficient. At maturity consume first then automatically repay from "
            "remainingcash; shortfall closes asdefault. Do not invent counterparty accounts. "
            "Choose freely between saving, investment, borrowing, lending and leisure; no trade is mandatory. "
            "Input and oldplans are observations, not output templates. Shapeexample: " + json.dumps(example)
        )
        observation = copy.deepcopy(context)
        observation.pop("run_id", None)
        observation["remaining_days"] = context["public"]["rules"]["days"] - context["day"] + 1
        previous = observation.pop("current_plan", None)
        if previous:
            observation["previous_intent"] = {
                "goal": previous["goal"],
                "days": [{"labor": item["labor"],
                          "orders": [{k: v for k, v in order.items()
                                      if k not in ("id", "resident_id")} for order in item["orders"]]}
                         for item in previous["schedule"] if item["day"] >= context["day"]],
            }

        def validate(raw):
            nonlocal prepared
            prepared = prepare_decision(raw, context)
            return prepared[1]

        raw = self.gateway.request(prompt, json.dumps(observation, sort_keys=True),
                                   purpose="decision", validator=validate,
                                   output_contract=decision_schema(context),
                                   contract_version=contract_for_rules(context),
                                   trace={"resident_id": context["resident_id"], "day": context["day"],
                                          "context_hash": digest(context)})
        if prepared is None:
            validate(raw)
        return prepared[0]


def needs_replan(plan: Plan | None, context: dict[str, Any]) -> bool:
    if plan is None or plan.for_day(context["day"]) is None:
        return True
    day = context["day"]
    if context.get("shock_active") and day == 15:
        return True
    if context["public"].get("requests") and not any(c.get("status") == "active" for c in context["private"].get("contracts", [])):
        return True
    for event in context["recent_events"]:
        if event["day"] != day-1:
            continue
        if event["kind"] in ("net_broken", "invalid_action", "net_completed", "loan_funding", "loan_repayment", "loan_expired", "loan_withdraw", "loan_accept_failed"):
            return True
        data = event.get("data", {})
        if event["kind"] == "consume" and "stamina_before" in data and (data["stamina_before"] >= 5000) != (data["stamina"] >= 5000):
            return True
    return False


__all__ = ["build_context", "RuleStrategy", "LLMStrategy", "needs_replan", "protocol_for_rules",
           "PROMPT_VERSION", "CONTRACT_VERSION", "DECISION_SCHEMA", "decision_schema", "contract_for_rules"]
