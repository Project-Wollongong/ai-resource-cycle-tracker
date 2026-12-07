"""Read-only, publication-date-gated P05/P06 pilot replay."""

from bisect import bisect_right
from dataclasses import replace
from datetime import date
import json
from math import isfinite

from sqlalchemy.orm import Session

from ..analysis.catalyst_lenses import read_all as read_catalyst
from ..analysis.lens_reading import REPORTED
from ..analysis.scoring import RiskAnnouncement, risk_score
from ..analysis.indicators import compute_indicators
from ..analysis.technical_lenses import read_all as read_technical
from ..models import AnalyticalSignal, Announcement, CommodityBar, EvidenceDocument, P3Event, Stock
from .config_service import get_config
from .p5_catalyst_agent import load_events, _dependency_group as catalyst_group
from .p5_fundamental_agent import read_preview
from .p5_technical_agent import _CONFIDENCE, _MAGNITUDE
from .p56_shadow import _group_inputs, _verdict
from .scoring_service import load_bars

REPLAY_VERSION = "p56_publication_replay_v1"
HORIZONS = (5, 20, 60, 120)


def _publication_ledger(session: Session, stock_id: int, manifest: dict):
    """Require real feed metadata or a hash-bound independently checked source."""
    dates, provenance, announcements = {}, {}, {}
    rows = session.query(EvidenceDocument, Announcement).outerjoin(
        Announcement, EvidenceDocument.announcement_id == Announcement.id
    ).filter(EvidenceDocument.stock_id == stock_id).all()
    for doc, ann in rows:
        checked = manifest.get(doc.file_hash_sha256)
        if checked:
            published = date.fromisoformat(checked["published"])
            source = checked["source_url"]
            kind = "verified_local_pdf"
        elif ann and ann.url and not ann.ann_id.startswith("historical:"):
            published = ann.ann_date.date()
            source = ann.url
            kind = "linked_feed"
        else:
            continue
        dates[doc.id] = published
        provenance[doc.id] = {"published": published.isoformat(), "source": source, "kind": kind}
        if ann and not ann.ann_id.startswith("historical:"):
            announcements[doc.id] = ann
    return dates, provenance, announcements, len(rows) - len(dates)


def _forward_outcomes(bars, as_of, benchmark):
    """Separate evaluation: enter at the first stored close strictly after cutoff."""
    index = bisect_right([b.date for b in bars], as_of)
    outcomes = {}
    for horizon in HORIZONS:
        end = index + horizon
        if end >= len(bars):
            outcomes[str(horizon)] = {"status": "insufficient_forward_bars"}
            continue
        start, finish = bars[index], bars[end]
        if not all(isfinite(b.close) and b.close > 0 for b in (start, finish)):
            outcomes[str(horizon)] = {"status": "invalid_price"}
            continue
        stock_return = (finish.close / start.close - 1) * 100
        first, last = benchmark.get(start.date), benchmark.get(finish.date)
        excess = stock_return - (last / first - 1) * 100 if first and last else None
        outcomes[str(horizon)] = {
            "status": "observed", "entry_date": start.date.isoformat(), "exit_date": finish.date.isoformat(),
            "return_pct": round(stock_return, 2), "excess_pct": round(excess, 2) if excess is not None else None,
        }
    return outcomes


