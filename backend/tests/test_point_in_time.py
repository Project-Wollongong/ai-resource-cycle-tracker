from datetime import date, datetime

from app.models import (
    Announcement,
    AppConfigHistory,
    CommodityBar,
    EvidenceDocument,
    P3Fact,
    P4Feature,
    PriceBar,
    Stock,
)
from app.services.config_service import DEFAULTS, set_config
from app.services.historical_input import build_historical_analysis_input
from app.services.point_in_time import (
    BASIS_AS_OF_DATE,
    BASIS_DATE_ONLY,
    BASIS_MARKET_CLOSE,
    BASIS_SOURCE_ANNOUNCEMENT,
    BASIS_SOURCE_TIMESTAMP,
    as_of_cutoff_utc,
    backfill_available_at,
    config_as_of,
)


def _stock(session, code="PIT", commodity="gold"):
    stock = Stock(code=code, name=f"{code} Ltd", commodity=commodity)
    session.add(stock)
    session.commit()
    return stock


def _announcement(session, stock, ann_id, ann_date):
    row = Announcement(
        stock_id=stock.id,
        ann_id=ann_id,
        headline=ann_id,
        ann_date=ann_date,
        url="",
        price_sensitive=False,
        ann_type="OTHER",
        type_score=20.0,
    )
    session.add(row)
    session.commit()
    return row


def _bar(session, stock, day, close=1.0):
    session.add(
        PriceBar(stock_id=stock.id, date=day, open=close, high=close, low=close, close=close, volume=100_000)
    )
    session.commit()


def test_cutoff_is_end_of_sydney_day_in_utc_across_daylight_saving():
    assert as_of_cutoff_utc(date(2026, 7, 4)) == datetime(2026, 7, 4, 13, 59, 59)  # AEST
    assert as_of_cutoff_utc(date(2026, 12, 4)) == datetime(2026, 12, 4, 12, 59, 59)  # AEDT


def test_announcement_with_release_time_keeps_it(db_session):
    stock = _stock(db_session)
    row = _announcement(db_session, stock, "timed", datetime(2026, 7, 3, 22, 30))
    assert row.available_at == datetime(2026, 7, 3, 22, 30)
    assert row.available_at_basis == BASIS_SOURCE_TIMESTAMP


def test_date_only_announcement_is_available_at_end_of_its_sydney_day(db_session):
    stock = _stock(db_session)
    row = _announcement(db_session, stock, "date-only", datetime(2026, 7, 3))
    assert row.available_at == datetime(2026, 7, 3, 13, 59, 59)
    assert row.available_at_basis == BASIS_DATE_ONLY


def test_price_and_commodity_bars_are_available_after_their_exchange_closes(db_session):
    stock = _stock(db_session)
    _bar(db_session, stock, date(2026, 7, 3))
    asx = db_session.query(PriceBar).one()
    assert asx.available_at == datetime(2026, 7, 3, 6, 15)  # 16:15 AEST
    assert asx.available_at_basis == BASIS_MARKET_CLOSE

    db_session.add(CommodityBar(instrument="GC=F", date=date(2026, 7, 3), close=2400.0))
    db_session.add(CommodityBar(instrument="OZR.AX", date=date(2026, 7, 3), close=10.0))
    db_session.commit()
    gold = db_session.query(CommodityBar).filter_by(instrument="GC=F").one()
    ozr = db_session.query(CommodityBar).filter_by(instrument="OZR.AX").one()
    assert gold.available_at == datetime(2026, 7, 3, 21, 0)  # 17:00 EDT
    assert ozr.available_at == datetime(2026, 7, 3, 6, 15)


