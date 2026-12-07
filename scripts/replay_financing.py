"""Replay the local placement-chain sample without updating the database."""

import argparse
from datetime import date
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.database import SessionLocal  # noqa: E402
from app.services.financing_replay import load_disclosures, review_window  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "docs" / "p56-financing-pilot.json")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    with SessionLocal() as session:
        session.connection().exec_driver_sql("PRAGMA query_only = ON")
        disclosures = load_disclosures(session, manifest["documents"], ROOT / "data" / "evidence" / "pilot")
    print(json.dumps([review_window(disclosures, date.fromisoformat(day)) for day in manifest["checkpoints"]],
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