def _point(session, stock, as_of, bars, dates, provenance, announcements, events, event_docs, thresholds):
    event_corpus = set()
    visible = []
    for event in events:
        document_id = event_docs[event.event_id]
        published = dates.get(document_id)
        if not published or published > as_of or (event.occurred_on and event.occurred_on > as_of):
            continue
        event_corpus.add(document_id)
        visible.append(replace(event, reported_on=published))
    context = read_preview(session, stock.id, as_of, publication_dates=dates)
    fixed, fundamental = [], []
    refs = {}

    def add(out, engine, key, direction, magnitude, confidence, group, documents):
        idx = len(fixed) + len(fundamental) + 1
        out.append(AnalyticalSignal(
            id=idx, engine=engine, source_event_id=key, direction=direction,
            magnitude=magnitude, confidence=confidence, dependency_group=group,
            evidence_ids_json=json.dumps(documents),
        ))
        refs.update({doc_id: provenance[doc_id] for doc_id in documents})

    for reading in read_technical(bars):
        if reading.status == REPORTED:
            add(fixed, "technical", reading.lens, reading.direction, _MAGNITUDE[reading.magnitude],
                _CONFIDENCE[reading.confidence], f"price_action:{bars[-1].date}", [])
    readers = read_catalyst(visible, as_of)
    for reading in readers:
        if reading.status == REPORTED:
            docs = sorted({event_docs[event_id] for event_id in reading.evidence.get("source_event_ids", [])})
            add(fixed, "catalyst", reading.lens, reading.direction, _MAGNITUDE[reading.magnitude],
                _CONFIDENCE[reading.confidence], catalyst_group(reading, as_of), docs)
    for reading in context["readings"]:
        if reading["status"] == "reported":
            add(fundamental, "fundamental", reading["lens"], reading["direction"],
                0.5 if reading["direction"] != "neutral" else None, 0.5,
                f"announcement_event:{as_of.isoformat()}:{reading['family']}", reading["evidence_ids"])
    disclosed = [
        RiskAnnouncement(
            headline=ann.headline, ann_type=ann.ann_type, ann_date=dates[doc_id],
            price_sensitive=ann.price_sensitive,
        )
        for doc_id, ann in announcements.items() if dates[doc_id] <= as_of
    ]
    score, risk = risk_score(compute_indicators(bars), disclosed, thresholds, as_of)
    blockers = ["catalyst:withdrawn_commitment"] if any(
        r.lens == "milestone" and r.status == REPORTED and r.direction == "negative" for r in readers
    ) else []
    if score < 30:
        blockers.append("legacy_risk_score_below_30")
    blockers.extend(f"legacy_risk:{event.get('reason') or 'material_risk_event'}"
                    for event in risk.get("events", []) if event.get("adjustment", 0) <= -16)
    control, _ = _verdict(_group_inputs(fixed, [], event_corpus)[0], blockers[:5])
    inputs, held, duplicates = _group_inputs(fixed, fundamental, event_corpus)
    experiment, basis = _verdict(inputs, blockers[:5])
    return {
        "stock": stock.code, "as_of": as_of.isoformat(), "last_bar": bars[-1].date.isoformat(),
        "control": control, "with_fundamental": experiment, "basis": basis,
        "held_out": held, "shared_documents": duplicates, "blockers": blockers[:5],
        "fundamental": context["readings"], "evidence": refs,
    }


def replay(session: Session, manifest: dict) -> dict:
    """Replay explicitly chosen checkpoints; does not write to the database."""
    points, coverage = [], {}
    index = {doc["sha256"]: doc for doc in manifest["documents"]}
    if len(index) != len(manifest["documents"]):
        raise ValueError("duplicate document hash in publication manifest")
    matched = {digest for (digest,) in session.query(EvidenceDocument.file_hash_sha256)
               .filter(EvidenceDocument.file_hash_sha256.in_(index)).all()}
    if missing := index.keys() - matched:
        raise ValueError(f"publication manifest hashes not found in evidence: {sorted(missing)}")
    benchmark_code = get_config(session, "benchmark_instrument")
    benchmark = dict(session.query(CommodityBar.date, CommodityBar.close)
                     .filter_by(instrument=benchmark_code).all())
    thresholds = get_config(session, "signal_thresholds")
    for code, days in sorted(manifest["checkpoints"].items()):
        stock = session.query(Stock).filter_by(code=code).one()
        dates, provenance, announcements, excluded = _publication_ledger(session, stock.id, index)
        bars = load_bars(session, stock)
        events = load_events(session, stock.id)
        event_docs = dict(session.query(P3Event.id, P3Event.evidence_document_id)
                          .filter(P3Event.stock_id == stock.id).all())
        coverage[code] = {"dated_documents": len(dates), "excluded_undated": excluded}
        for cutoff in sorted({date.fromisoformat(day) for day in days}):
            historical_bars = [bar for bar in bars if bar.date <= cutoff]
            if not historical_bars:
                points.append({"stock": code, "as_of": cutoff.isoformat(), "status": "no_prices"})
                continue
            point = _point(session, stock, cutoff, historical_bars, dates, provenance,
                           announcements, events, event_docs, thresholds)
            point["forward"] = _forward_outcomes(bars, cutoff, benchmark)
            points.append(point)
    return {"version": REPLAY_VERSION, "benchmark": benchmark_code, "coverage": coverage, "points": points}
