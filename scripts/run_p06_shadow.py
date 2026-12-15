"""Run P06 v0.3 Trader Agent shadow assessments from the CLI.

Writes only p06_assessments and llm_calls; official fusion, attention states,
P07 and P08 are untouched. Every call goes through the llm gateway, so the
paid-call switches, call caps and monthly budget apply.

    python scripts/run_p06_shadow.py --codes AAA BBB --as-of 2026-12-12
"""

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.database import SessionLocal, init_db  # noqa: E402
from app.models import Stock  # noqa: E402
from app.services.llm_gateway import LlmBlocked  # noqa: E402
from app.services.p06_trader_agent import assess  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--codes", nargs="+", required=True, help="stock codes to assess")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()

    init_db()
    with SessionLocal() as session:
        for code in args.codes:
            stock = session.query(Stock).filter(Stock.code == code.upper()).one_or_none()
            if stock is None:
                print(f"{code}: unknown stock")
                continue
            try:
                record = assess(session, stock.id, args.as_of)
            except LlmBlocked as exc:
                session.commit()  # keep the blocked row in the ledger
                print(f"{code}: blocked: {exc}")
                if "per-stock" in str(exc):
                    continue
                break  # switched off, daily cap or budget: the rest would be refused too
            session.commit()
            detail = record.primary_state or record.assessment_status or record.error
            print(f"{code}: {record.status} {detail}")


if __name__ == "__main__":
    main()
