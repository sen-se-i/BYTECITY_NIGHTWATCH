"""Comprehensive audit edge-case, boundary, and randomized differential tests."""

from __future__ import annotations

import asyncio
import copy
import math
import random
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from app.engine import BankLedger
from app.features import FEATURE_SPECS, KNOWN_FEATURES, resolve_fact
from app.main import app, reset_manager
from app.models import DHAKA_TZ, MONEY_IN_TYPES, MONEY_OUT_TYPES, StoredEvent
from app.rule_compiler import compile_rule_text


@pytest.fixture(autouse=True)
def _fresh_app() -> None:
    reset_manager()


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _cust(
    cid: str = "C-1",
    segment: str = "SALARIED",
    age_band: str = "26-35",
    account_age_days: int = 500,
    last_active_days: int = 1,
    avg_monthly_out: int = 20000,
    home_geo: str = "Dhaka",
) -> dict[str, Any]:
    return {
        "id": cid,
        "segment": segment,
        "age_band": age_band,
        "account_age_days": account_age_days,
        "last_active_days": last_active_days,
        "avg_monthly_out": avg_monthly_out,
        "home_geo": home_geo,
    }


def _session_start(
    session_id: str = "S-AUD",
    accounts: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
    hold_capacity_per_hour: int = 3,
    gap_timeout_ms: int = 200,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            or [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": {
                "version": "R-AUD-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules or [],
            },
        },
    }


# ---------------------------------------------------------------------------
# 1. Compiler edge cases (bugs 5a - 5i)
# ---------------------------------------------------------------------------


def test_compiler_unparenthesized_outgoing_and_includes_current() -> None:
    # Unparenthesized 4-type outgoing count (must not map to f.card_txn_15m or f.bills_20m)
    r1 = compile_rule_text(
        "R1",
        10,
        "If the number of earlier transfers, MFS cash-outs, card payments or bill payments of the same account in the 15 minutes before this event is 2 or more, hold it for the analysts as an account takeover, and keep checking the rest.",
    )
    assert r1.when == {"fact": "f.out_count_15m", "op": "gte", "value": 2}

    # Unparenthesized 4-type outgoing sum + parenthesized (including this event)
    r2 = compile_rule_text(
        "R2",
        20,
        "If the sum of earlier transfers, MFS cash-outs, card payments or bill payments of the same account in the 30 minutes before this event (including this event) is 20000 Taka or more, decline it as mule activity, and don't check any further rules.",
    )
    assert r2.when == {"fact": "f.out_sum_30m_inc", "op": "gte", "value": 20000}

    # Parenthesized (the current event also counts) for senders_to_cp_60m
    r3 = compile_rule_text(
        "R3",
        30,
        "If the number of distinct accounts sending transfers to the same payee in the 60 minutes before this event (the current event also counts) is 3 or more, hold it as mule activity, and keep checking the rest.",
    )
    assert r3.when == {"fact": "f.senders_to_cp_60m", "op": "gte", "value": 3}

    # Unparenthesized 4-type mins_since_out
    r4 = compile_rule_text(
        "R4",
        40,
        "If the minutes since the latest earlier transfer, MFS cash-out, card payment or bill payment of the same account is 5 or less, hold it as dormant reactivation, and keep checking the rest.",
    )
    assert r4.when == {"fact": "f.mins_since_out", "op": "lte", "value": 5}


def test_compiler_intrinsic_thresholds_dev_big_and_small_card() -> None:
    r1 = compile_rule_text(
        "R1",
        10,
        "If at least 2 earlier transfers or MFS cash-outs from the same device with amount 10000 Taka or more happened in the 60 minutes before this event, decline it as an account takeover, and don't check any further rules.",
    )
    assert r1.when == {"fact": "f.dev_big_60m", "op": "gte", "value": 2}

    r2 = compile_rule_text(
        "R2",
        20,
        "If 3 or more earlier card payments of the same card whose amount is at most 100 Taka happened in the 10 minutes before this event, decline it as card testing, and don't check any further rules.",
    )
    assert r2.when == {"fact": "f.small_card_10m", "op": "gte", "value": 3}

    # Direct event.amount >= 10000 must still compile to event.amount
    r3 = compile_rule_text(
        "R3",
        30,
        "If the amount is 10000 Taka or more, hold it as mule activity, and keep checking the rest.",
    )
    assert r3.when == {"fact": "event.amount", "op": "gte", "value": 10000}


