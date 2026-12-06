"""Before/after of the Fundamental magnitude fix on the latest fusion per stock.

Read-only: recomputes P06 opportunity strength and the primary driver twice
from the stored P5 rows -- once with the Fundamental projection's magnitude as
stored by cycle_score_adapter_v1 (0-100 scale), once with it mapped onto the
0.25-1.0 tiers the other agents use -- then rolls back. Prints a Markdown
table for the README.

    python scripts/compare_magnitude_scale.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import func  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import AnalyticalSignal, FusionRecord, Stock  # noqa: E402
from app.services.p5_p6_adapter import (  # noqa: E402
    _MAGNITUDE,
    _dominant_drivers,
    _magnitude_label_from_score,
    _opportunity_strength,
)


def _primary(session, ids):
    drivers = _dominant_drivers(session, ids)
    return drivers[0].split(":", 1)[0] if drivers else "—"


def _legacy_magnitude(score):
    return round(abs(score - 50.0) * 2, 1)


def main() -> None:
    rows = []
    with SessionLocal() as session:
        latest = (
            session.query(FusionRecord.stock_id, func.max(FusionRecord.fusion_date))
            .group_by(FusionRecord.stock_id)
            .all()
        )
        for stock_id, fusion_date in latest:
            fusion = (
                session.query(FusionRecord)
                .filter_by(stock_id=stock_id, fusion_date=fusion_date)
                .order_by(FusionRecord.id.desc())
                .first()
            )
            ids = json.loads(fusion.analytical_signal_ids_json or "[]")
            fundamentals = [
                row for row in session.query(AnalyticalSignal).filter(AnalyticalSignal.id.in_(ids))
                if row.engine == "fundamental" and "adapter" in (row.logic_version or "")
            ]
            scores = {row.id: json.loads(row.metadata_json or "{}").get("score") for row in fundamentals}

            for row in fundamentals:
                if scores[row.id] is not None:
                    row.magnitude = _legacy_magnitude(scores[row.id])
            session.flush()
            before, _ = _opportunity_strength(session, ids)
            before_driver = _primary(session, ids)

            for row in fundamentals:
                if scores[row.id] is not None:
                    row.magnitude = _MAGNITUDE[_magnitude_label_from_score(scores[row.id])]
            session.flush()
            after, _ = _opportunity_strength(session, ids)
            after_driver = _primary(session, ids)
            session.rollback()

            code = session.get(Stock, stock_id).code
            resource = ", ".join(f"{s:g}" for s in scores.values() if s is not None) or "—"
            rows.append((code, resource, before, after, before_driver, after_driver))

    print("| 股票 | resource 分 | 修复前强度 | 修复后强度 | 修复前主驱动 | 修复后主驱动 |")
    print("|---|---|---|---|---|---|")
    for row in sorted(rows):
        print("| " + " | ".join(row) + " |")


if __name__ == "__main__":
    main()
