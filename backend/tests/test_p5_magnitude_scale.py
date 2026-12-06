"""Every engine's magnitude is on one scale, or P06 compares unlike numbers.

The Technical and Catalyst agents write magnitude as a tier: 0.25 / 0.5 /
0.75 / 1.0. The Fundamental projection used to write the resource score's
distance from 50 on a 0-100 scale, so a barely-positive resource score of 65
arrived as magnitude 30 -- forty times the "strong" threshold -- and three
minor readings fused into an exceptional opportunity.
"""
import json
from datetime import date

import pytest

from app.models import AnalyticalSignal, ScoreSnapshot, Stock
from app.services import p5_catalyst_agent, p5_technical_agent
from app.services.p5_p6_adapter import (
    _MAGNITUDE,
    _magnitude_label_from_score,
    write_p5_p6_compat_records,
)

AS_OF = date(2026, 11, 27)


@pytest.fixture
def stock(db_session):
    row = Stock(code="MAG", name="Magnitude Co", commodity="gold")
    db_session.add(row)
    db_session.commit()
    return row


def agent_row(db_session, stock, engine, logic_version, table, group, lens):
    """A row shaped the way the real agents write one: the word kept in
    metadata, the number taken from the agent's own table."""
    row = AnalyticalSignal(
        stock_id=stock.id, signal_date=AS_OF, engine=engine,
        source_event_id=f"{lens}:{AS_OF.isoformat()}", logic_version=logic_version,
        direction="positive", magnitude=table["minor"], confidence=0.65,
        persistence="short", dependency_group=group,
        metadata_json=json.dumps({"lens": lens, "magnitude_label": "minor",
                                  "summary": f"{lens} 小幅转强"}),
    )
    db_session.add(row)
    db_session.flush()
    return row.id


def snapshot(db_session, stock, resource_score):
    row = ScoreSnapshot(
        stock_id=stock.id, date=AS_OF, funding_score=50, announcement_score=50,
        resource_score=resource_score, commodity_score=50, risk_score=60,
        cycle_score=55, label="neutral",
        components=json.dumps({"resource": {"source": "qualitative_context_auto"}}),
    )
    db_session.add(row)
    db_session.commit()
    return row


def test_the_projection_uses_the_agents_tier_table():
    assert _MAGNITUDE == p5_technical_agent._MAGNITUDE == p5_catalyst_agent._MAGNITUDE


@pytest.mark.parametrize("score,label", [
    (65, "minor"), (35, "minor"), (70, "moderate"), (79.9, "moderate"),
    (80, "strong"), (20, "strong"), (90, "exceptional"), (100, "exceptional"),
])
def test_resource_score_maps_onto_tiers(score, label):
    assert _magnitude_label_from_score(score) == label


def test_three_minor_readings_do_not_fuse_into_exceptional(db_session, stock):
    engine_ids = [
        agent_row(db_session, stock, "technical", p5_technical_agent.LOGIC_VERSION,
                  p5_technical_agent._MAGNITUDE, f"price_action:{AS_OF.isoformat()}", "trend"),
        agent_row(db_session, stock, "catalyst", "catalyst_seven_lens_v1",
                  p5_catalyst_agent._MAGNITUDE,
                  f"announcement_event:{AS_OF.isoformat()}:exploration", "drilling"),
    ]
    snap = snapshot(db_session, stock, resource_score=65)

    fusion = write_p5_p6_compat_records(db_session, stock, snap, [], engine_ids)

    fundamental = db_session.query(AnalyticalSignal).filter_by(engine="fundamental").one()
    assert fundamental.magnitude == 0.25
    assert json.loads(fundamental.metadata_json)["magnitude_label"] == "minor"

    basis = json.loads(fusion.metadata_json)["strength_basis"]
    assert basis["positive_sources"] == 3
    assert basis["strongest_positive_magnitude"] == 0.25
    assert fusion.opportunity_strength == "moderate"


def test_a_minor_projection_no_longer_outranks_agent_findings(db_session, stock):
    """Dominant drivers are ranked by magnitude. On the old scale the
    projection led every list whatever the agents found."""
    row = AnalyticalSignal(
        stock_id=stock.id, signal_date=AS_OF, engine="technical",
        source_event_id="trend", logic_version=p5_technical_agent.LOGIC_VERSION,
        direction="positive", magnitude=p5_technical_agent._MAGNITUDE["strong"],
        confidence=0.65, dependency_group=f"price_action:{AS_OF.isoformat()}",
        metadata_json=json.dumps({"lens": "trend", "summary": "均线多头排列"}),
    )
    db_session.add(row)
    db_session.flush()
    snap = snapshot(db_session, stock, resource_score=65)

    fusion = write_p5_p6_compat_records(db_session, stock, snap, [], [row.id])

    assert json.loads(fusion.dominant_drivers_json)[0].startswith("technical·trend")
