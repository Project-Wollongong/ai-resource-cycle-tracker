"""Incremental daily bars shared by the watchlist, proxies and benchmark."""

import logging
from sqlalchemy.orm import Session

from ..datasources.daily_prices import PriceFeed
from ..market_calendar import us_completed_weekday
from ..models import CommodityBar, PriceBar, Stock
from .config_service import get_config
from .startup_refresh import expected_latest_price_date

logger = logging.getLogger(__name__)


def sync_stock_prices(session: Session, stock: Stock, feed: PriceFeed | None = None) -> int:
    """Fetch new daily bars for a stock. First run backfills ~2y (≈500 trading days)."""
    if stock.listing_status in ("Suspended", "Delisted"):
        return 0
    previous = (session.query(PriceBar).filter_by(stock_id=stock.id)
                .order_by(PriceBar.date.desc()).first())
    last = previous.date if previous else None
    cutoff = expected_latest_price_date()
    if last is not None and last >= cutoff:
        return 0
    if stock.exchange != "ASX" or stock.trading_currency != "AUD":
        raise ValueError("only AUD-denominated ASX stock quotes are configured")
    df = (feed or PriceFeed()).fetch(f"{stock.code}.AX", last, previous.close if previous else None, cutoff)
    current = next((r for r in stock.identity_history if r.kind == "ticker" and r.is_current), None)
    if current and current.valid_from and df.date.min() < current.valid_from:
        if previous:
            raise ValueError("verify prices before ticker change separately")
        df = df[df.date >= current.valid_from]
    added = 0
    for row in df.itertuples(index=False):
        session.add(
            PriceBar(
                stock_id=stock.id,
                date=row.date,
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=int(row.volume),
            )
        )
        added += 1
    session.commit()
    return added


def sync_instrument(session: Session, instrument: str, feed: PriceFeed | None = None) -> int:
    previous = (session.query(CommodityBar).filter_by(instrument=instrument)
                .order_by(CommodityBar.date.desc()).first())
    last = previous.date if previous else None
    cutoff = expected_latest_price_date()
    if not instrument.endswith(".AX"):
        cutoff = min(cutoff, us_completed_weekday())
    if last and last >= cutoff:
        return 0
    df = (feed or PriceFeed()).fetch(instrument, last, previous.close if previous else None, cutoff)
    added = 0
    for row in df.itertuples(index=False):
        session.add(CommodityBar(instrument=instrument, date=row.date, close=float(row.close)))
        added += 1
    session.commit()
    return added


def sync_all_instruments(session: Session, feed: PriceFeed | None = None) -> dict[str, int]:
    """Commodity proxies + backtest benchmark."""
    instruments = set(get_config(session, "commodity_instruments").values())
    instruments.add(get_config(session, "benchmark_instrument"))
    results: dict[str, int] = {}
    feed = feed or PriceFeed()
    for instrument in sorted(instruments):
        try:
            results[instrument] = sync_instrument(session, instrument, feed)
        except Exception as exc:
            session.rollback()
            feed.used.pop(instrument, None)
            logger.warning("commodity sync failed for %s: %s", instrument, type(exc).__name__)
            results[instrument] = -1
    return results
