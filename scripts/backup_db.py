#!/usr/bin/env python3
"""
Copy the live database safely, check the copy, keep the newest 14.

On the server, from the project folder (the image does not contain scripts/):

    docker compose exec -T map python - < scripts/backup_db.py

SQLite's own backup is used, so the map keeps running and a half-written copy
cannot occur. The copies are written next to the database, inside the volume.
That protects against a bad release or a bad import, not against losing the
server: copy one off the machine regularly.
Exit code 0 means the copy was opened and checked.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

KEEP = 14


def backup(db: Path, folder: Path, keep: int = KEEP) -> Path:
    if not db.is_file():
        raise SystemExit(f"no database at {db}")
    folder.mkdir(exist_ok=True)
    out = folder / f"dxmap-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.db"
    part = out.with_suffix(".part")
    part.unlink(missing_ok=True)
    src, dst = sqlite3.connect(f"file:{db}?mode=ro", uri=True), sqlite3.connect(part)
    try:
        src.backup(dst, pages=2000, sleep=0.01)
        # A file that stands alone: no -wal next to it to forget.
        dst.execute("PRAGMA journal_mode=DELETE")
        state = dst.execute("PRAGMA integrity_check").fetchone()[0]
        rows = dst.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if state != "ok":
        part.unlink()
        raise SystemExit(f"the copy is damaged: {state}")
    os.chmod(part, 0o600)       # it holds accounts and unpublished reports
    part.rename(out)
    # Older copies go only after the new one has passed its check.
    for old in sorted(folder.glob("dxmap-*.db"))[:-keep]:
        old.unlink()
    print(f"{out} ok, {rows} reports, {out.stat().st_size // 1024} KB")
    return out


if __name__ == "__main__":
    path = Path(os.environ.get("DXMAP_DB_PATH", "backend/dxmap.db"))
    backup(path, path.parent / "backups")
    sys.exit(0)
