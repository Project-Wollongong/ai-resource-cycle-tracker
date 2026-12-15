"""P05 v1.0 output contract: new columns are additive, migrate idempotently,
and every existing writer fills them without changing what it already wrote."""
import json
from datetime import date

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import StaticPool

from app import database
from app.analysis.lens_reading import REPORTED, LensReading
from app.database import Base
from app.models import AnalyticalSignal, ScoreSnapshot, Stock
from app.services import p5_catalyst_agent, p5_technical_agent
from app.services.p5_p6_adapter import P5_LOGIC_VERSION, write_p5_p6_compat_records
from app.services.p5_signal_contract import (
    OUTPUT_CONTRACT_VERSION,
    confidence_label,
    magnitude_label,
    stamp,
)
from tests.test_technical_lenses import bars, rising

AS_OF = date(2026, 11, 27)
CONTRACT_COLUMNS = {
    "signal_type", "affected_entity_type", "project_id", "asset_unit_id", "fact_ids_json",
    "magnitude_label", "confidence_label", "agent_version", "instructions_version",
    "skills_version", "output_contract_version",
}


def _stock(db_session, code="CON"):
    stock = Stock(code=code, name=f"{code} Ltd", commodity="gold")
    db_session.add(stock)
    db_session.commit()
    return stock


def _assert_stamped(row, signal_type, agent_version):
    assert row.signal_type == signal_type
    assert row.affected_entity_type == "stock"
    assert row.project_id is None and row.asset_unit_id is None
    assert json.loads(row.fact_ids_json) == []
    assert row.agent_version == agent_version
    assert row.instructions_version is None and row.skills_version is None
    assert row.output_contract_version == OUTPUT_CONTRACT_VERSION


def test_each_engine_value_maps_back_to_its_own_tier():
    for label, value in p5_technical_agent._MAGNITUDE.items():
        assert magnitude_label(value) == label
    for label, value in p5_technical_agent._CONFIDENCE.items():
        assert confidence_label(value) == label
    assert magnitude_label(None) is None and confidence_label(None) is None


def test_stamp_refuses_an_unknown_entity_type():
    with pytest.raises(ValueError):
        stamp(AnalyticalSignal(), signal_type="x", agent_version="v", magnitude_label=None,
              confidence_label=None, entity_type="portfolio")


def test_technical_agent_fills_the_contract(db_session):
    stock = _stock(db_session)
    p5_technical_agent.analyse(db_session, stock.id, bars(rising(260)))
    db_session.commit()

    rows = db_session.query(AnalyticalSignal).filter_by(engine="technical").all()
    assert rows
    for row in rows:
        meta = json.loads(row.metadata_json)
        _assert_stamped(row, f"technical.{meta['lens']}", p5_technical_agent.LOGIC_VERSION)
        # the new labels agree with what the engine already kept in metadata
        assert row.magnitude_label == meta["magnitude_label"]
        assert row.confidence_label == meta["confidence_label"]


def test_catalyst_agent_fills_the_contract(db_session):
    stock = _stock(db_session)
    reading = LensReading(lens="drilling", status=REPORTED, direction="positive",
                          magnitude="strong", confidence="high", summary="钻探见矿")
    row = p5_catalyst_agent._upsert(db_session, stock.id, AS_OF, reading, "叙述")
    db_session.commit()

    _assert_stamped(row, "catalyst.drilling", p5_catalyst_agent.LOGIC_VERSION)
    assert (row.magnitude_label, row.confidence_label) == ("strong", "high")
    assert (row.magnitude, row.confidence) == (0.75, 0.85)  # unchanged by the contract


def test_fundamental_projection_fills_the_contract(db_session):
    stock = _stock(db_session)
    snap = ScoreSnapshot(
        stock_id=stock.id, date=AS_OF, funding_score=50, announcement_score=50,
        resource_score=70, commodity_score=50, risk_score=60, cycle_score=55, label="neutral",
        components=json.dumps({"resource": {"source": "qualitative_context_auto"}}),
    )
    db_session.add(snap)
    db_session.commit()

    write_p5_p6_compat_records(db_session, stock, snap, [], [])

    row = db_session.query(AnalyticalSignal).filter_by(engine="fundamental").one()
    _assert_stamped(row, "fundamental.resource_score_projection", P5_LOGIC_VERSION)
    assert row.magnitude_label == json.loads(row.metadata_json)["magnitude_label"] == "moderate"
    assert row.confidence_label == confidence_label(row.confidence)


def test_migration_adds_the_columns_once_and_keeps_old_rows(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        # put analytical_signals back to its pre-contract shape, with one row
        conn.exec_driver_sql("DROP TABLE analytical_signals")
        conn.exec_driver_sql(
            "CREATE TABLE analytical_signals (id INTEGER PRIMARY KEY, stock_id INTEGER, "
            "engine VARCHAR(30), signal_date DATE, direction VARCHAR(20), magnitude FLOAT, "
            "confidence FLOAT, persistence VARCHAR(30), source_event_id VARCHAR(120), "
            "dependency_group VARCHAR(120), evidence_ids_json TEXT, feature_ids_json TEXT, "
            "key_drivers_json TEXT, key_risks_json TEXT, logic_version VARCHAR(80), "
            "narrative TEXT, metadata_json TEXT, created_at DATETIME)"
        )
        conn.exec_driver_sql(
            "INSERT INTO analytical_signals (id, engine, direction, magnitude) "
            "VALUES (1, 'technical', 'positive', 0.5)"
        )
    monkeypatch.setattr(database, "engine", engine)

    database._apply_lightweight_migrations()
    database._apply_lightweight_migrations()  # second run must be a no-op

    columns = {c["name"] for c in inspect(engine).get_columns("analytical_signals")}
    assert CONTRACT_COLUMNS <= columns
    with engine.connect() as conn:
        row = conn.exec_driver_sql(
            "SELECT direction, magnitude, fact_ids_json, signal_type FROM analytical_signals"
        ).one()
    assert tuple(row) == ("positive", 0.5, "[]", None)
