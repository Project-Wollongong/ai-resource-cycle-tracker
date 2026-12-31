import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy.orm import sessionmaker
from yfinance.exceptions import YFRateLimitError

from app.analysis.ai_stub import RuleBasedFullTextAnalyzer
from app.config import settings
from app.datasources.asx_announcements import AsxJsonAnnouncementSource
from app.datasources.base import RawAnnouncement
from app.models import Announcement, PipelineRun, PriceBar, Stock
from app.services import evidence_service, pipeline
from app.services.announcements import sync_announcements
from app.services.evidence_downloader import DownloadedFile
from app.services.startup_refresh import expected_latest_price_date, should_refresh_on_startup
from app.services.today_service import build_today


@pytest.mark.parametrize("status,payload", [
    (400, {"error": {"message": "Symbol not found"}}),
    (404, {}),
    (200, {"error": {}}),
    (200, {"data": {"items": [{}]}}),
])
def test_invalid_feed_is_not_a_quiet_day(monkeypatch, status, payload):
    monkeypatch.setattr(httpx, "get", Mock(return_value=httpx.Response(status, json=payload)))
    with pytest.raises((RuntimeError, ValueError)):
        AsxJsonAnnouncementSource().fetch("AAA")


def test_recent_failed_document_recovered_once_without_duplicate_download(monkeypatch, db_session, tmp_path):
    monkeypatch.setattr(settings, "evidence_root", str(tmp_path))
    stock = Stock(code="AAA", name="Example", commodity="gold")
    db_session.add(stock)
    db_session.commit()
    source = Mock()
    source.fetch.return_value = [
        RawAnnouncement("test-1", "Drill results", datetime(2026, 10, 1), "https://example.test/1", True)
    ]
    download = Mock(side_effect=[TimeoutError(), DownloadedFile(b"%PDF-example", "application/pdf")])
    monkeypatch.setattr(evidence_service, "download_file", download)
    monkeypatch.setattr(evidence_service, "extract_pdf_text", lambda _: ("9m at 5.5 g/t Au from 101m", 1))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("second fetch for analysis"))

    def sync():
        return sync_announcements(db_session, stock, source, RuleBasedFullTextAnalyzer(),
                                  include_evidence_stats=True, parse_p3=False)

    assert sync()["evidence_failed"] == 1
    recovered = sync()
    assert recovered["new"] == 0 and recovered["text_extracted"] == 1
    assert sync()["new"] == 0
    assert download.call_count == 2
    metrics = json.loads(db_session.query(Announcement).one().ai_metrics)
    assert metrics["intercepts"][0]["grade"] == 5.5


@pytest.fixture
def daily(monkeypatch, db_session):
    monkeypatch.setattr(settings, "price_sources", "yfinance")
    for code in ("AAA", "BBB"):
        stock = Stock(code=code, name=code, commodity="gold")
        db_session.add(stock)
        db_session.flush()
        db_session.add(PriceBar(stock_id=stock.id, date=expected_latest_price_date(),
                                open=1, high=1, low=1, close=1, volume=100))
    db_session.commit()
    monkeypatch.setattr(pipeline, "SessionLocal", sessionmaker(bind=db_session.get_bind(), expire_on_commit=False))
    monkeypatch.setattr(settings, "request_delay_min", 0)
    monkeypatch.setattr(settings, "request_delay_max", 0)
    monkeypatch.setattr(pipeline, "sync_stock_prices", Mock(return_value=0))
    monkeypatch.setattr(pipeline, "sync_all_instruments", Mock(return_value={}))
    monkeypatch.setattr(pipeline, "sync_announcements", Mock(return_value={"new": 0}))
    monkeypatch.setattr(pipeline, "score_and_signal_stock", Mock(return_value={"cycle_score": 1}))
    monkeypatch.setattr(pipeline, "push_daily_report", Mock(return_value={"sent": False}))
    return pipeline


def test_rate_limit_stops_quotes_but_not_announcements(daily, db_session):
    daily.sync_stock_prices.side_effect = YFRateLimitError()
    daily.sync_announcements.side_effect = [{"new": 0}, RuntimeError("symbol not found")]
    stats = daily.run_daily_pipeline()
    daily.sync_stock_prices.assert_called_once()
    daily.sync_all_instruments.assert_not_called()
    daily.score_and_signal_stock.assert_not_called()
    daily.push_daily_report.assert_not_called()
    assert stats["price_rate_limited"]
    run = db_session.query(PipelineRun).one()
    assert (run.status, run.total_items, run.skipped_items, run.failed_items) == ("partial", 2, 1, 1)
    db_session.add(PipelineRun(trigger="cli", pipeline_type="p56_local", status="success"))
    db_session.commit()
    sync = build_today(db_session)["sync"]
    assert sync["rate_limited"] and sync["no_new"] == 1
    assert sync["announcement_failures"] == ["BBB"]


