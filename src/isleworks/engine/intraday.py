"""Deterministic, resumable market and credit phases for one simulation day.

The engine deliberately does not advance ``WorldState.day``.  A runner can
persist this object between phases and perform the labour/consumption part of
the day afterwards.
"""
from __future__ import annotations

import hashlib
from typing import Any

from isleworks.credit import validate_quote
from isleworks.domain import Event, LoanContract, ScenarioConfig, WorldState
from isleworks.engine.ledger import apply_trade, issue_loan
from isleworks.market import Trade


def _tie(seed: int, day: int, value: str) -> str:
    return hashlib.sha256(f"{seed}:{day}:{value}".encode()).hexdigest()


class IntradayEngine:
    """Run announcement, credit and purchase phases without an LLM call."""

    def __init__(self, state: WorldState, config: ScenarioConfig, seed: int = 42) -> None:
        self.state = state.clone()
        self.config = config
        self.seed = int(seed)
        self.day = self.state.day + 1
        self.events: list[Event] = []
        self.offers: dict[str, dict[str, Any]] = {}
        self.demands: dict[str, dict[str, Any]] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        self._phases: set[str] = set()
        self._reserved_fiber: dict[str, int] = {}
        self._reserved_nets: set[str] = set()

    def _emit(self, phase: str, actor: str | None, data: dict[str, Any]) -> Event:
        # Per-phase sequence is derived from the current event count.  The
        # phase and actor make IDs stable and useful when inspecting a log.
        index = sum(1 for event in self.events if event.kind.startswith(phase))
        actor_part = actor or "system"
        self.state.event_seq += 1
        # Event IDs remain compatible with the existing ledger (event_seq),
        # while stable replay identity is retained explicitly in the payload.
        data = dict(data)
        data.setdefault("stable_id", f"d{self.day}-{phase}-{actor_part}-{index}")
        event = Event(f"e{self.state.event_seq}", self.day, phase, actor, data)
        self.events.append(event)
        return event

    def _fail(self, phase: str, rid: str | None, reason: str, **extra: Any) -> None:
        data = {"reason": reason, "deltas": {}}
        data.update(extra)
        self._emit(f"{phase}_failed", rid, data)

    def announce(self, decisions: dict[str, Any]) -> tuple[Event, ...]:
        if "announce" in self._phases:
            return tuple(self.events)
        for rid in sorted(decisions):
            resident = self.state.residents.get(rid)
            if resident is None or not resident.active:
                self._fail("market", rid, "resident_not_active")
                continue
            value = decisions.get(rid) or {}
            sells = value.get("sells", []) if isinstance(value, dict) else []
            buys = value.get("buys", []) if isinstance(value, dict) else []
            for index, order in enumerate(sells):
                oid = f"offer-{self.day}-{rid}-{index}"
                if not isinstance(order, dict):
                    self._fail("market", rid, "invalid_offer", offer_id=oid); continue
                good, quantity, price = order.get("good"), order.get("quantity"), order.get("price")
                net_ids = tuple(order.get("net_ids", ()))
                if good not in {"fiber", "net"} or type(quantity) is not int or quantity <= 0 or type(price) is not int or price <= 0:
                    self._fail("market", rid, "invalid_offer", offer_id=oid); continue
                if good == "fiber":
                    if net_ids or self._reserved_fiber.get(rid, 0) + quantity > resident.fiber:
                        self._fail("market", rid, "insufficient_or_reserved_inventory", offer_id=oid); continue
                    self._reserved_fiber[rid] = self._reserved_fiber.get(rid, 0) + quantity
                else:
                    fresh = 50 if self.state.rules_version != "0.1.0" else 20
                    if len(net_ids) != quantity or len(set(net_ids)) != quantity or any(
                        nid in self._reserved_nets or nid not in self.state.nets or
                        self.state.nets[nid].owner != rid or self.state.nets[nid].durability != fresh
                        for nid in net_ids
                    ):
                        self._fail("market", rid, "invalid_or_reserved_net", offer_id=oid); continue
                    self._reserved_nets.update(net_ids)
                self.offers[oid] = {"id": oid, "seller": rid, "good": good,
                                    "quantity": quantity, "remaining": quantity,
                                    "price": price, "net_ids": list(net_ids), "status": "open"}
                self._emit("market_offer", rid, {"offer_id": oid, "good": good,
                                                  "quantity": quantity, "price": price,
                                                  "net_ids": list(net_ids), "deltas": {}})
            for index, order in enumerate(buys):
                did = f"demand-{self.day}-{rid}-{index}"
                if not isinstance(order, dict) or order.get("good") not in {"fiber", "net"} or type(order.get("quantity")) is not int or order["quantity"] <= 0 or type(order.get("price")) is not int or order["price"] <= 0:
                    self._fail("market", rid, "invalid_demand", demand_id=did); continue
                demand = {"id": did, "buyer": rid, "good": order["good"],
                          "quantity": order["quantity"], "price": order["price"]}
                self.demands[did] = demand
                self._emit("market_demand", rid, {**demand, "deltas": {}})
        self._phases.add("announce")
        return tuple(self.events)

    def request_loans(self, decisions: dict[str, Any]) -> tuple[Event, ...]:
        if "announce" not in self._phases:
            raise RuntimeError("announce must complete before loan requests")
        if "request_loans" in self._phases:
            return tuple(self.events)
        for rid in sorted(decisions):
            value = decisions.get(rid)
            resident = self.state.residents.get(rid)
            if value is None or value == {} or (isinstance(value, dict) and value.get("action") == "none"):
                continue
            if resident is None or not resident.active:
                self._fail("loan_request", rid, "resident_not_active"); continue
            if not self.config.credit_enabled:
                self._fail("loan_request", rid, "credit_disabled"); continue
            if any(c.status == "active" and rid in {c.lender, c.borrower} for c in self.state.contracts.values()):
                self._fail("loan_request", rid, "active_contract_exists"); continue
            if not isinstance(value, dict):
                self._fail("loan_request", rid, "invalid_request"); continue
            principal, rate = value.get("principal"), value.get("rate_bps")
            purpose = value.get("purpose", "")
            request_id = f"loan-{self.day}-{rid}"
            try:
                if type(principal) is not int or type(rate) is not int or not isinstance(purpose, str):
                    raise ValueError("invalid request")
                validate_quote(principal, rate)
                if not 1 <= self.day <= self.config.days:
                    raise ValueError("outside scenario days")
            except ValueError as exc:
                self._fail("loan_request", rid, str(exc), request_id=request_id); continue
            request = {"id": request_id, "borrower": rid, "principal": principal,
                       "rate_bps": rate, "interest": principal * rate // 10000,
                       "due": principal + principal * rate // 10000,
                       "purpose": purpose, "request_day": self.day,
                       "expires_day": self.day, "due_day": self.day + 3,
                       "status": "open"}
            if request["due_day"] > self.config.days:
                self._fail("loan_request", rid, "maturity_outside_scenario", request_id=request_id); continue
            self.requests[request_id] = request
            self._emit("loan_request", rid, {"request_id": request_id,
                                               "principal": principal,
                                               "rate_bps": rate,
                                               "interest": request["interest"],
                                               "due": request["due"],
                                               "purpose": purpose,
                                               "deltas": {}})
        self._phases.add("request_loans")
        return tuple(self.events)

    def publish_responses(self, decisions: dict[str, str]) -> tuple[Event, ...]:
        if "request_loans" not in self._phases:
            raise RuntimeError("request_loans must complete before responses")
        if "publish_responses" in self._phases:
            return tuple(self.events)
        for rid in sorted(decisions):
            request_id = decisions.get(rid) or ""
            if request_id:
                self._emit("loan_accept", rid, {"request_id": request_id, "deltas": {}})
        self._phases.add("publish_responses")
        return tuple(self.events)

    def settle_loans(self, decisions: dict[str, str]) -> tuple[Event, ...]:
        if "request_loans" not in self._phases:
            raise RuntimeError("request_loans must complete before settle_loans")
        if "settle_loans" in self._phases:
            return tuple(self.events)
        used: set[str] = set()
        # The order in which competing lenders are considered is independent
        # of dictionary insertion order and actor naming.
        for lender in sorted(decisions, key=lambda rid: _tie(self.seed, self.day, f"{decisions[rid]}:{rid}:loan")):
            request_id = decisions.get(lender) or ""
            if not request_id:
                continue
            request = self.requests.get(request_id)
            if request is None:
                self._fail("loan_accept", lender, "unknown_request", request_id=request_id); continue
            borrower = request["borrower"]
            if request_id in used or request["status"] != "open" or lender == borrower:
                self._fail("loan_accept", lender, "request_unavailable", request_id=request_id); continue
            lender_obj = self.state.residents.get(lender)
            borrower_obj = self.state.residents.get(borrower)
            if lender_obj is None or borrower_obj is None or not lender_obj.active or not borrower_obj.active:
                self._fail("loan_accept", lender, "loan_parties_not_active", request_id=request_id); continue
            if lender_obj.fish < request["principal"]:
                self._fail("loan_accept", lender, "insufficient_funds", request_id=request_id); continue
            if any(c.status == "active" and rid in {c.lender, c.borrower} for c in self.state.contracts.values() for rid in (lender, borrower)):
                self._fail("loan_accept", lender, "active_contract_exists", request_id=request_id); continue
            contract_id = f"contract-{request_id}"
            contract = LoanContract(contract_id, request_id, lender, borrower,
                                    request["principal"], request["rate_bps"],
                                    request["interest"], request["due"], self.day,
                                    request["due_day"])
            try:
                issue_loan(self.state, contract)
            except ValueError as exc:
                self._fail("loan_accept", lender, str(exc), request_id=request_id); continue
            used.add(request_id)
            request["status"] = "funded"
            self._emit("loan_funding", lender, {"contract_id": contract_id,
                                                 "request_id": request_id, "borrower": borrower,
                                                 "principal": contract.principal,
                                                 "rate_bps": contract.rate_bps,
                                                 "interest": contract.interest, "due": contract.due,
                                                 "deltas": {lender: {"fish": -contract.principal}, borrower: {"fish": contract.principal}}})
        for request in self.requests.values():
            if request["status"] == "open":
                request["status"] = "expired"
                self._emit("loan_expired", request["borrower"], {"request_id": request["id"], "deltas": {}})
        self._phases.add("settle_loans")
        return tuple(self.events)

    def settle_purchases(self, decisions: dict[str, list[dict[str, Any]]]) -> tuple[Event, ...]:
        if "settle_loans" not in self._phases:
            raise RuntimeError("settle_loans must complete before settle_purchases")
        if "settle_purchases" in self._phases:
            return tuple(self.events)
        intents = []
        for buyer, choices in decisions.items():
            seen = set()
            for index, choice in enumerate(choices or []):
                if not isinstance(choice, dict):
                    self._fail("trade", buyer, "invalid_purchase"); continue
                offer_id = choice.get("offer_id")
                if not isinstance(offer_id, str):
                    self._fail("trade", buyer, "invalid_purchase"); continue
                if offer_id in seen:
                    self._fail("trade", buyer, "duplicate_purchase", offer_id=offer_id); continue
                seen.add(offer_id)
                intents.append((offer_id, _tie(self.seed, self.day, f"{offer_id}:{buyer}"), index, buyer, choice))
        for offer_id, _, index, buyer, choice in sorted(intents):
            offer = self.offers.get(offer_id)
            quantity, max_price = choice.get("quantity"), choice.get("max_price")
            if offer is None or offer["status"] == "sold":
                self._fail("trade", buyer, "offer_unavailable", offer_id=offer_id); continue
            if buyer == offer["seller"]:
                self._fail("trade", buyer, "self_purchase", offer_id=offer_id); continue
            if type(quantity) is not int or quantity <= 0 or type(max_price) is not int or max_price < offer["price"] or quantity > offer["remaining"]:
                self._fail("trade", buyer, "invalid_or_partial_order", offer_id=offer_id); continue
            sold = offer["quantity"] - offer["remaining"]
            net_ids = tuple(offer["net_ids"][sold:sold + quantity]) if offer["good"] == "net" else ()
            trade = Trade(f"purchase-{self.day}-{buyer}-{index}-{offer_id}", offer_id, buyer, offer["seller"], offer["good"], quantity, offer["price"], net_ids)
            try:
                apply_trade(self.state, trade)
            except ValueError as exc:
                self._fail("trade", buyer, str(exc), offer_id=offer_id); continue
            offer["remaining"] -= quantity
            offer["status"] = "sold" if offer["remaining"] == 0 else "open"
            cost = quantity * offer["price"]
            self._emit("trade", buyer, {"trade_id": trade.buy_order,
                                         "offer_id": offer_id, "seller": offer["seller"],
                                         "good": offer["good"], "quantity": quantity,
                                         "price": offer["price"],
                                         "deltas": {buyer: {"fish": -cost, **({offer["good"]: quantity} if offer["good"] == "fiber" else {})},
                                                    offer["seller"]: {"fish": cost, **({"fiber": -quantity} if offer["good"] == "fiber" else {})}}})
        self._phases.add("settle_purchases")
        return tuple(self.events)

    def to_dict(self) -> dict[str, Any]:
        return {"version": 1, "day": self.day, "seed": self.seed,
                "config": self.config.to_dict(), "state": self.state.to_dict(),
                "events": [event.to_dict() for event in self.events],
                "offers": self.offers, "demands": self.demands,
                "requests": self.requests, "phases": sorted(self._phases),
                "reserved_fiber": self._reserved_fiber,
                "reserved_nets": sorted(self._reserved_nets)}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "IntradayEngine":
        engine = cls(WorldState.from_dict(value["state"]), ScenarioConfig.from_dict(value["config"]), int(value["seed"]))
        engine.day = int(value["day"])
        engine.events = [Event(**event) for event in value.get("events", [])]
        engine.offers = dict(value.get("offers", {})); engine.demands = dict(value.get("demands", {}))
        engine.requests = dict(value.get("requests", {})); engine._phases = set(value.get("phases", []))
        engine._reserved_fiber = {str(k): int(v) for k, v in value.get("reserved_fiber", {}).items()}
        engine._reserved_nets = set(value.get("reserved_nets", []))
        return engine


__all__ = ["IntradayEngine"]
