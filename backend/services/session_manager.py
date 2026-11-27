"""Synthetic visitor sessions.

A session is identified by the `fhsid` cookie (set per hostname). Cross-host links may carry
`?s=<session id>`; a host that receives a known id adopts it and sets its own cookie, which keeps a
visitor's scenario coherent across filmhub.test, mirrors, ad networks and streaming hosts.
"""
from __future__ import annotations

import random
import re
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass

from ..config import Settings
from ..database import Database
from .event_logger import EventLogger
from .scenario_engine import ScenarioEngine

SID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


@dataclass
class SessionInfo:
    sid: str
    random_seed: int
    set_cookie: bool       # response must set the cookie on this host
    created: bool          # brand-new session
    adopted: bool = False  # came from ?s= on a cross-host link


class SessionManager:
    def __init__(self, settings: Settings, db: Database, events: EventLogger, scenarios: ScenarioEngine):
        self.settings = settings
        self.db = db
        self.events = events
        self.scenarios = scenarios
        self.cookie_name = settings.file.sessions.cookie_name
        self.max_age = settings.file.sessions.max_age_days * 86400
        self._cache: OrderedDict[str, int] = OrderedDict()
        self._lock = threading.Lock()

    def _lookup(self, sid: str) -> int | None:
        if not sid or not SID_RE.match(sid):
            return None
        with self._lock:
            if sid in self._cache:
                self._cache.move_to_end(sid)
                return self._cache[sid]
        row = self.db.one("SELECT seed FROM sessions WHERE id=?", (sid,))
        if row is None:
            return None
        self._remember(sid, row["seed"])
        return row["seed"]

    def _remember(self, sid: str, seed: int) -> None:
        with self._lock:
            self._cache[sid] = seed
            self._cache.move_to_end(sid)
            while len(self._cache) > 20000:
                self._cache.popitem(last=False)

    def resolve(self, host: str, cookie_sid: str | None, query_sid: str | None,
                ip: str | None, ua: str | None) -> SessionInfo:
        seed = self._lookup(cookie_sid) if cookie_sid else None
        if seed is not None:
            # A cross-host link for a *different* known session wins (the visitor followed it).
            if query_sid and query_sid != cookie_sid:
                qseed = self._lookup(query_sid)
                if qseed is not None:
                    self.events.session_touch(query_sid)
                    return SessionInfo(query_sid, qseed, set_cookie=True, created=False, adopted=True)
            self.events.session_touch(cookie_sid)
            return SessionInfo(cookie_sid, seed, set_cookie=False, created=False)
        if query_sid:
            qseed = self._lookup(query_sid)
            if qseed is not None:
                self.events.session_touch(query_sid)
                return SessionInfo(query_sid, qseed, set_cookie=True, created=False, adopted=True)
        sid = secrets.token_urlsafe(18)
        rseed = random.SystemRandom().randrange(1, 2**31 - 1)
        self._remember(sid, rseed)
        mode = self.scenarios.config().mode
        self.events.session_create(sid, mode, rseed, host, ip, ua)
        return SessionInfo(sid, rseed, set_cookie=True, created=True)

    def cookie_header(self, sid: str) -> bytes:
        return (f"{self.cookie_name}={sid}; Path=/; Max-Age={self.max_age}; HttpOnly; SameSite=Lax").encode()
