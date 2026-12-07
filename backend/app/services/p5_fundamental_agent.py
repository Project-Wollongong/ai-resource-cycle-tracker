"""Evidence-led Fundamental pilot. Its outputs do not vote in official P06."""

import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from math import isfinite

from sqlalchemy.orm import Session

from ..models import AnalyticalSignal, Announcement, EvidenceDocument, P3Event, P3Fact, P3ParseRun, P4Feature

LOGIC_VERSION = "fundamental_evidence_v2"
_LIVE_RUNS = ("parsed", "partial", "review_needed")
_FEATURES = ("cash_runway_quarters", "net_operating_inflow", "placement_discount_pct")
_FACTS = ("total_available_funding", "total_relevant_outgoings", "estimated_quarters_funding",
          "issue_price", "contained_metal")
_PLACEMENT_EVENTS = ("Placement", "Capital Raising", "Share Purchase Plan / SPP", "Debt Facility", "Convertible Note")
_FINANCING_DOCUMENTS = ("ISSUED CAPITAL", "Commercial / Corporate Transaction")


def _reading(lens, summary, *, status="insufficient_data", direction="neutral", family=None,
             facts=(), features=(), documents=(), events=()):
    return {
        "lens": lens, "status": status, "direction": direction, "summary": summary,
        "family": family, "fact_ids": [f.id for f in facts], "feature_ids": [f.id for f in features],
        "event_ids": [e.id for e in events],
        "evidence_ids": sorted({*documents, *(f.evidence_document_id for f in facts),
                                *(e.evidence_document_id for e in events)}),
    }


def _facts(session, stock_id):
    # Imported baseline dates may be quarter-end, not publication dates.
    return session.query(P3Fact, Announcement.ann_date).join(
        EvidenceDocument, P3Fact.evidence_document_id == EvidenceDocument.id
    ).outerjoin(Announcement, EvidenceDocument.announcement_id == Announcement.id).join(
        P3ParseRun, P3Fact.parse_run_id == P3ParseRun.id
    ).filter(
        P3Fact.stock_id == stock_id,
        P3Fact.fact_type.in_(_FACTS),
        P3Fact.active_result.is_(True), P3Fact.validity_status == "current",
        P3Fact.review_status != "rejected", P3ParseRun.status.in_(_LIVE_RUNS),
    ).order_by(Announcement.ann_date.desc(), P3Fact.id.desc()).all()


def _features(session, stock_id, as_of, facts):
    chosen = {}
    rows = session.query(P4Feature).filter(
        P4Feature.stock_id == stock_id, P4Feature.as_of_date <= as_of,
        P4Feature.feature_name.in_(_FEATURES),
    ).order_by(P4Feature.as_of_date.desc(), P4Feature.id.desc()).all()
    for row in rows:
        refs = _load(row.input_refs_json, list)
        value = _load(row.value_json, dict).get("numeric")
        if (not refs or not all(type(ref) is int and ref in facts for ref in refs)
                or type(value) not in (int, float) or not isfinite(value)):
            continue
        inputs = [facts[ref] for ref in refs]
        if row.evidence_document_id not in {fact.evidence_document_id for fact in inputs}:
            continue
        chosen.setdefault(row.feature_name, (row, value, inputs))
    return chosen


def _load(raw, kind):
    try:
        value = json.loads(raw or "")
    except (ValueError, TypeError):
        return kind()
    return value if isinstance(value, kind) else kind()


def _cash(features, as_of):
    options = [features[key] for key in _FEATURES[:2] if key in features]
    if not options:
        return _reading("cash_runway", "证据不足：没有可核对披露日期和原始事实的现金跑道或净流入指标。")
    feature, value, facts = max(options, key=lambda item: (item[0].as_of_date, item[0].id))
    if (as_of - feature.as_of_date).days > 180:
        return _reading("cash_runway", f"证据不足：最近一期为 {feature.as_of_date}，已超过 180 天。",
                        facts=facts, features=[feature])
    if feature.feature_name == "net_operating_inflow":
        summary, direction = f"{feature.as_of_date} 季度净相关流入 {value:,.0f} {feature.unit or ''}，现金跑道不适用。", "neutral"
    else:
        summary = f"{feature.as_of_date} 季度现金跑道为 {value:.2f} 个季度。"
        direction = "negative" if value < 2 else "neutral"
    return _reading("cash_runway", summary, status="reported", direction=direction,
                    family="financial", facts=facts, features=[feature])


