"""Run-scoped provider selection for adjusted daily bars."""
import csv
import math
import re
from datetime import date, timedelta
from pathlib import Path

import httpx
import pandas as pd
from yfinance.exceptions import YFRateLimitError

from ..config import settings
from ..market_calendar import asx_open
from .yfinance_ohlcv import fetch_daily


class SourceUnavailable(Exception):
    """Do not keep retrying a blocked provider during the same batch."""


class PriceMismatch(ValueError):
    """The incremental series does not join the stored adjusted price."""


def _eodhd(symbol: str, start: date, end: date) -> list:
    if symbol.endswith(".AX"):
        ticker = symbol[:-3] + ".AU"
    elif symbol in {"LIT", "URA", "REMX"}:
        ticker = symbol + ".US"
    else:
        # A spot metal or an ETF cannot replace a continuous futures contract.
        raise ValueError("unsupported EODHD instrument")
    token = settings.eodhd_api_token.get_secret_value()
    if not token:
        raise SourceUnavailable("EODHD token not configured")
    response = httpx.get(
        f"https://eodhd.com/api/eod/{ticker}",
        headers={"Authorization": f"Bearer {token}"},
        params={"from": start.isoformat(), "to": end.isoformat(), "fmt": "json", "period": "d"},
        timeout=20,
    )
    if response.status_code in (401, 402, 403, 429):
        raise SourceUnavailable(f"EODHD HTTP {response.status_code}")
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list):
        raise ValueError("invalid EODHD response")
    return rows


def _csv(symbol: str) -> list:
    root = Path(settings.price_csv_dir).resolve()
    path = (root / f"{symbol}.csv").resolve()
    if path.parent != root:
        raise ValueError("invalid price file")
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _adjust(rows: list, start: date, end: date) -> pd.DataFrame:
    bars = []
    for row in rows:
        day = date.fromisoformat(row["date"])
        if not start <= day <= end:
            continue
        raw, close = float(row["close"]), float(row["adjusted_close"])
        if not math.isfinite(raw) or raw <= 0:
            raise ValueError("invalid raw close")
        factor = close / raw
        bars.append({"date": day, "close": close, "volume": float(row["volume"]),
                     **{col: float(row[col]) * factor for col in ("open", "high", "low")}})
    return pd.DataFrame(bars)


def _validate(frame: pd.DataFrame, last: date | None, previous: float | None, end: date):
    if frame.empty:
        raise ValueError("no daily prices")
    frame = frame[frame.date <= end].sort_values("date")
    if frame.empty or frame.date.duplicated().any():
        raise ValueError("missing or duplicate price dates")
    for row in frame.itertuples():
        if (not all(math.isfinite(x) and x > 0 for x in (row.open, row.high, row.low, row.close))
                or not row.low <= row.open <= row.high
                or not row.low - 1e-10 <= row.close <= row.high + 1e-10
                or not math.isfinite(row.volume) or row.volume < 0 or int(row.volume) != row.volume):
            raise ValueError("invalid daily bar")
    if last is not None:
        overlap = frame[frame.date == last]
        if overlap.empty or not math.isclose(float(overlap.iloc[0].close), previous, rel_tol=0.001, abs_tol=1e-7):
            raise PriceMismatch("check symbol, currency, split or dividend adjustment")
        frame = frame[frame.date > last]
    if frame.empty:
        raise ValueError("no new bars")
    return frame


class PriceFeed:
    def __init__(self):
        self.sources = settings.price_sources.split(",")
        self.disabled = set()
        self.used = {}
        self.failures = {}

    def fetch(self, symbol: str, last: date | None, previous: float | None, end: date) -> pd.DataFrame:
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9.=-]{0,24}", symbol):
            raise ValueError("invalid price symbol")
        start = last or end - timedelta(days=730)
        failure = None
        for source in self.sources:
            if source in self.disabled:
                continue
            try:
                if source == "yfinance":
                    frame = fetch_daily(symbol, start=start)
                else:
                    rows = _csv(symbol) if source == "csv" else _eodhd(symbol, start, end)
                    frame = _adjust(rows, start, end)
                frame = _validate(frame, last, previous, end)
                if frame.iloc[-1].date < end:
                    raise ValueError("incomplete daily series")
                if last and symbol.endswith(".AX"):
                    days = set(frame.date)
                    day = last + timedelta(days=1)
                    while day <= end:
                        if day.year in (2026, 2027) and asx_open(day) and day not in days:
                            raise ValueError(f"missing ASX session {day}")
                        day += timedelta(days=1)
                self.used[symbol] = source
                return frame
            except Exception as exc:
                # Provider libraries use different exception hierarchies; never log
                # response bodies, request URLs or authorization headers.
                failure = exc
                if isinstance(exc, (YFRateLimitError, SourceUnavailable)):
                    self.disabled.add(source)
                self.failures.setdefault(symbol, {})[source] = (
                    str(exc) if isinstance(exc, SourceUnavailable) else type(exc).__name__
                )
        if failure is not None:
            raise failure
        raise SourceUnavailable("all price providers paused for this run")
