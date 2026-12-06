"""Versioned SQLite schema migrations for Flow Draft.

The application keeps the migration runner deliberately small: every migration is
idempotent, records its version in ``schema_migrations``, and is safe to run
against an older database that was created before the version table existed.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

LATEST = 4

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS flows (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL,
    result TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS flow_versions (
    id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    result TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(flow_id, version),
    FOREIGN KEY(flow_id) REFERENCES flows(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS ai_runs (
    id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    input TEXT NOT NULL,
    output TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'local',
    model TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(flow_id) REFERENCES flows(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS pending_runs (
    id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    payload TEXT NOT NULL,
    messages TEXT NOT NULL,
    preview TEXT NOT NULL,
    request_json TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY(flow_id) REFERENCES flows(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flows_updated ON flows(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_versions_flow ON flow_versions(flow_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_runs_flow ON ai_runs(flow_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pending_flow ON pending_runs(flow_id, created_at DESC);
"""

PENDING_SNAPSHOT_COLUMNS = (
    ("flow_version", "INTEGER NOT NULL DEFAULT 0"),
    ("flow_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("flow_digest", "TEXT NOT NULL DEFAULT ''"),
    ("config_digest", "TEXT NOT NULL DEFAULT ''"),
    ("send_digest", "TEXT NOT NULL DEFAULT ''"),
    ("flow_snapshot", "TEXT NOT NULL DEFAULT '{}'"),
    ("config_snapshot", "TEXT NOT NULL DEFAULT '{}'"),
)

PENDING_ATTEMPT_COLUMNS = (
    ("attempt_no", "INTEGER NOT NULL DEFAULT 1"),
    ("origin_id", "TEXT NOT NULL DEFAULT ''"),
)

# The budget ledger is the authorization timestamp itself. It is written in the
# same transaction that flips a preview to ``running`` and is never cleared when
# the request later fails, completes or is recovered.
PENDING_BUDGET_COLUMNS = (("attempted_at", "TEXT"),)


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _record(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?,?)",
        (version, datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )


def migrate(conn: sqlite3.Connection) -> int:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied = {int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}

    if 1 not in applied:
        conn.executescript(BASE_SCHEMA)
        _record(conn, 1)

    if 2 not in applied:
        for column, definition in PENDING_SNAPSHOT_COLUMNS:
            _ensure_column(conn, "pending_runs", column, definition)
        _record(conn, 2)

    if 3 not in applied:
        for column, definition in PENDING_ATTEMPT_COLUMNS:
            _ensure_column(conn, "pending_runs", column, definition)
        _record(conn, 3)

    if 4 not in applied:
        for column, definition in PENDING_BUDGET_COLUMNS:
            _ensure_column(conn, "pending_runs", column, definition)
        # Existing rows are only counted when they actually reached the send
        # gate. ``started_at`` is the historical equivalent of authorization;
        # failed-before-send and cancelled previews must not consume budget.
        conn.execute(
            "UPDATE pending_runs SET attempted_at=started_at"
            " WHERE provider='byok' AND status IN ('running','failed','completed')"
            " AND started_at IS NOT NULL AND (attempted_at IS NULL OR attempted_at='')"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pending_attempted ON pending_runs(attempted_at)")
        _record(conn, 4)

    return LATEST


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(version) AS version FROM schema_migrations").fetchone()
    return int(row[0] or 0)
