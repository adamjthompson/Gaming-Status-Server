"""Fold the database's write-ahead log into it: python -m gss.checkpoint

Home Assistant runs this just before it backs the app up (backup_pre in
config.yaml), so the copied database is complete by itself, even if the log
next to it changes while files are being copied. The Server keeps running.

Always succeeds: Home Assistant abandons the app's backup if this fails, and
a backup without it is still better than none.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path


def checkpoint(path: Path) -> bool:
    """Whether the whole log was folded in."""
    if not path.is_file():
        return False
    try:
        db = sqlite3.connect(str(path), timeout=5)
        try:
            busy = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        finally:
            db.close()
    except sqlite3.Error as err:
        print(f"Couldn't prepare the database for the backup: {err}", file=sys.stderr)
        return False
    return not busy


if __name__ == "__main__":
    checkpoint(Path(os.environ.get("GSS_DATA_DIR") or "/data") / "server.db")
