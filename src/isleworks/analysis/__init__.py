"""Deterministic, versioned metrics derived from committed resource events."""
from __future__ import annotations

from collections import Counter, defaultdict


def _dict(value):
    return value.to_dict() if hasattr(value, "to_dict") else value


def build_metrics(config, initial_state, final_state, events):
    initial, final = _dict(initial_state), _dict(final_state)
    config_data = _dict(config)
    evs = [_dict(e) for e in events]
    totals = Counter()
    by_day = defaultdict(list)
    exits = {}
    for e in evs:
        by_day[e["day"]].append(e)
        data, kind = e["data"], e["kind"]
        if kind == "fish":
            totals["food_produced"] += sum(v.get("fish", 0) for v in data.get("deltas", {}).values())
        if kind == "consume":
            totals["food_consumed"] += data["amount"]
            totals["shortage"] += data["shortage"]
            totals["shortage_days"] += int(data["shortage"] > 0)
        if kind == "trade":
            totals["trades"] += 1
            totals["trade_value"] += data["quantity"] * data["price"]
        if kind in ("craft", "net_completed"):
            totals["nets_made"] += 1
        if kind == "net_broken":
            totals["nets_broken"] += 1
        if kind == "exit":
            exits.setdefault(e["actor"], e["day"])
        if kind in ("fish", "gather", "craft", "craft_block", "rest"):
            blocks = data.get("blocks", 1)
            totals["labor_blocks"] += blocks if kind != "rest" else 0
            totals["rest_blocks"] += blocks if kind == "rest" else 0
        if kind == "invalid_action":
            totals["invalid_actions"] += 1
    count = len(initial["residents"])
    days = final["day"]
    stock = sum(r["fish"] for r in initial["residents"].values())
    fiber = sum(r["fiber"] for r in initial["residents"].values())
    alive = sum(r["active"] for r in initial["residents"].values())
    daily = {"0": {"food_stock": stock, "fiber_stock": fiber, "active": alive, "trades": 0}}
    for day in range(1, days+1):
        row = {"food_produced": 0, "food_consumed": 0, "trades": 0, "shortage": 0, "nets_made": 0}
        for e in by_day[day]:
            data, kind = e["data"], e["kind"]
            for delta in data.get("deltas", {}).values():
                stock += delta.get("fish", 0)
                fiber += delta.get("fiber", 0)
            if kind == "fish":
                row["food_produced"] += sum(d.get("fish", 0) for d in data.get("deltas", {}).values())
            if kind == "consume":
                row["food_consumed"] += data["amount"]
                row["shortage"] += data["shortage"]
            if kind == "trade":
                row["trades"] += 1
            if kind in ("craft", "net_completed"):
                row["nets_made"] += 1
            if kind == "exit":
                alive -= 1
        row.update(food_stock=stock, fiber_stock=fiber, active=alive)
        daily[str(day)] = row
    metrics = dict(totals)
    metrics.update(
        resident_days=sum(min(days, exits.get(rid, days)) for rid in initial["residents"]),
        resident_day_capacity=count * config_data["days"],
        final_active=sum(r["active"] for r in final["residents"].values()),
        final_food=sum(r["fish"] for r in final["residents"].values()),
        final_fiber=sum(r["fiber"] for r in final["residents"].values()),
        final_nets=sum(n["durability"] > 0 for n in final["nets"].values()),
        completed_days=days,
    )
    for key in ("shortage", "trades", "nets_made", "food_produced", "food_consumed", "labor_blocks", "rest_blocks", "invalid_actions"):
        metrics.setdefault(key, 0)
    # Bounded evidence covers the whole run as well as rare, decision-relevant events.
    sample = []
    important = [e for e in evs if e["kind"] in ("exit", "craft", "net_completed", "net_broken", "invalid_action")]
    sample.extend(important[:8] + important[-8:])
    if evs:
        sample.extend(evs[min(len(evs)-1, round(i*(len(evs)-1)/11))] for i in range(12))
    credit_evidence = [e for e in evs if e["kind"] in ("loan_request", "loan_funding", "loan_repayment", "loan_accept_failed")]
    sample.extend(credit_evidence[:8] + credit_evidence[-8:])
    evidence = {e["id"]: e for e in sample}
    # Financial claims are separate from real resource stocks. Only committed
    # events through the selected day contribute to the following metrics.
    if config_data.get("rules_version") in ("0.2.0", "0.3.0"):
        def kind_is(event, *names):
            return event.get("kind") in names

        def amount(data, *names):
            for name in names:
                value = data.get(name)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return value
            return 0

        applications = [e for e in evs if kind_is(e, "loan_request")]
        fundings = [e for e in evs if kind_is(e, "loan_funding")]
        maturities = [e for e in evs if kind_is(e, "loan_repayment")]

        def weighted_rate(items):
            pairs = []
            for event in items:
                data = event.get("data", {})
                principal = amount(data, "principal", "amount")
                rate = amount(data, "rate_bps", "rate")
                if principal > 0 and rate >= 0:
                    pairs.append((principal, rate))
            return (sum(p * r for p, r in pairs) // sum(p for p, _ in pairs)) if pairs else None

        # A consume event is authoritative for shortage; a day is shortage
        # free only when all recorded consumption events for that day are 0.
        consume_days = defaultdict(int)
        for event in evs:
            if event.get("kind") == "consume":
                consume_days[event.get("day", 0)] += amount(event.get("data", {}), "shortage")
        resident_days = max(0, days) * count
        weak_days = 0
        for event in evs:
            data = event.get("data", {})
            before = data.get("stamina_before")
            if isinstance(before, int) and 0 < before < 5000:
                weak_days += int(data.get("stamina_days", 1))
        progress = sum(int(p.get("progress", 0)) for p in (final.get("craft_projects", {}) or {}).values())
        craft_blocks = sum(amount(e.get("data", {}), "blocks") for e in evs if kind_is(e, "craft_block"))
        nets_made = sum(1 for e in evs if kind_is(e, "net_completed"))
        requested_principal = sum(amount(e.get("data", {}), "principal", "amount") for e in applications)
        funded_principal = sum(amount(e.get("data", {}), "principal", "amount") for e in fundings)
        paid_principal = sum(amount(e.get("data", {}), "recovered_principal", "paid_principal", "principal") for e in maturities)
        paid_interest = sum(amount(e.get("data", {}), "recovered_interest", "paid_interest", "interest") for e in maturities)
        unrecovered = sum(amount(e.get("data", {}), "unpaid_principal", "unrecovered_principal") for e in maturities)
        matured = len(maturities)
        metrics.update({
            "shortage_free_resident_days": sum(e["kind"] == "consume" and e["data"]["shortage"] == 0 for e in evs),
            "settled_contracts": matured,
            "defaulted_contracts": sum(e["data"].get("status") == "defaulted" for e in maturities),
            "unreceived_interest": sum(e["data"].get("unpaid_interest",0) for e in maturities),
            "shortage_free_days": sum(1 for day in range(1, days + 1) if consume_days[day] == 0),
            "weak_resident_days": weak_days,
            "craft_progress": progress,
            "craft_progress_blocks": craft_blocks,
            "nets_made": nets_made,
            "loan_accept_failures": sum(e["kind"] == "loan_accept_failed" for e in evs),
            "loan_responses": sum(e["kind"] == "loan_accept" for e in evs),
            "market_offers": sum(e["kind"] == "market_offer" for e in evs),
            "market_demands": sum(e["kind"] == "market_demand" for e in evs),
            "trade_failures": sum(e["kind"] == "trade_failed" for e in evs),
            "loan_applications": len(applications),
            "application_count": len(applications),
            "application_principal": requested_principal,
            "application_rate_bps": weighted_rate(applications),
            "loan_fundings": len(fundings),
            "funding_count": len(fundings),
            "funded_principal": funded_principal,
            "funding_rate_bps": weighted_rate(fundings),
            "matured_contracts": matured,
            "paid_principal": paid_principal,
            "paid_interest": paid_interest,
            "unrecovered_principal": unrecovered,
        })
        metric_version = "2"
    else:
        metric_version = "1"
    return {"metric_version": metric_version, "metrics": metrics, "daily": daily, "evidence": evidence,
            "facts": {"initial_day": initial["day"], "final_day": days,
                      "fish_unit": "0.001 fish", "initial_food": sum(r["fish"] for r in initial["residents"].values()),
                      "rules_version": config_data["rules_version"]}}


def bounded_state_days(initial_state, final_state, events):
    """Return optional state snapshots attached to observer events.

    This intentionally never fabricates intermediate states; callers can
    still compute all event-based metrics when a compact archive omits them.
    """
    snapshots = []
    for event in events:
        state = event.get("data", {}).get("state")
        if isinstance(state, dict):
            snapshots.append({"state": state})
    return snapshots


def _primary_activity(labor):
    """Return a resident's primary activity, preserving first-place order on ties."""
    if not labor:
        return None
    counts = Counter(labor)
    maximum = max(counts.values())
    return next(action for action in labor if counts[action] == maximum)


def build_statistics(config, archive, *, as_of_day=None):
    """Build the observer's daily statistics from committed archive data only.

    ``archive`` is the value returned by :meth:`Store.archive`.  The function
    intentionally does not inspect decisions or call a model: plans are the
    committed ``intents`` and execution is the committed event ledger.  A
    ``None`` value means that a measurement is unavailable; an empty mapping
    means the measurement was available but no matching activity occurred.
    """
    days = archive["days"]
    if not days:
        raise ValueError("Run has no committed days")
    latest = days[-1]
    last_committed_day = archive.get("last_committed_day", latest["state"]["day"])
    if as_of_day is None:
        cutoff = last_committed_day
    else:
        if type(as_of_day) is not int or as_of_day < 0 or as_of_day > last_committed_day:
            raise ValueError("Unknown committed day")
        cutoff = as_of_day
    selected = next((day for day in days if day["state"]["day"] == cutoff), None)
    if selected is None:
        raise ValueError("Unknown committed day")
    bounded_days = [day for day in days if day["state"]["day"] <= cutoff]
    events = [event for day in bounded_days for event in day.get("events", [])]
    metrics = build_metrics(config, days[0]["state"], selected["state"], events)
    daily_metrics = metrics["daily"]
    daily_intents = {
        day["state"]["day"]: day.get("intents")
        for day in bounded_days
    }
    events_by_day = defaultdict(list)
    for event in events:
        events_by_day[event["day"]].append(event)

    daily = []
    for day in range(cutoff + 1):
        row = dict(daily_metrics[str(day)])
        # Keep the daily contract rectangular.  Day zero has no event totals,
        # so those values are known zero rather than missing measurements.
        for key in ("food_produced", "food_consumed", "shortage", "trades", "nets_made"):
            row.setdefault(key, 0)
        if day == 0:
            planned = None
        else:
            intents = daily_intents.get(day)
            if not intents:
                planned = None
            else:
                planned = {}
                for intent in intents:
                    activity = _primary_activity(intent.get("labor", ()))
                    if activity is not None:
                        planned[activity] = planned.get(activity, 0) + 1

        day_events = events_by_day.get(day, [])
        executed = None if not day_events else {}
        if executed is not None:
            for event in day_events:
                if event.get("kind") in ("fish", "gather", "craft", "craft_block", "rest"):
                    blocks = event.get("data", {}).get("blocks", 1)
                    activity = "craft" if event["kind"] == "craft_block" else event["kind"]
                    executed[activity] = executed.get(activity, 0) + blocks
        if _dict(config).get("rules_version") in ("0.2.0", "0.3.0"):
            snapshot = next(d["state"] for d in bounded_days if d["state"]["day"] == day)
            row["weak_next_day"] = sum(r["active"] and 0 < r.get("stamina",10000) < 5000 for r in snapshot["residents"].values())
            row["craft_progress"] = sum(p["progress"] for p in snapshot.get("craft_projects",{}).values())
            row["loan_fundings"] = sum(e["kind"] == "loan_funding" for e in day_events)
            row["funded_principal"] = sum(e["data"]["principal"] for e in day_events if e["kind"] == "loan_funding")
            row["active_contracts"] = sum(c["status"] == "active" for c in snapshot.get("contracts",{}).values())
        row["day"] = day
        row["planned_activity_counts"] = planned
        row["executed_labor_blocks"] = executed
        daily.append(row)

    return {
        "run_id": archive["run"]["id"],
        "as_of_day": cutoff,
        "last_committed_day": last_committed_day,
        "metric_version": metrics["metric_version"],
        "status": archive["run"]["status"],
        "source": {
            "planned_activity_counts": "committed day intents; ties use first labor block",
            "executed_labor_blocks": "committed labor events",
            "resources": "committed event deltas and selected state",
        },
        "units": {"food": "fish_units (0.001 fish)", "fiber": "fiber_units", "labor": "blocks"},
        "daily": daily,
        "totals": metrics["metrics"],
    }
