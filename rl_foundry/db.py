"""SQLite state store tracking mined commits, recipes, verifications, calibrations, and batches."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import DB_PATH, ensure_dirs

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_name TEXT NOT NULL,
    repo_path TEXT NOT NULL,
    sha TEXT NOT NULL,
    commit_date TEXT NOT NULL,
    subject TEXT NOT NULL,
    category TEXT NOT NULL,
    score INTEGER NOT NULL,
    code_files_json TEXT NOT NULL,
    test_files_json TEXT NOT NULL,
    insertions INTEGER NOT NULL,
    deletions INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(repo_name, sha)
);

CREATE TABLE IF NOT EXISTS recipes (
    recipe_id TEXT PRIMARY KEY,
    source_repo TEXT NOT NULL,
    source_sha TEXT NOT NULL,
    category TEXT NOT NULL,
    difficulty TEXT NOT NULL,
    title TEXT NOT NULL,
    failure_mode TEXT NOT NULL,
    recipe_path TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    task_dir TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    passed INTEGER NOT NULL,
    nop_exit_code INTEGER NOT NULL,
    tamper_exit_code INTEGER NOT NULL,
    oracle_runs INTEGER NOT NULL,
    avg_oracle_sec REAL NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS calibrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    solved INTEGER NOT NULL,
    pass_rate REAL NOT NULL,
    band TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    output_dir TEXT NOT NULL,
    task_count INTEGER NOT NULL,
    manifest_path TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect_db(db_path: Path | None = None) -> sqlite3.Connection:
    ensure_dirs()
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    return conn
