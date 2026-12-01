"""Provider-reported token totals, without exposing prompts or choices."""
from collections import Counter, defaultdict

TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")


def summarize_usage(calls, decisions=(), resident_days=0):
    totals = Counter(); phases = defaultdict(Counter); categories = defaultdict(Counter)
    for call in calls:
        phase = call.get("phase") or call.get("purpose") or "unknown"
        if call.get("purpose") == "review": category = "review"
        elif call.get("retry", 0): category = "correction"
        elif '"risk_feedback"' in (call.get("input") or ""): category = "risk_reassessment"
        else: category = "initial"
        usage = call.get("usage") or {}
        values = {k: usage[k] for k in TOKEN_KEYS if type(usage.get(k)) is int and usage[k] >= 0}
        values["calls"] = 1
        values["successful_calls"] = int(call.get("status") == "completed")
        values["missing_usage_calls"] = int("prompt_tokens" not in values or "completion_tokens" not in values)
        values["uncertain_calls"] = int(bool(call.get("uncertain") or call.get("status") == "pending"))
        for counter in (totals, phases[phase], categories[category]): counter.update(values)
    sources = Counter(); reasons = Counter()
    for row in decisions:
        details = row.get("decision", {}).get("details", {})
        source = details.get("source", row.get("status", "unknown"))
        sources[source] += 1
        if source == "model_new": reasons[details.get("replan_reason", "unknown")] += 1
    result = {key:totals[key] for key in (*TOKEN_KEYS, "calls", "successful_calls", "missing_usage_calls", "uncertain_calls")}
    result["total_tokens"] = totals["prompt_tokens"] + totals["completion_tokens"]
    result["cache_hit_ratio"] = totals["prompt_cache_hit_tokens"] / totals["prompt_tokens"] if totals["prompt_tokens"] else None
    result["tokens_per_resident_day"] = result["total_tokens"] / resident_days if resident_days else None
    result["by_phase"] = dict(phases)
    result["by_category"] = dict(categories)
    result["decision_sources"] = dict(sources)
    result["replan_reasons"] = dict(reasons)
    result["usage_scope"] = "provider-reported; missing/uncertain calls are not assumed free"
    return result
