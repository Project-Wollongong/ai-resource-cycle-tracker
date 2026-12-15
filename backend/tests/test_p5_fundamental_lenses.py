import json
from datetime import date, datetime, time

from app.models import Announcement, EvidenceDocument, P3Event, P3Fact, P3ParseRun, Project, Stock
from app.services.p5_fundamental_agent import read_preview
from app.services.p5_fundamental_lenses import read_project_lenses

AS_OF = date(2026, 11, 26)


def _setup(db):
    stock = Stock(code="LNS", name="Lens", commodity="gold")
    db.add(stock)
    db.flush()
    project = Project(project_key="lns-main", name="Main Project")
    db.add(project)
    db.flush()
    return stock, project


def _source(db, stock, name, published):
    ann = Announcement(stock_id=stock.id, ann_id=name, headline=name,
                       ann_date=datetime.combine(published, time.min))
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


def _fact(db, stock, project, source, kind, family, value, *, unit=None, meta=None, currency=None):
    evidence, run = source
    row = P3Fact(stock_id=stock.id, mapped_project_id=project.id, evidence_document_id=evidence.id,
                 parse_run_id=run.id, fact_type=kind, field_name=kind, fact_family=family,
                 value_numeric=value, value_json="{}", unit=unit, currency_normalized=currency,
                 status="reported", metadata_json=json.dumps(meta or {}))
    db.add(row)
    db.flush()
    return row


def _event(db, stock, source, family, event_type, status):
    evidence, run = source
    row = P3Event(stock_id=stock.id, evidence_document_id=evidence.id, parse_run_id=run.id,
                  primary_family=family, event_type=event_type, event_title=event_type, event_status=status)
    db.add(row)
    db.flush()
    return row


def _by_lens(readings):
    return {r["lens"]: r for r in readings}


def test_lenses_report_insufficient_data_without_evidence(db_session):
    stock, _ = _setup(db_session)
    readings = _by_lens(read_project_lenses(db_session, stock.id, AS_OF))
    assert set(readings) == {"geology", "metallurgy", "development", "economics", "permitting"}
    assert all(r["status"] == "insufficient_data" for r in readings.values())


def test_geology_compares_only_same_basis_grades(db_session):
    db = db_session
    stock, project = _setup(db)
    basis = {"classification": "Indicated", "resource_or_reserve_type": "resource", "cutoff_grade": 0.5}
    old = _fact(db, stock, project, _source(db, stock, "mre-2025", date(2025, 6, 1)), "grade", "F02", 2.0,
                unit="g/t Au", meta=basis)
    new = _fact(db, stock, project, _source(db, stock, "mre-2026", date(2026, 6, 1)), "grade", "F02", 2.4,
                unit="g/t Au", meta=basis)
    # Different cut-off: must not be compared with the two above.
    _fact(db, stock, project, _source(db, stock, "mre-alt", date(2026, 7, 1)), "grade", "F02", 9.0,
          unit="g/t Au", meta={**basis, "cutoff_grade": 3.0})

    reading = _by_lens(read_project_lenses(db, stock.id, AS_OF))["geology"]

    assert reading["status"] == "reported"
    assert reading["direction"] == "positive"
    assert reading["fact_ids"] == [new.id, old.id]
    assert "+20.0%" in reading["summary"]


def test_metallurgy_and_economics_directions(db_session):
    db = db_session
    stock, project = _setup(db)
    pfs = _source(db, stock, "pfs", date(2025, 9, 1))
    dfs = _source(db, stock, "dfs", date(2026, 9, 1))
    meta = {"scope": "variability_testwork"}
    _fact(db, stock, project, pfs, "recovery", "F03", 92.0, unit="%", meta=meta)
    _fact(db, stock, project, dfs, "recovery", "F03", 84.0, unit="%", meta=meta)
    npv_meta = {"basis": "study_estimate", "complete": True, "discount_rate_pct": 8, "tax_basis": "post-tax"}
    _fact(db, stock, project, pfs, "npv", "F04", 400e6, meta=npv_meta, currency="AUD")
    _fact(db, stock, project, dfs, "npv", "F04", 300e6, meta=npv_meta, currency="AUD")
    _fact(db, stock, project, pfs, "capex", "F04", 200e6, meta={"basis": "study_estimate"}, currency="AUD")
    _fact(db, stock, project, dfs, "capex", "F04", 260e6, meta={"basis": "study_estimate"}, currency="AUD")

    readings = _by_lens(read_project_lenses(db, stock.id, AS_OF))

    assert readings["metallurgy"]["direction"] == "negative"
    assert "-8.0" in readings["metallurgy"]["summary"]
    assert readings["economics"]["direction"] == "negative"
    assert len(readings["economics"]["fact_ids"]) == 4


def test_economics_does_not_compare_npv_at_different_discount_rates(db_session):
    db = db_session
    stock, project = _setup(db)
    for name, published, rate, value in (("a", date(2025, 9, 1), 5, 400e6), ("b", date(2026, 9, 1), 8, 300e6)):
        meta = {"basis": "study_estimate", "complete": True, "discount_rate_pct": rate, "tax_basis": "post-tax"}
        _fact(db, stock, project, _source(db, stock, name, published), "npv", "F04", value, meta=meta, currency="AUD")

    reading = _by_lens(read_project_lenses(db, stock.id, AS_OF))["economics"]

    assert reading["status"] == "insufficient_data"


def test_development_and_permitting_use_latest_event_before_cutoff(db_session):
    db = db_session
    stock, _ = _setup(db)
    delay = _event(db, stock, _source(db, stock, "delay", date(2026, 10, 1)), "F04", "Project Delay", "reported")
    _event(db, stock, _source(db, stock, "future", date(2026, 12, 20)), "F04",
           "Construction Progress Update", "ongoing")
    lease = _event(db, stock, _source(db, stock, "lease", date(2026, 8, 1)), "F05", "Mining Lease Grant", "granted")

    readings = _by_lens(read_project_lenses(db, stock.id, AS_OF))

    assert readings["development"]["direction"] == "negative"
    assert readings["development"]["event_ids"] == [delay.id]
    assert readings["permitting"]["direction"] == "positive"
    assert readings["permitting"]["event_ids"] == [lease.id]


def test_read_preview_includes_project_lenses_after_the_pilot_lenses(db_session):
    stock, _ = _setup(db_session)
    lenses = [r["lens"] for r in read_preview(db_session, stock.id, AS_OF)["readings"]]
    assert lenses == ["cash_runway", "funding_change", "financing", "resource_change",
                      "geology", "metallurgy", "development", "economics", "permitting"]