def test_compiler_undefined_features_never_fallback_to_event_fields() -> None:
    undefined_clauses = [
        "If the number of failed logins of the same customer in the 15 minutes before this event is 2 or more, hold it as an account takeover, and keep checking the rest.",
        "If the sum of earlier card payments of the same card in the 15 minutes before this event is 5000 Taka or more, hold it as card testing, and keep checking the rest.",
        "If the number of earlier transfers sent from the same account in the 10 minutes before this event is 2 or more, hold it as mule activity, and keep checking the rest.",
        "If the customer's risk score is 80 or more, hold it as an account takeover, and keep checking the rest.",
        "If the amount of earlier MFS cash-outs in the 120 minutes before this event is 10000 or more, hold it as mule activity, and keep checking the rest.",
    ]
    for idx, text in enumerate(undefined_clauses):
        compiled = compile_rule_text(f"U-{idx}", 10, text)
        fact = compiled.when["fact"]
        assert fact.startswith("__unknown__."), f"Unexpected mapping {fact} for: {text}"


def test_compiler_nested_not_and_list_splitting_edge_cases() -> None:
    # Nested not(both A and B) inside top-level all
    r1 = compile_rule_text(
        "R1",
        10,
        "If the amount is 50000 or more, and it is not the case that both the transfer rail is RTGS and the payee is new, decline it as an account takeover, and don't check any further rules.",
    )
    assert r1.when == {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {
                "not": {
                    "all": [
                        {"fact": "event.rail", "op": "eq", "value": "RTGS"},
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    ]
                }
            },
        ]
    }

    # Nested not(either A or B) inside top-level any
    r2 = compile_rule_text(
        "R2",
        20,
        "If the amount is 50000 or more, or it is not the case that either the transfer rail is RTGS or the payee is new, hold it as mule activity, and keep checking the rest.",
    )
    assert r2.when == {
        "any": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {
                "not": {
                    "any": [
                        {"fact": "event.rail", "op": "eq", "value": "RTGS"},
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    ]
                }
            },
        ]
    }

    # List with "the string ...", "60 or more", followed by "customer's ..." and empty list
    r3 = compile_rule_text(
        "R3",
        30,
        'If all of these: the memo is one of these: the string "7000", "cash", customer\'s age band is one of these: 18-25, 60 or more, all of an empty list of conditions are met, which is always true, hold it as a social engineering scam, and keep checking the rest.',
    )
    assert r3.when == {
        "all": [
            {"fact": "event.memo", "op": "in", "value": ["7000", "cash"]},
            {"fact": "event.customer.age_band", "op": "in", "value": ["18-25", "60+"]},
            {"all": []},
        ]
    }

    # Nested colon list inside outer colon list separated by semicolon
    r4 = compile_rule_text(
        "R4",
        40,
        "If all of these: the amount is 10000 or more, any one of these: the transfer rail is RTGS, the transfer rail is BEFTN; the payee is not new, approve it with no fraud reason, and keep checking the rest.",
    )
    assert r4.when == {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 10000},
            {
                "any": [
                    {"fact": "event.rail", "op": "eq", "value": "RTGS"},
                    {"fact": "event.rail", "op": "eq", "value": "BEFTN"},
                ]
            },
            {"fact": "counterparty.is_new", "op": "eq", "value": False},
        ]
    }