def test_missing_pdf_degrades_run_not_feed(daily, db_session):
    daily.sync_announcements.side_effect = [{"new": 1, "evidence_failed": 1}, {"new": 0}]
    daily.run_daily_pipeline()
    sync = build_today(db_session)["sync"]
    assert sync["status"] == "partial" and sync["document_failures"] == 1
    assert sync["added"] == 1 and not sync["announcement_failures"]


def test_current_quotes_and_quiet_feed_can_succeed(daily, db_session):
    daily.run_daily_pipeline()
    daily.push_daily_report.assert_called_once()
    sync = build_today(db_session)["sync"]
    assert sync["status"] == "success" and sync["no_new"] == 2
    assert not sync["stale_prices"] and not sync["unchecked"]


def test_one_fresh_price_does_not_mask_stale_peer(daily, db_session):
    stock = db_session.query(Stock).filter_by(code="AAA").one()
    db_session.query(PriceBar).filter_by(stock_id=stock.id).one().date -= timedelta(days=7)
    db_session.commit()
    assert should_refresh_on_startup(db_session).should_refresh
    daily.run_daily_pipeline()
    sync = build_today(db_session)["sync"]
    assert sync["stale_prices"] == ["AAA"]
    assert sync["status"] == "partial"
    daily.score_and_signal_stock.assert_called_once()
    daily.push_daily_report.assert_not_called()


def test_only_full_retry_replaces_last_watchlist_check(daily, db_session):
    daily.sync_announcements.side_effect = [RuntimeError("missing"), {"new": 0}]
    daily.run_daily_pipeline()
    run = db_session.query(PipelineRun).one()
    daily.sync_announcements.side_effect = None
    daily.run_daily_pipeline(only_stock_id=db_session.query(Stock.id).first()[0])
    daily.run_daily_pipeline(only_failed_run_id=run.id, retry_of_run_id=run.id)
    assert build_today(db_session)["sync"]["announcement_failures"] == ["AAA"]
    daily.push_daily_report.assert_not_called()
    daily.run_daily_pipeline(retry_of_run_id=run.id)
    assert build_today(db_session)["sync"]["status"] == "success"
    daily.push_daily_report.assert_called_once()


def test_halted_stock_keeps_announcements_only_and_delisted_keeps_history(daily, db_session):
    db_session.query(Stock).filter_by(code="AAA").one().listing_status = "Suspended"
    db_session.query(Stock).filter_by(code="BBB").one().listing_status = "Delisted"
    db_session.commit()
    stats = daily.run_daily_pipeline()
    daily.sync_stock_prices.assert_not_called()
    daily.sync_announcements.assert_called_once()
    daily.score_and_signal_stock.assert_not_called()
    assert stats["suspended"] == ["AAA"]
    assert build_today(db_session)["universe"] == 1
    assert db_session.query(PriceBar).count() == 2


def test_real_feed_fallback_in_daily_pipeline(daily, db_session, monkeypatch, tmp_path):
    from app.services import market_data
    from app.datasources import daily_prices

    monkeypatch.setattr(daily, "sync_stock_prices", market_data.sync_stock_prices)
    monkeypatch.setattr(settings, "price_sources", "yfinance,csv")
    monkeypatch.setattr(settings, "price_csv_dir", str(tmp_path))
    monkeypatch.setattr(daily_prices, "fetch_daily", Mock(side_effect=YFRateLimitError()))
    today = expected_latest_price_date()
    for price in db_session.query(PriceBar).all():
        price.date = today - timedelta(days=1)
        (tmp_path / f"{price.stock.code}.AX.csv").write_text(
            "date,open,high,low,close,adjusted_close,volume\n"
            f"{price.date},1,1,1,1,1,100\n{today},2,2,2,2,2,200\n"
        )
    db_session.commit()
    stats = daily.run_daily_pipeline()
    daily_prices.fetch_daily.assert_called_once()
    assert stats["price_rate_limited"] and not stats["errors"]
    assert stats["prices_added"] == 2
    assert stats["price_providers"] == {"AAA.AX": "csv", "BBB.AX": "csv"}
    assert build_today(db_session)["sync"]["price_providers"] == ["csv"]
