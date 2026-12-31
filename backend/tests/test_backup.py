import gzip
import sqlite3
from datetime import datetime, timedelta

import pytest

from app.config import settings
from app.services import backup


def _make_db(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.execute("INSERT INTO t VALUES (42)")
    conn.commit()
    conn.close()


def test_database_snapshot_is_gzipped_and_readable(tmp_path):
    db = tmp_path / "tracker.db"
    _make_db(db)
    snap = backup.backup_database(db, tmp_path / "out", datetime(2026, 12, 15, 21, 0, 0))
    assert snap.name == "tracker-20261215-210000.db.gz"
    restored = tmp_path / "restored.db"
    restored.write_bytes(gzip.decompress(snap.read_bytes()))
    assert sqlite3.connect(restored).execute("SELECT x FROM t").fetchone() == (42,)


def test_missing_database_is_an_error(tmp_path):
    with pytest.raises(backup.BackupError):
        backup.backup_database(tmp_path / "nope.db", tmp_path / "out", datetime.now())


def test_old_snapshots_are_pruned(tmp_path):
    now = datetime(2026, 12, 15, 21, 0, 0)
    old = tmp_path / f"tracker-{now - timedelta(days=20):%Y%m%d-%H%M%S}.db.gz"
    fresh = tmp_path / f"tracker-{now - timedelta(days=2):%Y%m%d-%H%M%S}.db.gz"
    stray = tmp_path / "tracker-notadate.db.gz"
    for f in (old, fresh, stray):
        f.write_bytes(b"x")
    assert backup.prune_snapshots(tmp_path, 14, now) == 1
    assert not old.exists() and fresh.exists() and stray.exists()


def test_evidence_mirror_copies_only_new_files(tmp_path):
    src, dest = tmp_path / "evidence", tmp_path / "mirror"
    (src / "asx" / "AGY").mkdir(parents=True)
    (src / "asx" / "AGY" / "a.pdf").write_bytes(b"pdf")
    assert backup.mirror_evidence(src, dest) == 1
    assert (dest / "asx" / "AGY" / "a.pdf").read_bytes() == b"pdf"
    assert backup.mirror_evidence(src, dest) == 0


def test_run_backup_without_remote(tmp_path, monkeypatch):
    db = tmp_path / "tracker.db"
    _make_db(db)
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "x.pdf").write_bytes(b"1")
    monkeypatch.setattr(settings, "db_path", str(db))
    monkeypatch.setattr(settings, "evidence_root", str(tmp_path / "evidence"))
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    monkeypatch.setattr(settings, "backup_remote", "")
    summary = backup.run_backup(datetime(2026, 12, 15, 21, 0, 0))
    assert summary["evidence_files_copied"] == 1
    assert summary["offsite"] is False


def test_remote_without_rclone_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.shutil, "which", lambda _: None)
    with pytest.raises(backup.BackupError, match="rclone"):
        backup.push_offsite(tmp_path, "r2:bucket")
