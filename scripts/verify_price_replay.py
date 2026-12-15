"""Replay stored adjusted stock bars offline. Never write to the source database."""
import argparse
import csv
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from yfinance.exceptions import YFRateLimitError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.config import settings
from app.database import Base
from app.datasources.daily_prices import PriceFeed
from app.models import PriceBar, Stock
from app.services.market_data import sync_stock_prices


def replay(source: sqlite3.Connection, end: date, days: int) -> dict:
    rows = source.execute(
        """SELECT code FROM stocks WHERE active=1 AND listing_status NOT IN ('Delisted','Suspended')
           ORDER BY code"""
    ).fetchall()
    if not rows:
        raise ValueError("no active stocks")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    expected = {}
    with TemporaryDirectory() as directory, Session(engine) as db:
        for (code,) in rows:
            bars = source.execute(
                """SELECT date,open,high,low,close,volume FROM price_bars JOIN stocks ON stock_id=stocks.id
                   WHERE code=? AND date<=? ORDER BY date DESC LIMIT ?""",
                (code, end.isoformat(), days + 1),
            ).fetchall()[::-1]
            if len(bars) != days + 1 or bars[-1][0] != end.isoformat():
                raise ValueError(f"{code}: missing requested history through {end}")
            dates = [date.fromisoformat(bar[0]) for bar in bars]
            if expected and dates != calendar:
                raise ValueError(f"{code}: inconsistent trading dates")
            calendar = dates
            expected[code] = bars
            stock = Stock(code=code, name=code, commodity="gold")
            db.add(stock)
            db.flush()
            _, op, high, low, close, volume = bars[0]
            db.add(PriceBar(stock_id=stock.id, date=dates[0], open=op, high=high,
                            low=low, close=close, volume=volume))
            path = Path(directory) / f"{code}.AX.csv"
            if path.parent != Path(directory):
                raise ValueError("invalid ticker path")
            with path.open("x", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["date", "open", "high", "low", "close", "volume", "adjusted_close"])
                for bar in bars:
                    writer.writerow([*bar, bar[4]])
        db.commit()
        counts = {}
        stocks = db.query(Stock).all()
        with patch.object(settings, "price_sources", "yfinance,csv"), \
             patch.object(settings, "price_csv_dir", directory), \
             patch("app.datasources.daily_prices.fetch_daily", side_effect=YFRateLimitError()) as primary:
            for day in calendar[1:]:
                with patch("app.services.market_data.expected_latest_price_date", return_value=day):
                    feed = PriceFeed()
                    counts[day.isoformat()] = sum(sync_stock_prices(db, s, feed) for s in stocks)
                    if set(feed.used.values()) != {"csv"}:
                        raise RuntimeError("fallback not exercised")
                    if sum(sync_stock_prices(db, s, PriceFeed()) for s in stocks):
                        raise RuntimeError("non-idempotent refresh")
            if primary.call_count != days:
                raise RuntimeError("unexpected requests after rate limit")
        for stock in stocks:
            actual = [(b.date.isoformat(), b.open, b.high, b.low, b.close, b.volume)
                      for b in db.query(PriceBar).filter_by(stock_id=stock.id).order_by(PriceBar.date)]
            if actual != expected[stock.code]:
                raise RuntimeError(f"{stock.code}: replay mismatch")
        return {"mode": "offline", "stocks": len(stocks), "matched_bars": sum(counts.values()),
                "by_date": counts, "duplicate_writes": 0, "simulated_rate_limits": primary.call_count}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--days", type=int, default=3, choices=range(1, 31))
    args = parser.parse_args()
    uri = Path(settings.db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        print(json.dumps(replay(conn, args.end, args.days), indent=2))
