"""Reproducible scenario assignment.

Every random decision is drawn from `random.Random("<seed>:<subject>:<category>")`. Python seeds
string inputs via SHA-512, so the same seed + subject + configuration gives the same result on
every run and every machine (independent of PYTHONHASHSEED).

* deterministic mode: every session uses the configured seed -> identical behaviour for everyone.
* randomized mode:    each session gets its own random seed (stored in `sessions`), so behaviour
                      varies between sessions but stays coherent within one session.

All draws for a subject are always made in the same order, even for disabled features, so that
toggling one feature does not reshuffle unrelated assignments.
"""
from __future__ import annotations

import copy
import hashlib
import json
import random
import threading
import time
from functools import lru_cache

from ..config import ScenarioCfg, Settings
from ..database import Database


def rng(seed: int, *parts: object) -> random.Random:
    return random.Random(":".join([str(seed), *map(str, parts)]))


def weighted(r: random.Random, weights: dict[str, float]) -> str:
    keys = [k for k, w in weights.items() if w > 0]
    return r.choices(keys, weights=[weights[k] for k in keys], k=1)[0]


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def config_hash(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:12]


# Expected outcome of each mirror behaviour, used by templates and the ground-truth API.
BEHAVIOUR_OUTCOMES = {
    "instant": {"entry_status": 302, "final_status": 200, "final": "media_file",
                "notes": "Entry redirects immediately to the public file endpoint."},
    "countdown": {"entry_status": 200, "final_status": 200, "final": "token_download",
                  "notes": "Countdown page; /dl/<token> returns 403 until the countdown elapses."},
    "button_triggered": {"entry_status": 200, "final_status": 200, "final": "token_download",
                         "notes": "POST /api/download/create (with cookie) returns a session-bound URL."},
    "advertisement_redirect": {"entry_status": 302, "final_status": 200, "final": "token_download",
                               "notes": "Entry -> advertisement redirect chain -> mirror countdown page."},
    "redirect_chain": {"entry_status": 302, "final_status": 200, "final": "media_file",
                       "notes": "Entry -> multi-hop redirect chain (HTTP/JS/meta) -> file."},
    "session_dependent": {"entry_status": 200, "final_status": 200, "final": "token_download",
                          "notes": "Download link only works with the session cookie issued by the mirror."},
    "referer_dependent": {"entry_status": 200, "final_status": 200, "final": "token_download",
                          "notes": "Download link returns 403 unless Referer is the mirror page."},
    "temporary_failure": {"entry_status": 503, "final_status": 200, "final": "media_file",
                          "notes": "HTTP 503 + Retry-After for the first N attempts per session, then instant."},
    "rate_limited": {"entry_status": 429, "final_status": 200, "final": "media_file",
                     "notes": "HTTP 429 + Retry-After; a retry after waiting succeeds (instant)."},
    "expired": {"entry_status": 200, "final_status": 410, "final": "expired",
                "notes": "Mirror page renders, but the generated download URL has already expired (410)."},
    "not_found": {"entry_status": 404, "final_status": 404, "final": "not_found",
                  "notes": "File removed from mirror."},
    "broken": {"entry_status": None, "final_status": None, "final": "broken",
               "notes": "Connection aborted mid-response (abort) or HTTP 500 (error)."},
}


