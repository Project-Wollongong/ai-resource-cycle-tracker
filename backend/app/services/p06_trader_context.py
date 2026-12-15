"""As-Of context for the P06 Trader Agent (PRD section 3, plan task 3.2).

The model never queries the database itself. This builder decides what it may
see, and nothing dated after ``As_Of_Time`` gets in:

- P05 signals with ``signal_date`` on or before the as-of date (with their
  narratives), newest first, over a bounded look-back;
- Forward Catalyst Map rows on or before the as-of date;
- daily price bars on or before the as-of date;
- announcements released before the end of the as-of day in Sydney;
- earlier P06 assessments whose ``as_of_time`` is before this one.

Rows are cut to fixed limits so one stock cannot blow the token budget.
Once point-in-time ``available_at`` (PR #8) is merged, the announcement and
price filters should switch to it.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import json
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from ..models import AnalyticalSignal, Announcement, ForwardCatalystMap, P06Assessment, PriceBar, Stock

SYDNEY = ZoneInfo("Australia/Sydney")

SIGNAL_LOOKBACK_DAYS = 120
ANNOUNCEMENT_LOOKBACK_DAYS = 120
PRICE_LOOKBACK_DAYS = 260
MAX_SIGNALS = 60
MAX_ANNOUNCEMENTS = 40
MAX_PREVIOUS = 3
MAX_NARRATIVE_CHARS = 1500


def as_of_cutoff_utc(as_of: date) -> datetime:
    local = datetime.combine(as_of, time(23, 59, 59), tzinfo=SYDNEY)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _json(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _clip(text: str | None, limit: int = MAX_NARRATIVE_CHARS) -> str | None:
    if text is None:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_context(session: Session, stock: Stock, as_of: date) -> dict[str, Any]:
    cutoff = as_of_cutoff_utc(as_of)

    signals = (
        session.query(AnalyticalSignal)
        .filter(
            AnalyticalSignal.stock_id == stock.id,
            AnalyticalSignal.signal_date <= as_of,
            AnalyticalSignal.signal_date >= as_of - timedelta(days=SIGNAL_LOOKBACK_DAYS),
        )
        .order_by(AnalyticalSignal.signal_date.desc(), AnalyticalSignal.id.desc())
        .limit(MAX_SIGNALS)
        .all()
    )
    catalyst_maps = (
        session.query(ForwardCatalystMap)
        .filter(ForwardCatalystMap.stock_id == stock.id, ForwardCatalystMap.as_of_date <= as_of)
        .order_by(ForwardCatalystMap.as_of_date.desc(), ForwardCatalystMap.id.desc())
        .limit(2)
        .all()
    )
    bars = (
        session.query(PriceBar)
        .filter(
            PriceBar.stock_id == stock.id,
            PriceBar.date <= as_of,
            PriceBar.date >= as_of - timedelta(days=PRICE_LOOKBACK_DAYS),
        )
        .order_by(PriceBar.date.asc())
        .all()
    )
    announcements = (
        session.query(Announcement)
        .filter(
            Announcement.stock_id == stock.id,
            Announcement.ann_date <= cutoff,
            Announcement.ann_date >= cutoff - timedelta(days=ANNOUNCEMENT_LOOKBACK_DAYS),
        )
        .order_by(Announcement.ann_date.desc(), Announcement.id.desc())
        .limit(MAX_ANNOUNCEMENTS)
        .all()
    )
    previous = (
        session.query(P06Assessment)
        .filter(P06Assessment.stock_id == stock.id, P06Assessment.as_of_time < cutoff,
                P06Assessment.status == "ok")
        .order_by(P06Assessment.as_of_time.desc(), P06Assessment.id.desc())
        .limit(MAX_PREVIOUS)
        .all()
    )

    return {
        "stock": {"id": stock.id, "code": stock.code, "name": stock.name,
                  "commodity": stock.commodity, "stage": stock.stage},
        "as_of_time": cutoff.isoformat() + "Z",
        "as_of_date": as_of.isoformat(),
        "p05_signals": [
            {
                "id": s.id, "engine": s.engine, "signal_date": s.signal_date.isoformat(),
                "direction": s.direction, "magnitude": s.magnitude, "confidence": s.confidence,
                "persistence": s.persistence, "dependency_group": s.dependency_group,
                "source_event_id": s.source_event_id, "logic_version": s.logic_version,
                "key_drivers": _json(s.key_drivers_json, []), "key_risks": _json(s.key_risks_json, []),
                "evidence_ids": _json(s.evidence_ids_json, []), "narrative": _clip(s.narrative),
            }
            for s in signals
        ],
        "forward_catalyst_map": [
            {
                "as_of_date": m.as_of_date.isoformat(), "current_stage": m.current_stage,
                "previous_stage": m.previous_stage, "next_expected_event": m.next_expected_event,
                "expected_window": m.expected_window, "importance": m.importance,
                "probability": m.probability, "bottlenecks": _json(m.bottlenecks_json, []),
                "change_since_previous": m.change_since_previous,
            }
            for m in catalyst_maps
        ],
        "price_bars": [
            {"date": b.date.isoformat(), "open": b.open, "high": b.high, "low": b.low,
             "close": b.close, "volume": b.volume}
            for b in bars
        ],
        "announcements": [
            {"id": a.id, "released_at": a.ann_date.isoformat(), "headline": a.headline,
             "price_sensitive": a.price_sensitive, "category": a.document_category,
             "evidence_document_id": a.evidence_document_id}
            for a in announcements
        ],
        "previous_assessments": [
            {"id": p.id, "as_of_time": p.as_of_time.isoformat() + "Z",
             "assessment": _json(p.assessment_json, {})}
            for p in previous
        ],
        "data_gaps": [
            "Sentiment engine is not connected; absence is not a negative signal.",
            *([] if signals else ["No P05 signals in the look-back window."]),
            *([] if bars else ["No price bars on or before the as-of date."]),
        ],
    }
