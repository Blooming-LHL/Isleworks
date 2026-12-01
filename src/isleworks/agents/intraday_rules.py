"""Small, explainable resident policy for the v0.3 intraday protocol.

This module is deliberately a policy, rather than a second simulation engine.
It only reads the resident's private observation and the public market/credit
boards.  It never inspects another resident's balance and it never assumes
that a loan will be funded.  Returning the phase no-op is a valid decision.
"""
from __future__ import annotations

import copy
from typing import Any

from .intraday import NOOP


FOOD_RESERVE = 1_000
REQUEST_RATE_BPS = 500
FRESH_NET_DURABILITY = 50


def _self(context: dict[str, Any]) -> dict[str, Any]:
    return context.get("self", {})


def _rules(context: dict[str, Any]) -> dict[str, Any]:
    return context.get("public", {}).get("rules", {})


def _contracts(context: dict[str, Any]) -> list[dict[str, Any]]:
    return context.get("private", {}).get("contracts", []) or []


def _has_active_contract(context: dict[str, Any]) -> bool:
    return any(c.get("status") == "active" for c in _contracts(context))


def _need_good(context: dict[str, Any], good: str) -> bool:
    me = _self(context)
    if good == "fiber":
        return int(me.get("fiber", 0)) < 4
    if good == "net":
        return not any(int(n.get("durability", 0)) > 0 for n in context.get("own_nets", []))
    return False


def _useful_offer(context: dict[str, Any]) -> dict[str, Any] | None:
    """Choose a public, useful offer without looking at its seller's wealth."""
    candidates = [
        offer for offer in context.get("offers", [])
        if offer.get("status", "open") == "open"
        and offer.get("seller") != context.get("resident_id", _self(context).get("id"))
        and int(offer.get("remaining", offer.get("quantity", 0))) > 0
        and offer.get("good") in {"fiber", "net"}
        and _need_good(context, offer["good"])
    ]
    candidates.sort(key=lambda item: (int(item.get("price", 0)), item.get("good", ""), str(item.get("id", ""))))
    return candidates[0] if candidates else None


def _announcement(context: dict[str, Any]) -> dict[str, Any]:
    me = _self(context)
    sells: list[dict[str, Any]] = []
    buys: list[dict[str, Any]] = []
    fiber = int(me.get("fiber", 0))
    # Keep four fiber for a possible own net project.  This is a transparent
    # reserve, not a requirement to craft one.
    if fiber > 4:
        sells.append({"good": "fiber", "quantity": min(fiber - 4, 8), "price": 500, "net_ids": []})

    nets = [n for n in context.get("own_nets", []) if int(n.get("durability", 0)) == FRESH_NET_DURABILITY]
    if len(nets) > 1:
        sells.append({"good": "net", "quantity": 1, "price": 2_000, "net_ids": [str(nets[0]["id"])]})

    # A demand is only an indication of interest.  It does not reserve money;
    # the actual purchase stage rechecks the resident's balance.
    if len(buys) < 3 and fiber < 4 and int(me.get("fish", 0)) > FOOD_RESERVE:
        buys.append({"good": "fiber", "quantity": 4 - fiber, "price": 500})
    if len(buys) < 3 and not nets and int(me.get("fish", 0)) >= FOOD_RESERVE + 2_000:
        buys.append({"good": "net", "quantity": 1, "price": 2_000})
    return {"sells": sells[:3], "buys": buys[:3]}


def _request(context: dict[str, Any]) -> dict[str, Any]:
    rules = _rules(context)
    me = _self(context)
    if not rules.get("credit_enabled", False) or _has_active_contract(context):
        return copy.deepcopy(NOOP["request"])
    day = int(context.get("day", 0))
    if day + 3 > int(rules.get("days", day + 3)):
        return copy.deepcopy(NOOP["request"])
    offer = _useful_offer(context)
    if offer is None:
        return copy.deepcopy(NOOP["request"])
    fish = int(me.get("fish", 0))
    quantity = min(1, int(offer.get("remaining", offer.get("quantity", 0))))
    cost = quantity * int(offer.get("price", 0))
    # Borrow only for a visible opportunity, and only enough to buy it while
    # preserving the simple one-fish food reserve.  Borrowing is optional.
    principal = max(0, cost + FOOD_RESERVE - fish)
    if principal <= 0:
        return copy.deepcopy(NOOP["request"])
    purpose = "购买纤维以支持生产" if offer["good"] == "fiber" else "购买渔网以提高捕鱼产出"
    return {"action": "request", "principal": principal, "rate_bps": REQUEST_RATE_BPS, "purpose": purpose}


def _response(context: dict[str, Any]) -> dict[str, Any]:
    rules = _rules(context)
    me = _self(context)
    if not rules.get("credit_enabled", False) or _has_active_contract(context):
        return copy.deepcopy(NOOP["response"])
    available = int(me.get("fish", 0)) - FOOD_RESERVE
    if available <= 0:
        return copy.deepcopy(NOOP["response"])
    rid = str(context.get("resident_id", me.get("id", "")))
    requests = [
        request for request in context.get("requests", [])
        if request.get("status", "open") == "open"
        and request.get("borrower") != rid
        and int(request.get("principal", 0)) <= available
    ]
    requests.sort(key=lambda item: (str(item.get("id", "")), str(item.get("borrower", ""))))
    return {"request_id": str(requests[0]["id"])} if requests else copy.deepcopy(NOOP["response"])


def _purchase(context: dict[str, Any]) -> dict[str, Any]:
    offer = _useful_offer(context)
    if offer is None:
        return copy.deepcopy(NOOP["purchase"])
    fish = int(_self(context).get("fish", 0))
    price = int(offer.get("price", 0))
    if price <= 0 or fish - price < FOOD_RESERVE:
        return copy.deepcopy(NOOP["purchase"])
    return {"buys": [{"offer_id": str(offer["id"]), "quantity": 1, "max_price": price}]}


def _choose_rule(phase: str, context: dict[str, Any]) -> dict[str, Any]:
    """Return one legal, deterministic decision for an intraday phase.

    The function is intentionally total: unknown phases and uninteresting
    observations degrade to the legal no-op rather than halting a world.
    """
    if phase == "announcement":
        return _announcement(context)
    if phase == "request":
        return _request(context)
    if phase == "response":
        return _response(context)
    if phase == "purchase":
        return _purchase(context)
    return copy.deepcopy(NOOP.get(phase, {}))


def choose_rule(phase: str, context: dict[str, Any]) -> dict[str, Any]:
    return {**_choose_rule(phase, context), "allow_reuse": False}


__all__ = ["choose_rule"]
