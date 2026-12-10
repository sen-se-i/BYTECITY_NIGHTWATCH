"""Per-session isolation, OOO buffering, gap timeouts, and idempotency."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from .engine import BankLedger, process_event
from .models import (
    NightWatchError,
    StoredEvent,
    validate_envelope,
    validate_event_payload,
    validate_session_start_payload,
)
from .rule_compiler import CompiledRuleset, compile_ruleset


def _canonical_payload(raw: dict[str, Any]) -> str:
    """Canonical JSON excluding delivery-only received_at for idempotency checks."""
    semantic = {k: v for k, v in raw.items() if k != "received_at"}
    return json.dumps(semantic, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class PendingSlot:
    canonical: str
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    result: tuple[int, dict[str, Any]] | None = None
    cancelled: bool = False


class SessionState:
    """Isolated runtime state for a single night (session_id)."""

    def __init__(self, session_id: str, gap_timeout_ms: int, ledger: BankLedger) -> None:
        self.session_id = session_id
        self.gap_timeout_ms = gap_timeout_ms
        self.ledger = ledger
        self.cond = asyncio.Condition()
        self.next_expected_seq: int = 1
        self.processed: dict[int, tuple[str, int, dict[str, Any]]] = {}
        self.skipped_seqs: set[int] = set()
        self.pending: dict[int, PendingSlot] = {}
        self.gap_deadline: float | None = None


class SessionManager:
    """Manages all active nights with strict isolation and concurrency safety."""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._create_lock = asyncio.Lock()

    async def handle_event(self, raw: Any) -> tuple[int, dict[str, Any]]:
        session_id, seq, ev_type, ts_epoch, dhaka_dt = validate_envelope(raw)
        canonical = _canonical_payload(raw)

        if ev_type == "SESSION_START":
            return await self._handle_session_start(
                session_id, seq, ev_type, ts_epoch, dhaka_dt, raw, canonical
            )

        session = self._sessions.get(session_id)
        if session is None:
            raise NightWatchError(400, "UNKNOWN_SESSION")

        # Validate event payload BEFORE touching sequence numbers or buffers (400 = no state change)
        validate_event_payload(raw, ev_type, set(session.ledger.balances.keys()))

        loop = asyncio.get_running_loop()

        async with session.cond:
            while True:
                # 1. Duplicate or mismatch of already-processed seq
                if seq in session.processed:
                    stored_canon, st, body = session.processed[seq]
                    if stored_canon != canonical:
                        raise NightWatchError(409, "PAYLOAD_MISMATCH")
                    return st, body

                # 2. Already abandoned seq (stale)
                if seq < session.next_expected_seq or seq in session.skipped_seqs:
                    raise NightWatchError(409, "STALE_SEQ")

                # 3. Duplicate or mismatch of currently buffered pending seq
                if seq in session.pending:
                    slot = session.pending[seq]
                    if slot.canonical != canonical:
                        raise NightWatchError(409, "PAYLOAD_MISMATCH")
                    done_ev = slot.done_event
                    while not done_ev.is_set():
                        await session.cond.wait()
                    if slot.cancelled:
                        continue
                    assert slot.result is not None
                    return slot.result

                break

            # 4. Out-of-order future seq -> buffer and wait for turn or gap_timeout_ms
            slot = PendingSlot(canonical=canonical)
            if seq > session.next_expected_seq:
                session.pending[seq] = slot
                if session.gap_deadline is None:
                    session.gap_deadline = loop.time() + (session.gap_timeout_ms / 1000.0)

                try:
                    while seq > session.next_expected_seq:
                        if session.gap_deadline is None:
                            session.gap_deadline = loop.time() + (session.gap_timeout_ms / 1000.0)
                        remaining = session.gap_deadline - loop.time()
                        if remaining <= 0:
                            # Gap timed out: skip missing seqs up to the lowest buffered seq
                            min_pending = min(session.pending.keys())
                            while session.next_expected_seq < min_pending:
                                session.skipped_seqs.add(session.next_expected_seq)
                                session.next_expected_seq += 1
                            session.gap_deadline = None
                            session.cond.notify_all()
                            continue
                        try:
                            await asyncio.wait_for(session.cond.wait(), timeout=remaining)
                        except asyncio.TimeoutError:
                            pass
                except BaseException:
                    slot.cancelled = True
                    slot.done_event.set()
                    session.pending.pop(seq, None)
                    if not session.pending:
                        session.gap_deadline = None
                    session.cond.notify_all()
                    raise

            # Now seq == session.next_expected_seq; execute atomically under session.cond
            status, body = self._execute_in_order(
                session, seq, ev_type, ts_epoch, dhaka_dt, raw
            )
            session.processed[seq] = (canonical, status, body)
            session.next_expected_seq = seq + 1

            # Finalize slot for any duplicate waiters
            slot.result = (status, body)
            slot.done_event.set()
            session.pending.pop(seq, None)

            # Reset or arm gap deadline for remaining buffered events
            if session.pending and session.next_expected_seq not in session.pending:
                session.gap_deadline = loop.time() + (session.gap_timeout_ms / 1000.0)
            else:
                session.gap_deadline = None

            session.cond.notify_all()
            return status, body

    async def _handle_session_start(
        self,
        session_id: str,
        seq: int,
        ev_type: str,
        ts_epoch: float,
        dhaka_dt: Any,
        raw: dict[str, Any],
        canonical: str,
    ) -> tuple[int, dict[str, Any]]:
        async with self._create_lock:
            existing = self._sessions.get(session_id)
            if existing is not None:
                async with existing.cond:
                    if seq in existing.processed:
                        stored_canon, st, body = existing.processed[seq]
                        if stored_canon != canonical:
                            raise NightWatchError(409, "PAYLOAD_MISMATCH")
                        return st, body
                    raise NightWatchError(409, "STALE_SEQ")

            if seq != 1:
                raise NightWatchError(400, "INVALID_FIELD")

            # Validate SESSION_START config (400 changes no state)
            config = validate_session_start_payload(raw)
            balances = {
                acc["account_id"]: acc["balance"] for acc in config["accounts"]
            }
            rules_raw = config["rules"]
            default_obj = rules_raw["default"]

            status = 200
            body: dict[str, Any] = {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            }
            try:
                compiled_ruleset = compile_ruleset(rules_raw)
            except NightWatchError as exc:
                if exc.status_code == 422:
                    compiled_ruleset = CompiledRuleset(
                        version=rules_raw["version"],
                        default_decision=default_obj["decision"],
                        default_reason=default_obj["reason"],
                        rules=[],
                    )
                    status = 422
                    body = {"error": exc.error_code}
                else:
                    raise

            ledger = BankLedger(
                balances=balances,
                hold_capacity_per_hour=config["hold_capacity_per_hour"],
                ruleset=compiled_ruleset,
            )
            session = SessionState(
                session_id=session_id,
                gap_timeout_ms=config["gap_timeout_ms"],
                ledger=ledger,
            )

            stored_ev = StoredEvent(
                seq=seq,
                ev_type=ev_type,
                ts_epoch=ts_epoch,
                dhaka_dt=dhaka_dt,
                payload=raw,
            )
            ledger.history.append(stored_ev)
            ledger.events_by_seq[seq] = stored_ev

            session.processed[seq] = (canonical, status, body)
            session.next_expected_seq = seq + 1
            self._sessions[session_id] = session
            return status, body

    def _execute_in_order(
        self,
        session: SessionState,
        seq: int,
        ev_type: str,
        ts_epoch: float,
        dhaka_dt: Any,
        raw: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        stored_ev = StoredEvent(
            seq=seq,
            ev_type=ev_type,
            ts_epoch=ts_epoch,
            dhaka_dt=dhaka_dt,
            payload=raw,
        )

        if ev_type == "RULES_UPDATE":
            try:
                new_ruleset = compile_ruleset(raw["rules"])
            except NightWatchError as exc:
                if exc.status_code == 422:
                    session.ledger.history.append(stored_ev)
                    session.ledger.events_by_seq[seq] = stored_ev
                    return 422, {"error": exc.error_code}
                raise
            session.ledger.ruleset = new_ruleset
            body = process_event(session.ledger, stored_ev)
            return 200, body

        body = process_event(session.ledger, stored_ev)
        return 200, body
