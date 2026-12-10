"""Fact resolution (event.*, built-ins, and all 49 f.* features)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable

from .models import (
    MONEY_OUT_TYPES,
    StoredEvent,
    is_strict_int,
    is_strict_number,
    parse_optional_date,
)

KNOWN_EVENT_FIELDS = frozenset({
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
})

KNOWN_BUILTIN_FACTS = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})


def get_nested(payload: dict[str, Any], dotted: str) -> Any:
    """Resolve a dotted path inside an event payload, returning None if absent/null."""
    cur: Any = payload
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    if isinstance(cur, (list, dict)):
        return None
    return cur


def _same_typed_value(a: Any, b: Any) -> bool:
    """Strict equality where values of different JSON types (e.g. True vs 1) differ."""
    if a is None or b is None:
        return False
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def _typed_key(val: Any) -> tuple[type, Any]:
    """Hashable key preserving JSON type distinction (int vs bool vs float vs str)."""
    return (bool if isinstance(val, bool) else type(val), val)


@dataclass(frozen=True)
class FeatureSpec:
    kind: str  # "count", "sum", "max", "distinct", "mins_since", "latest"
    key_path: str
    event_types: frozenset[str]
    window_mins: int | None = None
    include_current: bool = False
    target_path: str | None = None
    event_filter: Callable[[dict[str, Any]], bool] | None = None


OUTGOING_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


def _filter_big_amount(p: dict[str, Any]) -> bool:
    amt = p.get("amount")
    return is_strict_number(amt) and amt >= 10000


def _filter_small_card(p: dict[str, Any]) -> bool:
    amt = p.get("amount")
    return is_strict_number(amt) and amt <= 100


def _filter_login_fail(p: dict[str, Any]) -> bool:
    return p.get("success") is False


def _filter_login_ok(p: dict[str, Any]) -> bool:
    return p.get("success") is True


def _filter_new_payee(p: dict[str, Any]) -> bool:
    cp = p.get("counterparty")
    return isinstance(cp, dict) and cp.get("first_seen") is None


FEATURE_SPECS: dict[str, FeatureSpec] = {
    "f.agents_90m": FeatureSpec("distinct", "account_id", frozenset({"MFS_CASHOUT"}), 90, True, "agent_id"),
    "f.bills_20m": FeatureSpec("count", "account_id", frozenset({"BILL_PAY"}), 20, False),
    "f.card_30m": FeatureSpec("count", "card_id", frozenset({"CARD_TXN"}), 30, False),
    "f.card_cnt_5m": FeatureSpec("count", "card_id", frozenset({"CARD_TXN"}), 5, False),
    "f.card_count_10m": FeatureSpec("count", "card_id", frozenset({"CARD_TXN"}), 10, False),
    "f.card_max_120m": FeatureSpec("max", "card_id", frozenset({"CARD_TXN"}), 120, True, "amount"),
    "f.card_max_30m": FeatureSpec("max", "card_id", frozenset({"CARD_TXN"}), 30, False, "amount"),
    "f.card_txn_15m": FeatureSpec("count", "card_id", frozenset({"CARD_TXN"}), 15, False),
    "f.cash_count_60m": FeatureSpec("count", "customer.id", frozenset({"MFS_CASHOUT"}), 60, False),
    "f.cash_max_45m": FeatureSpec("max", "account_id", frozenset({"MFS_CASHOUT"}), 45, False, "amount"),
    "f.cashouts_10m": FeatureSpec("count", "account_id", frozenset({"MFS_CASHOUT"}), 10, False),
    "f.cp_senders_30m": FeatureSpec("distinct", "counterparty.account_id", frozenset({"TRANSFER"}), 30, True, "account_id"),
    "f.cust_amt_60m": FeatureSpec("sum", "customer.id", frozenset({"TRANSFER", "LOGIN"}), 60, False, "amount"),
    "f.dev_big_60m": FeatureSpec("count", "device_id", frozenset({"TRANSFER", "MFS_CASHOUT"}), 60, False, None, _filter_big_amount),
    "f.dev_fail_30m": FeatureSpec("count", "device_id", frozenset({"LOGIN"}), 30, False, None, _filter_login_fail),
    "f.dev_people_60m": FeatureSpec("distinct", "device_id", frozenset({"LOGIN", "TRANSFER"}), 60, False, "customer.id"),
    "f.devices_60m": FeatureSpec("distinct", "customer.id", frozenset({"LOGIN"}), 60, False, "device_id"),
    "f.failed_25m": FeatureSpec("count", "customer.id", frozenset({"LOGIN"}), 25, False, None, _filter_login_fail),
    "f.last_memo": FeatureSpec("latest", "account_id", frozenset({"TRANSFER"}), None, False, "memo"),
    "f.last_out_memo": FeatureSpec("latest", "account_id", frozenset({"TRANSFER", "MFS_CASHOUT"}), None, False, "memo"),
    "f.last_reset_method": FeatureSpec("latest", "customer.id", frozenset({"PASSWORD_RESET"}), None, False, "method"),
    "f.mins_since_device_change": FeatureSpec("mins_since", "customer.id", frozenset({"DEVICE_CHANGE"}), None, False),
    "f.mins_since_fail": FeatureSpec("mins_since", "customer.id", frozenset({"LOGIN"}), None, False, None, _filter_login_fail),
    "f.mins_since_login": FeatureSpec("mins_since", "customer.id", frozenset({"LOGIN"}), None, False, None, _filter_login_ok),
    "f.mins_since_out": FeatureSpec("mins_since", "account_id", OUTGOING_TYPES, None, False),
    "f.mins_since_reset": FeatureSpec("mins_since", "customer.id", frozenset({"PASSWORD_RESET"}), None, False),
    "f.mins_since_sim_swap": FeatureSpec("mins_since", "customer.id", frozenset({"SIM_SWAP"}), None, False),
    "f.new_device": FeatureSpec("latest", "customer.id", frozenset({"DEVICE_CHANGE"}), None, False, "new_device_id"),
    "f.out_cnt_60m": FeatureSpec("count", "account_id", OUTGOING_TYPES, 60, False),
    "f.out_new_sum_90m": FeatureSpec("sum", "account_id", frozenset({"TRANSFER"}), 90, False, "amount", _filter_new_payee),
    "f.out_sum_30m_inc": FeatureSpec("sum", "account_id", OUTGOING_TYPES, 30, True, "amount"),
    "f.payers_60m": FeatureSpec("distinct", "counterparty.account_id", frozenset({"TRANSFER"}), 60, False, "account_id"),
    "f.senders_15m": FeatureSpec("distinct", "counterparty.account_id", frozenset({"TRANSFER"}), 15, True, "account_id"),
    "f.senders_to_cp_60m": FeatureSpec("distinct", "counterparty.account_id", frozenset({"TRANSFER"}), 60, True, "account_id"),
    "f.small_card_10m": FeatureSpec("count", "card_id", frozenset({"CARD_TXN"}), 10, False, None, _filter_small_card),
    "f.tr_max_60m": FeatureSpec("max", "account_id", frozenset({"TRANSFER"}), 60, False, "amount"),
}

for _n in (20, 30, 45, 60):
    FEATURE_SPECS[f"f.failed_logins_{_n}m"] = FeatureSpec(
        "count", "customer.id", frozenset({"LOGIN"}), _n, False, None, _filter_login_fail
    )

for _n in (10, 15, 20, 25, 30):
    FEATURE_SPECS[f"f.out_count_{_n}m"] = FeatureSpec(
        "count", "account_id", OUTGOING_TYPES, _n, False
    )

for _n in (15, 30, 60, 90):
    FEATURE_SPECS[f"f.out_sum_{_n}m"] = FeatureSpec(
        "sum", "account_id", OUTGOING_TYPES, _n, False, "amount"
    )

KNOWN_FEATURES = frozenset(FEATURE_SPECS.keys())
ALL_KNOWN_KEYWORDS = KNOWN_EVENT_FIELDS | KNOWN_BUILTIN_FACTS | KNOWN_FEATURES


def _compute_feature(
    spec: FeatureSpec,
    curr: StoredEvent,
    history: list[StoredEvent],
) -> Any:
    curr_key = get_nested(curr.payload, spec.key_path)
    if curr_key is None:
        return None

    candidates: list[StoredEvent] = []
    min_dt = (
        curr.dhaka_dt - timedelta(minutes=spec.window_mins)
        if spec.window_mins is not None
        else None
    )

    iterable = history if not spec.include_current else [*history, curr]
    for ev in iterable:
        if ev.ev_type not in spec.event_types:
            continue
        ev_key = get_nested(ev.payload, spec.key_path)
        if not _same_typed_value(curr_key, ev_key):
            continue
        if min_dt is not None and not (min_dt <= ev.dhaka_dt <= curr.dhaka_dt):
            continue
        if spec.event_filter is not None and not spec.event_filter(ev.payload):
            continue
        candidates.append(ev)

    if spec.kind == "count":
        return len(candidates)

    if spec.kind == "sum":
        total = 0
        for ev in candidates:
            v = get_nested(ev.payload, spec.target_path or "amount")
            if is_strict_number(v):
                total += v
        return total

    if spec.kind == "max":
        best: int | float | None = None
        for ev in candidates:
            v = get_nested(ev.payload, spec.target_path or "amount")
            if is_strict_number(v) and (best is None or v > best):
                best = v
        return best

    if spec.kind == "distinct":
        seen: set[tuple[type, Any]] = set()
        for ev in candidates:
            v = get_nested(ev.payload, spec.target_path or "")
            if v is not None:
                seen.add(_typed_key(v))
        return len(seen)

    if spec.kind == "mins_since":
        if not candidates:
            return None
        latest = max(candidates, key=lambda e: (e.dhaka_dt, e.seq))
        return int((curr.dhaka_dt - latest.dhaka_dt) // timedelta(minutes=1))

    if spec.kind == "latest":
        if not candidates:
            return None
        latest = max(candidates, key=lambda e: (e.dhaka_dt, e.seq))
        return get_nested(latest.payload, spec.target_path or "")

    return None


def _compute_builtin(
    keyword: str,
    curr: StoredEvent,
    history: list[StoredEvent],
    available_balance: int | None,
    confirmed_fraud_payees: set[str],
) -> Any:
    ev_type = curr.ev_type
    payload = curr.payload

    if keyword == "account.balance":
        return available_balance if ev_type in MONEY_OUT_TYPES else None

    if keyword == "txn.hour":
        return curr.dhaka_dt.hour if ev_type in MONEY_OUT_TYPES else None

    if keyword == "txn.geo_is_home":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        geo = get_nested(payload, "geo")
        home_geo = get_nested(payload, "customer.home_geo")
        if geo is None or home_geo is None:
            return None
        return _same_typed_value(geo, home_geo)

    if keyword == "txn.amount_pct_of_monthly_avg":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        amt = get_nested(payload, "amount")
        avg_out = get_nested(payload, "customer.avg_monthly_out")
        if not is_strict_number(amt) or not is_strict_number(avg_out):
            return None
        denom = max(1, avg_out)
        if is_strict_int(amt) and is_strict_int(avg_out):
            return (amt * 100) // denom
        return math.floor((amt * 100) / denom)

    if ev_type != "TRANSFER":
        return None

    cp_acc = get_nested(payload, "counterparty.account_id")

    if keyword == "counterparty.is_new":
        cp = payload.get("counterparty")
        if not isinstance(cp, dict) or "first_seen" not in cp:
            return None
        return cp["first_seen"] is None

    if keyword == "counterparty.first_seen_days":
        cp = payload.get("counterparty")
        if not isinstance(cp, dict) or cp.get("first_seen") is None:
            return None
        fs_date = parse_optional_date(cp["first_seen"])
        if fs_date is None:
            return None
        return (curr.dhaka_dt.date() - fs_date).days

    if keyword == "counterparty.confirmed_fraud":
        if cp_acc is None or not isinstance(cp_acc, str):
            return None
        return cp_acc in confirmed_fraud_payees

    if keyword == "counterparty.mins_since_beneficiary_add":
        cust_id = get_nested(payload, "customer.id")
        if cust_id is None or cp_acc is None:
            return None
        matches: list[StoredEvent] = []
        for ev in history:
            if ev.ev_type != "BENEFICIARY_ADD":
                continue
            if not _same_typed_value(get_nested(ev.payload, "customer.id"), cust_id):
                continue
            if _same_typed_value(get_nested(ev.payload, "beneficiary.account_id"), cp_acc):
                matches.append(ev)
        if not matches:
            return None
        latest = max(matches, key=lambda e: (e.dhaka_dt, e.seq))
        return int((curr.dhaka_dt - latest.dhaka_dt) // timedelta(minutes=1))

    return None


def resolve_fact(
    keyword: str,
    curr: StoredEvent,
    history: list[StoredEvent],
    available_balance: int | None,
    confirmed_fraud_payees: set[str],
) -> Any:
    """Resolve any keyword (event.*, built-in, f.*, or unknown -> None)."""
    if keyword in KNOWN_EVENT_FIELDS:
        return get_nested(curr.payload, keyword[len("event.") :])
    if keyword in KNOWN_BUILTIN_FACTS:
        return _compute_builtin(keyword, curr, history, available_balance, confirmed_fraud_payees)
    spec = FEATURE_SPECS.get(keyword)
    if spec is not None:
        return _compute_feature(spec, curr, history)
    return None