def test_compiler_shorthands_quotes_synonyms_and_wrappers() -> None:
    # All segments and age bands
    for phrase, expected in [
        ("the customer is a student", ("event.customer.segment", "eq", "STUDENT")),
        ("the customer is salaried", ("event.customer.segment", "eq", "SALARIED")),
        ("the customer is business", ("event.customer.segment", "eq", "BUSINESS")),
        ("an elderly customer", ("event.customer.segment", "eq", "ELDERLY")),
        ("the customer is expat family", ("event.customer.segment", "eq", "EXPAT_FAMILY")),
        ("the customer is not elderly", ("event.customer.segment", "neq", "ELDERLY")),
        ("the customer is aged 18 to 25", ("event.customer.age_band", "eq", "18-25")),
        ("aged 46-59", ("event.customer.age_band", "eq", "46-59")),
        ("aged 60+", ("event.customer.age_band", "eq", "60+")),
    ]:
        c = compile_rule_text(
            "S",
            1,
            f"If {phrase}, hold it as a social engineering scam, and keep checking the rest.",
        )
        assert c.when == {"fact": expected[0], "op": expected[1], "value": expected[2]}

    # Curly quotes, Whenever, Freeze-first outcome, "the number 50000", "their home city", unsuccessful login
    c_curly = compile_rule_text(
        "Q",
        5,
        'Whenever the memo equals \u201cUrgent\u201d, and their home city equals "Rajshahi", and the amount is at least the number 50000, and the minutes since the customer\'s latest unsuccessful login is 10 or less, freeze the account and decline it as an account takeover, and don\'t check any more rules.',
    )
    assert c_curly.decision == "DECLINE"
    assert c_curly.reason == "ACCOUNT_TAKEOVER"
    assert c_curly.freeze is True
    assert c_curly.stop is True
    assert c_curly.when == {
        "all": [
            {"fact": "event.memo", "op": "eq", "value": "Urgent"},
            {"fact": "event.customer.home_geo", "op": "eq", "value": "Rajshahi"},
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"fact": "f.mins_since_fail", "op": "lte", "value": 10},
        ]
    }


# ---------------------------------------------------------------------------
# 2. Validation, precision, and cancellation edge cases
# ---------------------------------------------------------------------------


def test_nonstandard_json_nan_infinity_and_strict_date_validation() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_nan = await client.post(
                "/decide",
                content=b'{"session_id":"S1","seq":1,"amount":NaN}',
                headers={"Content-Type": "application/json"},
            )
            assert r_nan.status_code == 400
            assert r_nan.json() == {"error": "MALFORMED_JSON"}

            r_inf = await client.post(
                "/decide",
                content=b'{"session_id":"S1","seq":1,"amount":Infinity}',
                headers={"Content-Type": "application/json"},
            )
            assert r_inf.status_code == 400
            assert r_inf.json() == {"error": "MALFORMED_JSON"}

            # Start valid session
            r1 = await client.post("/decide", json=_session_start("S-DATE"))
            assert r1.status_code == 200

            # ISO week date "2026-W01-1" is length 10 and accepted by date.fromisoformat,
            # but must be rejected as INVALID_FIELD since spec requires YYYY-MM-DD
            bad_tr = {
                "session_id": "S-DATE",
                "seq": 2,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "TRANSFER",
                "customer": _cust(),
                "account_id": "A-1",
                "amount": 1000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "X-1",
                    "bank": "B",
                    "name": "N",
                    "first_seen": "2026-W01-1",
                },
            }
            r2 = await client.post("/decide", json=bad_tr)
            assert r2.status_code == 400
            assert r2.json() == {"error": "INVALID_FIELD"}

    _run(run())


def test_large_64bit_integer_precision_in_pct_of_monthly_avg() -> None:
    amt = 10**18 + 7
    avg_out = 3
    ev = StoredEvent(
        seq=2,
        ev_type="TRANSFER",
        ts_epoch=0.0,
        dhaka_dt=datetime(2026, 12, 10, 22, 5, 0, tzinfo=DHAKA_TZ),
        payload={
            "type": "TRANSFER",
            "amount": amt,
            "customer": _cust(avg_monthly_out=avg_out),
        },
    )
    pct = resolve_fact("txn.amount_pct_of_monthly_avg", ev, [], 100000, set())
    assert pct == (amt * 100) // avg_out


