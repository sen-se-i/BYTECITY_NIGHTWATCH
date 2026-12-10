"""Rule evaluator and 7-step bank decision pipeline for Night Watch."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .features import KNOWN_BUILTIN_FACTS, KNOWN_FEATURES, resolve_fact
from .models import (
    MONEY_IN_TYPES,
    MONEY_TYPES,
    StoredEvent,
    is_strict_number,
)
from .rule_compiler import CompiledRule, CompiledRuleset

_DECISION_RANK = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}


@dataclass
class OpenHold:
    account_id: str
    amount: int
    rail: str | None = None
    counterparty_account_id: str | None = None


@dataclass
class BankLedger:
    """Mutable per-night state updated strictly in seq order."""

    balances: dict[str, int]
    hold_capacity_per_hour: int
    ruleset: CompiledRuleset
    frozen_accounts: set[str] = field(default_factory=set)
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    open_holds: dict[int, OpenHold] = field(default_factory=dict)
    holds_per_hour: dict[tuple[date, int], int] = field(default_factory=dict)
    history: list[StoredEvent] = field(default_factory=list)
    events_by_seq: dict[int, StoredEvent] = field(default_factory=dict)


def _json_type_tag(val: Any) -> str:
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, (int, float)):
        return "number"
    if isinstance(val, str):
        return "string"
    if val is None:
        return "null"
    return type(val).__name__


def _strict_eq(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    if _json_type_tag(a) != _json_type_tag(b):
        return False
    return a == b


def _normalize_text(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def collect_referenced_facts(ruleset: CompiledRuleset) -> list[str]:
    """Return deduplicated built-in facts and f.* features referenced by enabled rules."""
    seen: set[str] = set()
    ordered: list[str] = []

    def walk(node: dict[str, Any]) -> None:
        if "all" in node:
            for ch in node["all"]:
                walk(ch)
        elif "any" in node:
            for ch in node["any"]:
                walk(ch)
        elif "not" in node:
            walk(node["not"])
        elif "fact" in node:
            kw = node["fact"]
            if (kw in KNOWN_BUILTIN_FACTS or kw in KNOWN_FEATURES) and kw not in seen:
                seen.add(kw)
                ordered.append(kw)

    for rule in ruleset.rules:
        walk(rule.when)
    return ordered


def eval_condition(
    node: dict[str, Any],
    curr: StoredEvent,
    ledger: BankLedger,
    available_balance: int | None,
    fact_cache: dict[str, Any],
) -> bool:
    if "all" in node:
        return all(
            eval_condition(ch, curr, ledger, available_balance, fact_cache)
            for ch in node["all"]
        )
    if "any" in node:
        return any(
            eval_condition(ch, curr, ledger, available_balance, fact_cache)
            for ch in node["any"]
        )
    if "not" in node:
        return not eval_condition(node["not"], curr, ledger, available_balance, fact_cache)

    kw = node["fact"]
    op = node["op"]
    target = node.get("value")

    if kw not in fact_cache:
        fact_cache[kw] = resolve_fact(
            kw, curr, ledger.history, available_balance, ledger.confirmed_fraud_payees
        )
    val = fact_cache[kw]

    if op == "is_missing":
        return val is None

    # For every operator except is_missing, missing/null fact is ALWAYS False
    if val is None:
        return False

    if op == "eq":
        return _strict_eq(val, target)

    if op == "neq":
        if target is None or _json_type_tag(val) != _json_type_tag(target):
            return False
        return val != target

    if op in ("gt", "gte", "lt", "lte"):
        if not is_strict_number(val) or not is_strict_number(target):
            return False
        if op == "gt":
            return val > target
        if op == "gte":
            return val >= target
        if op == "lt":
            return val < target
        return val <= target

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_strict_eq(val, el) for el in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return all(not _strict_eq(val, el) for el in target)

    if op == "contains_any":
        if not isinstance(val, str) or not isinstance(target, list):
            return False
        norm_val = _normalize_text(val)
        for el in target:
            if isinstance(el, str) and _normalize_text(el) in norm_val:
                return True
        return False

    return False


def _ack_response() -> dict[str, Any]:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _apply_analyst_verdict(ledger: BankLedger, ev: StoredEvent) -> None:
    ref_seq = ev.payload["ref_seq"]
    verdict = ev.payload["verdict"]

    ref_ev = ledger.events_by_seq.get(ref_seq)
    if ref_ev is not None and ref_ev.ev_type == "TRANSFER" and verdict == "FRAUD":
        cp = ref_ev.payload.get("counterparty")
        if isinstance(cp, dict) and isinstance(cp.get("account_id"), str):
            ledger.confirmed_fraud_payees.add(cp["account_id"])

    hold = ledger.open_holds.pop(ref_seq, None)
    if hold is not None:
        if verdict == "FRAUD":
            ledger.balances[hold.account_id] += hold.amount
        elif verdict == "LEGIT":
            if hold.rail == "INTERNAL" and hold.counterparty_account_id in ledger.balances:
                ledger.balances[hold.counterparty_account_id] += hold.amount


def process_event(ledger: BankLedger, ev: StoredEvent) -> dict[str, Any]:
    """Execute the full Night Watch decision pipeline for a validated, in-order event."""
    ev_type = ev.ev_type
    payload = ev.payload

    # Non-money events bypass the 7-step money pipeline
    if ev_type not in MONEY_TYPES:
        if ev_type == "ANALYST_VERDICT":
            _apply_analyst_verdict(ledger, ev)
        ledger.history.append(ev)
        ledger.events_by_seq[ev.seq] = ev
        return _ack_response()

    acc_id: str = payload["account_id"]
    amount: int = payload["amount"]

    # Step 1: Money coming in (always credited, even if frozen)
    if ev_type in MONEY_IN_TYPES:
        ledger.balances[acc_id] += amount
        ledger.history.append(ev)
        ledger.events_by_seq[ev.seq] = ev
        return {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": ledger.balances[acc_id],
            "explanation": f"Incoming {ev_type} of {amount} credited to {acc_id}; balance is now {ledger.balances[acc_id]}.",
        }

    # Step 2: Frozen source account
    if acc_id in ledger.frozen_accounts:
        ledger.history.append(ev)
        ledger.events_by_seq[ev.seq] = ev
        return {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": ledger.balances[acc_id],
            "explanation": f"Declined {ev_type} of {amount} because account {acc_id} is frozen.",
        }

    # Step 3: Insufficient available funds
    avail_before = ledger.balances[acc_id]
    if avail_before < amount:
        ledger.history.append(ev)
        ledger.events_by_seq[ev.seq] = ev
        return {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": avail_before,
            "explanation": f"Declined {ev_type} of {amount} because available balance {avail_before} is insufficient.",
        }

    # Step 4: Rule engine
    ref_facts = collect_referenced_facts(ledger.ruleset)
    fact_cache: dict[str, Any] = {}
    facts_out: dict[str, Any] = {}
    for kw in ref_facts:
        val = resolve_fact(
            kw, ev, ledger.history, avail_before, ledger.confirmed_fraud_payees
        )
        fact_cache[kw] = val
        facts_out[kw] = val

    matched_rules: list[CompiledRule] = []
    for rule in ledger.ruleset.rules:
        if eval_condition(rule.when, ev, ledger, avail_before, fact_cache):
            matched_rules.append(rule)
            if rule.stop:
                break

    if not matched_rules:
        decision = ledger.ruleset.default_decision
        reason_codes = [ledger.ruleset.default_reason]
        matched_ids: list[str] = []
        should_freeze = False
    else:
        matched_ids = [r.id for r in matched_rules]
        decision = max(matched_rules, key=lambda r: _DECISION_RANK[r.decision]).decision
        raw_reasons: list[str] = []
        for r in matched_rules:
            if r.decision == decision and r.reason not in raw_reasons:
                raw_reasons.append(r.reason)
        non_none = [rc for rc in raw_reasons if rc != "NONE"]
        reason_codes = non_none if non_none else ["NONE"]
        should_freeze = decision == "DECLINE" and any(
            r.decision == "DECLINE" and r.freeze for r in matched_rules
        )

    # Step 5: Hold capacity (by Dhaka clock hour of the held event)
    if decision == "HOLD":
        hour_key = (ev.dhaka_dt.date(), ev.dhaka_dt.hour)
        used = ledger.holds_per_hour.get(hour_key, 0)
        if used >= ledger.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            ledger.holds_per_hour[hour_key] = used + 1

    # Step 6: Freeze action
    actions: list[dict[str, Any]] = []
    if decision == "DECLINE" and should_freeze:
        actions = [{"type": "FREEZE", "account_id": acc_id}]
        ledger.frozen_accounts.add(acc_id)

    # Step 7: Apply balance effects & store
    if decision == "APPROVE":
        ledger.balances[acc_id] -= amount
        if ev_type == "TRANSFER" and payload.get("rail") == "INTERNAL":
            cp_acc = payload["counterparty"]["account_id"]
            ledger.balances[cp_acc] += amount
    elif decision == "HOLD":
        ledger.balances[acc_id] -= amount
        cp_acc = (
            payload["counterparty"]["account_id"]
            if ev_type == "TRANSFER"
            else None
        )
        ledger.open_holds[ev.seq] = OpenHold(
            account_id=acc_id,
            amount=amount,
            rail=payload.get("rail"),
            counterparty_account_id=cp_acc,
        )

    ledger.history.append(ev)
    ledger.events_by_seq[ev.seq] = ev

    if matched_ids:
        explanation = (
            f"Decision {decision} on {ev_type} ({amount}) via matched rules {', '.join(matched_ids)} "
            f"with reasons {', '.join(reason_codes)}."
        )
    else:
        explanation = (
            f"Decision {decision} on {ev_type} ({amount}) by default policy "
            f"with reasons {', '.join(reason_codes)}."
        )

    return {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_ids,
        "actions": actions,
        "balance_after": ledger.balances[acc_id],
        "facts": facts_out,
        "explanation": explanation,
    }
