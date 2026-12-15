"""Daily backup of the SQLite database and the PDF evidence folder.

- Database: an online snapshot through sqlite3's backup API (safe while the
  app is running), checked with PRAGMA integrity_check, then gzipped as
  BACKUP_DIR/db/tracker-YYYYMMDD-HHMMSS.db.gz. Snapshots older than
  BACKUP_KEEP_DAYS are removed.
- Evidence: PDFs are append-only, so new or changed files are mirrored into
  BACKUP_DIR/evidence instead of re-archiving 600+ MB every day.
- Off-site (optional): when BACKUP_REMOTE is set (an rclone target such as
  "r2:tracker-backup"), BACKUP_DIR is copied there with `rclone copy`, with a
  timeout and a few retries. Credentials live in rclone's own config, not here.
"""

import gzip
import logging
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..config import settings

logger = logging.getLogger(__name__)

RCLONE_TIMEOUT_SECONDS = 30 * 60
RCLONE_ATTEMPTS = 3


class BackupError(RuntimeError):
    pass


def backup_database(db_path: Path, dest_dir: Path, now: datetime) -> Path:
    if not db_path.exists():
        raise BackupError(f"database not found: {db_path}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    raw = dest_dir / f"tracker-{now:%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(raw)
    try:
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if result != "ok":
        raw.unlink(missing_ok=True)
        raise BackupError(f"snapshot failed integrity check: {result}")
    gz = raw.with_suffix(".db.gz")
    with raw.open("rb") as fin, gzip.open(gz, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout)
    raw.unlink()
    return gz


def prune_snapshots(dest_dir: Path, keep_days: int, now: datetime) -> int:
    cutoff = now - timedelta(days=keep_days)
    removed = 0
    for snap in dest_dir.glob("tracker-*.db.gz"):
        try:
            taken = datetime.strptime(snap.name[8:23], "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        if taken < cutoff:
            snap.unlink()
            removed += 1
    return removed


def mirror_evidence(src_root: Path, dest_root: Path) -> int:
    """Copy files that are new or whose size/mtime changed. Never deletes."""
    if not src_root.exists():
        return 0
    copied = 0
    for src in src_root.rglob("*"):
        if not src.is_file():
            continue
        dest = dest_root / src.relative_to(src_root)
        stat = src.stat()
        if dest.exists():
            dstat = dest.stat()
            if dstat.st_size == stat.st_size and int(dstat.st_mtime) >= int(stat.st_mtime):
                continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied += 1
    return copied


def push_offsite(local_dir: Path, remote: str) -> None:
    if shutil.which("rclone") is None:
        raise BackupError("BACKUP_REMOTE is set but rclone is not installed")
    cmd = ["rclone", "copy", str(local_dir), remote, "--checksum", "--retries", "1"]
    last_error = ""
    for attempt in range(1, RCLONE_ATTEMPTS + 1):
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=RCLONE_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            last_error = "rclone timed out"
        else:
            if done.returncode == 0:
                return
            last_error = done.stderr.strip()[-500:] or f"exit {done.returncode}"
        logger.warning("off-site backup attempt %d failed: %s", attempt, last_error)
        if attempt < RCLONE_ATTEMPTS:
            time.sleep(30 * attempt)
    raise BackupError(f"off-site copy failed: {last_error}")


def run_backup(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    backup_dir = Path(settings.backup_dir)
    started = time.monotonic()
    snapshot = backup_database(Path(settings.db_path), backup_dir / "db", now)
    pruned = prune_snapshots(backup_dir / "db", settings.backup_keep_days, now)
    copied = mirror_evidence(Path(settings.evidence_root), backup_dir / "evidence")
    remote = settings.backup_remote.strip()
    if remote:
        push_offsite(backup_dir, remote)
    summary = {
        "snapshot": snapshot.name,
        "snapshot_bytes": snapshot.stat().st_size,
        "pruned_snapshots": pruned,
        "evidence_files_copied": copied,
        "offsite": bool(remote),
        "seconds": round(time.monotonic() - started, 1),
    }
    logger.info("backup finished: %s", summary)
    return summary
