"""Fundamental Agent: the project-quality lenses (P05 v1.0, G1).

The pilot in ``p5_fundamental_agent`` reads money (cash runway, funding change,
financing, contained metal). These five lenses read the project itself:

- ``geology``: same-basis grade between two resource disclosures (F02)
- ``metallurgy``: recovery between two disclosures of the same scope (F03)
- ``development``: the latest study, schedule or construction event (F04)
- ``economics``: study NPV and capital cost between two studies (F04 facts)
- ``permitting``: the latest permit, lease or access event (F05)

Every lens follows the pilot's rules: it only reads sources published before
the cutoff, it stays ``insufficient_data`` rather than guessing, it never
compares figures on different bases, and every reading carries the P03 fact,
event and evidence IDs it rests on. Thresholds are deliberately wide so that a
direction is only given for a change a reader would agree is material.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from math import isfinite

from sqlalchemy.orm import Session

from ..models import Announcement, EvidenceDocument, P3Event, P3Fact, P3ParseRun

LENSES_VERSION = "fundamental_project_lenses_v1"

_LIVE_RUNS = ("parsed", "partial", "review_needed")
_STALE_DAYS = {"development": 365, "permitting": 540}

GRADE_CHANGE_PCT = 10.0
RECOVERY_CHANGE_PP = 5.0
NPV_CHANGE_PCT = 15.0
CAPEX_CHANGE_PCT = 15.0

_DEVELOPMENT_NEGATIVE = {"Project Delay"}
_DEVELOPMENT_POSITIVE = {"Construction Progress Update"}
_STUDY_EVENTS = {"Definitive Feasibility Study / DFS", "Study Update / Revision"}
_PERMIT_POSITIVE_STATUS = {"granted", "effective", "approved", "completed"}
_PERMIT_NEGATIVE_STATUS = {"refused", "rejected", "withdrawn", "appealed", "revoked", "cancelled"}


def _reading(lens, summary, *, status="insufficient_data", direction="neutral", family=None,
             facts=(), events=()):
    return {
        "lens": lens, "status": status, "direction": direction, "summary": summary,
        "family": family, "fact_ids": [f.id for f in facts], "feature_ids": [],
        "event_ids": [e.id for e in events],
        "evidence_ids": sorted({*(f.evidence_document_id for f in facts),
                                *(e.evidence_document_id for e in events)}),
        "lens_version": LENSES_VERSION,
    }


def _load(raw):
    try:
        value = json.loads(raw or "")
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _published_filter(rows, cutoff, as_of, publication_dates):
    """Keep (row, published) pairs known before the cutoff, newest first."""

    if publication_dates is None:
        kept = [(row, published) for row, published in rows if published and published < cutoff]
    else:
        kept = [
            (row, datetime.combine(publication_dates[row.evidence_document_id], time.min))
            for row, _ in rows
            if row.evidence_document_id in publication_dates
            and publication_dates[row.evidence_document_id] <= as_of
        ]
    kept.sort(key=lambda item: (item[1], item[0].id), reverse=True)
    return kept


def _facts(session, stock_id, fact_types, family):
    return session.query(P3Fact, Announcement.ann_date).join(
        EvidenceDocument, P3Fact.evidence_document_id == EvidenceDocument.id
    ).outerjoin(Announcement, EvidenceDocument.announcement_id == Announcement.id).join(
        P3ParseRun, P3Fact.parse_run_id == P3ParseRun.id
    ).filter(
        P3Fact.stock_id == stock_id, P3Fact.fact_type.in_(fact_types), P3Fact.fact_family == family,
        P3Fact.active_result.is_(True), P3Fact.validity_status == "current",
        P3Fact.review_status != "rejected", P3ParseRun.status.in_(_LIVE_RUNS),
        P3Fact.value_numeric.is_not(None),
    ).all()


def _events(session, stock_id, family):
    return session.query(P3Event, Announcement.ann_date).join(
        EvidenceDocument, P3Event.evidence_document_id == EvidenceDocument.id
    ).outerjoin(Announcement, EvidenceDocument.announcement_id == Announcement.id).join(
        P3ParseRun, P3Event.parse_run_id == P3ParseRun.id
    ).filter(
        P3Event.stock_id == stock_id, P3Event.primary_family == family,
        P3Event.active_result.is_(True), P3Event.validity_status == "current",
        P3ParseRun.status.in_(_LIVE_RUNS),
    ).all()


def _two_disclosures(rows, key_fn):
    """Group facts by comparable basis and return the best (newer, older) pair.

    Within a basis, the newest two *different documents* are compared, and a
    document that states two different values for the same basis is skipped as
    ambiguous.
    """

    groups: dict[tuple, dict[int, list]] = defaultdict(lambda: defaultdict(list))
    published_of: dict[int, datetime] = {}
    for fact, published in rows:
        if not isfinite(fact.value_numeric):
            continue
        key = key_fn(fact)
        if key is None:
            continue
        groups[key][fact.evidence_document_id].append(fact)
        published_of[fact.evidence_document_id] = published
    best = None
    for documents in groups.values():
        ordered = sorted(documents, key=lambda doc: (published_of[doc], doc), reverse=True)
        unambiguous = [doc for doc in ordered if len({f.value_numeric for f in documents[doc]}) == 1]
        if len(unambiguous) < 2:
            continue
        newer, older = documents[unambiguous[0]][0], documents[unambiguous[1]][0]
        rank = (published_of[newer.evidence_document_id], newer.id)
        if best is None or rank > best[0]:
            best = (rank, newer, older, published_of[newer.evidence_document_id],
                    published_of[older.evidence_document_id])
    return None if best is None else best[1:]


def _scope(fact):
    project = fact.mapped_project_id or fact.project_id
    if not project:
        return None
    return project, fact.mapped_asset_unit_id or fact.asset_unit_id


def _unit(fact):
    return (fact.unit_normalized or fact.unit or fact.unit_raw or "").casefold() or None


# ---------------------------------------------------------------------------
# Lenses
# ---------------------------------------------------------------------------


def geology(rows, as_of):
    def key(fact):
        meta = _load(fact.metadata_json)
        scope, unit = _scope(fact), _unit(fact)
        classification = meta.get("classification")
        kind = meta.get("resource_or_reserve_type")
        if not scope or not unit or not classification or not kind or fact.status != "reported":
            return None
        return (*scope, unit, str(classification).casefold(), str(kind).casefold(),
                str(meta.get("cutoff_grade")), str(meta.get("commodity") or "").casefold())

    pair = _two_disclosures(rows, key)
    if pair is None:
        return _reading("geology", "证据不足：未找到同一项目、类别、单位和边界品位口径下的两期品位披露。")
    newer, older, newer_at, older_at = pair
    if older.value_numeric <= 0:
        return _reading("geology", "证据不足：前一期品位为零或缺失，无法比较。", facts=[newer, older])
    pct = (newer.value_numeric / older.value_numeric - 1) * 100
    direction = "positive" if pct >= GRADE_CHANGE_PCT else "negative" if pct <= -GRADE_CHANGE_PCT else "neutral"
    unit = newer.unit_normalized or newer.unit or newer.unit_raw or ""
    return _reading(
        "geology",
        f"项目 {_scope(newer)[0]} 同口径品位：{older_at.date()} 的 {older.value_numeric:g} {unit} 到 "
        f"{newer_at.date()} 的 {newer.value_numeric:g} {unit}，变化 {pct:+.1f}%。",
        status="reported", direction=direction, family="resource", facts=[newer, older],
    )


def metallurgy(rows, as_of):
    def key(fact):
        scope = _scope(fact)
        if not scope or (_unit(fact) or "%") != "%":
            return None
        meta = _load(fact.metadata_json)
        # Sighter testwork and a pilot plant are different claims; only compare
        # like with like.
        return (*scope, str(meta.get("scope") or "unspecified").casefold(),
                str(meta.get("product") or meta.get("commodity") or "").casefold())

    pair = _two_disclosures(rows, key)
    if pair is None:
        latest = rows[0] if rows else None
        if latest is None:
            return _reading("metallurgy", "证据不足：没有可核对的回收率披露。")
        fact, published = latest
        return _reading(
            "metallurgy",
            f"{published.date()} 披露回收率 {fact.value_numeric:g}%（单期，无同口径对比）。",
            status="reported", direction="neutral", family="metallurgy", facts=[fact],
        )
    newer, older, newer_at, older_at = pair
    change = newer.value_numeric - older.value_numeric
    direction = "positive" if change >= RECOVERY_CHANGE_PP else "negative" if change <= -RECOVERY_CHANGE_PP else "neutral"
    return _reading(
        "metallurgy",
        f"同口径回收率：{older_at.date()} 的 {older.value_numeric:g}% 到 {newer_at.date()} 的 "
        f"{newer.value_numeric:g}%，变化 {change:+.1f} 个百分点。",
        status="reported", direction=direction, family="metallurgy", facts=[newer, older],
    )


def economics(rows, as_of):
    def key_for(kind):
        def key(fact):
            meta = _load(fact.metadata_json)
            scope = _scope(fact)
            if fact.fact_type != kind or not scope or meta.get("basis") != "study_estimate":
                return None
            currency = (fact.currency_normalized or fact.currency_raw or fact.unit or "").casefold()
            if not currency or currency == "unknown":
                return None
            if kind == "npv":
                # An NPV is only comparable at the same discount rate and tax basis.
                if not meta.get("complete") or meta.get("discount_rate_pct") is None:
                    return None
                return (*scope, currency, str(meta.get("discount_rate_pct")), str(meta.get("tax_basis")))
            return (*scope, currency)
        return key

    npv = _two_disclosures([r for r in rows if r[0].fact_type == "npv"], key_for("npv"))
    capex = _two_disclosures([r for r in rows if r[0].fact_type == "capex"], key_for("capex"))
    if npv is None and capex is None:
        return _reading("economics", "证据不足：未找到同一项目、同币种（NPV 还要同折现率和税前后口径）的两期研究数据。")
    parts, facts, votes = [], [], []
    if npv is not None:
        newer, older, newer_at, older_at = npv
        if older.value_numeric > 0:
            pct = (newer.value_numeric / older.value_numeric - 1) * 100
            parts.append(f"NPV 从 {older_at.date()} 到 {newer_at.date()} 变化 {pct:+.1f}%")
            votes.append(1 if pct >= NPV_CHANGE_PCT else -1 if pct <= -NPV_CHANGE_PCT else 0)
            facts += [newer, older]
    if capex is not None:
        newer, older, newer_at, older_at = capex
        if older.value_numeric > 0:
            pct = (newer.value_numeric / older.value_numeric - 1) * 100
            parts.append(f"资本开支从 {older_at.date()} 到 {newer_at.date()} 变化 {pct:+.1f}%")
            votes.append(-1 if pct >= CAPEX_CHANGE_PCT else 1 if pct <= -CAPEX_CHANGE_PCT else 0)
            facts += [newer, older]
    if not parts:
        return _reading("economics", "证据不足：前一期研究数值为零或缺失。")
    # NPV and capex pulling opposite ways is a mixed reading, not a net one.
    direction = "neutral"
    if votes and all(v >= 0 for v in votes) and any(v > 0 for v in votes):
        direction = "positive"
    elif votes and all(v <= 0 for v in votes) and any(v < 0 for v in votes):
        direction = "negative"
    return _reading("economics", "；".join(parts) + "。", status="reported", direction=direction,
                    family="economics", facts=facts)


def development(rows, as_of):
    recent = [(e, p) for e, p in rows if (as_of - p.date()).days <= _STALE_DAYS["development"]]
    if not recent:
        return _reading("development", "证据不足：近一年没有可核对的研究、进度或建设事件。")
    event, published = recent[0]
    if event.event_type in _DEVELOPMENT_NEGATIVE:
        direction = "negative"
    elif event.event_type in _DEVELOPMENT_POSITIVE or (
        event.event_type in _STUDY_EVENTS and event.event_status in {"reported", "completed"}
    ):
        direction = "positive"
    else:
        direction = "neutral"
    return _reading(
        "development",
        f"{published.date()} 最新开发事件：{event.event_type}（{event.event_status}）。",
        status="reported", direction=direction, family="development", events=[event],
    )


def permitting(rows, as_of):
    recent = [(e, p) for e, p in rows if (as_of - p.date()).days <= _STALE_DAYS["permitting"]]
    if not recent:
        return _reading("permitting", "证据不足：近 18 个月没有可核对的许可、矿权或准入事件。")
    event, published = recent[0]
    status = (event.event_status or "").casefold()
    direction = ("positive" if status in _PERMIT_POSITIVE_STATUS
                 else "negative" if status in _PERMIT_NEGATIVE_STATUS else "neutral")
    return _reading(
        "permitting",
        f"{published.date()} 最新许可事件：{event.event_type}（{event.event_status}）。",
        status="reported", direction=direction, family="permitting", events=[event],
    )


def read_project_lenses(session: Session, stock_id: int, as_of: date, *, publication_dates=None) -> list[dict]:
    """Evaluate the five project lenses without writing anything."""

    cutoff = datetime.combine(as_of + timedelta(days=1), time.min)

    def facts(types, family):
        return _published_filter(_facts(session, stock_id, types, family), cutoff, as_of, publication_dates)

    def events(family):
        return _published_filter(_events(session, stock_id, family), cutoff, as_of, publication_dates)

    return [
        geology(facts(("grade",), "F02"), as_of),
        metallurgy(facts(("recovery",), "F03"), as_of),
        development(events("F04"), as_of),
        economics(facts(("npv", "capex"), "F04"), as_of),
        permitting(events("F05"), as_of),
    ]
