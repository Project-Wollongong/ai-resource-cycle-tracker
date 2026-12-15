import json
from datetime import date, datetime

import httpx
import pytest

from app.config import settings
from app.models import AnalyticalSignal, Announcement, FusionRecord, LlmCall, P06Assessment, PriceBar, Stock
from app.services.config_service import DEFAULTS, set_config
from app.services.llm_gateway import LlmBlocked, validate
from app.services.p06_trader_agent import assess, system_prompt
from app.services.p06_trader_context import build_context
from app.services.p06_trader_schema import TRADER_ASSESSMENT_SCHEMA

AS_OF = date(2026, 7, 3)
NOW = datetime(2026, 7, 3, 9, 0)


@pytest.fixture
def ready(db_session, monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "llm_allow_paid_calls", True)
    set_config(db_session, "llm", {
        **DEFAULTS["llm"], "enabled": True, "model": "test-model",
        "input_usd_per_million_tokens": 1.0, "output_usd_per_million_tokens": 4.0,
    })


def _seed(db):
    stock = Stock(code="TRD", name="Trader", commodity="gold")
    db.add(stock)
    db.flush()
    db.add(PriceBar(stock_id=stock.id, date=date(2026, 7, 3), open=1, high=1, low=1, close=1, volume=10))
    db.add(PriceBar(stock_id=stock.id, date=date(2026, 7, 6), open=2, high=2, low=2, close=2, volume=10))
    signal = AnalyticalSignal(stock_id=stock.id, engine="technical", signal_date=date(2026, 7, 3),
                              direction="positive", narrative="Breakout on volume.")
    future_signal = AnalyticalSignal(stock_id=stock.id, engine="catalyst", signal_date=date(2026, 7, 6),
                                     direction="positive")
    # 13:00 UTC on 3 July is 23:00 in Sydney; 15:00 UTC is already 4 July there.
    inside = Announcement(stock_id=stock.id, ann_id="in", headline="Drilling update",
                          ann_date=datetime(2026, 7, 3, 13, 0))
    outside = Announcement(stock_id=stock.id, ann_id="out", headline="Placement",
                           ann_date=datetime(2026, 7, 3, 15, 0))
    db.add_all([signal, future_signal, inside, outside])
    db.flush()
    return stock, signal, inside


def _assessment(**overrides):
    data = {
        "Assessment_Status": "Classified",
        "Primary_Opportunity_State": "Early Formation",
        "Secondary_Characteristics": [],
        "Opportunity_Strength": "Moderate",
        "Market_Trading_Phase": "底部构筑后突破初期",
        "Directional_Bias": "Bullish",
        "Directional_Bias_Note": "放量突破，但尚未回踩确认。",
        "Top_Bottom_Reversal_Assessment": "Potential Bottom",
        "Top_Bottom_Reversal_Basis": "下跌后量价改善。",
        "Key_Divergences": [],
        "Key_Drivers": ["放量突破"],
        "Independent_Evidence": [],
        "Contradictions": [],
        "Blocking_Conditions": [],
        "Emerging_Technical_Setups": ["VCP 候选"],
        "Upcoming_Catalysts": [{"event": "钻探结果", "date_basis": "Company-indicated Window",
                                "window": "2026 Q3", "relevance": "可能确认形态"}],
        "Liquidity_Considerations": ["成交稀薄"],
        "Preliminary_Trade_Posture": "值得观察，等待回踩确认。",
        "Continuation_Scenario": "放量站稳突破位。",
        "Reversal_Scenario": "跌回区间。",
        "Confirmation_Triggers": ["回踩不破"],
        "Invalidation_Conditions": ["收盘跌回区间"],
        "Change_Since_Last_Assessment": {"direction": "First Assessment", "summary": "首次研判。"},
        "P05_Result_References": [],
        "Supporting_Source_References": [],
        "Narrative": "早期形成，等待确认。",
    }
    data.update(overrides)
    return data


def _transport(content):
    def send(url, headers, body, timeout):
        send.body = body
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 3000, "completion_tokens": 800},
        })
    return send


def test_schema_accepts_a_full_assessment_and_is_strict_shaped():
    assert validate(_assessment(), TRADER_ASSESSMENT_SCHEMA) == []
    assert validate(_assessment(Assessment_Status="Buy"), TRADER_ASSESSMENT_SCHEMA)

    def walk(node):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
            for child in node["properties"].values():
                walk(child)
        if "items" in node:
            walk(node["items"])

    walk(TRADER_ASSESSMENT_SCHEMA)


def test_context_contains_nothing_after_as_of(db_session):
    stock, signal, inside = _seed(db_session)
    context = build_context(db_session, stock, AS_OF)
    assert [s["id"] for s in context["p05_signals"]] == [signal.id]
    assert [a["id"] for a in context["announcements"]] == [inside.id]
    assert [b["date"] for b in context["price_bars"]] == ["2026-07-03"]
    assert context["as_of_time"] == "2026-07-03T13:59:59Z"


def test_system_prompt_carries_both_prd_prompts():
    prompt = system_prompt()
    assert "P06 Signal Fusion & Trading Assessment Agent" in prompt
    assert "你是 Wollongong Project" in prompt
    assert "Assessment Pending" in prompt


def test_assess_stores_a_shadow_record_and_leaves_official_fusion_alone(db_session, ready):
    stock, signal, inside = _seed(db_session)
    reply = _assessment(
        P05_Result_References=[signal.id],
        Supporting_Source_References=[{"kind": "announcement", "id": inside.id, "note": "钻探更新"}],
    )
    transport = _transport(reply)

    record = assess(db_session, stock.id, AS_OF, transport=transport, now=NOW)

    assert record.status == "ok"
    assert record.mode == "shadow"
    assert record.primary_state == "Early Formation"
    assert json.loads(record.p05_signal_ids_json) == [signal.id]
    assert record.llm_call_id == db_session.query(LlmCall).one().id
    assert transport.body["messages"][0]["role"] == "system"
    assert db_session.query(FusionRecord).count() == 0


def test_references_outside_the_context_make_the_record_invalid(db_session, ready):
    stock, _, _ = _seed(db_session)
    future = db_session.query(AnalyticalSignal).filter_by(engine="catalyst").one()
    record = assess(db_session, stock.id, AS_OF, transport=_transport(_assessment(
        P05_Result_References=[future.id])), now=NOW)
    assert record.status == "invalid"
    assert "not in the as-of context" in record.error
    assert record.primary_state is None


def test_pending_status_must_not_carry_a_state(db_session, ready):
    stock, _, _ = _seed(db_session)
    record = assess(db_session, stock.id, AS_OF, transport=_transport(_assessment(
        Assessment_Status="Assessment Pending")), now=NOW)
    assert record.status == "invalid"


def test_blocked_call_stores_no_assessment(db_session):
    stock, _, _ = _seed(db_session)
    with pytest.raises(LlmBlocked):
        assess(db_session, stock.id, AS_OF, transport=_transport(_assessment()), now=NOW)
    assert db_session.query(P06Assessment).count() == 0
