"""The single door every P06 LLM request goes through (G2, plan task 3.3).

It enforces, in this order, before any network traffic:

1. the paid-call switches (``OPENAI_API_KEY``, ``LLM_ALLOW_PAID_CALLS`` and the
   ``llm`` app_config block being enabled with a model and its prices);
2. the per-day and per-stock-per-day call caps;
3. the monthly budget, counting this call at its worst case (the whole prompt
   plus ``max_output_tokens``).

Then it sends one structured-output request, retries rate limits and server
errors with backoff, checks the reply against the JSON schema, and writes one
``llm_calls`` row whatever happened, so the ledger the caps read is complete.

The transport is injectable so tests and replays never touch the network.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import time
from typing import Any, Callable

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..models import LlmCall
from .config_service import get_config

Transport = Callable[[str, dict[str, str], dict[str, Any], float], httpx.Response]

RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}
CHARS_PER_TOKEN = 3  # conservative: overestimates tokens, so the budget check errs safe


class LlmBlocked(RuntimeError):
    """The call was not sent: switched off, over a cap, or over budget."""


class LlmFailed(RuntimeError):
    """The call was sent but produced no usable, schema-valid answer."""

    def __init__(self, message: str, call_id: int | None = None):
        super().__init__(message)
        self.call_id = call_id


@dataclass
class LlmResult:
    data: dict[str, Any]
    call_id: int
    model: str
    cost_usd: float


def _default_transport(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> httpx.Response:
    return httpx.post(url, headers=headers, json=body, timeout=timeout)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _price(cfg: dict[str, Any], input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * float(cfg["input_usd_per_million_tokens"])
        + output_tokens * float(cfg["output_usd_per_million_tokens"])
    ) / 1_000_000


def readiness(cfg: dict[str, Any] | None = None) -> list[str]:
    """Reasons a call would be refused before the caps; empty means ready."""

    cfg = cfg or {}
    reasons = []
    if not settings.openai_api_key:
        reasons.append("OPENAI_API_KEY is not set")
    if not settings.llm_allow_paid_calls:
        reasons.append("LLM_ALLOW_PAID_CALLS is not true")
    if not cfg.get("enabled"):
        reasons.append("app_config llm.enabled is false")
    if cfg.get("provider") != "openai":
        reasons.append(f"unsupported provider: {cfg.get('provider')}")
    if not cfg.get("model"):
        reasons.append("app_config llm.model is empty")
    for key in ("input_usd_per_million_tokens", "output_usd_per_million_tokens"):
        if not isinstance(cfg.get(key), (int, float)) or cfg.get(key) <= 0:
            reasons.append(f"app_config llm.{key} is not set, so the budget cannot be enforced")
    return reasons


def usage_summary(session: Session, now: datetime | None = None, stock_id: int | None = None) -> dict[str, Any]:
    now = now or _utcnow()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    sent = LlmCall.status != "blocked"
    calls_today = session.query(func.count(LlmCall.id)).filter(sent, LlmCall.created_at >= day_start).scalar() or 0
    stock_calls_today = 0
    if stock_id is not None:
        stock_calls_today = (
            session.query(func.count(LlmCall.id))
            .filter(sent, LlmCall.created_at >= day_start, LlmCall.stock_id == stock_id)
            .scalar()
            or 0
        )
    month_cost = (
        session.query(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
        .filter(LlmCall.created_at >= month_start)
        .scalar()
        or 0.0
    )
    return {"calls_today": calls_today, "stock_calls_today": stock_calls_today, "month_cost_usd": float(month_cost)}


def call_structured(
    session: Session,
    *,
    purpose: str,
    messages: list[dict[str, str]],
    schema: dict[str, Any],
    schema_name: str,
    stock_id: int | None = None,
    transport: Transport | None = None,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> LlmResult:
    cfg = get_config(session, "llm") or {}
    model = str(cfg.get("model") or "")
    request_hash = hashlib.sha256(
        json.dumps({"model": model, "messages": messages, "schema": schema}, sort_keys=True).encode("utf-8")
    ).hexdigest()

    def record(status: str, **fields) -> LlmCall:
        row = LlmCall(
            stock_id=stock_id, purpose=purpose, provider=str(cfg.get("provider") or ""), model=model,
            status=status, request_hash=request_hash, schema_name=schema_name,
            created_at=now or _utcnow(), **fields,
        )
        session.add(row)
        session.flush()
        return row

    reasons = readiness(cfg)
    if reasons:
        record("blocked", error="; ".join(reasons))
        raise LlmBlocked("; ".join(reasons))

    usage = usage_summary(session, now, stock_id)
    if usage["calls_today"] >= int(cfg["max_calls_per_day"]):
        record("blocked", error="daily call cap reached")
        raise LlmBlocked("daily call cap reached")
    if stock_id is not None and usage["stock_calls_today"] >= int(cfg["max_calls_per_stock_per_day"]):
        record("blocked", error="per-stock daily call cap reached")
        raise LlmBlocked("per-stock daily call cap reached")
    max_output = int(cfg["max_output_tokens"])
    prompt_chars = sum(len(m.get("content", "")) for m in messages) + len(json.dumps(schema))
    worst_case = _price(cfg, prompt_chars // CHARS_PER_TOKEN + 1, max_output) * (int(cfg["max_retries"]) + 1)
    if usage["month_cost_usd"] + worst_case > float(cfg["monthly_budget_usd"]):
        record("blocked", error=f"monthly budget: spent {usage['month_cost_usd']:.4f}, this call up to {worst_case:.4f}")
        raise LlmBlocked("monthly budget would be exceeded")

    send = transport or _default_transport
    url = str(cfg.get("api_base") or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"}
    body = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max_output,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "schema": schema, "strict": True},
        },
    }

    attempts, input_tokens, output_tokens, last_error = 0, 0, 0, None
    for attempt in range(int(cfg["max_retries"]) + 1):
        attempts = attempt + 1
        try:
            response = send(url, headers, body, float(cfg["timeout_seconds"]))
        except httpx.HTTPError as exc:
            last_error = f"transport: {exc.__class__.__name__}"
            sleep(2 ** attempt)
            continue
        if response.status_code in RETRYABLE_STATUS:
            last_error = f"http {response.status_code}"
            sleep(2 ** attempt)
            continue
        if response.status_code >= 400:
            last_error = f"http {response.status_code}: {response.text[:300]}"
            break
        payload = response.json()
        usage_block = payload.get("usage") or {}
        input_tokens += int(usage_block.get("prompt_tokens") or 0)
        output_tokens += int(usage_block.get("completion_tokens") or 0)
        cost = _price(cfg, input_tokens, output_tokens)
        try:
            message = payload["choices"][0]["message"]
            if message.get("refusal"):
                raise ValueError(f"refusal: {message['refusal'][:200]}")
            data = json.loads(message["content"])
            problems = validate(data, schema)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            problems = [str(exc)]
            data = None
        if problems:
            row = record("invalid_output", attempts=attempts, input_tokens=input_tokens,
                         output_tokens=output_tokens, cost_usd=cost, error="; ".join(problems)[:2000])
            raise LlmFailed(f"call {row.id}: output failed schema: {problems[:3]}", row.id)
        row = record("ok", attempts=attempts, input_tokens=input_tokens, output_tokens=output_tokens,
                     cost_usd=cost, response_json=json.dumps(data, ensure_ascii=False))
        return LlmResult(data=data, call_id=row.id, model=model, cost_usd=cost)

    row = record("error", attempts=attempts, input_tokens=input_tokens, output_tokens=output_tokens,
                 cost_usd=_price(cfg, input_tokens, output_tokens), error=last_error)
    raise LlmFailed(f"call {row.id}: {last_error}", row.id)


# ---------------------------------------------------------------------------
# A small JSON-schema check. Structured outputs should already conform, but the
# reply is checked again so a provider change can never write a malformed
# assessment.
# ---------------------------------------------------------------------------

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float), "null": type(None),
}


def validate(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    problems: list[str] = []
    expected = schema.get("type")
    if expected is not None:
        options = expected if isinstance(expected, list) else [expected]
        ok = False
        for name in options:
            kind = _TYPES[name]
            if isinstance(value, bool) and name in {"integer", "number"}:
                continue
            if isinstance(value, kind):
                ok = True
                break
        if not ok:
            return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path}.{key}: missing")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in properties:
                    problems.append(f"{path}.{key}: not allowed")
        for key, sub in properties.items():
            if key in value:
                problems += validate(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            problems += validate(item, schema["items"], f"{path}[{index}]")
    return problems
