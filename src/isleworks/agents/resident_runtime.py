"""Private, bounded observation and model-authorized decision reuse."""
from __future__ import annotations

import copy
from isleworks.domain import digest


def observe(context):
    """Project once per phase; never hide or truncate today's public board."""
    c = context
    me = {k: v for k, v in c["self"].items() if k not in ("id", "name", "stamina", "active")}
    public = {k: copy.deepcopy(v) for k, v in c["public"].items() if k not in ("rules", "requests", "market")}
    rules = {k: v for k, v in c["public"]["rules"].items()
             if k in ("days", "nets_enabled", "credit_enabled", "fishing_abundance_percent", "shock_enabled")}
    result = {"resident_id": c["resident_id"], "day": c["day"], "phase": c["phase"],
              "self": me, "private": copy.deepcopy(c["private"]), "public": public,
              "rules": rules, "own_nets": copy.deepcopy(c["own_nets"]),
              "calculated_facts": copy.deepcopy(c["calculated_facts"]),
              "offers": copy.deepcopy(c["offers"]), "demands": copy.deepcopy(c["demands"]),
              "requests": copy.deepcopy(c["requests"]), "settlements": copy.deepcopy(c["settlements"])}
    events = c.get("recent_events", [])
    result["recent_summary"] = {"days": sorted({e["day"] for e in events}),
        "food_produced": sum(e.get("data", {}).get("self_delta", {}).get("fish", 0) for e in events if e["kind"] == "fish"),
        "food_consumed": sum(e.get("data", {}).get("amount", 0) for e in events if e["kind"] == "consume"),
        "trades": [{k: e.get("data", {}).get(k) for k in ("good", "quantity", "price")} for e in events if e["kind"] == "trade"]}
    if "decision_policy" in c:
        result["decision_policy"] = copy.deepcopy(c["decision_policy"])
    if c.get("memory"):
        result["memory"] = copy.deepcopy(c["memory"])
    for key in ("previous_choice", "risk_feedback", "action_facts"):
        if key in c: result[key] = copy.deepcopy(c[key])
    return result


def context_guard(context, phase):
    """Semantic invalidation facts; ordinary fish accumulation is not a trigger for labor."""
    c = context
    me = c["self"]
    nets = [{"id": n["id"], "durability": n["durability"]} for n in c["own_nets"]]
    guard = {"capacity": c["private"]["work_capacity"],
             "nets": [{"id": n["id"], "usable": n["durability"] > 0} for n in nets],
             "projects": c["private"]["craft_projects"], "contracts": c["private"]["contracts"],
             "yield": c["calculated_facts"]["fish_per_block"],
             "fiber_yield": me["fiber_yield"], "craft_blocks": me["craft_blocks"]}
    if phase != "labor":
        guard.update(fish=me["fish"], fiber=me["fiber"], stamina=c["private"]["stamina"],
                     offers=c["offers"], demands=c["demands"], requests=c["requests"], nets=nets,
                     credit_history=c["public"].get("credit_history", []))
    return digest(guard)


def reusable_noop(phase, choice):
    if phase == "announcement": return not choice["sells"] and not choice["buys"]
    if phase == "request": return choice["action"] == "none"
    if phase == "response": return not choice["request_id"]
    if phase == "purchase": return not choice["buys"]
    return False


def last_memory(stages, run_id, day, phase, rid):
    # The immediately preceding day is enough: skipped/degraded phases break reuse.
    if day <= 1: return None
    return next((r for r in stages.decisions(run_id, day-1, phase) if r.resident_id == rid), None)


def reuse_candidate(previous, context, phase, config):
    if not config["enabled"]: return None, "disabled"
    if previous is None: return None, "no_previous_decision"
    if previous.status not in ("model", "reused"): return None, "previous_not_model"
    choice = previous.decision["choice"]
    memory = previous.decision.get("details", {}).get("reuse")
    if not choice.get("allow_reuse") or not memory: return None, "not_authorized"
    if context["day"] > memory["expires_day"]: return None, "expired"
    if phase != "labor" and not reusable_noop(phase, choice): return None, "transaction_requires_confirmation"
    if memory["guard"] != context_guard(context, phase): return None, "observation_changed"
    day = context["day"]
    if any(c.get("status") == "active" and c.get("due_day", day+2) <= day+1 for c in context["private"]["contracts"]):
        return None, "debt_due"
    rid = context["resident_id"]
    for e in context["settlements"]:
        data = e.get("data", {})
        if e["kind"] in ("trade", "loan_funding") and rid in (e.get("actor"), data.get("seller"), data.get("buyer"), data.get("lender"), data.get("borrower")):
            return None, "settlement"
    return copy.deepcopy(choice), "valid"


def reuse_metadata(choice, context, phase, config, previous=None):
    if previous is not None:
        return copy.deepcopy(previous.decision["details"]["reuse"])
    if not config["enabled"] or not choice.get("allow_reuse"): return None
    if phase != "labor" and not reusable_noop(phase, choice): return None
    days = config["labor_valid_days" if phase == "labor" else "abstention_valid_days"]
    return {"origin_day": context["day"], "expires_day": context["day"]+days-1,
            "guard": context_guard(context, phase)}
