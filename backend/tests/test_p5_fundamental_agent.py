import json
from datetime import date, datetime, time

from app.models import AnalyticalSignal, Announcement, EvidenceDocument, P3Event, P3Fact, P3ParseRun, P4Feature, Stock
from app.services.p5_fundamental_agent import analyse


def _source(db, stock, name, published, *, category="ISSUED CAPITAL"):
    ann = Announcement(stock_id=stock.id, ann_id=name, headline=name,
                       ann_date=datetime.combine(published, time.min), document_category=category)
    db.add(ann)
    db.flush()
    evidence = EvidenceDocument(stock_id=stock.id, announcement_id=ann.id, source_type="asx_pdf", source_id=name)
    db.add(evidence)
    db.flush()
    run = P3ParseRun(evidence_document_id=evidence.id, parser_name="test",
                     parser_version="test", input_hash=name, status="parsed")
    db.add(run)
    db.flush()
    return evidence, run


def _fact(db, stock, source, period, value, *, kind="total_available_funding"):
    evidence, run = source
    row = P3Fact(stock_id=stock.id, evidence_document_id=evidence.id, parse_run_id=run.id,
                 as_of_date=period, fact_type=kind, field_name=kind, fact_family="F08",
                 value_numeric=value, value_json="{}", currency_normalized="AUD", unit_normalized="AUD thousand")
    db.add(row)
    db.flush()
    return row


def test_fundamental_preview_uses_only_dated_sources_and_preserves_evidence(db_session):
    db = db_session
    stock = Stock(code="FND", name="Fundamental", commodity="gold")
    db.add(stock)
    db.flush()
    previous = _source(db, stock, "previous", date(2026, 7, 30))
    current = _source(db, stock, "current", date(2026, 10, 30))
    future = _source(db, stock, "future", date(2026, 12, 1))
    quarter = date(2026, 9, 30)
    old_cash = _fact(db, stock, previous, date(2026, 6, 30), 100)
    cash = _fact(db, stock, current, quarter, 70)
    burn = _fact(db, stock, current, quarter, -50, kind="total_relevant_outgoings")
    _fact(db, stock, future, quarter, 1000)
    feature = P4Feature(stock_id=stock.id, evidence_document_id=current[0].id, as_of_date=quarter,
                        feature_group="funding", feature_name="cash_runway_quarters",
                        value_json='{"numeric": 1.4}', input_refs_json=json.dumps([cash.id, burn.id]))
    db.add(feature)
    issue = _fact(db, stock, current, quarter, 0.1, kind="issue_price")
    db.add(P4Feature(stock_id=stock.id, evidence_document_id=current[0].id, as_of_date=date(2026, 10, 30),
                     feature_group="dilution", feature_name="placement_discount_pct",
                     value_json='{"numeric": -25}', input_refs_json=json.dumps([issue.id])))
    for source, status in [(current, "firm_commitments"), (future, "funds_received")]:
        evidence, run = source
        db.add(P3Event(stock_id=stock.id, evidence_document_id=evidence.id, parse_run_id=run.id,
                       primary_family="F06", event_type="Placement", event_title="Placement", event_status=status))
    db.flush()

    first = analyse(db, stock.id, date(2026, 11, 26))
    assert first == analyse(db, stock.id, date(2026, 11, 26))
    cash_view, change_view, financing_view, resource_view = first["readings"]
    assert cash_view["feature_ids"] == [feature.id]
    assert cash_view["direction"] == "negative"
    assert change_view["fact_ids"] == [cash.id, old_cash.id]
    assert "-30.0%" in change_view["summary"]
    assert "未确认到账" in financing_view["summary"]
    assert "-25.00%" in financing_view["summary"]
    assert financing_view["evidence_ids"] == [current[0].id]
    assert resource_view["status"] == "insufficient_data"
    rows = {row.source_event_id: row for row in db.query(AnalyticalSignal).all()}
    assert len(rows) == 3
    assert rows["financing"].dependency_group == "announcement_event:2026-11-26:funding"
    assert rows["cash_runway"].dependency_group == rows["funding_change"].dependency_group


def test_resource_comparison_requires_matching_scope_and_cutoff():
    from types import SimpleNamespace

    from app.services.p5_fundamental_agent import _resource_change

    def fact(idx, value, cutoff):
        return SimpleNamespace(
            id=idx, evidence_document_id=idx, fact_type="contained_metal", fact_family="F02",
            mapped_project_id=1, mapped_asset_unit_id=2, unit="koz", value_numeric=value,
            as_of_date=None, effective_date=None, metadata_json=json.dumps({
                "commodity": "gold", "classification": "Indicated", "resource_or_reserve_type": "Mineral Resource",
                "cutoff_grade": cutoff, "cutoff_unit": "g/t",
            }),
        )

    prior_date, latest_date = datetime(2026, 2, 1), datetime(2026, 10, 1)
    eval_date = latest_date.date()
    prior = fact(1, 100, 0.5)
    assert _resource_change([(prior, prior_date), (fact(2, 130, 0.6), latest_date)], eval_date)["status"] == "insufficient_data"
    reading = _resource_change([(prior, prior_date), (fact(2, 130, 0.5), latest_date)], eval_date)
    assert "+30.0%" in reading["summary"]
    assert reading["evidence_ids"] == [1, 2]


def test_financing_ignores_construction_and_does_not_call_completion_cash_received(db_session):
    db = db_session
    stock = Stock(code="ISS", name="Issuer", commodity="gold")
    db.add(stock)
    db.flush()
    completed = _source(db, stock, "Completion of Placement", date(2026, 10, 1))
    construction = _source(db, stock, "Early Works", date(2026, 10, 2), category="PROGRESS REPORT")
    for evidence, run in (completed, construction):
        db.add(P3Event(stock_id=stock.id, evidence_document_id=evidence.id, parse_run_id=run.id,
                       primary_family="F06", event_type="Placement", event_title="Placement",
                       event_status="proposed"))
    db.flush()
    reading = next(r for r in analyse(db, stock.id, date(2026, 11, 26))["readings"] if r["lens"] == "financing")
    assert reading["evidence_ids"] == [completed[0].id]
    assert "披露完成，未单独确认到账" in reading["summary"]
