"""Event schema validation, timestamps, and Night Watch error definitions."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

DHAKA_TZ = timezone(timedelta(hours=6))

VALID_EVENT_TYPES = frozenset({
    "SESSION_START",
    "SESSION_END",
    "RULES_UPDATE",
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
})

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

VALID_RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
VALID_ENTRY_MODES = frozenset({"ONLINE", "POS"})
VALID_VERDICTS = frozenset({"FRAUD", "LEGIT"})
VALID_SEGMENTS = frozenset({
    "STUDENT",
    "SALARIED",
    "BUSINESS",
    "ELDERLY",
    "EXPAT_FAMILY",
    "GENERAL",
})
VALID_AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
VALID_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
VALID_REASONS = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})


class NightWatchError(Exception):
    """Domain error mapped directly to HTTP status and {"error": code} body."""

    def __init__(self, status_code: int, error_code: str) -> None:
        super().__init__(error_code)
        self.status_code = status_code
        self.error_code = error_code


def is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def is_strict_number(val: Any) -> bool:
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(val)
    )


def _require_key(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise NightWatchError(400, "MISSING_FIELD")
    return obj[key]


def _require_str(obj: dict[str, Any], key: str, allow_empty: bool = False) -> str:
    val = _require_key(obj, key)
    if not isinstance(val, str):
        raise NightWatchError(400, "INVALID_FIELD")
    if not allow_empty and val == "":
        raise NightWatchError(400, "INVALID_FIELD")
    return val


def _require_nonneg_int(obj: dict[str, Any], key: str) -> int:
    val = _require_key(obj, key)
    if not is_strict_int(val) or val < 0:
        raise NightWatchError(400, "INVALID_FIELD")
    return val


def _require_pos_int(obj: dict[str, Any], key: str) -> int:
    val = _require_key(obj, key)
    if not is_strict_int(val) or val <= 0:
        raise NightWatchError(400, "INVALID_FIELD")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_key(obj, key)
    if not isinstance(val, dict):
        raise NightWatchError(400, "INVALID_FIELD")
    return val


def parse_timestamp(ts_str: Any) -> tuple[float, datetime]:
    """Parse an ISO-8601 timestamp string with timezone into (epoch_sec, dhaka_dt)."""
    if not isinstance(ts_str, str) or "T" not in ts_str:
        raise NightWatchError(400, "INVALID_FIELD")
    normalized = ts_str[:-1] + "+00:00" if ts_str.endswith("Z") else ts_str
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise NightWatchError(400, "INVALID_FIELD") from exc
    if dt.tzinfo is None:
        raise NightWatchError(400, "INVALID_FIELD")
    return dt.timestamp(), dt.astimezone(DHAKA_TZ)


def parse_optional_date(val: Any) -> date | None:
    """Parse strict YYYY-MM-DD date or None."""
    if val is None:
        return None
    if not isinstance(val, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
        raise NightWatchError(400, "INVALID_FIELD")
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise NightWatchError(400, "INVALID_FIELD") from exc


def validate_customer(event: dict[str, Any]) -> dict[str, Any]:
    cust = _require_dict(event, "customer")
    _require_str(cust, "id")
    seg = _require_str(cust, "segment")
    if seg not in VALID_SEGMENTS:
        raise NightWatchError(400, "INVALID_FIELD")
    age_band = _require_str(cust, "age_band")
    if age_band not in VALID_AGE_BANDS:
        raise NightWatchError(400, "INVALID_FIELD")
    _require_nonneg_int(cust, "account_age_days")
    _require_nonneg_int(cust, "last_active_days")
    _require_nonneg_int(cust, "avg_monthly_out")
    _require_str(cust, "home_geo")
    return cust


def validate_optional_memo(event: dict[str, Any]) -> None:
    if "memo" in event and event["memo"] is not None:
        if not isinstance(event["memo"], str):
            raise NightWatchError(400, "INVALID_FIELD")


def validate_ruleset_shape(rules_obj: Any) -> dict[str, Any]:
    if not isinstance(rules_obj, dict):
        raise NightWatchError(400, "INVALID_FIELD")
    _require_str(rules_obj, "version")
    default_obj = _require_dict(rules_obj, "default")
    dec = _require_str(default_obj, "decision")
    rsn = _require_str(default_obj, "reason")
    if dec not in VALID_DECISIONS or rsn not in VALID_REASONS:
        raise NightWatchError(400, "INVALID_FIELD")
    rules_list = _require_key(rules_obj, "rules")
    if not isinstance(rules_list, list):
        raise NightWatchError(400, "INVALID_FIELD")
    for item in rules_list:
        if not isinstance(item, dict):
            raise NightWatchError(400, "INVALID_FIELD")
        _require_str(item, "id")
        prio = _require_key(item, "priority")
        if not is_strict_int(prio):
            raise NightWatchError(400, "INVALID_FIELD")
        enabled = _require_key(item, "enabled")
        if not isinstance(enabled, bool):
            raise NightWatchError(400, "INVALID_FIELD")
        _require_str(item, "text", allow_empty=False)
    return rules_obj


def validate_envelope(raw: Any) -> tuple[str, int, str, float, datetime]:
    """Validate common envelope fields and return (session_id, seq, type, ts_epoch, dhaka_dt)."""
    if not isinstance(raw, dict):
        raise NightWatchError(400, "MALFORMED_JSON")

    session_id = _require_str(raw, "session_id")

    seq = _require_key(raw, "seq")
    if not is_strict_int(seq) or seq < 1:
        raise NightWatchError(400, "INVALID_FIELD")

    ev_type = _require_key(raw, "type")
    if not isinstance(ev_type, str):
        raise NightWatchError(400, "INVALID_FIELD")
    if ev_type not in VALID_EVENT_TYPES:
        raise NightWatchError(400, "UNKNOWN_TYPE")

    ts_raw = _require_key(raw, "ts")
    ts_epoch, dhaka_dt = parse_timestamp(ts_raw)

    recv_raw = _require_key(raw, "received_at")
    parse_timestamp(recv_raw)

    return session_id, seq, ev_type, ts_epoch, dhaka_dt


def validate_session_start_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate SESSION_START config and accounts."""
    config = _require_dict(raw, "config")
    if "night_start" in config and config["night_start"] is not None:
        parse_timestamp(config["night_start"])
    if "night_end" in config and config["night_end"] is not None:
        parse_timestamp(config["night_end"])

    _require_nonneg_int(config, "hold_capacity_per_hour")
    _require_nonneg_int(config, "gap_timeout_ms")

    accounts_raw = _require_key(config, "accounts")
    if not isinstance(accounts_raw, list) or len(accounts_raw) == 0:
        raise NightWatchError(400, "INVALID_FIELD")

    seen_acc: set[str] = set()
    for acc in accounts_raw:
        if not isinstance(acc, dict):
            raise NightWatchError(400, "INVALID_FIELD")
        acc_id = _require_str(acc, "account_id")
        _require_str(acc, "customer_id")
        _require_nonneg_int(acc, "balance")
        if acc_id in seen_acc:
            raise NightWatchError(400, "INVALID_FIELD")
        seen_acc.add(acc_id)

    rules_raw = _require_dict(config, "rules")
    validate_ruleset_shape(rules_raw)
    return config


