"""Step event recording, AI trace serialization, artifact persistence, and usage aggregation."""

from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from ._utils import canonical
from .agent_support import trace_value
from .errors import E2EError
from .types import StepRecord

MAX_STEP_EVENTS = 500
MAX_TRACE_COLUMN_BYTES = 262144


def merge_usage_entry(target: dict[str, Any], usage: dict[str, Any]) -> None:
    """Merge one model call's usage metrics into a step or session usage dictionary."""
    for key, value in usage.items():
        if value is None:
            continue
        if key == "peak_prompt_tokens":
            target[key] = max(target.get(key, 0), value)
        elif key == "observation_bytes":
            target[key] = target.get(key, 0) + value
        elif key == "token_accounting":
            if value == "adapter-upper-bound":
                target[key] = "adapter-upper-bound"
            elif key not in target:
                target[key] = value
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            target[key] = round(target.get(key, 0) + value, 6)


def aggregate_session_usage(steps: list[StepRecord]) -> dict[str, Any]:
    """Aggregate model spend across every recorded step in a session."""
    total: dict[str, Any] = {}
    for step in steps:
        merge_usage_entry(total, step.model_usage)
    return total


def append_step_event(
    row: StepRecord | None,
    *,
    ledger: Any,
    step_started: float,
    category: str,
    started: float,
    details: dict[str, Any],
) -> None:
    """Append one redacted diagnostic event to ``row.events``, bounded to 500 entries."""
    if row is None:
        return
    if len(row.events) >= MAX_STEP_EVENTS:
        if len(row.events) == MAX_STEP_EVENTS:
            row.events.append({"category": "diagnostic", "omitted": 0})
        row.events[-1]["omitted"] += 1
        return
    payload = {
        "category": category,
        "at_ms": round((started - step_started) * 1000),
        "duration_ms": round((time.monotonic() - started) * 1000),
        **details,
    }
    row.events.append(ledger.redact_fragments(trace_value(payload)))


def _encode_trace_column(value: Any) -> str | None:
    if value is None:
        return None
    serialized = canonical(trace_value(value))
    if len(serialized.encode()) > MAX_TRACE_COLUMN_BYTES:
        return canonical({"truncated": True, "bytes": len(serialized.encode())})
    return serialized


def _ensure_trace_run(session: Any, row: StepRecord, started_at: str) -> str:
    if session._trace_run is None:
        session._trace_run = str(uuid4())
        session._model_trace["runs"].append(
            {
                "id": session._trace_run,
                "started_at": started_at,
                "parent_run_id": None,
                "parent_step_id": None,
                "function_id": f"{session._identity['test']} {row.api} {row.instruction[:80]}",
                "e2e": {
                    "test": session._identity["test"],
                    "agent": session.config.name,
                    "api": row.api,
                    "label": row.instruction,
                },
            }
        )
    return session._trace_run


def _encode_trace_columns(request: dict[str, Any], answer: Any, error: dict[str, Any] | None, wire: dict[str, Any]) -> dict[str, Any]:
    output = wire.get("output", answer)
    usage = output.get("usage") if isinstance(output, dict) else None
    try:
        return {
            "input": _encode_trace_column(wire.get("input", {"prompt": [request]})),
            "output": _encode_trace_column(output),
            "usage": _encode_trace_column(usage),
            "error": _encode_trace_column(error),
        }
    except (ValueError, E2EError):
        return {"input": "{}", "output": None, "usage": None, "error": '{"code":"TRACE_SERIALIZATION_FAILED"}'}


def record_model_trace_step(
    session: Any,
    *,
    row: StepRecord,
    executor: Any,
    request: dict[str, Any],
    answer: Any,
    error: dict[str, Any] | None,
    started: float,
    started_at: str,
    wire: dict[str, Any],
) -> None:
    """Record a model call event and, when tracing is enabled, append an AI trace step."""
    provider = getattr(executor, "endpoint", None)
    source = type(executor).__name__
    model = getattr(executor, "model", source)
    session._event(
        "model",
        started,
        source=source,
        model=model,
        request_bytes=len(canonical(request).encode()),
        vision=bool(request.get("screenshot")),
        outcome=error.get("code") if error else "received",
    )
    if session._model_trace is None:
        return
    run_id = _ensure_trace_run(session, row, started_at)
    try:
        host = urlsplit(provider).hostname if isinstance(provider, str) else None
    except ValueError:
        host = None
    session._model_trace["steps"].append(
        {
            "id": str(uuid4()),
            "run_id": run_id,
            "step_number": row.model_calls - 1,
            "type": "generate",
            "model_id": model,
            "provider": host or source,
            "started_at": started_at,
            "duration_ms": round((time.monotonic() - started) * 1000),
            **_encode_trace_columns(request, answer, error, wire),
        }
    )


def write_session_artifacts(
    artifacts_dir: Path | None,
    *,
    steps: list[StepRecord],
    model_trace: dict[str, list[dict[str, Any]]] | None,
    ledger: Any,
) -> None:
    """Persist redacted ``steps.json`` and optional ``ai-trace.json`` into ``artifacts_dir``."""
    if not artifacts_dir:
        return
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    steps_payload = ledger.redact_fragments(trace_value([asdict(step) for step in steps]))
    (artifacts_dir / "steps.json").write_text(canonical(steps_payload) + "\n", encoding="utf-8")
    if model_trace is None:
        return
    for item in model_trace["steps"]:
        for key in ("input", "output", "usage", "error"):
            if item[key] is not None:
                item[key] = canonical(ledger.redact_fragments(json.loads(item[key])))
    trace = {
        "runs": ledger.redact_fragments(model_trace["runs"]),
        "steps": [
            dict(
                ledger.redact_fragments(
                    {k: v for k, v in item.items() if k not in {"input", "output", "usage", "error"}}
                ),
                **{k: item[k] for k in ("input", "output", "usage", "error")},
            )
            for item in model_trace["steps"]
        ],
    }
    (artifacts_dir / "ai-trace.json").write_text(canonical(trace) + "\n", encoding="utf-8")
