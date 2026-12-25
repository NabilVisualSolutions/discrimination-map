import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import backup_db  # noqa: E402


def _db(p: Path, n: int = 3) -> Path:
    c = sqlite3.connect(p)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE reports (id INTEGER PRIMARY KEY)")
    c.executemany("INSERT INTO reports VALUES (?)", [(i,) for i in range(n)])
    c.commit()
    c.close()
    return p


def test_copy_includes_rows_still_in_the_wal(tmp_path):
    src = _db(tmp_path / "live.db")
    writer = sqlite3.connect(src)
    writer.execute("INSERT INTO reports VALUES (99)")
    writer.commit()                      # stays in the -wal while this is open
    out = backup_db.backup(src, tmp_path / "backups")
    assert sqlite3.connect(out).execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 4
    assert out.stat().st_mode & 0o077 == 0
    writer.close()


def test_keeps_the_newest_and_touches_nothing_else(tmp_path):
    src, folder = _db(tmp_path / "live.db"), tmp_path / "backups"
    folder.mkdir()
    for d in range(1, 6):
        (folder / f"dxmap-2026010{d}-000000.db").write_text("old")
    (folder / "by-hand.db").write_text("mine")
    out = backup_db.backup(src, folder, keep=3)
    assert sorted(p.name for p in folder.iterdir()) == [
        "by-hand.db", "dxmap-20260104-000000.db", "dxmap-20260105-000000.db", out.name]


def test_missing_database_is_an_error(tmp_path):
    with pytest.raises(SystemExit):
        backup_db.backup(tmp_path / "none.db", tmp_path / "backups")
    assert not (tmp_path / "backups").exists()
