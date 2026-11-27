"""Redirect chains (advertisement networks, shorteners, mirror hand-offs).

A chain is a deterministic plan of hops. Hop *i* is served at
``http://<hop.host>/r/<chain_id>/<i>`` and responds according to its kind (HTTP 301/302/303/307/308,
JavaScript, meta refresh or delayed JavaScript) with the URL of hop *i+1* or the final destination.
Plans are stored in SQLite so any host can serve its hop and the ground-truth API can report them.
"""
from __future__ import annotations

import hashlib
import json
import time

from ..config import Settings
from ..database import Database
from .scenario_engine import ScenarioEngine, rng, weighted
from .urls import UrlBuilder

CAMPAIGNS = ["speedvpn", "turbo-downloader", "galaxy-quest", "cleaner-pro", "prize-survey", "hd-player"]
HTTP_KINDS = {"http_301": 301, "http_302": 302, "http_303": 303, "http_307": 307, "http_308": 308}


class RedirectEngine:
    def __init__(self, settings: Settings, db: Database, scenarios: ScenarioEngine, urls: UrlBuilder):
        self.settings = settings
        self.db = db
        self.scenarios = scenarios
        self.urls = urls
        self.hosts = settings.file.hosts
        self._stored: dict[str, float] = {}

    # ------------------------------------------------------------------ plan construction
    def _chain_id(self, seed: int, subject: str, slot: str, movie_slug: str | None = None) -> str:
        """Every input of a plan is part of its id, so one id can never map to two different plans."""
        cfg_hash = self.scenarios.config_hash()
        origin = self.urls.origin("")  # public scheme/port are part of the plan's URLs
        return hashlib.sha1(f"{seed}:{subject}:{slot}:{movie_slug}:{cfg_hash}:{origin}".encode()).hexdigest()[:16]

    def hop_url(self, chain_id: str, plan: dict, i: int) -> str:
        return self.urls.url(plan["hops"][i]["host"], f"/r/{chain_id}/{i}")

    def ad_chain(self, seed: int, subject: str, slot: str, session_id: str | None,
                 movie_slug: str | None = None, final_override: dict | None = None,
                 min_depth: int = 1) -> dict:
        """Advertisement chain: ads-one -> ads-two -> ads-three ... -> landing/failure/download."""
        ac = self.scenarios.config().advertisements
        r = rng(seed, subject, slot, "chain")
        nested = r.random() < ac.nested_redirect_probability
        depth_draw = r.randint(2, max(2, ac.max_redirect_depth))
        depth = max(min_depth, depth_draw if nested else 1)
        start = r.randrange(len(self.hosts.ads))
        kinds = [weighted(r, ac.redirect_kinds) for _ in range(depth)]
        hops = [{"host": self.hosts.ads[(start + i) % len(self.hosts.ads)], "kind": kinds[i]} for i in range(depth)]
        dest_type = weighted(r, ac.final_destinations)
        failure_kind = weighted(r, ac.failure_kinds)
        campaign = r.choice(CAMPAIGNS)
        land_host = self.hosts.ads[(start + depth) % len(self.hosts.ads)]
        chain_id = self._chain_id(seed, subject, slot, movie_slug)
        if final_override:
            final = final_override
        elif dest_type == "download_provider" and movie_slug:
            mirror = r.choice(self.hosts.mirrors)
            final = {"type": "download_provider",
                     "url": self.urls.url(mirror, f"/download/{movie_slug}", via="ad", c=chain_id),
                     "expected_status": None}
        elif dest_type == "failure":
            if failure_kind == "dead_host":
                final = {"type": "failure", "failure": "dead_host",
                         "url": f"{self.urls.scheme}://{self.hosts.dead_host}/offer/{campaign}",
                         "expected_status": None}
            else:
                code = 404 if failure_kind == "http_404" else 500
                final = {"type": "failure", "failure": failure_kind, "expected_status": code,
                         "url": self.urls.url(land_host, f"/offer/{code}/{chain_id}")}
        else:
            final = {"type": "landing", "campaign": campaign, "expected_status": 200,
                     "url": self.urls.url(land_host, f"/landing/{campaign}", c=chain_id)}
        plan = {"kind": "advertisement", "hops": hops, "final": final, "campaign": campaign}
        return self._store(chain_id, plan, seed, session_id, movie_slug, f"{subject}:{slot}")

    def download_chain(self, seed: int, movie_slug: str, mirror_host: str, final_url: str,
                       session_id: str | None) -> dict:
        """Mirror 'redirect_chain' behaviour: shortlinks and mirrors bounce the client before the file."""
        ac = self.scenarios.config().advertisements
        r = rng(seed, movie_slug, mirror_host, "download-chain")
        depth = r.randint(2, max(2, ac.max_redirect_depth))
        pool = [*self.hosts.shortlinks, *self.hosts.mirrors]
        kinds = list(HTTP_KINDS) + ["javascript", "meta_refresh"]
        hops = [{"host": mirror_host, "kind": "http_302"}]
        for _ in range(depth - 1):
            hops.append({"host": r.choice(pool), "kind": r.choice(kinds)})
        chain_id = self._chain_id(seed, f"{movie_slug}:{mirror_host}", "download-chain")
        plan = {"kind": "download", "hops": hops,
                "final": {"type": "media_file", "url": final_url, "expected_status": 200}}
        return self._store(chain_id, plan, seed, session_id, movie_slug, f"download:{mirror_host}")

    def _store(self, chain_id: str, plan: dict, seed: int, session_id: str | None,
               movie_slug: str | None, slot: str) -> dict:
        plan["chain_id"] = chain_id
        plan["entry_url"] = self.hop_url(chain_id, plan, 0)
        plan["hop_urls"] = [self.hop_url(chain_id, plan, i) for i in range(len(plan["hops"]))]
        # Plans are deterministic, so the stored row is refreshed (upsert) the first time this process
        # serves a chain and then at most hourly - stale rows from older code/config never linger.
        now = time.time()
        if now - self._stored.get(chain_id, 0) > 3600:
            self.db.execute(
                "INSERT INTO redirect_chains(chain_id, created_at, session_id, seed, movie_slug, slot, plan)"
                " VALUES (?,?,?,?,?,?,?) ON CONFLICT(chain_id) DO UPDATE SET plan=excluded.plan,"
                " created_at=excluded.created_at",
                (chain_id, now, session_id, seed, movie_slug, slot, json.dumps(plan)))
            self._stored[chain_id] = now
            if len(self._stored) > 200000:
                self._stored.clear()
        return plan

    def get(self, chain_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM redirect_chains WHERE chain_id=?", (chain_id,))
        if not row:
            return None
        plan = json.loads(row["plan"])
        plan["movie_slug"] = row["movie_slug"]
        plan["session_id"] = row["session_id"]
        return plan

    def next_url(self, plan: dict, hop: int) -> str:
        if hop + 1 < len(plan["hops"]):
            return plan["hop_urls"][hop + 1]
        return plan["final"]["url"]

    # ------------------------------------------------------------------ shortlinks
    def shortlink(self, host: str, target: str, mode: str, seed: int, subject: str,
                  movie_slug: str | None) -> str:
        raw = hashlib.sha1(f"{seed}:{subject}:{target}".encode()).digest()
        alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        n = int.from_bytes(raw[:8], "big")
        code = "".join(alphabet[(n >> (6 * i)) % len(alphabet)] for i in range(7))
        if time.time() - self._stored.get("short:" + code, 0) > 3600:
            self.db.execute(
                "INSERT INTO shortlinks(code, host, target, mode, movie_slug, created_at) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(code) DO UPDATE SET host=excluded.host, target=excluded.target, mode=excluded.mode",
                (code, host, target, mode, movie_slug, time.time()))
            self._stored["short:" + code] = time.time()
        return self.urls.url(host, f"/{code}")