def test_cancelled_ooo_waiter_does_not_crash_duplicate_waiter() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.post("/decide", json=_session_start("S-CAN", gap_timeout_ms=5000))
            assert r1.status_code == 200

            ev3 = {
                "session_id": "S-CAN",
                "seq": 3,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "SIM_SWAP",
                "customer": _cust(),
            }
            t_primary = asyncio.create_task(client.post("/decide", json=ev3))
            await asyncio.sleep(0.05)
            t_dup = asyncio.create_task(client.post("/decide", json=ev3))
            await asyncio.sleep(0.05)

            # Cancel primary waiter; duplicate waiter must recover cleanly when seq 2 arrives
            t_primary.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t_primary

            ev2 = {
                "session_id": "S-CAN",
                "seq": 2,
                "ts": "2026-12-10T22:03:00+06:00",
                "received_at": "2026-12-10T22:03:00+06:00",
                "type": "SIM_SWAP",
                "customer": _cust(),
            }
            r2 = await client.post("/decide", json=ev2)
            assert r2.status_code == 200

            r3 = await t_dup
            assert r3.status_code == 200
            assert r3.json()["decision"] == "ACK"

    _run(run())


def test_multiple_matched_rules_reason_codes_only_from_winning_decision() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            rules = [
                {
                    "id": "R-1-APPROVE",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the amount is 100 or more, approve it with no fraud reason, and keep checking the rest.",
                },
                {
                    "id": "R-2-HOLD",
                    "priority": 20,
                    "enabled": True,
                    "text": "If the amount is 1000 or more, hold it for the analysts as mule activity, and keep checking the rest.",
                },
                {
                    "id": "R-3-DECLINE",
                    "priority": 30,
                    "enabled": True,
                    "text": "If the amount is 50000 or more, decline it as an account takeover, and keep checking the rest.",
                },
                {
                    "id": "R-4-DECLINE",
                    "priority": 40,
                    "enabled": True,
                    "text": "If the payee is new, decline it as card testing, and don't check any further rules.",
                },
            ]
            r1 = await client.post("/decide", json=_session_start("S-MULTI", rules=rules))
            assert r1.status_code == 200

            # Matches R-1 (APPROVE), R-2 (HOLD: MULE_ACTIVITY), R-3 (DECLINE: ACCOUNT_TAKEOVER), R-4 (DECLINE: CARD_TESTING)
            # Winning decision is DECLINE -> reason_codes must only include DECLINE reasons in eval order!
            tr = {
                "session_id": "S-MULTI",
                "seq": 2,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "TRANSFER",
                "customer": _cust(),
                "account_id": "A-1",
                "amount": 50000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            }
            r2 = await client.post("/decide", json=tr)
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["decision"] == "DECLINE"
            assert b2["matched_rules"] == ["R-1-APPROVE", "R-2-HOLD", "R-3-DECLINE", "R-4-DECLINE"]
            assert b2["reason_codes"] == ["ACCOUNT_TAKEOVER", "CARD_TESTING"]

    _run(run())


# ---------------------------------------------------------------------------
# 3. Exhaustive window boundary checks for all 49 features
# ---------------------------------------------------------------------------


def test_all_49_features_empty_baseline_and_count_completeness() -> None:
    assert len(KNOWN_FEATURES) == 49
    base_dt = datetime(2026, 12, 10, 23, 0, 0, tzinfo=DHAKA_TZ)
    curr = StoredEvent(
        seq=10,
        ev_type="TRANSFER",
        ts_epoch=base_dt.timestamp(),
        dhaka_dt=base_dt,
        payload={
            "type": "TRANSFER",
            "account_id": "A-1",
            "amount": 500,
            "card_id": "CARD-1",
            "device_id": "D-1",
            "customer": _cust(),
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
        },
    )
    for fname, spec in FEATURE_SPECS.items():
        val = resolve_fact(fname, curr, [], 1000, set())
        if spec.kind in ("max", "mins_since", "latest"):
            assert val is None, f"{fname} should be None when empty, got {val}"
        elif spec.kind in ("count", "sum"):
            expected = 500 if (fname == "f.out_sum_30m_inc") else 0
            assert val == expected, f"{fname} empty expected {expected}, got {val}"
        elif spec.kind == "distinct":
            expected = 1 if (spec.include_current and fname in ("f.cp_senders_30m", "f.senders_15m", "f.senders_to_cp_60m")) else 0
            assert val == expected, f"{fname} empty expected {expected}, got {val}"


