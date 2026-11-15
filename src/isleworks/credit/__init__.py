"""Pure credit request validation and deterministic matching helpers."""
from __future__ import annotations

import hashlib
from isleworks.domain import CreditIntent, LoanRequest

# Technical transport bound (JavaScript-safe integer), not an economic cap.
MAX_ENCODED_PRINCIPAL = 2**53 - 1
MAX_ENCODED_RATE_BPS = 2**53 - 1

def validate_quote(principal: int, rate_bps: int) -> None:
    if type(principal) is not int or not 0 < principal <= MAX_ENCODED_PRINCIPAL:
        raise ValueError("principal must be a positive millifish integer")
    if type(rate_bps) is not int or not 0 <= rate_bps <= MAX_ENCODED_RATE_BPS:
        raise ValueError("rate_bps must be a nonnegative encoded integer")
    if principal + principal * rate_bps // 10000 > MAX_ENCODED_PRINCIPAL:
        raise ValueError("derived due amount exceeds the technical encoding range")

def request_id(owner: str, day: int) -> str:
    return "req-" + hashlib.sha256(f"{owner}:{day}".encode()).hexdigest()[:24]

def build_request(owner: str, day: int, intent: CreditIntent) -> LoanRequest:
    if intent.action != "request":
        raise ValueError("credit intent is not a request")
    validate_quote(intent.principal, intent.rate_bps)
    rid = request_id(owner, day)
    return LoanRequest(rid, owner, intent.principal, intent.rate_bps, intent.purpose, day, day + 1)

__all__ = ["MAX_ENCODED_PRINCIPAL", "MAX_ENCODED_RATE_BPS", "validate_quote", "request_id", "build_request"]
