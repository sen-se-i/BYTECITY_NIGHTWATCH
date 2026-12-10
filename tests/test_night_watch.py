"""Comprehensive test suite for Night Watch real-time fraud rule engine."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.features import KNOWN_FEATURES
from app.main import app, reset_manager
from app.rule_compiler import compile_rule_text

NIGHT_0_PATH = (
    Path(__file__).resolve().parents[2]
    / "BYTECITY_AIHackathon_RUET_CSEFEST_2K27"
    / "problem_set"
    / "Night_Watch_Night_0.json"
)


def _make_customer(
    cid: str = "C-101",
    segment: str = "SALARIED",
    age_band: str = "26-35",
    account_age_days: int = 365,
    last_active_days: int = 2,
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
    session_id: str = "S-TEST",
    accounts: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
    default: dict[str, str] | None = None,
    hold_capacity_per_hour: int = 5,
    gap_timeout_ms: int = 1500,
) -> dict[str, Any]:
    if accounts is None:
        accounts = [{"account_id": "A-101", "customer_id": "C-101", "balance": 100000}]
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
            "accounts": accounts,
            "rules": {
                "version": "R-TEST-1",
                "default": default or {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules if rules is not None else [],
            },
        },
    }


@pytest.fixture(autouse=True)
def _fresh_app() -> None:
    reset_manager()


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_health_endpoint() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
            assert resp.status_code == 200
            assert resp.json() == {"status": "ok"}

    _run(run())


def test_night_0_exact_replay_with_ooo_wave() -> None:
    data = json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Deliveries 0, 1 sequentially (seq 1, seq 2)
            for d in deliveries[:2]:
                r = await client.post("/decide", json=d["event"])
                assert r.status_code == d["status"]
                body = r.json()
                for k, v in d["body"].items():
                    if k == "explanation":
                        continue
                    assert body[k] == v, f"seq {d['event']['seq']} field {k}: {body[k]} != {v}"

            # waves: order [4, 3] -> deliver seq 4 (SIM_SWAP) BEFORE seq 3 (failed LOGIN)
            d3, d4 = deliveries[2], deliveries[3]
            assert d4["event"]["seq"] == 4
            assert d3["event"]["seq"] == 3

            async def send_d4() -> httpx.Response:
                return await client.post("/decide", json=d4["event"])

            async def send_d3() -> httpx.Response:
                await asyncio.sleep(0.05)
                return await client.post("/decide", json=d3["event"])

            r4, r3 = await asyncio.gather(send_d4(), send_d3())
            for r, d in ((r4, d4), (r3, d3)):
                assert r.status_code == d["status"]
                body = r.json()
                for k, v in d["body"].items():
                    if k == "explanation":
                        continue
                    assert body[k] == v

            # Remaining deliveries sequentially (seq 5 RULES_UPDATE, seq 6 TRANSFER, seq 7 SESSION_END)
            for d in deliveries[4:]:
                r = await client.post("/decide", json=d["event"])
                assert r.status_code == d["status"]
                body = r.json()
                for k, v in d["body"].items():
                    if k == "explanation":
                        assert isinstance(body["explanation"], str) and len(body["explanation"]) > 0
                        continue
                    assert body[k] == v, f"seq {d['event']['seq']} field {k}: {body[k]} != {v}"
                if "explanation" not in d["body"]:
                    assert "explanation" not in body
                # Ensure no extra unexpected facts or missing keys
                if "facts" in d["body"]:
                    assert set(body["facts"].keys()) == set(d["body"]["facts"].keys())
                else:
                    assert "facts" not in body

    _run(run())


def test_rule_compiler_conventions_and_422_semantics() -> None:
    # Check §1.7 groupings, empty lists, NFC/lowercase contains_any, type prefixes, unknown keyword
    r1 = compile_rule_text(
        "R-1",
        10,
        'If all of these: the event type is transfer, the memo contains any of these, ignoring case: "Cash", "বিকাশ", and it is not the case that both the amount is more than 5000 and the rail is RTGS, then hold it for the analysts as mule activity, and keep checking the rest.',
    )
    assert r1.decision == "HOLD"
    assert r1.reason == "MULE_ACTIVITY"
    assert r1.freeze is False
    assert r1.stop is False
    assert "all" in r1.when

    r2 = compile_rule_text(
        "R-2",
        20,
        'Decline it as card testing and freeze the account when either the counterparty\'s account is one of an empty list of values, which is never true, or the customer credit trust index is less than the number 1. Once that matches, don\'t check any further rules.',
    )
    assert r2.decision == "DECLINE"
    assert r2.freeze is True
    assert r2.stop is True

    r_empty = compile_rule_text(
        "R-EMPTY",
        30,
        "If all of an empty list of conditions are met, which is always true, approve it with no fraud reason, and keep checking the rest.",
    )
    assert r_empty.when == {"all": []}

    r_str_num = compile_rule_text(
        "R-STR",
        40,
        'If the memo equals the string "7000" and the customer segment is none of these: "ELDERLY", then hold it as a social engineering scam, and keep checking the rest.',
    )
    assert r_str_num.when == {
        "all": [
            {"fact": "event.memo", "op": "eq", "value": "7000"},
            {"fact": "event.customer.segment", "op": "not_in", "value": ["ELDERLY"]},
        ]
    }

    # Test 422 state semantics on SESSION_START & RULES_UPDATE
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bad_start = _session_start(
                session_id="S-422",
                rules=[{"id": "R-BAD", "priority": 10, "enabled": True, "text": "totally broken english text"}],
                default={"decision": "APPROVE", "reason": "NONE"},
            )
            r1_resp = await client.post("/decide", json=bad_start)
            assert r1_resp.status_code == 422
            assert r1_resp.json() == {"error": "COMPILATION_FAILED"}

            # Duplicate of failed SESSION_START returns same 422
            r1_dup = await client.post("/decide", json=bad_start)
            assert r1_dup.status_code == 422
            assert r1_dup.json() == {"error": "COMPILATION_FAILED"}

            # Night exists with config/accounts and empty rules -> seq 2 transfer gets default APPROVE
            tr = {
                "session_id": "S-422",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "TRANSFER",
                "customer": _make_customer(),
                "account_id": "A-101",
                "amount": 1000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            }
            r2_resp = await client.post("/decide", json=tr)
            assert r2_resp.status_code == 200
            assert r2_resp.json()["decision"] == "APPROVE"
            assert r2_resp.json()["balance_after"] == 99000

            # Valid RULES_UPDATE at seq 3
            good_upd = {
                "session_id": "S-422",
                "seq": 3,
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "type": "RULES_UPDATE",
                "rules": {
                    "version": "R-GOOD",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-HOLD-AMT",
                            "priority": 10,
                            "enabled": True,
                            "text": "If the amount is 500 or more, then hold it as mule activity, and keep checking the rest.",
                        }
                    ],
                },
            }
            assert (await client.post("/decide", json=good_upd)).status_code == 200

            # Failed RULES_UPDATE at seq 4 keeps R-GOOD in force and takes seq 4 turn
            bad_upd = {
                "session_id": "S-422",
                "seq": 4,
                "ts": "2026-12-10T22:03:00+06:00",
                "received_at": "2026-12-10T22:03:00+06:00",
                "type": "RULES_UPDATE",
                "rules": {
                    "version": "R-BAD",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [{"id": "R-X", "priority": 10, "enabled": True, "text": "invalid garbage rule"}],
                },
            }
            assert (await client.post("/decide", json=bad_upd)).status_code == 422

            tr5 = copy.deepcopy(tr)
            tr5["seq"] = 5
            tr5["ts"] = "2026-12-10T22:04:00+06:00"
            tr5["received_at"] = "2026-12-10T22:04:00+06:00"
            r5 = await client.post("/decide", json=tr5)
            assert r5.status_code == 200
            assert r5.json()["decision"] == "HOLD"
            assert r5.json()["matched_rules"] == ["R-HOLD-AMT"]

    _run(run())


def test_features_windows_inclusions_missing_and_builtins() -> None:
    assert len(KNOWN_FEATURES) == 49

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            rules = [
                {
                    "id": "R-PROBE",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If all of these: "
                        "the sum of outgoing payment (transfers, MFS cash-outs, card payments or bill payments) amounts from the same account in the 30 minutes before this event including this one is 1000000 or more, "
                        "the number of different senders (account_id) to the same payee account in the 15 minutes before this event including this one is 5 or more, "
                        "the latest transfer memo from the same account is missing or null, "
                        "the amount as a percentage of the customer's average monthly outgoing amount is 9999 or more, "
                        "the days since the customer first paid this payee is 9999 or more, "
                        "the minutes since this customer last added this payee as a beneficiary is 9999 or more, "
                        "the card maximum in f.card_max_120m is 9999 or more "
                        "then decline it as mule activity, and don't check any further rules."
                    ),
                }
            ]
            # Verify rules compile and report exact computed facts on seq 2, 3, 4
            assert (
                await client.post(
                    "/decide",
                    json=_session_start(
                        session_id="S-FEAT",
                        accounts=[
                            {"account_id": "A-101", "customer_id": "C-101", "balance": 100000},
                            {"account_id": "A-102", "customer_id": "C-102", "balance": 100000},
                        ],
                        rules=rules,
                    ),
                )
            ).status_code == 200

            # seq 2: TRANSFER with memo="first"
            tr2 = {
                "session_id": "S-FEAT",
                "seq": 2,
                "ts": "2026-12-10T22:10:00+06:00",
                "received_at": "2026-12-10T22:10:00+06:00",
                "type": "TRANSFER",
                "customer": _make_customer(avg_monthly_out=0),
                "account_id": "A-101",
                "amount": 500,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "memo": "first",
                "counterparty": {"account_id": "X-99", "bank": "B", "name": "N", "first_seen": "2026-12-01"},
            }
            r2 = (await client.post("/decide", json=tr2)).json()
            assert r2["facts"]["f.out_sum_30m_inc"] == 500
            assert r2["facts"]["f.senders_15m"] == 1
            assert r2["facts"]["f.last_memo"] is None
            assert r2["facts"]["txn.amount_pct_of_monthly_avg"] == 50000
            assert r2["facts"]["counterparty.first_seen_days"] == 9
            assert r2["facts"]["counterparty.mins_since_beneficiary_add"] is None
            assert r2["facts"]["f.card_max_120m"] is None  # TRANSFER has no card_id!

            # seq 3: BENEFICIARY_ADD at 22:12
            b3 = {
                "session_id": "S-FEAT",
                "seq": 3,
                "ts": "2026-12-10T22:12:00+06:00",
                "received_at": "2026-12-10T22:12:00+06:00",
                "type": "BENEFICIARY_ADD",
                "customer": _make_customer(avg_monthly_out=0),
                "beneficiary": {"account_id": "X-99", "bank": "B", "name": "N"},
            }
            assert (await client.post("/decide", json=b3)).status_code == 200

            # seq 4: TRANSFER from A-101 with null memo at 22:15 (3m after beneficiary add)
            tr4 = {
                "session_id": "S-FEAT",
                "seq": 4,
                "ts": "2026-12-10T22:15:00+06:00",
                "received_at": "2026-12-10T22:15:00+06:00",
                "type": "TRANSFER",
                "customer": _make_customer(avg_monthly_out=0),
                "account_id": "A-101",
                "amount": 1000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "memo": None,
                "counterparty": {"account_id": "X-99", "bank": "B", "name": "N", "first_seen": None},
            }
            r4 = (await client.post("/decide", json=tr4)).json()
            assert r4["facts"]["f.out_sum_30m_inc"] == 1500
            assert r4["facts"]["f.last_memo"] == "first"
            assert r4["facts"]["counterparty.mins_since_beneficiary_add"] == 3

            # seq 5: TRANSFER from A-102 to X-99 at 22:25 (exactly 15m from seq 2 -> both ends included!)
            tr5 = {
                "session_id": "S-FEAT",
                "seq": 5,
                "ts": "2026-12-10T22:25:00+06:00",
                "received_at": "2026-12-10T22:25:00+06:00",
                "type": "TRANSFER",
                "customer": _make_customer(cid="C-102", avg_monthly_out=1000),
                "account_id": "A-102",
                "amount": 200,
                "rail": "NPSB",
                "device_id": "D-2",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-99", "bank": "B", "name": "N", "first_seen": None},
            }
            r5 = (await client.post("/decide", json=tr5)).json()
            assert r5["facts"]["f.senders_15m"] == 2  # A-101 (at 22:10) and A-102 (at 22:25)
            assert r5["facts"]["f.last_memo"] is None

    _run(run())


def test_strict_type_and_missing_operator_semantics() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            rules = [
                # Bool != 1 (must NOT match)
                {
                    "id": "R-BOOL-NUM",
                    "priority": 10,
                    "enabled": True,
                    "text": "If counterparty.is_new equals the number 1, then decline it as card testing, and don't check any further rules.",
                },
                # neq on missing fact (memo is missing -> neq MUST be FALSE)
                {
                    "id": "R-NEQ-MISS",
                    "priority": 20,
                    "enabled": True,
                    "text": 'If the memo is not equal to "safe", then decline it as mule activity, and don\'t check any further rules.',
                },
                # not_in on missing merchant category on TRANSFER -> MUST be FALSE
                {
                    "id": "R-NOTIN-MISS",
                    "priority": 30,
                    "enabled": True,
                    "text": 'If event.merchant.category is none of these: "GROCERY", then decline it as card testing, and don\'t check any further rules.',
                },
                # not wrapping missing eq -> not(False) = True! MUST MATCH!
                {
                    "id": "R-NOT-WRAP",
                    "priority": 40,
                    "enabled": True,
                    "text": 'If it is not the case that event.merchant.category equals "GROCERY", then hold it as dormant reactivation, and don\'t check any further rules.',
                },
            ]
            assert (await client.post("/decide", json=_session_start("S-TYP", rules=rules))).status_code == 200

            tr = {
                "session_id": "S-TYP",
                "seq": 2,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "TRANSFER",
                "customer": _make_customer(),
                "account_id": "A-101",
                "amount": 500,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            }
            res = (await client.post("/decide", json=tr)).json()
            assert res["matched_rules"] == ["R-NOT-WRAP"]
            assert res["decision"] == "HOLD"
            assert res["reason_codes"] == ["DORMANT_REACTIVATION"]

    _run(run())


def test_ooo_gap_timeout_stale_idempotency_and_mismatch() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (
                await client.post(
                    "/decide", json=_session_start("S-OOO", gap_timeout_ms=150)
                )
            ).status_code == 200

            # Bad 400 at seq 2 must NOT consume seq 2!
            bad2 = {"session_id": "S-OOO", "seq": 2, "ts": "2026-12-10T22:01:00+06:00", "received_at": "2026-12-10T22:01:00+06:00", "type": "LOGIN"}
            assert (await client.post("/decide", json=bad2)).status_code == 400

            # Skip seq 2 and send seq 3 -> waits 150ms then executes!
            ev3 = {
                "session_id": "S-OOO",
                "seq": 3,
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "type": "SIM_SWAP",
                "customer": _make_customer(),
            }
            r3 = await client.post("/decide", json=ev3)
            assert r3.status_code == 200
            assert r3.json()["decision"] == "ACK"

            # Now send late seq 2 -> 409 STALE_SEQ
            ev2 = {
                "session_id": "S-OOO",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "SIM_SWAP",
                "customer": _make_customer(),
            }
            r2 = await client.post("/decide", json=ev2)
            assert r2.status_code == 409
            assert r2.json() == {"error": "STALE_SEQ"}

            # Resend seq 3 with different received_at -> idempotent repeat
            ev3_retry = copy.deepcopy(ev3)
            ev3_retry["received_at"] = "2026-12-10T22:09:00+06:00"
            r3_dup = await client.post("/decide", json=ev3_retry)
            assert r3_dup.status_code == 200
            assert r3_dup.json() == r3.json()

            # Resend seq 3 with different payload -> 409 PAYLOAD_MISMATCH
            ev3_bad = copy.deepcopy(ev3)
            ev3_bad["type"] = "LOGIN"
            ev3_bad["device_id"] = "D-X"
            ev3_bad["geo"] = "Dhaka"
            ev3_bad["success"] = True
            r3_mis = await client.post("/decide", json=ev3_bad)
            assert r3_mis.status_code == 409
            assert r3_mis.json() == {"error": "PAYLOAD_MISMATCH"}

    _run(run())


def test_concurrency_30_burst_no_overdraft_and_session_isolation() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for sid, bal in (("S-B1", 10000), ("S-B2", 50000)):
                assert (
                    await client.post(
                        "/decide",
                        json=_session_start(
                            sid,
                            accounts=[{"account_id": "A-101", "customer_id": "C-101", "balance": bal}],
                        ),
                    )
                ).status_code == 200

            async def send_tr(sid: str, seq: int, amt: int) -> httpx.Response:
                return await client.post(
                    "/decide",
                    json={
                        "session_id": sid,
                        "seq": seq,
                        "ts": "2026-12-10T22:05:00+06:00",
                        "received_at": "2026-12-10T22:05:00+06:00",
                        "type": "TRANSFER",
                        "customer": _make_customer(),
                        "account_id": "A-101",
                        "amount": amt,
                        "rail": "NPSB",
                        "device_id": "D-1",
                        "geo": "Dhaka",
                        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
                    },
                )

            # Launch 30 concurrent transfers of 1000 each on S-B1 (balance 10000 -> 10 approved, 20 INSUFFICIENT_FUNDS)
            # AND 5 concurrent transfers on S-B2 to confirm zero cross-session bleed
            tasks = [send_tr("S-B1", seq, 1000) for seq in range(2, 32)] + [
                send_tr("S-B2", seq, 1000) for seq in range(2, 7)
            ]
            resps = await asyncio.gather(*tasks)
            b1_resps = [r.json() for r in resps[:30]]
            b2_resps = [r.json() for r in resps[30:]]

            approved_b1 = [r for r in b1_resps if r["decision"] == "APPROVE"]
            declined_b1 = [r for r in b1_resps if r["decision"] == "DECLINE"]
            assert len(approved_b1) == 10
            assert len(declined_b1) == 20
            assert all(r["reason_codes"] == ["INSUFFICIENT_FUNDS"] for r in declined_b1)
            assert all(r["balance_after"] >= 0 for r in b1_resps)
            assert all(r["decision"] == "APPROVE" for r in b2_resps)
            assert min(r["balance_after"] for r in b2_resps) == 45000

    _run(run())


def test_hold_capacity_analyst_verdict_internal_transfer_and_freeze() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            rules = [
                {
                    "id": "R-FRAUD-PAYEE",
                    "priority": 5,
                    "enabled": True,
                    "text": "If this payee has been confirmed as fraud, then decline it as mule activity and freeze the account, and don't check any further rules.",
                },
                {
                    "id": "R-HOLD-ALL",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the amount is 1000 or more, then hold it for the analysts as account takeover, and keep checking the rest.",
                },
            ]
            start = _session_start(
                session_id="S-MECH",
                accounts=[
                    {"account_id": "A-101", "customer_id": "C-101", "balance": 20000},
                    {"account_id": "A-202", "customer_id": "C-202", "balance": 5000},
                ],
                rules=rules,
                hold_capacity_per_hour=2,
            )
            assert (await client.post("/decide", json=start)).status_code == 200

            def mk_tr(seq: int, ts: str, amt: int, rail: str = "NPSB", cp_acc: str = "X-1") -> dict[str, Any]:
                return {
                    "session_id": "S-MECH",
                    "seq": seq,
                    "ts": ts,
                    "received_at": ts,
                    "type": "TRANSFER",
                    "customer": _make_customer(),
                    "account_id": "A-101",
                    "amount": amt,
                    "rail": rail,
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {"account_id": cp_acc, "bank": "B", "name": "N", "first_seen": None},
                }

            # seq 2: INTERNAL transfer 3000 at 22:05 -> HOLD #1 (reserves 3000 -> A-101=17000, A-202 still 5000)
            r2 = (await client.post("/decide", json=mk_tr(2, "2026-12-10T22:05:00+06:00", 3000, "INTERNAL", "A-202"))).json()
            assert r2["decision"] == "HOLD"
            assert r2["balance_after"] == 17000

            # seq 3: external transfer 4000 at 22:10 -> HOLD #2 (reserves 4000 -> A-101=13000)
            r3 = (await client.post("/decide", json=mk_tr(3, "2026-12-10T22:10:00+06:00", 4000, "NPSB", "X-BAD"))).json()
            assert r3["decision"] == "HOLD"
            assert r3["balance_after"] == 13000

            # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> credits A-202 to 8000; hour 22 capacity stays 2/2!
            v4 = {
                "session_id": "S-MECH",
                "seq": 4,
                "ts": "2026-12-10T22:12:00+06:00",
                "received_at": "2026-12-10T22:12:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 2,
                "verdict": "LEGIT",
            }
            assert (await client.post("/decide", json=v4)).status_code == 200

            # seq 5: transfer 1000 at 22:15 -> HOLD_CAPACITY_EXCEEDED -> APPROVE! (13000 - 1000 = 12000)
            r5 = (await client.post("/decide", json=mk_tr(5, "2026-12-10T22:15:00+06:00", 1000, "NPSB", "X-OK"))).json()
            assert r5["decision"] == "APPROVE"
            assert r5["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert r5["matched_rules"] == ["R-HOLD-ALL"]
            assert r5["balance_after"] == 12000

            # seq 6: ANALYST_VERDICT FRAUD on seq 3 -> refunds 4000 (A-101=16000) and marks X-BAD confirmed fraud
            v6 = {
                "session_id": "S-MECH",
                "seq": 6,
                "ts": "2026-12-10T23:01:00+06:00",
                "received_at": "2026-12-10T23:01:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 3,
                "verdict": "FRAUD",
            }
            assert (await client.post("/decide", json=v6)).status_code == 200

            # seq 7: transfer from A-202 at 23:02 -> A-202 has 8000 (from LEGIT internal transfer!), held in hour 23 -> bal 6000
            tr7 = mk_tr(7, "2026-12-10T23:02:00+06:00", 2000, "NPSB", "X-NEW")
            tr7["account_id"] = "A-202"
            tr7["customer"] = _make_customer(cid="C-202")
            r7 = (await client.post("/decide", json=tr7)).json()
            assert r7["decision"] == "HOLD"
            assert r7["balance_after"] == 6000

            # seq 8: transfer from A-101 to X-BAD -> DECLINE + FREEZE! Balance stays 16000!
            r8 = (await client.post("/decide", json=mk_tr(8, "2026-12-10T23:05:00+06:00", 1000, "NPSB", "X-BAD"))).json()
            assert r8["decision"] == "DECLINE"
            assert r8["reason_codes"] == ["MULE_ACTIVITY"]
            assert r8["actions"] == [{"type": "FREEZE", "account_id": "A-101"}]
            assert r8["balance_after"] == 16000

            # seq 9: money-out from frozen A-101 -> Step 2 ACCOUNT_FROZEN
            r9 = (await client.post("/decide", json=mk_tr(9, "2026-12-10T23:06:00+06:00", 500, "NPSB", "X-OK"))).json()
            assert r9["decision"] == "DECLINE"
            assert r9["reason_codes"] == ["ACCOUNT_FROZEN"]
            assert r9["matched_rules"] == []
            assert "facts" not in r9

            # seq 10: SALARY_CREDIT into frozen A-101 still succeeds!
            sal10 = {
                "session_id": "S-MECH",
                "seq": 10,
                "ts": "2026-12-10T23:10:00+06:00",
                "received_at": "2026-12-10T23:10:00+06:00",
                "type": "SALARY_CREDIT",
                "customer": _make_customer(),
                "account_id": "A-101",
                "amount": 5000,
                "source": "ACME Corp",
            }
            r10 = (await client.post("/decide", json=sal10)).json()
            assert r10["decision"] == "APPROVE"
            assert r10["balance_after"] == 21000

    _run(run())


def test_validation_errors_400() -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post("/decide", content="{bad json", headers={"content-type": "application/json"})
            assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

            r = await client.post("/decide", json=[1, 2, 3])
            assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

            r = await client.post("/decide", json={"session_id": "S-1", "seq": 1, "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"})
            assert r.status_code == 400 and r.json() == {"error": "MISSING_FIELD"}

            r = await client.post("/decide", json={"session_id": "S-1", "seq": 1, "type": "WEIRD_EVENT", "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"})
            assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_TYPE"}

            r = await client.post("/decide", json={"session_id": "NO-SUCH", "seq": 2, "type": "SESSION_END", "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"})
            assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_SESSION"}

            assert (await client.post("/decide", json=_session_start("S-VAL"))).status_code == 200

            bad_acc = {
                "session_id": "S-VAL",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "BILL_PAY",
                "customer": _make_customer(),
                "account_id": "A-999",
                "amount": 100,
                "biller_category": "ELECTRICITY",
            }
            r = await client.post("/decide", json=bad_acc)
            assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_ACCOUNT"}

            bad_amt = {
                "session_id": "S-VAL",
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "BILL_PAY",
                "customer": _make_customer(),
                "account_id": "A-101",
                "amount": -5,
                "biller_category": "ELECTRICITY",
            }
            r = await client.post("/decide", json=bad_amt)
            assert r.status_code == 400 and r.json() == {"error": "INVALID_FIELD"}

            # Float avg_monthly_out -> 400 INVALID_FIELD
            bad_avg = copy.deepcopy(bad_amt)
            bad_avg["amount"] = 100
            bad_avg["customer"]["avg_monthly_out"] = 1000.5
            r = await client.post("/decide", json=bad_avg)
            assert r.status_code == 400 and r.json() == {"error": "INVALID_FIELD"}

            # SESSION_START with seq != 1 -> 400 INVALID_FIELD
            bad_start = _session_start("S-BAD-SEQ")
            bad_start["seq"] = 2
            r = await client.post("/decide", json=bad_start)
            assert r.status_code == 400 and r.json() == {"error": "INVALID_FIELD"}

    _run(run())


def test_audited_edge_cases() -> None:
    # 1. Exact AST for "whether the payee is new equals the number 1"
    r_bool_int = compile_rule_text(
        "R-BOOL-INT",
        10,
        "If whether the payee is new equals the number 1, then decline it as card testing, and don't check any further rules.",
    )
    assert r_bool_int.when == {"fact": "counterparty.is_new", "op": "eq", "value": 1}

    # 2. Negation wrapping compound group ("it is not the case that both ...")
    r_not_group = compile_rule_text(
        "R-NOT-GRP",
        10,
        "If it is not the case that both the amount is more than 5000 and the rail is RTGS, then hold it as account takeover, and keep checking the rest.",
    )
    assert r_not_group.when == {
        "not": {
            "all": [
                {"fact": "event.amount", "op": "gt", "value": 5000},
                {"fact": "event.rail", "op": "eq", "value": "RTGS"},
            ]
        }
    }

    # 3. Undefined window falls through to __unknown__.* (missing fact, never misrouted!)
    r_unk_win = compile_rule_text(
        "R-UNK-WIN",
        10,
        "If the number of MFS cash-outs from the same account in the 40 minutes before this event is 1 or more, then decline it as mule activity, and don't check any further rules.",
    )
    assert r_unk_win.when["fact"].startswith("__unknown__.")

    # 4. Aged 60 or more -> event.customer.age_band eq "60+"
    r_age60 = compile_rule_text(
        "R-AGE60",
        10,
        "If aged 60 or more, then hold it as social engineering scam, and keep checking the rest.",
    )
    assert r_age60.when == {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}

    # 5. Negative number (-5) and >32-bit integer (5000000000)
    r_big_neg = compile_rule_text(
        "R-BIGNUM",
        10,
        "If both the days since the customer first paid this payee is -5 or more and the amount is less than 5000000000, then hold it as dormant reactivation, and keep checking the rest.",
    )
    assert r_big_neg.when == {
        "all": [
            {"fact": "counterparty.first_seen_days", "op": "gte", "value": -5},
            {"fact": "event.amount", "op": "lt", "value": 5000000000},
        ]
    }

    # 6. Multi-waiter OOO gap timeout preserves exact ordering seq 3 before seq 4, then seq 2 is STALE_SEQ
    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            start = _session_start(
                "S-MULTI-OOO",
                gap_timeout_ms=150,
                rules=[
                    {
                        "id": "R-UNK",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the number of MFS cash-outs from the same account in the 40 minutes before this event is 1 or more, then decline it as mule activity, and don't check any further rules.",
                    },
                    {
                        "id": "R-BIGNUM",
                        "priority": 20,
                        "enabled": True,
                        "text": "If both the days since the customer first paid this payee is -5 or more and the amount is less than 5000000000, then hold it as dormant reactivation, and keep checking the rest.",
                    },
                ],
            )
            assert (await client.post("/decide", json=start)).status_code == 200

            # Skip seq 2; send seq 3 (1000) and seq 4 (2000) concurrently
            def mk_tr(seq: int, amt: int) -> dict[str, Any]:
                return {
                    "session_id": "S-MULTI-OOO",
                    "seq": seq,
                    "ts": "2026-12-10T22:05:00+06:00",
                    "received_at": "2026-12-10T22:05:00+06:00",
                    "type": "TRANSFER",
                    "customer": _make_customer(),
                    "account_id": "A-101",
                    "amount": amt,
                    "rail": "NPSB",
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {
                        "account_id": "X-1",
                        "bank": "B",
                        "name": "N",
                        "first_seen": "2026-12-10",
                    },
                }

            async def send3() -> httpx.Response:
                return await client.post("/decide", json=mk_tr(3, 1000))

            async def send4() -> httpx.Response:
                await asyncio.sleep(0.02)
                return await client.post("/decide", json=mk_tr(4, 2000))

            r3, r4 = await asyncio.gather(send3(), send4())
            assert r3.status_code == 200 and r4.status_code == 200
            b3, b4 = r3.json(), r4.json()
            # Balance must strictly step 100000 -> 99000 (seq 3) -> 97000 (seq 4)
            assert b3["balance_after"] == 99000
            assert b4["balance_after"] == 97000
            # Undefined window feature must NOT appear in facts; known built-in does
            assert list(b3["facts"].keys()) == ["counterparty.first_seen_days"]
            assert isinstance(b3["explanation"], str) and b3["explanation"]

            # Late seq 2 must get 409 STALE_SEQ
            r2 = await client.post("/decide", json=mk_tr(2, 500))
            assert r2.status_code == 409
            assert r2.json() == {"error": "STALE_SEQ"}

    _run(run())
