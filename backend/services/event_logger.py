"""Structured request/event logging into SQLite through a single background writer thread.

Writes are queued and committed in batches, so request handling never waits on disk I/O.
Retention limits (age + max rows per table) are applied periodically.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time

from ..config import Settings
from ..database import Database

log = logging.getLogger(__name__)

REQUEST_COLS = ("ts", "host", "path", "query", "method", "status", "referer", "user_agent", "session_id",
                "scenario_id", "redirect_to", "duration_ms", "bytes_sent", "client_ip", "range_header", "outcome")
EVENT_COLS = ("ts", "type", "host", "session_id", "movie_slug", "scenario_id", "source", "detail")
REDIRECT_COLS = ("ts", "chain_id", "hop", "kind", "status", "from_url", "to_url", "session_id", "movie_slug")


class EventLogger:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.q: queue.Queue = queue.Queue(maxsize=50000)
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self.dropped = 0
        self._thread: threading.Thread | None = None
        self._last_prune = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="event-writer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _put(self, item: tuple) -> None:
        try:
            self._idle.clear()
            self.q.put_nowait(item)
        except queue.Full:
            self.dropped += 1

    # ------------------------------------------------------------------ public API
    def request(self, **row) -> None:
        self._put(("request", tuple(row.get(c) for c in REQUEST_COLS)))

    def event(self, type: str, *, host: str | None = None, session_id: str | None = None,
              movie_slug: str | None = None, scenario_id: str | None = None, source: str = "server",
              **detail) -> None:
        self._put(("event", (time.time(), type, host, session_id, movie_slug, scenario_id, source,
                             json.dumps(detail, default=str) if detail else None)))

    def redirect(self, **row) -> None:
        row.setdefault("ts", time.time())
        self._put(("redirect", tuple(row.get(c) for c in REDIRECT_COLS)))

    def session_create(self, sid: str, mode: str, seed: int, host: str, ip: str | None, ua: str | None) -> None:
        now = time.time()
        self._put(("session_new", (sid, now, now, mode, seed, host, ip, ua)))

    def session_touch(self, sid: str) -> None:
        self._put(("session_touch", (time.time(), sid)))

    def movie_view(self, slug: str) -> None:
        """Popularity counter, batched with the other writes to avoid SQLite write-lock contention."""
        self._put(("movie_view", (slug,)))

    def flush(self, timeout: float = 5.0) -> bool:
        """Block until everything queued so far is written (used by tests and admin APIs)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.q.empty() and self._idle.wait(0.05):
                return True
            time.sleep(0.02)
        return False

    # ------------------------------------------------------------------ writer thread
    def _run(self) -> None:
        while not self._stop.is_set() or not self.q.empty():
            try:
                first = self.q.get(timeout=0.25)
            except queue.Empty:
                self._idle.set()
                self._maybe_prune()
                continue
            batch = [first]
            while len(batch) < 500:
                try:
                    batch.append(self.q.get_nowait())
                except queue.Empty:
                    break
            try:
                self._write(batch)
            except Exception:  # noqa: BLE001
                log.exception("Failed to write %d log records", len(batch))
            if self.q.empty():
                self._idle.set()
            self._maybe_prune()

    def _write(self, batch: list[tuple]) -> None:
        groups: dict[str, list] = {}
        for kind, row in batch:
            groups.setdefault(kind, []).append(row)
        with self.db.transaction() as c:
            if "session_new" in groups:
                c.executemany("INSERT OR IGNORE INTO sessions(id, created_at, last_seen, mode, seed, first_host,"
                              " client_ip, user_agent) VALUES (?,?,?,?,?,?,?,?)", groups["session_new"])
            if "request" in groups:
                c.executemany(f"INSERT INTO request_log({','.join(REQUEST_COLS)}) VALUES "
                              f"({','.join('?' * len(REQUEST_COLS))})", groups["request"])
            if "event" in groups:
                c.executemany(f"INSERT INTO event_log({','.join(EVENT_COLS)}) VALUES "
                              f"({','.join('?' * len(EVENT_COLS))})", groups["event"])
            if "redirect" in groups:
                c.executemany(f"INSERT INTO redirect_log({','.join(REDIRECT_COLS)}) VALUES "
                              f"({','.join('?' * len(REDIRECT_COLS))})", groups["redirect"])
            if "session_touch" in groups:
                c.executemany("UPDATE sessions SET last_seen=?, hits=hits+1 WHERE id=?", groups["session_touch"])
            if "movie_view" in groups:
                c.executemany("UPDATE movies SET views = views + 1 WHERE slug=?", groups["movie_view"])

    # ------------------------------------------------------------------ retention
    def _maybe_prune(self) -> None:
        lc = self.settings.file.logging
        if time.time() - self._last_prune < lc.prune_interval_minutes * 60:
            return
        self._last_prune = time.time()
        try:
            self.prune()
        except Exception:  # noqa: BLE001
            log.exception("Log pruning failed")

    def prune(self) -> dict:
        lc = self.settings.file.logging
        cutoff = time.time() - lc.retention_days * 86400
        removed = {}
        limits = {"request_log": lc.request_log_max_rows, "event_log": lc.event_log_max_rows,
                  "redirect_log": lc.redirect_log_max_rows}
        for table, max_rows in limits.items():
            n = self.db.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,)).rowcount
            max_id = self.db.scalar(f"SELECT MAX(id) FROM {table}") or 0
            n += self.db.execute(f"DELETE FROM {table} WHERE id <= ?", (max_id - max_rows,)).rowcount
            removed[table] = n
        removed["sessions"] = self.db.execute("DELETE FROM sessions WHERE last_seen < ?", (cutoff,)).rowcount
        excess = (self.db.scalar("SELECT COUNT(*) FROM sessions") or 0) - lc.session_max_rows
        if excess > 0:
            removed["sessions"] += self.db.execute(
                "DELETE FROM sessions WHERE id IN (SELECT id FROM sessions ORDER BY last_seen LIMIT ?)",
                (excess,)).rowcount
        token_cutoff = time.time() - 86400
        removed["download_tokens"] = self.db.execute(
            "DELETE FROM download_tokens WHERE expires_at < ?", (token_cutoff,)).rowcount
        removed["counters"] = self.db.execute("DELETE FROM counters WHERE last_at < ?", (token_cutoff,)).rowcount
        removed["redirect_chains"] = self.db.execute(
            "DELETE FROM redirect_chains WHERE created_at < ?", (cutoff,)).rowcount
        if any(removed.values()):
            log.info("Pruned log records: %s", removed)
        return removed
