import json
from datetime import date

from app.models import AnalyticalSignal, AttentionState, FusionRecord, PipelineRunItem, Stock, TradeDecision
from app.services.p5_p6_adapter import P6_RULE_VERSION, _signal_structure, _strength_from_readings
from app.services.p56_shadow import _group_inputs, run_shadow


def _signal(idx, engine, group, docs):
    return AnalyticalSignal(id=idx, engine=engine, direction="positive", magnitude=0.75,
                            confidence=0.65, dependency_group=group, evidence_ids_json=json.dumps(docs))


def test_same_pdf_does_not_create_independent_confirmation():
    catalyst = _signal(1, "catalyst", "funding", [14])
    fundamental = _signal(2, "fundamental", "financial", [14, 15])
    rows, held, duplicates = _group_inputs([catalyst], [fundamental], set())
    assert _signal_structure(rows) == "shared_source"
    assert _strength_from_readings(rows)[1]["positive_sources"] == 1
    assert duplicates == [{"evidence_id": 14, "signal_ids": [1, 2]}]
    assert not held
    assert (catalyst.dependency_group, fundamental.dependency_group) == ("funding", "financial")


def test_unresolved_legacy_provenance_does_not_create_an_extra_vote():
    rows, held, _ = _group_inputs(
        [_signal(1, "catalyst", "project_progress", [])],
        [_signal(2, "fundamental", "funding", [14])],
        {14},
    )
    assert [row.id for row in rows] == [1]
    assert held[0]["signal_id"] == 2


def test_shadow_stores_only_its_report_and_never_advances_official_workflow(db_session):
    stock = Stock(code="SHD", name="Shadow", commodity="gold", active=True)
    db_session.add(stock)
    db_session.flush()
    as_of = date(2026, 11, 26)
    projection = _signal(1, "fundamental", "projection", [])
    projection.stock_id, projection.signal_date = stock.id, as_of
    db_session.add(projection)
    db_session.flush()
    fusion = FusionRecord(
        stock_id=stock.id, fusion_date=as_of, rule_version=P6_RULE_VERSION,
        opportunity_strength="weak", official_result="weak", signal_structure="single_signal",
        analytical_signal_ids_json="[1]",
    )
    db_session.add(fusion)
    db_session.commit()

    report = run_shadow(db_session)
    item = db_session.query(PipelineRunItem).one()
    result = report["per_stock"]["SHD"]
    assert json.loads(item.metadata_json) == result
    assert result["removed_projection_ids"] == [1]
    assert result["control"]["result"] == "weak"
    assert result["shadow"]["result"] == "none"
    assert fusion.official_result == "weak"
    assert fusion.shadow_result is None
    assert db_session.query(FusionRecord).count() == 1
    assert db_session.query(AttentionState).count() == db_session.query(TradeDecision).count() == 0
