"""P06 v0.3 Signal Fusion & Trading Assessment Agent, shadow mode (plan 3.2).

``assess()`` builds the As-Of context, sends it with the PRD's bilingual system
prompt through the guarded gateway, checks the reply against the v0.3 schema
and the rules the schema cannot express, and stores one ``p06_assessments``
row. It never touches ``fusion_records``, attention states, P07 or P08: the
rule-based P06 stays official until the two have been compared on replay
(plan 3.4).
"""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..models import P06Assessment, Stock
from .llm_gateway import LlmFailed, Transport, call_structured
from .p06_trader_context import as_of_cutoff_utc, build_context
from .p06_trader_schema import TRADER_ASSESSMENT_SCHEMA, semantic_problems

AGENT_VERSION = "p06_trader_agent_v0.3.0"
PROMPT_VERSION = "p06_prd_v0.3_bilingual"
OUTPUT_SCHEMA_VERSION = "p06_assessment_v0.3"
SCHEMA_NAME = "p06_trader_assessment_v0_3"
PURPOSE = "p06_trader_assessment"

_PROMPTS = Path(__file__).resolve().parents[1] / "prompts"

_OUTPUT_INSTRUCTIONS = """
---

Output contract for this system:
- Reply with one JSON object that matches the provided schema. The Narrative field carries the Trader-to-Trader Narrative, written in Chinese.
- The user message is the complete As-Of context. Use nothing dated after As_Of_Time and do not assume facts that are not in it. If the context is not enough for a judgement, return Assessment Pending.
- P05_Result_References may only contain ids from p05_signals. Supporting_Source_References may only cite announcement ids and previous assessment ids that appear in the context.
- When the status is No Active Opportunity or Assessment Pending, Primary_Opportunity_State and Opportunity_Strength are null.
""".strip()


def system_prompt() -> str:
    cn = (_PROMPTS / "p06_trader_v0_3_cn.md").read_text(encoding="utf-8")
    en = (_PROMPTS / "p06_trader_v0_3_en.md").read_text(encoding="utf-8")
    return f"{cn}\n\n---\n\n{en}\n\n{_OUTPUT_INSTRUCTIONS}\n"


def assess(
    session: Session,
    stock_id: int,
    as_of: date,
    *,
    transport: Transport | None = None,
    **gateway_options: Any,
) -> P06Assessment:
    """Run one shadow assessment. ``LlmBlocked`` propagates and stores nothing
    here (the gateway's ledger already records the refusal)."""

    stock = session.get(Stock, stock_id)
    if stock is None:
        raise ValueError(f"unknown stock {stock_id}")
    context = build_context(session, stock, as_of)
    context_json = json.dumps(context, ensure_ascii=False, sort_keys=True, default=str)
    context_hash = hashlib.sha256(context_json.encode("utf-8")).hexdigest()
    messages = [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": context_json},
    ]

    record = P06Assessment(
        stock_id=stock.id, as_of_time=as_of_cutoff_utc(as_of), mode="shadow",
        agent_version=AGENT_VERSION, prompt_version=PROMPT_VERSION,
        output_schema_version=OUTPUT_SCHEMA_VERSION, model="", context_hash=context_hash,
    )
    try:
        result = call_structured(
            session, purpose=PURPOSE, messages=messages, schema=TRADER_ASSESSMENT_SCHEMA,
            schema_name=SCHEMA_NAME, stock_id=stock.id, transport=transport, **gateway_options,
        )
    except LlmFailed as exc:
        record.status, record.error, record.llm_call_id = "failed", str(exc)[:2000], exc.call_id
        session.add(record)
        session.flush()
        return record

    data = result.data
    record.model, record.llm_call_id = result.model, result.call_id
    record.assessment_json = json.dumps(data, ensure_ascii=False)
    problems = semantic_problems(data, context)
    if problems:
        record.status, record.error = "invalid", "; ".join(problems)[:2000]
    else:
        record.status = "ok"
        record.assessment_status = data["Assessment_Status"]
        record.primary_state = data["Primary_Opportunity_State"]
        record.opportunity_strength = data["Opportunity_Strength"]
        record.directional_bias = data["Directional_Bias"]
        record.reversal_assessment = data["Top_Bottom_Reversal_Assessment"]
        record.narrative = data["Narrative"]
        record.p05_signal_ids_json = json.dumps(sorted(set(data["P05_Result_References"])))
    session.add(record)
    session.flush()
    return record
