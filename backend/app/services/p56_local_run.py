"""Re-evaluate the active watchlist using only stored data."""

import json
from datetime import date, datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import FusionRecord, PipelineRun, PipelineRunItem, PriceBar, Stock
from .config_service import get_config
from .p5_p6_adapter import P6_RULE_VERSION
from .scoring_service import score_and_signal_stock


def run_active_watchlist(session: Session) -> dict:
    stocks = (session.query(Stock.id, Stock.code).filter_by(active=True)
              .filter(Stock.listing_status.notin_(["Suspended", "Delisted"])).order_by(Stock.code).all())
    config = {
        key: get_config(session, key)
        for key in ("signal_thresholds", "weights", "label_thresholds", "commodity_instruments")
    }
    run = PipelineRun(
        trigger="cli", pipeline_type="p56_local", provider="stored_data",
        started_at=datetime.utcnow(), total_items=len(stocks),
        configuration_snapshot_json=json.dumps(config, ensure_ascii=False),
    )
    session.add(run)
    session.commit()
    results = {}
    counts = dict(success=0, skipped=0, failed=0)

    for stock_id, code in stocks:
        item = PipelineRunItem(
            run_id=run.id, stock_id=stock_id, provider="stored_data",
            item_type="p56_analysis", status="running", started_at=datetime.utcnow(),
        )
        session.add(item)
        session.commit()
        data_date = session.query(func.max(PriceBar.date)).filter_by(stock_id=stock_id).scalar()
        result = {"data_date": data_date.isoformat() if data_date else None}
        try:
            score = score_and_signal_stock(
                session, session.get(Stock, stock_id), config["signal_thresholds"],
                config["weights"], config["label_thresholds"], config["commodity_instruments"],
            )
            if score.get("skipped"):
                item.status = "skipped"
                result.update(outcome="insufficient_data", reason=score["skipped"])
            else:
                fusion = session.query(FusionRecord).filter_by(
                    stock_id=stock_id, fusion_date=date.fromisoformat(score["eval_date"]),
                    rule_version=P6_RULE_VERSION,
                ).one()
                payload = json.loads(fusion.metadata_json)
                rosters = payload["lens_rosters"]
                engines = {engine: _engine_status(roster) for engine, roster in rosters.items()}
                item.status = "success"
                result.update(
                    outcome="analysed" if "reported" in engines.values() else
                    "insufficient_data" if "insufficient_data" in engines.values() else "no_material_change",
                    eval_date=score["eval_date"], engines=engines, fusion_id=fusion.id,
                    rule_version=fusion.rule_version, structure=fusion.signal_structure,
                    opportunity_strength=fusion.opportunity_strength, official_result=fusion.official_result,
                    fundamental_preview={
                        reading["lens"]: reading["status"]
                        for reading in (payload.get("fundamental_preview") or {}).get("readings", [])
                    },
                )
        except Exception as exc:
            session.rollback()
            item.status = "failed"
            item.error_message = str(exc)
            result.update(outcome="failed", reason=str(exc))
        counts[item.status] += 1
        item.finished_at = datetime.utcnow()
        item.metadata_json = json.dumps(result, ensure_ascii=False)
        results[code] = result
        session.commit()

    stats = {"run_id": run.id, "mode": "stored_data", **counts, "per_stock": results}
    run.status = "failed" if counts["failed"] and counts["failed"] == len(stocks) else (
        "partial" if counts["failed"] or counts["skipped"] else "success"
    )
    run.succeeded_items, run.skipped_items, run.failed_items = (
        counts["success"], counts["skipped"], counts["failed"],
    )
    run.error_summary = "; ".join(
        f"{code}: {result['reason']}" for code, result in results.items() if result["outcome"] == "failed"
    ) or None
    run.finished_at = datetime.utcnow()
    run.stats_json = json.dumps(stats, ensure_ascii=False)
    session.commit()
    return stats


def _engine_status(roster: list[dict]) -> str:
    statuses = {reading["status"] for reading in roster}
    if "reported" in statuses:
        return "reported"
    if not statuses or "insufficient_data" in statuses:
        return "insufficient_data"
    return "no_material_change"
