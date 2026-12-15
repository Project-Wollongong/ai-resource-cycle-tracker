"""Daily OHLCV via yfinance. ASX tickers use the .AX suffix.

auto_adjust=True supplies adjusted prices. Never invent missing OHLCV fields.
"""

import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
import yfinance as yf

EMPTY = pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
YFINANCE_CACHE_DIR = Path(tempfile.gettempdir()) / "ai-resource-cycle-tracker-yfinance-cache"
YFINANCE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
yf.set_tz_cache_location(str(YFINANCE_CACHE_DIR))


def fetch_daily(symbol: str, start: date | None = None, period: str = "2y") -> pd.DataFrame:
    """Fetch daily bars. `start` for incremental sync, else `period` backfill.

    Returns a DataFrame[date, open, high, low, close, volume] where `date` is a
    python date in the instrument's exchange timezone.
    """
    ticker = yf.Ticker(symbol)
    # Let the pipeline distinguish provider errors from an empty trading interval.
    window = {"start": start} if start is not None else {"period": period}
    df = ticker.history(**window, auto_adjust=True, raise_errors=True)
    if df is None or df.empty:
        return EMPTY.copy()

    df = df.reset_index()
    df.columns = [str(c).lower() for c in df.columns]
    if not set(EMPTY.columns).issubset(df.columns):
        raise ValueError(f"missing daily price columns for {symbol}")
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df[["date", "open", "high", "low", "close", "volume"]]
