"""Small central ledger for atomic inventory mutations."""
from __future__ import annotations

from isleworks.domain import WorldState, LoanContract
from isleworks.market import Trade


def change_inventory(state: WorldState, resident_id: str, *, fish: int = 0, fiber: int = 0) -> None:
    resident = state.residents[resident_id]
    if resident.fish + fish < 0 or resident.fiber + fiber < 0:
        raise ValueError("inventory cannot become negative")
    resident.fish += fish
    resident.fiber += fiber


def apply_trade(state: WorldState, trade: Trade) -> None:
    if trade.quantity <= 0 or trade.price <= 0 or trade.buyer == trade.seller:
        raise ValueError("invalid trade")
    buyer = state.residents[trade.buyer]
    seller = state.residents[trade.seller]
    cost = trade.quantity * trade.price
    # Complete preflight before changing either side.
    if buyer.fish < cost:
        raise ValueError("market preflight failed")
    if trade.good == "fiber" and seller.fiber < trade.quantity:
        raise ValueError("market preflight failed")
    if trade.good == "net":
        if len(set(trade.net_ids)) != len(trade.net_ids):
            raise ValueError("duplicate net ids")
        if len(trade.net_ids) != trade.quantity or any(
            nid not in state.nets or state.nets[nid].owner != seller.id
            or state.nets[nid].durability != (50 if state.rules_version in ("0.2.0", "0.3.0") else 20) for nid in trade.net_ids
        ):
            raise ValueError("market preflight failed")
    buyer.fish -= cost
    seller.fish += cost
    if trade.good == "fiber":
        seller.fiber -= trade.quantity
        buyer.fiber += trade.quantity
    else:
        for nid in trade.net_ids:
            state.nets[nid].owner = buyer.id


def transfer_fish(state: WorldState, source: str, target: str, amount: int) -> None:
    if type(amount) is not int or amount < 0 or source == target:
        raise ValueError("invalid fish transfer")
    if state.residents[source].fish < amount:
        raise ValueError("insufficient fish")
    state.residents[source].fish -= amount
    state.residents[target].fish += amount


def issue_loan(state: WorldState, contract: LoanContract) -> None:
    if contract.id in state.contracts or contract.lender == contract.borrower or contract.principal <= 0:
        raise ValueError("invalid loan")
    if contract.lender not in state.residents or contract.borrower not in state.residents or not state.residents[contract.lender].active or not state.residents[contract.borrower].active:
        raise ValueError("loan parties must be active residents")
    if contract.lender in {c.lender for c in state.contracts.values() if c.status == "active"} | {c.borrower for c in state.contracts.values() if c.status == "active"}:
        raise ValueError("lender already has an active contract")
    if contract.borrower in {c.lender for c in state.contracts.values() if c.status == "active"} | {c.borrower for c in state.contracts.values() if c.status == "active"}:
        raise ValueError("borrower already has an active contract")
    transfer_fish(state, contract.lender, contract.borrower, contract.principal)
    state.contracts[contract.id] = contract


def apply_loan_settlements(state: WorldState, plans: list[tuple[LoanContract, int, int]]) -> None:
    """Apply repayments calculated from one pre-settlement balance snapshot."""
    snapshot = {rid: r.fish for rid, r in state.residents.items()}
    seen: set[str] = set(); totals: dict[str, int] = {}
    for contract, principal_paid, interest_paid in plans:
        if contract.id in seen or state.contracts.get(contract.id) is not contract or contract.status != "active": raise ValueError("invalid settlement plan")
        seen.add(contract.id)
        if type(principal_paid) is not int or type(interest_paid) is not int or principal_paid < 0 or interest_paid < 0: raise ValueError("invalid settlement amount")
        if principal_paid > contract.principal - contract.recovered_principal or interest_paid > contract.interest - contract.recovered_interest: raise ValueError("settlement exceeds due")
        total = principal_paid + interest_paid
        totals[contract.borrower] = totals.get(contract.borrower, 0) + total
        if totals[contract.borrower] > snapshot[contract.borrower]: raise ValueError("aggregate borrower cash shortfall")
    for contract, p, i in plans:
        total = p + i
        state.residents[contract.borrower].fish -= total; state.residents[contract.lender].fish += total
        contract.paid += total; contract.recovered_principal += p; contract.recovered_interest += i
        if contract.paid >= contract.due: contract.status = "repaid"
        else:
            contract.status = "defaulted"; contract.unpaid_principal = contract.principal - contract.recovered_principal; contract.unpaid_interest = contract.interest - contract.recovered_interest
