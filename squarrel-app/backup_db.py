"""Safe online SQLite backup utility (WAL-friendly)."""

from __future__ import annotations

import datetime
import sqlite3
from pathlib import Path

from db import DB_PATH


def create_backup(backup_dir: Path | None = None, keep_last: int = 15) -> Path:
    if not DB_PATH.is_file():
        raise FileNotFoundError(f"Database not found at {DB_PATH}")
    if backup_dir is None:
        backup_dir = DB_PATH.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backup_dir / f"squarrel_{stamp}.db"

    src_conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    # Prune old backups
    backups = sorted(backup_dir.glob("squarrel_*.db"))
    while len(backups) > keep_last:
        oldest = backups.pop(0)
        try:
            oldest.unlink()
        except OSError:
            pass

    return dest


if __name__ == "__main__":
    path = create_backup()
    print(f"Backup created successfully: {path} ({path.stat().st_size} bytes)")
