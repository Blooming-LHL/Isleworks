"""Non-secret resident runtime settings, frozen when a run is created."""
from __future__ import annotations

import copy
from pathlib import Path
import tomllib
from isleworks.domain import digest

POLICY_VERSION = "resident-runtime-v2"
DEFAULT_MODE = "daily_base"
DEFAULT_REUSE = {"enabled": True, "labor_valid_days": 2, "abstention_valid_days": 2}
DEFAULT_BUDGET = {"max_tokens": 2000000, "max_stage_calls": 3}
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config.toml"


def load_runtime_config(path=None):
    selected = DEFAULT_PATH if path is None else Path(path).expanduser().resolve()
    if not selected.exists() and path is not None:
        raise ValueError(f"Runtime config not found: {selected}")
    try:
        data = tomllib.loads(selected.read_text(encoding="utf-8")) if selected.exists() else {}
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"Cannot load runtime config: {selected}: {exc}") from exc
    if set(data) - {"agent"} or type(data.get("agent", {})) is not dict:
        raise ValueError("Unknown or invalid runtime configuration section")
    agent = data.get("agent", {})
    if set(agent) - {"decision_reuse", "budget", "decision_mode"} or type(agent.get("decision_reuse", {})) is not dict:
        raise ValueError("Unknown or invalid agent configuration section")
    mode=agent.get("decision_mode", DEFAULT_MODE)
    if mode not in ("daily_base", "staged"): raise ValueError("agent.decision_mode must be daily_base or staged")
    reuse = {**DEFAULT_REUSE, **agent.get("decision_reuse", {})}
    validate_reuse(reuse)
    budget = {**DEFAULT_BUDGET, **agent.get("budget", {})} if type(agent.get("budget", {})) is dict else None
    validate_budget(budget)
    return {"version": POLICY_VERSION, "decision_mode": mode, "decision_reuse": reuse, "budget": budget,
            "source": str(selected) if selected.exists() else "built-in defaults",
            "hash": digest({"version": POLICY_VERSION, "decision_mode": mode, "decision_reuse": reuse, "budget": budget})}


def validate_reuse(reuse):
    if type(reuse) is not dict or set(reuse) != set(DEFAULT_REUSE):
        raise ValueError("Unknown decision_reuse configuration key")
    if type(reuse["enabled"]) is not bool:
        raise ValueError("decision_reuse.enabled must be a boolean")
    for key in ("labor_valid_days", "abstention_valid_days"):
        if type(reuse[key]) is not int or reuse[key] < 1:
            raise ValueError(f"decision_reuse.{key} must be a positive integer")


def validate_budget(budget):
    if type(budget) is not dict or set(budget) != set(DEFAULT_BUDGET):
        raise ValueError("Unknown agent.budget configuration key")
    for key, value in budget.items():
        if type(value) is not int or value < 1:
            raise ValueError(f"agent.budget.{key} must be a positive integer")


def archived_runtime(metadata):
    value = metadata.get("resident_runtime")
    if not isinstance(value, dict) or value.get("version") != POLICY_VERSION:
        raise ValueError("Original resident runtime unavailable; create a new run (archive remains readable)")
    if value.get("decision_mode") not in ("daily_base", "staged"):
        raise ValueError("Archived decision mode unavailable")
    validate_reuse(value.get("decision_reuse"))
    validate_budget(value.get("budget"))
    if value.get("hash") != digest({"version": POLICY_VERSION, "decision_mode": value["decision_mode"], "decision_reuse": value["decision_reuse"], "budget": value["budget"]}):
        raise ValueError("Archived resident runtime configuration hash mismatch")
    return copy.deepcopy(value)
