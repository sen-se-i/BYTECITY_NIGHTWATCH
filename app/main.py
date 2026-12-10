"""FastAPI HTTP entrypoint for the Night Watch real-time fraud rule engine."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .models import NightWatchError
from .session_manager import SessionManager

app = FastAPI(title="Night Watch Fraud Rule Engine", version="1.0.0")
manager = SessionManager()


def reset_manager() -> None:
    """Reset in-memory sessions (used by tests)."""
    global manager
    manager = SessionManager()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


def _reject_json_constant(constant: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {constant}")


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw_bytes = await request.body()
    try:
        payload: Any = json.loads(raw_bytes, parse_constant=_reject_json_constant)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    try:
        status_code, body = await manager.handle_event(payload)
    except NightWatchError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.error_code})

    return JSONResponse(status_code=status_code, content=body)
