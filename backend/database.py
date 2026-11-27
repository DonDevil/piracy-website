"""SQLite access: one connection per thread, WAL mode, schema creation."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS movies (
    id              INTEGER PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,          -- public stable id, e.g. movie-001
    relpath         TEXT NOT NULL UNIQUE,          -- path relative to MEDIA_ROOT
    filename        TEXT NOT NULL,
    extension       TEXT NOT NULL,
    fingerprint     TEXT NOT NULL,                 -- sha1(size + first/last 64 KiB); detects renames
    size_bytes      INTEGER NOT NULL,
    mtime_ns        INTEGER NOT NULL,
    container       TEXT,
    mime_type       TEXT NOT NULL,
    duration_s      REAL,
    width           INTEGER,
    height          INTEGER,
    video_codec     TEXT,
    audio_codec     TEXT,
    frame_rate      REAL,
    bit_rate        INTEGER,
    probe_error     TEXT,
    title           TEXT NOT NULL,
    year            INTEGER,
    genre           TEXT NOT NULL DEFAULT 'Uncategorized',
    language        TEXT NOT NULL DEFAULT 'Unknown',
    description     TEXT NOT NULL DEFAULT '',
    cast_info       TEXT NOT NULL DEFAULT '',
    metadata_source TEXT NOT NULL DEFAULT 'filename',
    poster_path     TEXT,                          -- relative to DATA_DIR or absolute local artwork
    poster_source   TEXT NOT NULL DEFAULT 'placeholder',  -- artwork | thumbnail | upload | placeholder
    enabled         INTEGER NOT NULL DEFAULT 1,
    available       INTEGER NOT NULL DEFAULT 1,
    views           INTEGER NOT NULL DEFAULT 0,
    added_at        REAL NOT NULL,
    updated_at      REAL NOT NULL,
    missing_since   REAL
);
CREATE INDEX IF NOT EXISTS ix_movies_listing ON movies(enabled, available, added_at);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY, started_at REAL, finished_at REAL, media_root TEXT,
    files_seen INTEGER, added INTEGER, updated INTEGER, removed INTEGER, renamed INTEGER,
    restored INTEGER, ignored INTEGER, errors INTEGER, detail TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    created_at  REAL NOT NULL,
    last_seen   REAL NOT NULL,
    mode        TEXT NOT NULL,
    seed        INTEGER NOT NULL,
    first_host  TEXT,
    client_ip   TEXT,
    user_agent  TEXT,
    hits        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_sessions_seen ON sessions(last_seen);

CREATE TABLE IF NOT EXISTS scenario_runs (
    id INTEGER PRIMARY KEY, created_at REAL, mode TEXT, seed INTEGER, config_hash TEXT,
    source TEXT, config_json TEXT
);

CREATE TABLE IF NOT EXISTS config_overrides (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS download_tokens (
    token        TEXT PRIMARY KEY,
    movie_slug   TEXT NOT NULL,
    mirror_host  TEXT NOT NULL,
    behaviour    TEXT NOT NULL,
    session_id   TEXT,
    bind_session INTEGER NOT NULL DEFAULT 0,
    require_referer TEXT,
    created_at   REAL NOT NULL,
    available_at REAL NOT NULL,
    expires_at   REAL NOT NULL,
    uses         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_tokens_created ON download_tokens(created_at);

CREATE TABLE IF NOT EXISTS redirect_chains (
    chain_id   TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    session_id TEXT,
    seed       INTEGER,
    movie_slug TEXT,
    slot       TEXT,
    plan       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shortlinks (
    code       TEXT PRIMARY KEY,
    host       TEXT NOT NULL,
    target     TEXT NOT NULL,
    mode       TEXT NOT NULL,          -- direct | interstitial
    movie_slug TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS counters (
    key TEXT PRIMARY KEY, count INTEGER NOT NULL, first_at REAL NOT NULL, last_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS request_log (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL, host TEXT, path TEXT, query TEXT, method TEXT, status INTEGER,
    referer TEXT, user_agent TEXT, session_id TEXT, scenario_id TEXT, redirect_to TEXT,
    duration_ms REAL, bytes_sent INTEGER, client_ip TEXT, range_header TEXT, outcome TEXT
);
CREATE INDEX IF NOT EXISTS ix_req_ts ON request_log(ts);
CREATE INDEX IF NOT EXISTS ix_req_session ON request_log(session_id);

CREATE TABLE IF NOT EXISTS event_log (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL, type TEXT NOT NULL, host TEXT, session_id TEXT, movie_slug TEXT,
    scenario_id TEXT, source TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_evt_ts ON event_log(ts);
CREATE INDEX IF NOT EXISTS ix_evt_session ON event_log(session_id);
CREATE INDEX IF NOT EXISTS ix_evt_type ON event_log(type);

CREATE TABLE IF NOT EXISTS redirect_log (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL, chain_id TEXT, hop INTEGER, kind TEXT, status INTEGER,
    from_url TEXT, to_url TEXT, session_id TEXT, movie_slug TEXT
);
CREATE INDEX IF NOT EXISTS ix_redir_chain ON redirect_log(chain_id);
CREATE INDEX IF NOT EXISTS ix_redir_ts ON redirect_log(ts);
"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("PRAGMA temp_store=MEMORY")
            self._local.conn = c
        return c

    def init_schema(self) -> None:
        self.conn().executescript(SCHEMA)

    def execute(self, sql: str, params: Iterable[Any] | dict = ()) -> sqlite3.Cursor:
        return self.conn().execute(sql, params)

    def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        self.conn().executemany(sql, rows)

    def query(self, sql: str, params: Iterable[Any] | dict = ()) -> list[dict]:
        return [dict(r) for r in self.conn().execute(sql, params).fetchall()]

    def one(self, sql: str, params: Iterable[Any] | dict = ()) -> dict | None:
        row = self.conn().execute(sql, params).fetchone()
        return dict(row) if row else None

    def scalar(self, sql: str, params: Iterable[Any] | dict = ()) -> Any:
        row = self.conn().execute(sql, params).fetchone()
        return row[0] if row else None

    def incr(self, key: str) -> tuple[int, float]:
        """Atomically increment a named counter; returns (count, first_at)."""
        import time
        now = time.time()
        row = self.conn().execute(
            "INSERT INTO counters(key, count, first_at, last_at) VALUES (?, 1, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET count = count + 1, last_at = excluded.last_at "
            "RETURNING count, first_at", (key, now, now)).fetchone()
        return row[0], row[1]

    def counter(self, key: str) -> dict | None:
        return self.one("SELECT * FROM counters WHERE key=?", (key,))

    def set_counter(self, key: str, count: int, first_at: float) -> None:
        self.execute("INSERT INTO counters(key, count, first_at, last_at) VALUES (?,?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET count=excluded.count, first_at=excluded.first_at, "
                     "last_at=excluded.last_at", (key, count, first_at, first_at))

    @contextmanager
    def transaction(self):
        c = self.conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        else:
            c.execute("COMMIT")

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None
