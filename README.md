# Night Watch — Real-Time Fraud Rule Engine

**BYTE CITY AI Hackathon · RUET CSE Fest 2K27 (Mission 01)**

Night Watch is a deterministic, concurrency-safe HTTP fraud rule engine built with **FastAPI** and **Python**. It processes streaming banking events per isolated night (`session_id`), compiles natural-English fraud rules on the fly, resolves out-of-order and duplicate deliveries, enforces strict ledger/hold/freeze mechanics, and returns synchronous decisions within milliseconds.

---

## Key Capabilities

- **Natural-English Rule Compiler (`app/rule_compiler.py`):** Translates spoken-English rules (including mid-night `RULES_UPDATE` hot-swaps) into exact ASTs (`all`, `any`, `not`, strict JSON types, `is_missing`, `contains_any`, `in`/`not_in`, `stop` flags, and `FREEZE` actions) with zero external LLM latency. Returns `422 COMPILATION_FAILED` on invalid rule texts while preserving the prior active ruleset.
- **Out-of-Order Buffering & Idempotency (`app/session_manager.py`):** Per-session `asyncio.Condition` synchronization buffers future `seq` events up to `gap_timeout_ms` (skipping abandoned slots with `409 STALE_SEQ`), replays duplicate deliveries identically via canonical payload matching, and rejects altered replays with `409 PAYLOAD_MISMATCH`.
- **7-Step Bank Decision Pipeline (`app/engine.py`):** Handles all 15 event types (`SESSION_START`, `SESSION_END`, `RULES_UPDATE`, `SALARY_CREDIT`, `REMITTANCE_IN`, `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`, `LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`), atomic balances, per-Dhaka-hour `HOLD` capacity, `INTERNAL` transfers, `ANALYST_VERDICT` resolution, and permanent account `FREEZE`.
- **Fact & Feature Engine (`app/features.py`):** Computes all `event.*` fields, 8 built-in facts, and 49 sliding-window `f.*` features over `seq`-ordered history, reporting only facts referenced by enabled live rules.
- **Strict Validation (`app/main.py`, `app/models.py`):** Rejects malformed JSON (including `NaN`/`Infinity`), missing/null fields, invalid types/dates, unknown event types, unknown sessions, and unknown accounts with the exact graded `400` error codes.

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Language** | Python 3.13 |
| **Web Framework** | FastAPI |
| **ASGI Server** | Uvicorn (`uvicorn[standard]`) |
| **Concurrency & State** | Python `asyncio` (`asyncio.Condition`, `asyncio.Lock`), in-memory per-session isolation |
| **Validation & Parsing** | Custom strict schema/type validators, Pydantic (`>=2.0.0`), deterministic regex/AST rule compiler |
| **Testing** | Pytest, HTTPX (`ASGITransport` async integration, concurrency & differential tests) |
| **Deployment** | Railway (Railpack, `Procfile` / `railway.json`) |

---

## AI & Development Tooling

- **Runtime Execution:** Zero external LLM API calls on the `/decide` request path — rules are compiled deterministically in-memory in sub-millisecond time to guarantee consistency and stay well within the 8-second per-request timeout.
- **AI Tools Used in Development:** **Antigravity** (Google Deepmind) and **Puku 2.8** were used during architecture design, natural-English rule compiler implementation, edge-case auditing, and automated test generation.

---

## Project Structure

| File | Responsibility |
|---|---|
| `app/main.py` | FastAPI HTTP entrypoint (`GET /health`, `POST /decide`) |
| `app/models.py` | Envelope & payload validation, strict timestamps/dates, `NightWatchError` |
| `app/session_manager.py` | Per-session isolation, OOO buffering, `gap_timeout_ms`, idempotency |
| `app/rule_compiler.py` | Deterministic natural-English to AST rule compiler |
| `app/features.py` | `event.*`, 8 built-in facts, and 49 `f.*` feature resolvers |
| `app/engine.py` | 7-step decision pipeline, ledger balances, holds, freezes, verdicts |
| `tests/` | Unit, wording, concurrency, OOO, edge-case, and differential tests |
| `Procfile` / `railway.json` | Production deployment configuration for Uvicorn / Railway |

---

## Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Returns `{"status": "ok"}` with HTTP `200` |
| `POST` | `/decide` | Validates, orders, evaluates, and synchronously returns the event decision |

---

## Local Setup & Running

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Running Tests

```bash
python -m pytest -v
```

The test suite (`tests/test_night_watch.py`, `tests/test_compiler_wording.py`, `tests/test_compiler_wording_round2.py`, and `tests/test_audit_edge_cases.py`) verifies **140 test cases** covering Night 0 replay, all 49 features, rule compiler wording variants, 30-request concurrent bursts, OOO gap timeouts, idempotency, validation errors, winning-decision `reason_codes` filtering, and randomized differential verification against a brute-force reference oracle.