def test_p3_fact_inherits_its_announcement_and_p4_feature_uses_its_day(db_session):
    stock = _stock(db_session)
    ann = _announcement(db_session, stock, "quarterly", datetime(2026, 7, 3, 23, 5))
    doc = EvidenceDocument(
        stock_id=stock.id, announcement_id=ann.id, source_type="asx", source_id="q1", document_date=ann.ann_date
    )
    db_session.add(doc)
    db_session.commit()
    fact = P3Fact(
        announcement_id=ann.id,
        evidence_document_id=doc.id,
        stock_id=stock.id,
        fact_type="cash",
        field_name="cash",
        value_json="{}",
    )
    feature = P4Feature(
        stock_id=stock.id,
        as_of_date=date(2026, 7, 6),
        feature_group="funding",
        feature_name="cash_runway_quarters",
        value_json="4",
    )
    db_session.add_all([fact, feature])
    db_session.commit()

    assert fact.available_at == datetime(2026, 7, 3, 23, 5)
    assert fact.available_at_basis == BASIS_SOURCE_ANNOUNCEMENT
    assert feature.available_at == datetime(2026, 7, 6, 13, 59, 59)
    assert feature.available_at_basis == BASIS_AS_OF_DATE


def test_backfill_fills_rows_written_before_the_column_existed(db_session):
    stock = _stock(db_session)
    _announcement(db_session, stock, "old", datetime(2026, 7, 3))
    _bar(db_session, stock, date(2026, 7, 3))
    db_session.execute(Announcement.__table__.update().values(available_at=None, available_at_basis=None))
    db_session.execute(PriceBar.__table__.update().values(available_at=None, available_at_basis=None))
    db_session.commit()

    counts = backfill_available_at(db_session.connection())
    db_session.commit()
    db_session.expire_all()

    assert counts["announcements"] == 1
    assert counts["price_bars"] == 1
    assert db_session.query(Announcement).one().available_at_basis == BASIS_DATE_ONLY
    assert db_session.query(PriceBar).one().available_at == datetime(2026, 7, 3, 6, 15)
    assert backfill_available_at(db_session.connection())["announcements"] == 0


def test_config_as_of_replays_change_history(db_session):
    first = {**DEFAULTS["label_thresholds"], "high_priority": 80}
    second = {**DEFAULTS["label_thresholds"], "high_priority": 70}
    set_config(db_session, "label_thresholds", first)
    set_config(db_session, "label_thresholds", second)
    rows = db_session.query(AppConfigHistory).order_by(AppConfigHistory.id).all()
    rows[0].changed_at = datetime(2026, 8, 1)
    rows[1].changed_at = datetime(2026, 9, 1)
    db_session.commit()

    before = config_as_of(db_session, datetime(2026, 7, 1))
    between = config_as_of(db_session, datetime(2026, 8, 15))
    after = config_as_of(db_session, datetime(2026, 10, 1))

    assert before["config"]["label_thresholds"] == DEFAULTS["label_thresholds"]
    assert before["provenance"]["label_thresholds"] == "default"
    assert between["config"]["label_thresholds"]["high_priority"] == 80
    assert between["provenance"]["label_thresholds"] == "history"
    assert after["config"]["label_thresholds"]["high_priority"] == 70
    assert len({before["fingerprint"], between["fingerprint"], after["fingerprint"]}) == 3


def test_historical_input_does_not_see_the_us_close_of_the_same_day(db_session):
    stock = _stock(db_session)
    _bar(db_session, stock, date(2026, 7, 2))
    _bar(db_session, stock, date(2026, 7, 3))
    db_session.add(CommodityBar(instrument="GC=F", date=date(2026, 7, 2), close=2390.0))
    db_session.add(CommodityBar(instrument="GC=F", date=date(2026, 7, 3), close=2400.0))
    db_session.commit()

    payload = build_historical_analysis_input(db_session, stock, date(2026, 7, 3))

    assert [bar["date"] for bar in payload["commodity"]["bars"]] == [date(2026, 7, 2)]
    assert payload["as_of"]["boundary_status"] == "strict"
    assert payload["as_of"]["config_fingerprint"]


def test_historical_input_is_approximate_when_release_times_are_estimated(db_session):
    stock = _stock(db_session)
    _bar(db_session, stock, date(2026, 7, 3))
    _announcement(db_session, stock, "date-only", datetime(2026, 7, 3))

    payload = build_historical_analysis_input(db_session, stock, date(2026, 7, 3))

    assert payload["as_of"]["boundary_status"] == "approximate"
    assert payload["announcements"][0]["available_at_basis"] == BASIS_DATE_ONLY