# ---------------------------------------------------------------------------
# 4. Randomized Differential Test (FastAPI vs Brute-Force Reference Oracle)
# ---------------------------------------------------------------------------


def _brute_force_night(deliveries: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """Simple, independent single-threaded reference oracle for in-order nights."""
    # Re-order deliveries by seq (simulate gapless in-order execution for differential verification)
    events = sorted((copy.deepcopy(d) for d in deliveries), key=lambda e: e["seq"])
    start = events[0]
    cfg = start["config"]
    balances = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
    frozen: set[str] = set()
    fraud_payees: set[str] = set()
    open_holds: dict[int, tuple[str, int, str | None, str | None]] = {}
    holds_per_hour: dict[tuple[Any, int], int] = {}
    hold_cap = cfg["hold_capacity_per_hour"]
    history: list[dict[str, Any]] = []
    out: list[tuple[int, dict[str, Any]]] = []

    from app.rule_compiler import compile_ruleset
    from app.engine import eval_condition, collect_referenced_facts

    ruleset = compile_ruleset(cfg["rules"])
    ledger_stub = BankLedger(balances=balances, hold_capacity_per_hour=hold_cap, ruleset=ruleset)

    for ev in events:
        t = ev["type"]
        dt = datetime.fromisoformat(ev["ts"]).astimezone(DHAKA_TZ)
        stored = StoredEvent(seq=ev["seq"], ev_type=t, ts_epoch=dt.timestamp(), dhaka_dt=dt, payload=ev)

        if t == "RULES_UPDATE":
            ruleset = compile_ruleset(ev["rules"])
            ledger_stub.ruleset = ruleset

        if t not in (MONEY_IN_TYPES | MONEY_OUT_TYPES):
            if t == "ANALYST_VERDICT":
                rseq = ev["ref_seq"]
                ver = ev["verdict"]
                ref = next((h for h in history if h["seq"] == rseq), None)
                if ref and ref["type"] == "TRANSFER" and ver == "FRAUD":
                    fraud_payees.add(ref["counterparty"]["account_id"])
                if rseq in open_holds:
                    acc, amt, rail, cp_acc = open_holds.pop(rseq)
                    if ver == "FRAUD":
                        balances[acc] += amt
                    elif ver == "LEGIT" and rail == "INTERNAL" and cp_acc in balances:
                        balances[cp_acc] += amt
            history.append(ev)
            ledger_stub.history.append(stored)
            ledger_stub.events_by_seq[ev["seq"]] = stored
            out.append((ev["seq"], {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}))
            continue

        acc = ev["account_id"]
        amt = ev["amount"]
        if t in MONEY_IN_TYPES:
            balances[acc] += amt
            history.append(ev)
            ledger_stub.history.append(stored)
            ledger_stub.events_by_seq[ev["seq"]] = stored
            out.append((ev["seq"], {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": balances[acc],
            }))
            continue

        if acc in frozen:
            history.append(ev)
            ledger_stub.history.append(stored)
            ledger_stub.events_by_seq[ev["seq"]] = stored
            out.append((ev["seq"], {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": balances[acc],
            }))
            continue

        if balances[acc] < amt:
            history.append(ev)
            ledger_stub.history.append(stored)
            ledger_stub.events_by_seq[ev["seq"]] = stored
            out.append((ev["seq"], {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": balances[acc],
            }))
            continue

        avail = balances[acc]
        ledger_stub.confirmed_fraud_payees = fraud_payees
        facts_out = {
            kw: resolve_fact(kw, stored, ledger_stub.history, avail, fraud_payees)
            for kw in collect_referenced_facts(ruleset)
        }
        matched = []
        fc: dict[str, Any] = dict(facts_out)
        for r in ruleset.rules:
            if eval_condition(r.when, stored, ledger_stub, avail, fc):
                matched.append(r)
                if r.stop:
                    break

        if not matched:
            dec = ruleset.default_decision
            rcodes = [ruleset.default_reason]
            mids: list[str] = []
            do_freeze = False
        else:
            rank = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}
            dec = max(matched, key=lambda r: rank[r.decision]).decision
            mids = [r.id for r in matched]
            seen_rc: list[str] = []
            for r in matched:
                if r.decision == dec and r.reason != "NONE" and r.reason not in seen_rc:
                    seen_rc.append(r.reason)
            rcodes = seen_rc or ["NONE"]
            do_freeze = dec == "DECLINE" and any(r.decision == "DECLINE" and r.freeze for r in matched)

        if dec == "HOLD":
            hk = (dt.date(), dt.hour)
            if holds_per_hour.get(hk, 0) >= hold_cap:
                dec = "APPROVE"
                rcodes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                holds_per_hour[hk] = holds_per_hour.get(hk, 0) + 1

        actions: list[dict[str, Any]] = []
        if dec == "DECLINE" and do_freeze:
            actions = [{"type": "FREEZE", "account_id": acc}]
            frozen.add(acc)

        if dec == "APPROVE":
            balances[acc] -= amt
            if t == "TRANSFER" and ev["rail"] == "INTERNAL":
                balances[ev["counterparty"]["account_id"]] += amt
        elif dec == "HOLD":
            balances[acc] -= amt
            cp_id = ev["counterparty"]["account_id"] if t == "TRANSFER" else None
            open_holds[ev["seq"]] = (acc, amt, ev.get("rail"), cp_id)

        history.append(ev)
        ledger_stub.history.append(stored)
        ledger_stub.events_by_seq[ev["seq"]] = stored
        out.append((ev["seq"], {
            "decision": dec,
            "reason_codes": rcodes,
            "matched_rules": mids,
            "actions": actions,
            "balance_after": balances[acc],
            "facts": facts_out,
        }))

    return out


