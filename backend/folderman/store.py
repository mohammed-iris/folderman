"""SQLite storage for scans, suggestions, applied changes and the model cache."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY,
    root TEXT NOT NULL,
    options TEXT NOT NULL,
    status TEXT NOT NULL,          -- running | done | failed | cancelled
    total INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    error TEXT,
    model TEXT,
    tree TEXT,                     -- JSON: folder consolidation, with its transcript
    started_at REAL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER NOT NULL REFERENCES scans(id),
    rel_path TEXT NOT NULL,
    new_name TEXT,                 -- without extension
    ext TEXT,
    folder TEXT,                   -- after tree consolidation
    model_name TEXT,               -- what the model first said, before any edit
    model_folder TEXT,
    reason TEXT,
    evidence TEXT,                 -- JSON list
    confidence REAL,
    inputs TEXT,                   -- JSON: everything the model saw except the image
    thumbnail TEXT,                -- data URL the model saw, if any
    transcript TEXT,               -- JSON: prompt and raw reply
    from_cache INTEGER DEFAULT 0,
    edited INTEGER DEFAULT 0,
    status TEXT NOT NULL,          -- pending | approved | rejected | applied | failed | error
    error TEXT
);
CREATE INDEX IF NOT EXISTS sug_scan ON suggestions(scan_id);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER,
    root TEXT NOT NULL,
    applied_at REAL,
    undone_at REAL
);
CREATE TABLE IF NOT EXISTS ops (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    seq INTEGER NOT NULL,
    suggestion_id INTEGER,
    src TEXT NOT NULL,             -- absolute paths
    dst TEXT NOT NULL,
    created_dirs TEXT,             -- JSON list of folders this op created
    note TEXT,
    status TEXT NOT NULL,          -- pending | done | failed | undone | undo_failed
    error TEXT
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.lastrowid

    # --- scans ---------------------------------------------------------------
    def create_scan(self, root: str, options: dict) -> int:
        return self.x(
            "INSERT INTO scans(root, options, status, started_at) VALUES (?,?,?,?)",
            (root, json.dumps(options), "running", time.time()),
        )

    def scan(self, scan_id: int) -> dict | None:
        s = self.one("SELECT * FROM scans WHERE id=?", (scan_id,))
        if s:
            s["options"] = json.loads(s["options"])
            s["tree"] = json.loads(s["tree"]) if s["tree"] else None
        return s

    # --- cache ---------------------------------------------------------------
    def cache_get(self, key: str) -> dict | None:
        r = self.one("SELECT value FROM cache WHERE key=?", (key,))
        return json.loads(r["value"]) if r else None

    def cache_put(self, key: str, value: dict) -> None:
        self.x("INSERT OR REPLACE INTO cache(key, value) VALUES (?,?)", (key, json.dumps(value)))


def suggestion_row(r: dict, full: bool = False) -> dict:
    out = dict(r)
    out["evidence"] = json.loads(r["evidence"] or "[]")
    out["inputs"] = json.loads(r["inputs"] or "{}")
    out["transcript"] = json.loads(r["transcript"] or "{}")
    out["has_thumbnail"] = bool(r.get("thumbnail"))
    if not full:
        out.pop("thumbnail", None)
        out.pop("transcript", None)
    return out
