"""Replay selected P05/P06 dates from stored evidence without writing to the database."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.database import SessionLocal  # noqa: E402
from app.services.p56_historical_replay import replay  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "docs" / "p56-replay-pilot.json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with SessionLocal() as session:
        session.connection().exec_driver_sql("PRAGMA query_only = ON")
        result = replay(session, json.loads(args.manifest.read_text(encoding="utf-8")))
    payload = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as output:
            output.write(payload)
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