def _funding_change(facts, as_of):
    by_quarter = defaultdict(list)
    for fact, _published in facts:
        if (fact.fact_family == "F08" and fact.fact_type == "total_available_funding"
                and fact.as_of_date and fact.as_of_date <= as_of and fact.value_numeric is not None):
            by_quarter[fact.as_of_date].append(fact)
    quarters = sorted(by_quarter, reverse=True)
    if len(quarters) >= 2:
        recent, prior = quarters[:2]
        current, previous = by_quarter[recent][0], by_quarter[prior][0]
        currency = current.currency_normalized
        unit = current.unit_normalized or current.unit
        if (80 <= (recent - prior).days <= 100 and (as_of - recent).days <= 180
                and currency and currency != "unknown" and currency == previous.currency_normalized
                and unit and unit == (previous.unit_normalized or previous.unit)
                and current.value_numeric >= 0 and previous.value_numeric > 0):
            pct = (current.value_numeric / previous.value_numeric - 1) * 100
            return _reading("funding_change", f"{recent} 可用资金较 {prior} 变化 {pct:+.1f}%。",
                            status="reported", direction="positive" if pct >= 20 else "negative" if pct <= -20 else "neutral",
                            family="financial", facts=[current, previous])
    return _reading("funding_change", "证据不足：未找到币种与单位一致、且可核对披露日期的连续两季资金。")


def _financing(session, stock_id, cutoff, as_of, features, publication_dates=None):
    candidates = session.query(P3Event, Announcement.ann_date, Announcement.headline).join(
        EvidenceDocument, P3Event.evidence_document_id == EvidenceDocument.id
    ).join(Announcement, EvidenceDocument.announcement_id == Announcement.id).join(
        P3ParseRun, P3Event.parse_run_id == P3ParseRun.id
    ).filter(
        P3Event.stock_id == stock_id, P3Event.primary_family == "F06",
        P3Event.event_type.in_(_PLACEMENT_EVENTS), P3Event.active_result.is_(True),
        P3Event.validity_status == "current", P3ParseRun.status.in_(_LIVE_RUNS),
        Announcement.document_category.in_(_FINANCING_DOCUMENTS),
        Announcement.ann_date < cutoff, Announcement.ann_date >= cutoff - timedelta(days=120),
    ).order_by(Announcement.ann_date.desc(), P3Event.id.desc()).all()
    if publication_dates is not None:
        candidates = [
            (event, datetime.combine(publication_dates[event.evidence_document_id], time.min), headline)
            for event, _, headline in candidates
            if event.evidence_document_id in publication_dates
            and 0 <= (as_of - publication_dates[event.evidence_document_id]).days < 120
        ]
    latest = max(candidates, key=lambda row: (row[1], row[0].id), default=None)
    discount = features.get("placement_discount_pct")
    if discount and (as_of - discount[0].as_of_date).days >= 120:
        discount = None
    if not latest and not discount:
        return _reading("financing", "证据不足：近 120 天无可核对的融资状态或配售折价。")
    parts, facts, linked_features, events = [], [], [], []
    if latest:
        event, published, headline = latest
        event_status = event.event_status
        # An explicit completion notice takes precedence over a proposed tag.
        # Share issuance is not evidence that cash was received.
        if event.event_type == "Placement" and headline.casefold().startswith("completion of placement"):
            if event_status != "funds_received":
                event_status = "completed"
        statuses = {"proposed": "拟议，未确认到账", "planned": "计划，未确认到账",
                    "firm_commitments": "取得认购承诺，未确认到账", "completed": "披露完成，未单独确认到账",
                    "funds_received": "公告明确披露已到账"}
        parts.append(f"{published.date()} {event.event_type}：{statuses.get(event_status, '状态未确认')}。")
        events = [event]
    direction = "neutral"
    if discount:
        feature, pct, facts = discount
        linked_features = [feature]
        parts.append(f"{feature.as_of_date} 配售价较公告前收盘价变动 {pct:+.2f}%。两项不默认属于同笔融资。")
        direction = "negative" if pct <= -20 else "neutral"
    return _reading("financing", " ".join(parts), status="reported", direction=direction,
                    family="funding", facts=facts, features=linked_features, events=events)


