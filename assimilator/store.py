"""One project is one SQLite file."""
import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    id INTEGER PRIMARY KEY,
    file TEXT NOT NULL UNIQUE,     -- file name inside the folder of papers
    sha256 TEXT NOT NULL,
    mode TEXT NOT NULL,            -- the user's choice: auto, best or faster
    reader TEXT NOT NULL,          -- the reader that was used
    state TEXT NOT NULL,           -- ok, review or failed
    introduction TEXT NOT NULL,
    flags TEXT NOT NULL,           -- JSON: [{code, message}]
    removed TEXT NOT NULL,         -- JSON: [[reason, line]], what the clean-up took out
    markdown TEXT NOT NULL,        -- the reader's full output
    pages INTEGER NOT NULL,
    pages_read INTEGER NOT NULL,
    scanned INTEGER NOT NULL,
    seconds REAL NOT NULL,
    extracted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""
VERSION = 1


class Project:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > VERSION:
            self._db.close()
            raise ValueError("This project was made with a newer version of the app.")
        self._db.executescript(SCHEMA)
        self._db.execute(f"PRAGMA user_version = {VERSION}")

    def save(self, result):
        """Add a result, or replace the earlier one for the same file. The paper keeps its ID."""
        row = {
            "file": result.file, "sha256": result.sha256, "mode": result.mode, "reader": result.reader,
            "state": result.state, "introduction": result.introduction, "markdown": result.markdown,
            "flags": json.dumps([{"code": flag.code, "message": flag.message} for flag in result.flags]),
            "removed": json.dumps(result.removed), "pages": result.pages, "pages_read": result.pages_read,
            "scanned": int(result.scanned), "seconds": result.seconds,
        }
        names = ", ".join(row)
        marks = ", ".join(f":{name}" for name in row)
        changes = ", ".join(f"{name} = excluded.{name}" for name in row if name != "file")
        with self._lock, self._db:
            self._db.execute(
                f"INSERT INTO papers ({names}) VALUES ({marks}) "
                f"ON CONFLICT(file) DO UPDATE SET {changes}, extracted_at = CURRENT_TIMESTAMP",
                row,
            )

    def papers(self):
        with self._lock:
            rows = self._db.execute("SELECT * FROM papers ORDER BY file").fetchall()
        return [{**row, "flags": json.loads(row["flags"]), "removed": json.loads(row["removed"])} for row in map(dict, rows)]

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
