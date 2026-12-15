"""A stored-data counterfactual of P06, isolated from the official pipeline."""

import json
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..analysis.catalyst_lenses import read_all as read_catalyst
from ..models import AnalyticalSignal, FusionRecord, P3Event, P3ParseRun, PipelineRun, PipelineRunItem, Stock
from .p5_catalyst_agent import load_events
from .p5_fundamental_agent import LOGIC_VERSION, analyse
from .p5_p6_adapter import (
    P6_RULE_VERSION, _confidence_from_readings, _independence_from_readings,
    _signal_structure, _strength_from_readings,
)

SHADOW_VERSION = "fundamental_shadow_v1"


def _source_ids(row):
    return set(json.loads(row.evidence_ids_json or "[]"))


def _restore_catalyst_sources(session, stock_id, as_of, baseline):
    if not any(r.engine == "catalyst" and not _source_ids(r) for r in baseline):
        return baseline, []
    events = [e for e in load_events(session, stock_id) if e.reported_on and e.reported_on <= as_of]
    replay = {r.lens: r for r in read_catalyst(events, as_of)}
    event_docs = dict(session.query(P3Event.id, P3Event.evidence_document_id)
                      .filter(P3Event.id.in_([e.event_id for e in events])).all())
    restored, reconciled = [], []
    for row in baseline:
        if row.engine != "catalyst" or _source_ids(row):
            restored.append(row)
            continue
        stored = json.loads(row.metadata_json or "{}")
        reading = replay.get(stored.get("lens"))
        if (reading is None or reading.status != "reported" or reading.direction != row.direction
                or reading.summary != stored.get("summary")):
            restored.append(row)
            continue
        details = dict(reading.evidence)
        event_ids = details.pop("source_event_ids", [])
        documents = sorted({event_docs[event] for event in event_ids if event in event_docs})
        if not documents or details != (stored.get("evidence") or {}):
            restored.append(row)
            continue
        restored.append(AnalyticalSignal(
            id=row.id, engine=row.engine, direction=row.direction, dependency_group=row.dependency_group,
            magnitude=row.magnitude, confidence=row.confidence, evidence_ids_json=json.dumps(documents),
        ))
        reconciled.append({"signal_id": row.id, "evidence_ids": documents})
    return restored, reconciled


def _group_inputs(fixed, new, catalyst_corpus):
    """Keep same documents together, and abstain where old lineage is ambiguous."""
    untraced = [
        row for row in fixed if row.engine == "catalyst"
        and not _source_ids(row)
    ]
    held = []
    rows = list(fixed)
    for row in new:
        other_groups = {r.dependency_group for r in untraced if r.dependency_group != row.dependency_group}
        if _source_ids(row) & catalyst_corpus and other_groups:
            held.append({"signal_id": row.id, "lens": row.source_event_id,
                         "reason": "legacy_catalyst_overlap_unresolved",
                         "evidence_ids": sorted(_source_ids(row) & catalyst_corpus)})
        else:
            rows.append(row)
    # Linked components keep shared evidence together even when two lenses
    # attach different family keys to one document, or overlap transitively.
    parents = list(range(len(rows)))

    def root(i):
        while parents[i] != i:
            i = parents[i]
        return i

    sources = {}
    groups = {}
    duplicates = []
    for i, row in enumerate(rows):
        if not row.dependency_group and not _source_ids(row):
            continue
        if row.dependency_group:
            j = groups.setdefault(row.dependency_group, i)
            parents[root(i)] = root(j)
        for evidence_id in sorted(_source_ids(row)):
            j = sources.setdefault(evidence_id, i)
            if j != i:
                duplicates.append({"evidence_id": evidence_id, "signal_ids": [rows[j].id, row.id]})
            parents[root(i)] = root(j)

    result = []
    for i, row in enumerate(rows):
        if not row.dependency_group and not _source_ids(row):
            result.append(row)
            continue
        # Do not mutate the ORM object. A transient reading is all the rule
        # functions need; official vote counts and signal rows stay untouched.
        result.append(AnalyticalSignal(
            id=row.id, engine=row.engine, direction=row.direction,
            magnitude=row.magnitude, confidence=row.confidence,
            dependency_group=f"shadow_source:{root(i)}",
        ))
    return result, held, duplicates


def _source_confidence(rows):
    by_source = {}
    for row in rows:
        if row.direction != "neutral" and row.dependency_group and row.confidence is not None:
            by_source.setdefault(row.dependency_group, []).append(row.confidence)
    return _confidence_from_readings([
        AnalyticalSignal(direction="positive", dependency_group=group, confidence=sum(values) / len(values))
        for group, values in by_source.items()
    ])


def _verdict(rows, blockers):
    strength, basis = _strength_from_readings(rows)
    return {
        "result": "blocked" if blockers else strength, "strength": strength,
        "structure": _signal_structure(rows), "confidence": _source_confidence(rows),
        "independence": _independence_from_readings(rows),
    }, basis


