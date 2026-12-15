from datetime import date, datetime, timezone
from unittest.mock import Mock

import httpx
import pytest
from pydantic import SecretStr

from app import scheduler
from app.config import settings
from app.datasources.daily_prices import PriceFeed, PriceMismatch, SourceUnavailable
from app.market_calendar import us_completed_weekday
from app.services import pipeline
from app.services.startup_refresh import expected_latest_price_date

START = date(2026, 11, 23)
END = date(2026, 11, 24)


@pytest.fixture
def prices(monkeypatch):
    monkeypatch.setattr(settings, "price_sources", "eodhd")
    monkeypatch.setattr(settings, "eodhd_api_token", SecretStr("test-key"))
    return [dict(date=d.isoformat(), open=2, low=1, high=3, close=2, adjusted_close=1, volume=120)
            for d in (START, END)]


def test_adjusted_prices_volume_and_no_key_in_url(prices, monkeypatch):
    request = httpx.Request("GET", "https://eodhd.com/api/eod/AAA.AU")
    get = Mock(return_value=httpx.Response(200, json=prices, request=request))
    monkeypatch.setattr(httpx, "get", get)
    frame = PriceFeed().fetch("AAA.AX", START, 1, END)
    assert get.call_args.args[0] == str(request.url)
    assert "test-key" not in str(get.call_args.kwargs["params"])
    assert frame[["open", "high", "low", "close", "volume"]].values.tolist() == [[1, 1.5, 0.5, 1, 120]]


@pytest.mark.parametrize("change", [
    {"volume": -1}, {"volume": 1.5}, {"low": 3}, {"close": 0},
    {"adjusted_close": "nan"}, {"date": START.isoformat()}, {"date": "2026-11-25"},
])
def test_malformed_series_not_written(prices, change, monkeypatch):
    prices[1].update(change)
    monkeypatch.setattr("app.datasources.daily_prices._eodhd", lambda *_: prices)
    with pytest.raises(ValueError):
        PriceFeed().fetch("AAA.AX", START, 1, END)


def test_overlap_and_missing_session(prices, monkeypatch):
    monkeypatch.setattr("app.datasources.daily_prices._eodhd", lambda *_: prices)
    with pytest.raises(PriceMismatch):
        PriceFeed().fetch("AAA.AX", START, 2, END)
    prices[1]["date"] = "2026-11-25"
    with pytest.raises(ValueError, match="missing ASX session"):
        PriceFeed().fetch("AAA.AX", START, 1, date(2026, 11, 25))


def test_provider_auth_failure_disables_remaining_calls(prices, monkeypatch):
    get = Mock(return_value=httpx.Response(401))
    monkeypatch.setattr(httpx, "get", get)
    feed = PriceFeed()
    for ticker in ["AAA.AX", "BBB.AX"]:
        with pytest.raises(SourceUnavailable):
            feed.fetch(ticker, START, 1, END)
    get.assert_called_once()
    assert "test-key" not in str(feed.failures)


def test_sydney_evening_does_not_need_future_us_bars():
    now = datetime(2026, 12, 15, 8, tzinfo=timezone.utc)
    assert us_completed_weekday(now) == date(2026, 12, 14)
    assert expected_latest_price_date(datetime(2026, 12, 28, 20)) == date(2026, 12, 24)


def test_scheduled_holiday_and_trading_day(monkeypatch):
    clock = Mock()
    monkeypatch.setattr(scheduler, "datetime", clock)
    run = Mock(return_value={})
    monkeypatch.setattr(pipeline, "run_daily_pipeline", run)
    clock.now.return_value = datetime(2026, 12, 28, 19)
    scheduler._run_scheduled_pipeline()
    run.assert_not_called()
    clock.now.return_value = datetime(2026, 12, 29, 19)
    scheduler._run_scheduled_pipeline()
    run.assert_called_once_with(trigger="scheduled")
