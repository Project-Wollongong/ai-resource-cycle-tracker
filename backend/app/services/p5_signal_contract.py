"""P05 v1.0 unified output contract: the fields every analytical signal carries
besides direction/magnitude/confidence.

One place so the three writers (technical, catalyst, the fundamental
projection in p5_p6_adapter) fill them the same way. It only stamps metadata
onto a row; it never changes direction, magnitude, confidence or any verdict.
"""
import json

from ..models import AnalyticalSignal

OUTPUT_CONTRACT_VERSION = "p05_output_v1"
ENTITY_TYPES = {"stock", "project", "asset_unit"}

# The engines' float scales, read back as the tier names the contract uses.
# Thresholds sit halfway between the engines' tier values (0.4/0.65/0.85 and
# 0.25/0.5/0.75/1.0), so an engine's own value always maps to its own tier.
_CONFIDENCE_TIERS = ((0.75, "high"), (0.525, "medium"))
_MAGNITUDE_TIERS = ((0.875, "exceptional"), (0.625, "strong"), (0.375, "moderate"))


def confidence_label(value: float | None) -> str | None:
    if value is None:
        return None
    return next((label for floor, label in _CONFIDENCE_TIERS if value >= floor), "low")


def magnitude_label(value: float | None) -> str | None:
    if value is None:
        return None
    return next((label for floor, label in _MAGNITUDE_TIERS if value >= floor), "minor")


def stamp(
    row: AnalyticalSignal,
    *,
    signal_type: str,
    agent_version: str,
    magnitude_label: str | None,
    confidence_label: str | None,
    fact_ids: list | None = None,
    entity_type: str = "stock",
    project_id: int | None = None,
    asset_unit_id: int | None = None,
) -> AnalyticalSignal:
    if entity_type not in ENTITY_TYPES:
        raise ValueError(f"unknown affected_entity_type: {entity_type}")
    row.signal_type = signal_type
    row.affected_entity_type = entity_type
    row.project_id = project_id
    row.asset_unit_id = asset_unit_id
    row.fact_ids_json = json.dumps(list(fact_ids or []))
    row.magnitude_label = magnitude_label
    row.confidence_label = confidence_label
    row.agent_version = agent_version
    # Rule-based engines: no LLM instructions or skills yet. Left empty rather
    # than invented, so a later LLM-backed agent's versions stand out.
    row.instructions_version = None
    row.skills_version = None
    row.output_contract_version = OUTPUT_CONTRACT_VERSION
    return row