def compare_stock(session: Session, stock_id: int) -> dict:
    fusion = session.query(FusionRecord).filter_by(
        stock_id=stock_id, rule_version=P6_RULE_VERSION,
    ).order_by(FusionRecord.fusion_date.desc(), FusionRecord.id.desc()).first()
    if fusion is None:
        return {"status": "skipped", "reason": "no_v2_official_record"}
    ids = json.loads(fusion.analytical_signal_ids_json)
    baseline = session.query(AnalyticalSignal).filter(
        AnalyticalSignal.id.in_(ids), AnalyticalSignal.stock_id == stock_id,
        AnalyticalSignal.signal_date == fusion.fusion_date,
    ).order_by(AnalyticalSignal.id).all()
    if len(baseline) != len(set(ids)):
        return {"status": "skipped", "reason": "official_signal_missing"}
    baseline, restored = _restore_catalyst_sources(session, stock_id, fusion.fusion_date, baseline)
    fixed = [r for r in baseline if r.engine != "fundamental"]
    preview = analyse(session, stock_id, fusion.fusion_date)
    replacements = session.query(AnalyticalSignal).filter_by(
        stock_id=stock_id, signal_date=fusion.fusion_date, engine="fundamental", logic_version=LOGIC_VERSION,
    ).order_by(AnalyticalSignal.id).all()
    cutoff = datetime.combine(fusion.fusion_date + timedelta(days=1), datetime.min.time())
    catalyst_corpus = {
        doc_id for (doc_id,) in session.query(P3Event.evidence_document_id).join(
            P3ParseRun, P3ParseRun.id == P3Event.parse_run_id
        ).filter(
            P3Event.stock_id == stock_id, P3Event.reported_on < cutoff,
            P3ParseRun.status.in_(("parsed", "partial", "review_needed")),
        ).distinct()
    }
    rows, held, duplicates = _group_inputs(fixed, replacements, catalyst_corpus)
    blockers = json.loads(fusion.blocking_conditions_json or "[]")
    official = {
        "result": fusion.official_result, "strength": fusion.opportunity_strength,
        "structure": fusion.signal_structure, "confidence": fusion.confidence,
        "independence": fusion.evidence_independence,
    }
    # Same normalization for both experimental arms. This separates source
    # normalization effects from replacing the fundamental projection.
    control, _ = _verdict(_group_inputs(baseline, [], set())[0], blockers)
    shadow, basis = _verdict(rows, blockers)
    return {
        "status": "success", "data_date": fusion.fusion_date.isoformat(), "fusion_id": fusion.id,
        "official": official, "control": control, "shadow": shadow,
        "changes": [k for k in official if official[k] != shadow[k]],
        "replacement_changes": [k for k in control if control[k] != shadow[k]],
        "blocking_conditions": blockers, "fixed_signal_ids": [r.id for r in fixed],
        "removed_projection_ids": [r.id for r in baseline if r.engine == "fundamental"],
        "included_preview_ids": sorted({r.id for r in rows} & {r.id for r in replacements}),
        "held_out": held, "shared_documents": duplicates,
        "reconstructed_catalyst_sources": restored,
        "basis": basis, "fundamental": preview,
    }


def run_shadow(session: Session) -> dict:
    stocks = (session.query(Stock.id, Stock.code).filter_by(active=True)
              .filter(Stock.listing_status.notin_(["Suspended", "Delisted"])).order_by(Stock.code).all())
    run = PipelineRun(trigger="cli", pipeline_type="p56_shadow", provider="stored_data",
                      status="running", started_at=datetime.utcnow(), total_items=len(stocks))
    session.add(run)
    session.flush()
    results = {}
    for stock_id, code in stocks:
        started = datetime.utcnow()
        try:
            with session.begin_nested():
                result = compare_stock(session, stock_id)
        except Exception as exc:
            result = {"status": "failed", "reason": str(exc)}
        session.add(PipelineRunItem(
            run_id=run.id, stock_id=stock_id, provider="stored_data", item_type="p56_shadow",
            status=result["status"], started_at=started, finished_at=datetime.utcnow(),
            error_message=result.get("reason") if result["status"] == "failed" else None,
            metadata_json=json.dumps(result, ensure_ascii=False),
        ))
        results[code] = result
    run.succeeded_items = sum(r["status"] == "success" for r in results.values())
    run.skipped_items = sum(r["status"] == "skipped" for r in results.values())
    run.failed_items = sum(r["status"] == "failed" for r in results.values())
    run.status = "failed" if run.failed_items and not run.succeeded_items else (
        "partial" if run.failed_items or run.skipped_items else "success"
    )
    stats = {"run_id": run.id, "mode": SHADOW_VERSION, "failed": run.failed_items, "per_stock": results}
    run.stats_json = json.dumps(stats, ensure_ascii=False)
    run.finished_at = datetime.utcnow()
    session.commit()
    return stats
