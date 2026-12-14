#!/usr/bin/env python3
"""
Atomic online SQLite hot-backup for /home/ubuntu/mybot/data/assistant.db
+ 90-day retention pruning for data/activity.db.
NEVER touches or exports assistant.session.
"""
from datetime import datetime, timezone
import gzip
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

BASE_DIR = Path("/home/ubuntu/mybot")
DATA_DIR = BASE_DIR / "data"
BACKUP_DIR = Path("/home/ubuntu/backups/mybot")
RETENTION_DAYS = 14
ACTIVITY_RETENTION_DAYS = 90


def hot_backup_sqlite(src_db: Path, dst_gz: Path) -> int:
    """Uses SQLite online backup API (lock-safe while bot is running) -> gzip file (chmod 600)."""
    dst_gz.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(dst_gz.parent, 0o700)
    with tempfile.TemporaryDirectory(prefix="mybot_bak_") as tmp:
        raw_snap = Path(tmp) / src_db.name
        src_con = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True, timeout=30.0)
        dst_con = sqlite3.connect(str(raw_snap))
        try:
            src_con.backup(dst_con)
        finally:
            dst_con.close()
            src_con.close()

        with open(raw_snap, "rb") as f_in, gzip.open(dst_gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)
    os.chmod(dst_gz, 0o600)
    return dst_gz.stat().st_size


def prune_old_backups(backup_dir: Path, keep_last: int = RETENTION_DAYS) -> int:
    files = sorted(backup_dir.glob("assistant_*.db.gz"))
    removed = 0
    if len(files) > keep_last:
        for old in files[:-keep_last]:
            old.unlink(missing_ok=True)
            removed += 1
    return removed


def prune_activity_db(activity_db: Path, retention_days: int = ACTIVITY_RETENTION_DAYS) -> dict[str, int]:
    if not activity_db.exists():
        return {"heartbeats_deleted": 0, "messages_deleted": 0}
    cutoff = int(time.time()) - retention_days * 86400
    con = sqlite3.connect(str(activity_db), timeout=30.0)
    try:
        cur1 = con.execute("DELETE FROM online_heartbeats WHERE timestamp < ?", (cutoff,))
        cur2 = con.execute("DELETE FROM message_activity WHERE timestamp < ?", (cutoff,))
        con.commit()
        return {"heartbeats_deleted": cur1.rowcount, "messages_deleted": cur2.rowcount}
    finally:
        con.close()


def main():
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    src = DATA_DIR / "assistant.db"
    dst = BACKUP_DIR / f"assistant_{ts}.db.gz"
    sz = hot_backup_sqlite(src, dst)
    removed = prune_old_backups(BACKUP_DIR, keep_last=RETENTION_DAYS)
    pruned = prune_activity_db(DATA_DIR / "activity.db", retention_days=ACTIVITY_RETENTION_DAYS)
    print(f"[{ts}] Backup OK: {dst.name} ({sz} bytes) | old_removed={removed} | activity_pruned={pruned}")


if __name__ == "__main__":
    main()