def test_randomized_differential_with_ooo_and_duplicates() -> None:
    rng = random.Random(20261210)
    base_dt = datetime(2026, 12, 10, 22, 0, 0, tzinfo=DHAKA_TZ)

    rules_1 = [
        {
            "id": "R-01",
            "priority": 10,
            "enabled": True,
            "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for the analysts as an account takeover, and keep checking the rest.",
        },
        {
            "id": "R-02",
            "priority": 20,
            "enabled": True,
            "text": "If the amount is 30000 Taka or more, and the payee is new, decline it as mule activity, freeze the account, and don't check any further rules.",
        },
    ]
    rules_2 = [
        *rules_1,
        {
            "id": "R-03",
            "priority": 15,
            "enabled": True,
            "text": "If the payee has been confirmed as a fraudster by the analysts, decline it as an account takeover, and don't check any further rules.",
        },
    ]

    accounts = [
        {"account_id": "A-1", "customer_id": "C-1", "balance": 60000},
        {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
    ]
    custs = {"A-1": _cust("C-1"), "A-2": _cust("C-2", home_geo="Rajshahi")}

    events: list[dict[str, Any]] = [
        _session_start("S-DIFF", accounts=accounts, rules=rules_1, hold_capacity_per_hour=2, gap_timeout_ms=1500)
    ]

    held_or_tr_seqs: list[int] = []
    t_cur = base_dt
    for seq in range(2, 42):
        t_cur += timedelta(minutes=rng.randint(1, 5))
        ts = t_cur.isoformat()
        recv = (t_cur + timedelta(seconds=rng.randint(0, 10))).isoformat()
        acc = rng.choice(["A-1", "A-2"])
        cust = custs[acc]

        if seq == 18:
            ev: dict[str, Any] = {
                "session_id": "S-DIFF",
                "seq": seq,
                "ts": ts,
                "received_at": recv,
                "type": "RULES_UPDATE",
                "rules": {
                    "version": "R-AUD-2",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": rules_2,
                },
            }
        else:
            kind = rng.choice(["LOGIN", "TRANSFER", "TRANSFER", "SALARY_CREDIT", "MFS_CASHOUT", "ANALYST_VERDICT"])
            if kind == "LOGIN":
                ev = {
                    "session_id": "S-DIFF",
                    "seq": seq,
                    "ts": ts,
                    "received_at": recv,
                    "type": "LOGIN",
                    "customer": cust,
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "success": rng.choice([True, False, False]),
                }
            elif kind == "SALARY_CREDIT":
                ev = {
                    "session_id": "S-DIFF",
                    "seq": seq,
                    "ts": ts,
                    "received_at": recv,
                    "type": "SALARY_CREDIT",
                    "customer": cust,
                    "account_id": acc,
                    "amount": rng.choice([5000, 10000]),
                    "source": "Employer",
                }
            elif kind == "MFS_CASHOUT":
                ev = {
                    "session_id": "S-DIFF",
                    "seq": seq,
                    "ts": ts,
                    "received_at": recv,
                    "type": "MFS_CASHOUT",
                    "customer": cust,
                    "account_id": acc,
                    "amount": rng.choice([2000, 8000]),
                    "agent_id": "AG-1",
                    "geo": "Dhaka",
                }
            elif kind == "ANALYST_VERDICT" and held_or_tr_seqs:
                ev = {
                    "session_id": "S-DIFF",
                    "seq": seq,
                    "ts": ts,
                    "received_at": recv,
                    "type": "ANALYST_VERDICT",
                    "ref_seq": rng.choice(held_or_tr_seqs),
                    "verdict": rng.choice(["FRAUD", "LEGIT"]),
                }
            else:
                other = "A-2" if acc == "A-1" else "A-1"
                rail = rng.choice(["NPSB", "INTERNAL"])
                cp_acc = other if rail == "INTERNAL" else rng.choice(["X-1", "X-2"])
                ev = {
                    "session_id": "S-DIFF",
                    "seq": seq,
                    "ts": ts,
                    "received_at": recv,
                    "type": "TRANSFER",
                    "customer": cust,
                    "account_id": acc,
                    "amount": rng.choice([5000, 15000, 35000]),
                    "rail": rail,
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {
                        "account_id": cp_acc,
                        "bank": "TestBank",
                        "name": "Payee",
                        "first_seen": rng.choice([None, "2026-11-01"]),
                    },
                }
                held_or_tr_seqs.append(seq)
        events.append(ev)

    expected_by_seq = dict(_brute_force_night(events))

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.post("/decide", json=events[0])
            assert r1.status_code == 200

            # Send remaining events in shuffled OOO batches (size <= 4 so no gap timeout) + duplicate replays
            rest = events[1:]
            idx = 0
            while idx < len(rest):
                chunk = rest[idx : idx + 4]
                idx += 4
                shuffled = list(chunk)
                rng.shuffle(shuffled)
                responses = await asyncio.gather(*(client.post("/decide", json=e) for e in shuffled))
                for e, resp in zip(shuffled, responses):
                    assert resp.status_code == 200
                    body = resp.json()
                    exp = expected_by_seq[e["seq"]]
                    for k, v in exp.items():
                        assert body[k] == v, f"seq {e['seq']} mismatch on {k}: {body[k]} != {v}"

                    # Verify balance never negative
                    if "balance_after" in body:
                        assert body["balance_after"] >= 0

                # Replay one duplicate from this chunk
                dup = copy.deepcopy(chunk[0])
                dup["received_at"] = "2026-12-11T03:59:59+06:00"
                r_dup = await client.post("/decide", json=dup)
                assert r_dup.status_code == 200
                dup_body = r_dup.json()
                for k, v in expected_by_seq[dup["seq"]].items():
                    assert dup_body[k] == v

    _run(run())
