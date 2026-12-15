"""P06 v0.3 Structured Trading Assessment (PRD section 6A) as a strict JSON schema.

OpenAI strict structured outputs need every property listed in ``required`` and
``additionalProperties: false``; optional fields are therefore nullable rather
than omitted. Enumerations are copied from the PRD. ``Market_Trading_Phase`` is
left free text because the PRD defers the enum to implementation.
"""

from __future__ import annotations

from typing import Any

ASSESSMENT_STATUSES = ["Classified", "No Active Opportunity", "Assessment Pending"]
PRIMARY_STATES = ["Early Formation", "Confirmation", "Divergence", "Speculative Move", "Exhaustion", "Deterioration"]
STRENGTHS = ["Weak", "Moderate", "Strong", "Exceptional"]
DIRECTIONAL_BIASES = ["Bullish", "Bearish", "Neutral", "Mixed", "Unclear"]
REVERSAL_ASSESSMENTS = ["None", "Potential Top", "Potential Bottom", "Reversal Confirmed", "Unclear"]
CATALYST_DATE_BASES = ["Confirmed Date", "Company-indicated Window", "Analyst-inferred Window", "Unverified Rumour"]
DIVERGENCE_STAGES = ["Warning", "Setup", "Confirmation"]
CHANGE_DIRECTIONS = ["Improved", "Deteriorated", "Evidence Structure Changed", "Unchanged", "First Assessment"]


def _s(nullable: bool = False) -> dict[str, Any]:
    return {"type": ["string", "null"]} if nullable else {"type": "string"}


def _enum(values: list[str], nullable: bool = False) -> dict[str, Any]:
    if nullable:
        return {"type": ["string", "null"], "enum": [*values, None]}
    return {"type": "string", "enum": values}


def _obj(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def _list(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


_STRINGS = _list(_s())
_IDS = _list({"type": "integer"})

_DIVERGENCE = _obj({
    "signals": _list(_obj({
        "engine": _s(),
        "signal": _s(),
        "direction": _s(),
        "time": _s(nullable=True),
        "p05_signal_id": {"type": ["integer", "null"]},
    })),
    "stage": _enum(DIVERGENCE_STAGES),
    "evidence": _s(),
    "trading_interpretation": _s(),
})

_CATALYST = _obj({
    "event": _s(),
    "date_basis": _enum(CATALYST_DATE_BASES),
    "window": _s(nullable=True),
    "relevance": _s(),
})

TRADER_ASSESSMENT_SCHEMA: dict[str, Any] = _obj({
    "Assessment_Status": _enum(ASSESSMENT_STATUSES),
    "Primary_Opportunity_State": _enum(PRIMARY_STATES, nullable=True),
    "Secondary_Characteristics": _STRINGS,
    "Opportunity_Strength": _enum(STRENGTHS, nullable=True),
    "Market_Trading_Phase": _s(nullable=True),
    "Directional_Bias": _enum(DIRECTIONAL_BIASES),
    "Directional_Bias_Note": _s(),
    "Top_Bottom_Reversal_Assessment": _enum(REVERSAL_ASSESSMENTS),
    "Top_Bottom_Reversal_Basis": _s(),
    "Key_Divergences": _list(_DIVERGENCE),
    "Key_Drivers": _STRINGS,
    "Independent_Evidence": _STRINGS,
    "Contradictions": _STRINGS,
    "Blocking_Conditions": _STRINGS,
    "Emerging_Technical_Setups": _STRINGS,
    "Upcoming_Catalysts": _list(_CATALYST),
    "Liquidity_Considerations": _STRINGS,
    "Preliminary_Trade_Posture": _s(),
    "Continuation_Scenario": _s(),
    "Reversal_Scenario": _s(),
    "Confirmation_Triggers": _STRINGS,
    "Invalidation_Conditions": _STRINGS,
    "Change_Since_Last_Assessment": _obj({
        "direction": _enum(CHANGE_DIRECTIONS),
        "summary": _s(),
    }),
    "P05_Result_References": _IDS,
    "Supporting_Source_References": _list(_obj({
        "kind": _enum(["announcement", "evidence_document", "price_bars", "p06_assessment"]),
        "id": {"type": ["integer", "null"]},
        "note": _s(),
    })),
    "Narrative": _s(),
})


def semantic_problems(data: dict[str, Any], context: dict[str, Any]) -> list[str]:
    """Rules the JSON schema cannot express, checked after the schema passes."""

    problems = []
    status = data["Assessment_Status"]
    primary = data["Primary_Opportunity_State"]
    if status == "Classified" and primary is None:
        problems.append("Classified needs a Primary_Opportunity_State")
    if status != "Classified" and primary is not None:
        problems.append(f"{status} must not carry a Primary_Opportunity_State")
    if status != "Classified" and data["Opportunity_Strength"] is not None:
        problems.append(f"{status} must not carry an Opportunity_Strength")
    if not data["Narrative"].strip():
        problems.append("Narrative is empty")

    known_signals = {s["id"] for s in context.get("p05_signals", [])}
    unknown = sorted(set(data["P05_Result_References"]) - known_signals)
    if unknown:
        problems.append(f"P05_Result_References not in the as-of context: {unknown}")
    known_sources = {
        "announcement": {a["id"] for a in context.get("announcements", [])},
        "p06_assessment": {a["id"] for a in context.get("previous_assessments", [])},
    }
    for ref in data["Supporting_Source_References"]:
        allowed = known_sources.get(ref["kind"])
        if allowed is not None and ref["id"] is not None and ref["id"] not in allowed:
            problems.append(f"{ref['kind']} {ref['id']} is not in the as-of context")
    return problems