def _resource_change(facts, as_of):
    comparable = defaultdict(lambda: defaultdict(list))
    for fact, published in facts:
        if (fact.fact_type != "contained_metal" or fact.fact_family != "F02"
                or not fact.mapped_project_id or not fact.unit or fact.value_numeric is None
                or not isfinite(fact.value_numeric) or fact.value_numeric <= 0):
            continue
        meta = _load(fact.metadata_json, dict)
        fields = tuple(meta.get(key) for key in (
            "commodity", "classification", "resource_or_reserve_type", "cutoff_grade", "cutoff_unit",
        ))
        asset = fact.mapped_asset_unit_id
        if not all(fields) or (not asset and meta.get("scope") != "project_total"):
            continue
        effective = fact.as_of_date or fact.effective_date or published.date()
        if effective <= as_of:
            key = (fact.mapped_project_id, asset, fact.unit.casefold(), *(str(field).casefold() for field in fields))
            comparable[key][effective].append(fact)
    candidates = []
    for periods in comparable.values():
        dates = sorted(periods, reverse=True)
        if len(dates) >= 2:
            latest, prior = (periods[period] for period in dates[:2])
            if any(len({f.value_numeric for f in rows}) != 1 for rows in (latest, prior)):
                continue
            if latest[0].evidence_document_id != prior[0].evidence_document_id:
                candidates.append((dates[0], dates[1], latest[0], prior[0]))
    if not candidates:
        return _reading("resource_change", "证据不足：未找到同一项目范围、类别、单位及边界品位口径下的两期资源披露。")
    latest, prior, current, previous = max(candidates, key=lambda item: (item[0], item[1], item[2].id))
    pct = (current.value_numeric / previous.value_numeric - 1) * 100
    return _reading("resource_change", f"项目 {current.mapped_project_id} 同口径金属量：{prior} 至 {latest} 变化 {pct:+.1f}%。",
                    status="reported", direction="neutral", family="resource", facts=[current, previous])


def read_preview(session: Session, stock_id: int, as_of: date, *, publication_dates=None) -> dict:
    """Evaluate without writes; replay can supply a bounded document date ledger."""
    cutoff = datetime.combine(as_of + timedelta(days=1), time.min)
    rows = _facts(session, stock_id)
    if publication_dates is None:
        facts = [(fact, published) for fact, published in rows if published and published < cutoff]
    else:
        facts = [
            (fact, datetime.combine(publication_dates[fact.evidence_document_id], time.min))
            for fact, _ in rows
            if fact.evidence_document_id in publication_dates
            and publication_dates[fact.evidence_document_id] <= as_of
        ]
        facts.sort(key=lambda row: (row[1], row[0].id), reverse=True)
    features = _features(session, stock_id, as_of, {fact.id: fact for fact, _ in facts})
    readings = [
        _cash(features, as_of), _funding_change(facts, as_of),
        _financing(session, stock_id, cutoff, as_of, features, publication_dates), _resource_change(facts, as_of),
    ]
    return {"logic_version": LOGIC_VERSION, "as_of": as_of.isoformat(), "readings": readings}


def analyse(session: Session, stock_id: int, as_of: date) -> dict:
    preview = read_preview(session, stock_id, as_of)
    existing = {r.source_event_id: r for r in session.query(AnalyticalSignal).filter_by(
        stock_id=stock_id, signal_date=as_of, engine="fundamental", logic_version=LOGIC_VERSION,
    )}
    for reading in preview["readings"]:
        lens = reading["lens"]
        row = existing.pop(lens, None)
        if reading["status"] != "reported":
            if row is not None:
                session.delete(row)
            continue
        if row is None:
            row = AnalyticalSignal(stock_id=stock_id, signal_date=as_of, engine="fundamental",
                                   logic_version=LOGIC_VERSION, source_event_id=lens)
            session.add(row)
        row.direction = reading["direction"]
        row.magnitude = 0.5 if row.direction != "neutral" else None
        row.confidence = 0.5
        row.dependency_group = f"announcement_event:{as_of.isoformat()}:{reading['family']}"
        row.evidence_ids_json = json.dumps(reading["evidence_ids"])
        row.feature_ids_json = json.dumps(reading["feature_ids"])
        row.key_drivers_json = json.dumps([reading["summary"]], ensure_ascii=False)
        row.narrative = reading["summary"]
        row.metadata_json = json.dumps({**reading, "preview": True}, ensure_ascii=False)
    session.flush()
    return preview
