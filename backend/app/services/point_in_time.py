"""Point-in-time (As-Of) visibility rules.

Every row that can feed an analysis carries ``available_at``: the earliest UTC
moment the system could have known it. Replays and historical analysis only see
rows whose ``available_at`` is at or before the analysis cutoff, and they read
the configuration that was in force at that cutoff.

All datetimes here are naive UTC, matching how the rest of the database stores
timestamps (SQLite ``CURRENT_TIMESTAMP`` and the ASX feed are both UTC).

``available_at_basis`` records how ``available_at`` was derived, so a replay can
tell an exact timestamp from a conservative estimate:

- ``source_timestamp``: the source published a time (ASX release time).
- ``date_only_end_of_day``: only a date was known; taken as 23:59:59 Sydney.
- ``market_close``: a daily bar, available once its exchange has closed.
- ``source_announcement``: a P3 fact or event, inherits its announcement.
- ``source_document``: a P3 fact or event without an announcement, from the
  evidence document's date.
- ``event_reported_on``: a P3 event with neither, from its own reported_on.
- ``as_of_date_end_of_day``: a P4 feature, end of its as-of day in Sydney.
- ``row_created_at``: nothing better was known; the time the row was written.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import inspect
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from ..models import (
    Announcement,
    AppConfig,
    AppConfigHistory,
    CommodityBar,
    EvidenceDocument,
    P3Event,
    P3Fact,
    P4Feature,
    PriceBar,
)

SYDNEY = ZoneInfo("Australia/Sydney")
NEW_YORK = ZoneInfo("America/New_York")

# ASX closes at 16:00 with the closing single price auction finishing by ~16:12.
ASX_CLOSE = time(16, 15)
# US futures and ETFs (commodity proxies) are taken as settled by 17:00 New York.
US_CLOSE = time(17, 0)

BASIS_SOURCE_TIMESTAMP = "source_timestamp"
BASIS_DATE_ONLY = "date_only_end_of_day"
BASIS_MARKET_CLOSE = "market_close"
BASIS_SOURCE_ANNOUNCEMENT = "source_announcement"
BASIS_SOURCE_DOCUMENT = "source_document"
BASIS_EVENT_REPORTED_ON = "event_reported_on"
BASIS_AS_OF_DATE = "as_of_date_end_of_day"
BASIS_ROW_CREATED = "row_created_at"

EXACT_BASES = frozenset(
    {BASIS_SOURCE_TIMESTAMP, BASIS_MARKET_CLOSE, BASIS_SOURCE_ANNOUNCEMENT, BASIS_AS_OF_DATE}
)

POINT_IN_TIME_MODELS = (Announcement, PriceBar, CommodityBar, P3Fact, P3Event, P4Feature)
# The before_insert listener that calls stamp_available_at is registered in models.py.


# ---------------------------------------------------------------------------
# Clock helpers
# ---------------------------------------------------------------------------


def local_to_utc(day: date, at: time, zone: ZoneInfo) -> datetime:
    """Return the naive UTC datetime for a wall-clock time in ``zone``."""

    local = datetime.combine(day, at, tzinfo=zone)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def as_of_cutoff_utc(as_of_date: date) -> datetime:
    """End of ``as_of_date`` in Sydney, as naive UTC.

    An analysis "as of" an ASX trading day sees everything released up to the end
    of that Sydney calendar day. Using naive ``time.max`` on UTC data would leak up
    to 11 hours of the next Sydney morning into the replay.
    """

    return local_to_utc(as_of_date, time(23, 59, 59), SYDNEY)


def _to_naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _is_date_only(value: datetime) -> bool:
    return value.tzinfo is None and value.time() == time(0, 0)


# ---------------------------------------------------------------------------
# available_at derivation, per row type
# ---------------------------------------------------------------------------


def announcement_available_at(ann_date: datetime) -> tuple[datetime, str]:
    if _is_date_only(ann_date):
        # Historical imports only know the Sydney publication date. Taking the
        # end of that day can delay an announcement by a few hours but never
        # lets it appear early.
        return as_of_cutoff_utc(ann_date.date()), BASIS_DATE_ONLY
    return _to_naive_utc(ann_date), BASIS_SOURCE_TIMESTAMP


def price_bar_available_at(bar_date: date) -> tuple[datetime, str]:
    return local_to_utc(bar_date, ASX_CLOSE, SYDNEY), BASIS_MARKET_CLOSE


def commodity_bar_available_at(instrument: str, bar_date: date) -> tuple[datetime, str]:
    if instrument.upper().endswith(".AX"):
        return local_to_utc(bar_date, ASX_CLOSE, SYDNEY), BASIS_MARKET_CLOSE
    return local_to_utc(bar_date, US_CLOSE, NEW_YORK), BASIS_MARKET_CLOSE


def p4_feature_available_at(as_of_date: date) -> tuple[datetime, str]:
    return as_of_cutoff_utc(as_of_date), BASIS_AS_OF_DATE


def _source_available_at(
    conn: Connection, announcement_id: int | None, evidence_document_id: int | None
) -> tuple[datetime, str] | None:
    if announcement_id is not None:
        row = conn.execute(
            Announcement.__table__.select()
            .with_only_columns(
                Announcement.__table__.c.available_at, Announcement.__table__.c.ann_date
            )
            .where(Announcement.__table__.c.id == announcement_id)
        ).first()
        if row is not None:
            if row.available_at is not None:
                return _coerce_datetime(row.available_at), BASIS_SOURCE_ANNOUNCEMENT
            if row.ann_date is not None:
                return announcement_available_at(_coerce_datetime(row.ann_date))[0], BASIS_SOURCE_ANNOUNCEMENT
    if evidence_document_id is not None:
        row = conn.execute(
            EvidenceDocument.__table__.select()
            .with_only_columns(EvidenceDocument.__table__.c.document_date)
            .where(EvidenceDocument.__table__.c.id == evidence_document_id)
        ).first()
        if row is not None and row.document_date is not None:
            available_at, _ = announcement_available_at(_coerce_datetime(row.document_date))
            return available_at, BASIS_SOURCE_DOCUMENT
    return None


def _reported_on_available_at(reported_on: Any) -> tuple[datetime, str]:
    available_at, _ = announcement_available_at(_coerce_datetime(reported_on))
    return available_at, BASIS_EVENT_REPORTED_ON


def _coerce_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time(0, 0))
    return datetime.fromisoformat(str(value))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Automatic stamping on insert
# ---------------------------------------------------------------------------


def stamp_available_at(target: Any, conn: Connection) -> None:
    """Fill ``available_at`` and its basis on a new row if the writer did not."""

    if getattr(target, "available_at", None) is not None:
        if not getattr(target, "available_at_basis", None):
            target.available_at_basis = BASIS_SOURCE_TIMESTAMP
        target.available_at = _to_naive_utc(target.available_at)
        return

    derived: tuple[datetime, str] | None = None
    if isinstance(target, Announcement) and target.ann_date is not None:
        derived = announcement_available_at(target.ann_date)
    elif isinstance(target, PriceBar) and target.date is not None:
        derived = price_bar_available_at(target.date)
    elif isinstance(target, CommodityBar) and target.date is not None and target.instrument:
        derived = commodity_bar_available_at(target.instrument, target.date)
    elif isinstance(target, (P3Fact, P3Event)):
        derived = _source_available_at(conn, target.announcement_id, target.evidence_document_id)
        if derived is None and isinstance(target, P3Event) and target.reported_on is not None:
            derived = _reported_on_available_at(target.reported_on)
    elif isinstance(target, P4Feature) and target.as_of_date is not None:
        derived = p4_feature_available_at(target.as_of_date)

    if derived is None:
        derived = (_utcnow(), BASIS_ROW_CREATED)
    target.available_at, target.available_at_basis = derived


# ---------------------------------------------------------------------------
# Backfill for rows written before available_at existed
# ---------------------------------------------------------------------------


def backfill_available_at(conn: Connection, batch_size: int = 2000) -> dict[str, int]:
    """Derive ``available_at`` for rows that predate the column. Idempotent.

    Announcements go first so P3 facts and events can inherit from them.
    """

    counts: dict[str, int] = {}
    order = (Announcement, PriceBar, CommodityBar, P4Feature, P3Event, P3Fact)
    for model in order:
        table = model.__table__
        if "available_at" not in {c["name"] for c in inspect(conn).get_columns(table.name)}:
            continue
        updated = 0
        while True:
            rows = conn.execute(
                table.select().where(table.c.available_at.is_(None)).limit(batch_size)
            ).mappings().all()
            if not rows:
                break
            for row in rows:
                derived = _derive_for_row(conn, model, row)
                conn.execute(
                    table.update()
                    .where(table.c.id == row["id"])
                    .values(available_at=derived[0], available_at_basis=derived[1])
                )
            updated += len(rows)
        counts[table.name] = updated
    return counts


def _derive_for_row(conn: Connection, model: type, row: Any) -> tuple[datetime, str]:
    derived: tuple[datetime, str] | None = None
    if model is Announcement and row["ann_date"] is not None:
        derived = announcement_available_at(_coerce_datetime(row["ann_date"]))
    elif model is PriceBar and row["date"] is not None:
        derived = price_bar_available_at(_coerce_datetime(row["date"]).date())
    elif model is CommodityBar and row["date"] is not None:
        derived = commodity_bar_available_at(row["instrument"], _coerce_datetime(row["date"]).date())
    elif model is P4Feature and row["as_of_date"] is not None:
        derived = p4_feature_available_at(_coerce_datetime(row["as_of_date"]).date())
    elif model in (P3Fact, P3Event):
        derived = _source_available_at(conn, row["announcement_id"], row["evidence_document_id"])
        if derived is None and model is P3Event and row["reported_on"] is not None:
            derived = _reported_on_available_at(row["reported_on"])
    if derived is None:
        created = row.get("created_at") if hasattr(row, "get") else None
        derived = (_coerce_datetime(created) if created else _utcnow(), BASIS_ROW_CREATED)
    return derived


# ---------------------------------------------------------------------------
# Query helper
# ---------------------------------------------------------------------------


def visible_as_of(query, model: type, cutoff: datetime):
    """Restrict ``query`` to rows of ``model`` known at or before ``cutoff``."""

    return query.filter(model.available_at.is_not(None), model.available_at <= cutoff)


# ---------------------------------------------------------------------------
# Configuration as of a moment
# ---------------------------------------------------------------------------


def config_as_of(session: Session, cutoff: datetime) -> dict[str, Any]:
    """Rebuild the app configuration that was in force at ``cutoff``.

    Uses ``app_config_history``. For each key:

    - the newest change at or before the cutoff gives the value (``history``);
    - otherwise, if the key changed later, the value before that first change
      (``history_before_first_change``), or the code default if the key did not
      exist yet;
    - otherwise the current value, since it was never changed (``unchanged``).
      If the key also has no stored row it is the code default (``default``).

    Returns ``{"config", "provenance", "fingerprint", "exact"}``. ``exact`` is
    False when any key relied on an unchanged current value whose start date is
    unknown and the row was updated after the cutoff.
    """

    from .config_service import DEFAULTS

    config: dict[str, Any] = {key: value for key, value in DEFAULTS.items()}
    provenance: dict[str, str] = {key: "default" for key in DEFAULTS}
    exact = True

    stored = {row.key: row for row in session.query(AppConfig).all()}
    keys = set(DEFAULTS) | set(stored)
    for key in sorted(keys):
        before = (
            session.query(AppConfigHistory)
            .filter(AppConfigHistory.key == key, AppConfigHistory.changed_at <= cutoff)
            .order_by(AppConfigHistory.changed_at.desc(), AppConfigHistory.id.desc())
            .first()
        )
        if before is not None:
            config[key] = json.loads(before.new_value)
            provenance[key] = "history"
            continue
        after = (
            session.query(AppConfigHistory)
            .filter(AppConfigHistory.key == key, AppConfigHistory.changed_at > cutoff)
            .order_by(AppConfigHistory.changed_at.asc(), AppConfigHistory.id.asc())
            .first()
        )
        if after is not None:
            if after.old_value is not None:
                config[key] = json.loads(after.old_value)
                provenance[key] = "history_before_first_change"
            elif key in DEFAULTS:
                config[key] = DEFAULTS[key]
                provenance[key] = "default"
            else:
                config.pop(key, None)
                provenance.pop(key, None)
            continue
        row = stored.get(key)
        if row is not None:
            config[key] = json.loads(row.value)
            provenance[key] = "unchanged"
            if row.updated_at is not None and _coerce_datetime(row.updated_at) > cutoff:
                # Written after the cutoff with no history entry (seeded by
                # ensure_defaults). It matches the code default unless a
                # migration rewrote it, so the value is right but unproven.
                exact = exact and json.loads(row.value) == DEFAULTS.get(key)

    return {
        "config": config,
        "provenance": provenance,
        "fingerprint": config_fingerprint(config),
        "exact": exact,
    }


def config_fingerprint(config: dict[str, Any]) -> str:
    encoded = json.dumps(config, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