def validate_event_payload(
    raw: dict[str, Any],
    ev_type: str,
    known_accounts: set[str],
) -> None:
    """Validate type-specific fields and account existence for non-SESSION_START events."""
    if ev_type == "SESSION_END":
        return

    if ev_type == "RULES_UPDATE":
        rules_raw = _require_dict(raw, "rules")
        validate_ruleset_shape(rules_raw)
        return

    if ev_type == "ANALYST_VERDICT":
        _require_pos_int(raw, "ref_seq")
        verdict = _require_str(raw, "verdict")
        if verdict not in VALID_VERDICTS:
            raise NightWatchError(400, "INVALID_FIELD")
        return

    # All remaining events require customer
    validate_customer(raw)

    if ev_type == "SIM_SWAP":
        return

    if ev_type == "LOGIN":
        _require_str(raw, "device_id")
        _require_str(raw, "geo")
        success = _require_key(raw, "success")
        if not isinstance(success, bool):
            raise NightWatchError(400, "INVALID_FIELD")
        return

    if ev_type == "DEVICE_CHANGE":
        _require_str(raw, "old_device_id")
        _require_str(raw, "new_device_id")
        return

    if ev_type == "PASSWORD_RESET":
        _require_str(raw, "device_id")
        _require_str(raw, "method")
        return

    if ev_type == "BENEFICIARY_ADD":
        ben = _require_dict(raw, "beneficiary")
        _require_str(ben, "account_id")
        _require_str(ben, "bank")
        _require_str(ben, "name")
        return

    # Money events
    acc_id = _require_str(raw, "account_id")
    if acc_id not in known_accounts:
        raise NightWatchError(400, "UNKNOWN_ACCOUNT")
    _require_pos_int(raw, "amount")

    if ev_type == "SALARY_CREDIT":
        _require_str(raw, "source")
        return

    if ev_type == "REMITTANCE_IN":
        _require_str(raw, "source_country")
        return

    if ev_type == "BILL_PAY":
        _require_str(raw, "biller_category")
        return

    if ev_type == "CARD_TXN":
        _require_str(raw, "card_id")
        entry_mode = _require_str(raw, "entry_mode")
        if entry_mode not in VALID_ENTRY_MODES:
            raise NightWatchError(400, "INVALID_FIELD")
        merchant = _require_dict(raw, "merchant")
        _require_str(merchant, "id")
        _require_str(merchant, "category")
        _require_str(merchant, "country")
        return

    if ev_type == "MFS_CASHOUT":
        _require_str(raw, "agent_id")
        _require_str(raw, "geo")
        validate_optional_memo(raw)
        return

    if ev_type == "TRANSFER":
        rail = _require_str(raw, "rail")
        if rail not in VALID_RAILS:
            raise NightWatchError(400, "INVALID_FIELD")
        _require_str(raw, "device_id")
        _require_str(raw, "geo")
        validate_optional_memo(raw)

        cp = _require_dict(raw, "counterparty")
        cp_acc = _require_str(cp, "account_id")
        _require_str(cp, "bank")
        _require_str(cp, "name")
        if "first_seen" not in cp:
            raise NightWatchError(400, "MISSING_FIELD")
        parse_optional_date(cp["first_seen"])

        if rail == "INTERNAL" and cp_acc not in known_accounts:
            raise NightWatchError(400, "UNKNOWN_ACCOUNT")
        return


@dataclass
class StoredEvent:
    """Canonical event record stored in seq-ordered history."""

    seq: int
    ev_type: str
    ts_epoch: float
    dhaka_dt: datetime
    payload: dict[str, Any]