class ScenarioEngine:
    OVERRIDE_KEY = "scenarios"

    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self._lock = threading.Lock()
        self._cached: tuple[float, ScenarioCfg, dict, str] | None = None
        self._ttl = 2.0

    # ------------------------------------------------------------------ configuration
    def _load(self) -> tuple[ScenarioCfg, dict, str]:
        row = self.db.one("SELECT value FROM config_overrides WHERE key=?", (self.OVERRIDE_KEY,))
        merged = deep_merge(self.settings.scenario_file, json.loads(row["value"]) if row else {})
        try:
            cfg = ScenarioCfg.model_validate(merged)
        except ValueError:
            # A stored override became invalid (e.g. file changed). Fall back to the file config.
            merged = copy.deepcopy(self.settings.scenario_file)
            cfg = ScenarioCfg.model_validate(merged)
        data = cfg.model_dump()
        return cfg, data, config_hash(data)

    def _get(self) -> tuple[ScenarioCfg, dict, str]:
        now = time.monotonic()
        with self._lock:
            if self._cached is None or now - self._cached[0] > self._ttl:
                cfg, data, h = self._load()
                self._cached = (now, cfg, data, h)
            return self._cached[1], self._cached[2], self._cached[3]

    def config(self) -> ScenarioCfg:
        return self._get()[0]

    def config_dict(self) -> dict:
        return copy.deepcopy(self._get()[1])

    def config_hash(self) -> str:
        return self._get()[2]

    def overrides(self) -> dict:
        row = self.db.one("SELECT value FROM config_overrides WHERE key=?", (self.OVERRIDE_KEY,))
        return json.loads(row["value"]) if row else {}

    def save_overrides(self, override: dict, source: str = "admin", replace: bool = False) -> ScenarioCfg:
        """Merge `override` into the stored overrides (or replace them) after validating the result."""
        full_override = override if replace else deep_merge(self.overrides(), override)
        merged = deep_merge(self.settings.scenario_file, full_override)
        cfg = ScenarioCfg.model_validate(merged)  # raises ValidationError on bad input
        self.db.execute(
            "INSERT INTO config_overrides(key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (self.OVERRIDE_KEY, json.dumps(full_override), time.time()))
        self.invalidate()
        self.record_run(source)
        return cfg

    def reset_overrides(self) -> None:
        self.db.execute("DELETE FROM config_overrides WHERE key=?", (self.OVERRIDE_KEY,))
        self.invalidate()
        self.record_run("reset")

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None
        self.assignment_cached.cache_clear()

    def record_run(self, source: str) -> None:
        cfg, data, h = self._load()
        last = self.db.one("SELECT config_hash FROM scenario_runs ORDER BY id DESC LIMIT 1")
        if last and last["config_hash"] == h and source == "startup":
            return
        self.db.execute(
            "INSERT INTO scenario_runs(created_at, mode, seed, config_hash, source, config_json) VALUES (?,?,?,?,?,?)",
            (time.time(), cfg.mode, cfg.seed, h, source, json.dumps(data)))

    # ------------------------------------------------------------------ seeds
    def effective_seed(self, session_seed: int) -> int:
        cfg = self.config()
        return cfg.seed if cfg.mode == "deterministic" else session_seed

    # ------------------------------------------------------------------ assignments
    def assignment(self, seed: int, slug: str) -> dict:
        return copy.deepcopy(self.assignment_cached(seed, slug, self.config_hash()))

    @lru_cache(maxsize=4096)
    def assignment_cached(self, seed: int, slug: str, _hash: str) -> dict:
        cfg = self.config()
        hosts = self.settings.file.hosts
        js = cfg.javascript.enabled

        # --- download mirrors
        r = rng(seed, slug, "mirrors")
        mirrors = []
        for i, host in enumerate(hosts.mirrors[:3]):
            behaviour = weighted(r, cfg.download.behaviours)
            style = weighted(r, cfg.download.link_styles)
            shortlink_host = r.choice(hosts.shortlinks)
            shortlink_mode = "interstitial" if r.random() < 0.5 else "direct"
            broken_mode = cfg.download.broken_mode
            mirrors.append({"index": i + 1, "host": host, "behaviour": behaviour, "link_style": style,
                            "shortlink_host": shortlink_host, "shortlink_mode": shortlink_mode,
                            "broken_mode": broken_mode})
        # Never let all three mirrors behave identically.
        guard = 0
        while len({m["behaviour"] for m in mirrors}) == 1 and guard < 50:
            mirrors[-1]["behaviour"] = weighted(r, cfg.download.behaviours)
            guard += 1
        for m in mirrors:
            m["configured_behaviour"] = m["behaviour"]
            mc = cfg.download.mirrors.get(m["host"])
            m["mirror_enabled"] = mc.enabled if mc else True
            if not m["mirror_enabled"]:
                m["behaviour"] = "broken"
            if not js and m["link_style"] in ("js_generated", "onclick_window_open"):
                m["link_style"] = "html_anchor"
            m["expected"] = dict(BEHAVIOUR_OUTCOMES[m["behaviour"]])
            m["scenario_id"] = f"{seed}/{slug}/mirror{m['index']}/{m['behaviour']}"

        # --- streaming
        r = rng(seed, slug, "streaming")
        player = weighted(r, cfg.streaming.players)
        stream = {"player": player,
                  "host": hosts.streams[-1] if player == "iframe" else hosts.streams[0],
                  "scenario_id": f"{seed}/{slug}/stream/{player}"}
        if not js and player in ("iframe", "hls"):
            # iframe is still plain HTML, but HLS needs hls.js -> fall back to direct when JS is off
            if player == "hls":
                stream["player"] = "direct"

        # --- advertisements
        r = rng(seed, slug, "ads")
        ac = cfg.advertisements
        popup_roll, popup_type = r.random(), weighted(r, ac.popup_types)
        fake_roll, iframe_roll = r.random(), r.random()
        ads = {
            "enabled": ac.enabled,
            "popup": popup_type if (ac.enabled and js and popup_roll < ac.popup_probability) else None,
            "fake_download_button": ac.enabled and fake_roll < ac.fake_download_button_probability,
            "iframe": ac.enabled and iframe_roll < ac.iframe_probability,
            "tracking": ac.tracking_enabled,
        }
        if ads["popup"] == "overlay_target_blank" and not js:
            ads["popup"] = None

        # --- page-level failures
        r = rng(seed, slug, "page")
        fc = cfg.failures
        rolls = [r.random() for _ in range(4)]
        page = {
            "slow_delay_ms": fc.slow_page_delay_ms if fc.enabled and rolls[0] < fc.slow_page_probability else 0,
            "slow_body": fc.enabled and rolls[1] < fc.slow_body_probability,
            "malformed_html": fc.enabled and rolls[2] < fc.malformed_html_probability,
            "broken_related_link": fc.enabled and rolls[3] < fc.broken_link_probability,
        }
        return {"movie": slug, "seed": seed, "mode": cfg.mode, "config_hash": self.config_hash(),
                "mirrors": mirrors, "streaming": stream, "ads": ads, "page": page,
                "countdown_seconds": cfg.download.countdown_seconds, "javascript": js}

    def session_flag(self, seed: int, subject: str, probability: float) -> bool:
        """Stable per-session yes/no decision (e.g. 'does /top-rated fail for this session')."""
        return rng(seed, subject, "flag").random() < probability
