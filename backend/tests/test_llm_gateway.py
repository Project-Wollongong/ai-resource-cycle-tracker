import json
from datetime import datetime

import httpx
import pytest

from app.config import settings
from app.models import LlmCall, Stock
from app.services import llm_gateway
from app.services.config_service import DEFAULTS, set_config
from app.services.llm_gateway import LlmBlocked, LlmFailed, call_structured, validate

NOW = datetime(2026, 12, 15, 8, 0)
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["state", "reason"],
    "properties": {
        "state": {"type": "string", "enum": ["watch", "ignore"]},
        "reason": {"type": "string"},
    },
}
MESSAGES = [{"role": "user", "content": "assess"}]


@pytest.fixture
def ready(db_session, monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "llm_allow_paid_calls", True)
    cfg = {
        **DEFAULTS["llm"],
        "enabled": True,
        "model": "test-model",
        "input_usd_per_million_tokens": 1.0,
        "output_usd_per_million_tokens": 4.0,
    }
    set_config(db_session, "llm", cfg)
    return cfg


def _reply(content, status=200, prompt=1000, completion=200):
    body = {
        "choices": [{"message": {"content": json.dumps(content) if not isinstance(content, str) else content}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion},
    }
    return httpx.Response(status, json=body)


def _transport(*responses):
    queue = list(responses)
    sent = []

    def send(url, headers, body, timeout):
        sent.append(body)
        return queue.pop(0)

    send.sent = sent
    return send


def _stock(db):
    stock = Stock(code="LLM", name="LLM", commodity="gold")
    db.add(stock)
    db.flush()
    return stock


def test_nothing_is_sent_by_default(db_session):
    transport = _transport()
    with pytest.raises(LlmBlocked):
        call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA,
                        schema_name="t", transport=transport, now=NOW)
    assert transport.sent == []
    assert db_session.query(LlmCall).one().status == "blocked"


def test_missing_prices_block_the_call(db_session, ready):
    set_config(db_session, "llm", {**ready, "output_usd_per_million_tokens": None})
    with pytest.raises(LlmBlocked, match="budget cannot be enforced"):
        call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA,
                        schema_name="t", transport=_transport(), now=NOW)


def test_valid_reply_is_returned_and_costed(db_session, ready):
    stock = _stock(db_session)
    transport = _transport(_reply({"state": "watch", "reason": "ok"}))
    result = call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA, schema_name="t",
                             stock_id=stock.id, transport=transport, now=NOW)
    assert result.data == {"state": "watch", "reason": "ok"}
    assert result.cost_usd == pytest.approx((1000 * 1.0 + 200 * 4.0) / 1_000_000)
    body = transport.sent[0]
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["max_completion_tokens"] == ready["max_output_tokens"]


def test_per_stock_cap_blocks_the_second_call(db_session, ready):
    stock = _stock(db_session)
    transport = _transport(_reply({"state": "watch", "reason": "ok"}))
    call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA, schema_name="t",
                    stock_id=stock.id, transport=transport, now=NOW)
    with pytest.raises(LlmBlocked, match="per-stock"):
        call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA, schema_name="t",
                        stock_id=stock.id, transport=transport, now=NOW)
    assert len(transport.sent) == 1


def test_monthly_budget_counts_the_worst_case(db_session, ready):
    set_config(db_session, "llm", {**ready, "monthly_budget_usd": 0.001})
    with pytest.raises(LlmBlocked, match="budget"):
        call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA,
                        schema_name="t", transport=_transport(), now=NOW)


def test_rate_limit_is_retried_then_succeeds(db_session, ready):
    waits = []
    transport = _transport(httpx.Response(429, json={}), _reply({"state": "ignore", "reason": "x"}))
    result = call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA, schema_name="t",
                             transport=transport, now=NOW, sleep=waits.append)
    assert result.data["state"] == "ignore"
    assert waits == [1]
    assert db_session.query(LlmCall).one().attempts == 2


def test_out_of_schema_reply_is_rejected_and_still_costed(db_session, ready):
    transport = _transport(_reply({"state": "buy", "reason": "x", "extra": 1}))
    with pytest.raises(LlmFailed):
        call_structured(db_session, purpose="p06", messages=MESSAGES, schema=SCHEMA, schema_name="t",
                        transport=transport, now=NOW)
    row = db_session.query(LlmCall).one()
    assert row.status == "invalid_output"
    assert row.cost_usd > 0
    assert "not in" in row.error and "not allowed" in row.error


def test_validate_rejects_bool_as_number():
    assert validate(True, {"type": "number"})
    assert validate(1.5, {"type": "number"}) == []
