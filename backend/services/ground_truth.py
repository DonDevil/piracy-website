"""Ground truth: what the website serves for a given visitor, computed through the same
SiteModel code path that renders the HTML. Exposed only on the admin host."""
from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from .redirect_engine import HTTP_KINDS
from .site_model import Visitor

if TYPE_CHECKING:
    from ..context import Services

FAILING = {"temporary_failure", "rate_limited", "expired", "not_found", "broken"}


class GroundTruth:
    def __init__(self, svc: "Services"):
        self.svc = svc

    def visitor(self, session_id: str | None = None, seed: int | None = None) -> Visitor:
        cfg = self.svc.scenarios.config()
        if session_id:
            row = self.svc.db.one("SELECT * FROM sessions WHERE id=?", (session_id,))
            if row is None:
                raise KeyError(session_id)
            return Visitor(sid=session_id, seed=self.svc.scenarios.effective_seed(row["seed"]), mode=cfg.mode)
        return Visitor(sid="ground-truth", seed=seed if seed is not None else cfg.seed, mode=cfg.mode)

    # ------------------------------------------------------------------ redirects
    def chain(self, plan: dict) -> dict:
        hops = []
        for i, h in enumerate(plan["hops"]):
            hops.append({"hop": i, "url": plan["hop_urls"][i], "host": h["host"], "kind": h["kind"],
                         "status": HTTP_KINDS.get(h["kind"], 200),
                         "mechanism": "http" if h["kind"] in HTTP_KINDS else h["kind"],
                         "next_url": self.svc.redirects.next_url(plan, i)})
        return {"chain_id": plan["chain_id"], "kind": plan["kind"], "entry_url": plan["entry_url"],
                "depth": len(hops), "hops": hops, "final": plan["final"], "campaign": plan.get("campaign")}

    # ------------------------------------------------------------------ pages
    def _listing_page(self, slug: str, size: int, **filters) -> int | None:
        page = 1
        while True:
            p = self.svc.catalog.list(page=page, size=size, **filters)
            if any(m["slug"] == slug for m in p.items):
                return page
            if page >= p.pages:
                return None
            page += 1

    def expected_pages(self, movie: dict) -> list[dict]:
        s = self.svc
        site = s.settings.file.site
        u = s.urls
        pages = [{"page": "movie_detail", "url": movie["url"]},
                 {"page": "watch", "url": u.main(f"/watch/{movie['slug']}")},
                 {"page": "sitemap", "url": u.main("/sitemap.xml")}]
        if not (movie["enabled"] and movie["available"]):
            return pages[:1]
        n = site.home_section_size
        sections = []
        if any(m["slug"] == movie["slug"] for m in s.catalog.featured(5)):
            sections.append("featured")
        if any(m["slug"] == movie["slug"] for m in s.catalog.list(sort="added", size=n).items):
            sections.append("recently_added")
        if any(m["slug"] == movie["slug"] for m in s.catalog.list(sort="year", size=n).items):
            sections.append("latest_releases")
        home_page = self._listing_page(movie["slug"], site.page_size, sort="title")
        pages.append({"page": "homepage", "url": u.main("/" if home_page == 1 else f"/?page={home_page}"),
                      "sections": sections + ["all_movies"], "all_movies_page": home_page})
        cat_page = self._listing_page(movie["slug"], site.page_size, sort="added")
        pages.append({"page": "catalogue", "url": u.catalog("/" if cat_page == 1 else f"/?page={cat_page}"),
                      "catalogue_page": cat_page})
        for g in movie["genres"]:
            gp = self._listing_page(movie["slug"], site.page_size, genre=g)
            pages.append({"page": "genre", "genre": g,
                          "url": u.catalog(f"/genre/{quote(g)}" + ("" if gp == 1 else f"?page={gp}"))})
        if movie.get("year"):
            yp = self._listing_page(movie["slug"], site.page_size, year=movie["year"])
            pages.append({"page": "year", "url": u.catalog(f"/year/{movie['year']}" + ("" if yp == 1 else f"?page={yp}"))})
        qp = self._listing_page(movie["slug"], site.page_size, quality=movie["quality"])
        pages.append({"page": "quality", "url": u.catalog(f"/quality/{movie['quality']}" + ("" if qp == 1 else f"?page={qp}"))})
        pages.append({"page": "ajax_api", "url": u.main("/api/movies"), "note": "JS-only lists (/browse, /latest)"})
        return pages

    # ------------------------------------------------------------------ movie
    def movie(self, slug: str, v: Visitor) -> dict | None:
        s = self.svc
        movie = s.catalog.get(slug)
        if not movie:
            return None
        plan = s.site.movie_page(v, movie)
        a = plan["assignment"]
        mirrors, redirects = [], []
        for m in plan["mirrors"]:
            chain = s.site.mirror_chain_plans(v, movie, m)
            entry = {k: m[k] for k in ("index", "host", "brand", "behaviour", "configured_behaviour", "link_style",
                                       "mirror_enabled", "scenario_id", "entry_url", "html_href", "dom_href",
                                       "shortlink_url", "form", "expected")}
            if m["link_style"] == "shortlink":
                entry["shortlink_mode"] = m["shortlink_mode"]
            if m["behaviour"] == "countdown" or m["behaviour"] == "advertisement_redirect":
                entry["countdown_seconds"] = a["countdown_seconds"]
            if m["behaviour"] == "temporary_failure":
                entry["failures_before_success"] = s.settings.file.downloads.temporary_failure_attempts
                entry["retry_after"] = s.settings.file.downloads.temporary_failure_retry_after
            if m["behaviour"] == "rate_limited":
                entry["retry_after"] = s.settings.file.downloads.rate_limit_retry_after
            if m["behaviour"] == "broken":
                entry["broken_mode"] = m["broken_mode"]
            if m["expected"]["final"] == "media_file":
                entry["final_url"] = s.urls.url(m["host"], f"/files/{slug}/{quote(movie['filename'])}")
            if chain:
                c = self.chain(chain)
                entry["redirect_chain"] = c["chain_id"]
                redirects.append({"source": f"mirror{m['index']}", **c})
            mirrors.append(entry)

        ads = {}
        for slot, ad in plan["ads"].items():
            c = self.chain(ad["plan"])
            ads[slot] = {"chain_id": ad["chain_id"], "entry_url": ad["entry_url"], "creative_url": ad["creative_url"],
                         "campaign": ad["campaign"], "final": c["final"], "depth": c["depth"]}
            if slot == "sidebar_iframe":
                ads[slot]["frame_url"] = ad["frame_url"]
                ads[slot]["dynamic"] = True
            redirects.append({"source": f"ad:{slot}", **c})
        popup = plan["popup"]
        if popup:
            for cid in popup["chain_ids"]:
                c = self.chain(s.redirects.get(cid))
                redirects.append({"source": "popup", **c})

        stream = plan["stream"]
        failures = []
        for m in mirrors:
            if m["behaviour"] in FAILING:
                failures.append({"source": f"mirror{m['index']}", "behaviour": m["behaviour"],
                                 "url": m["entry_url"], "expected": m["expected"]})
        for r in redirects:
            if r["final"].get("type") == "failure":
                failures.append({"source": r["source"], "behaviour": f"ad_failure:{r['final'].get('failure')}",
                                 "url": r["final"]["url"], "expected_status": r["final"].get("expected_status")})
        if plan["broken_related"]:
            failures.append({"source": "related", "behaviour": "broken_link", "url": plan["broken_related"]["url"],
                             "expected_status": 404})
        flags = plan["page_flags"]
        if flags["slow_delay_ms"]:
            failures.append({"source": "page", "behaviour": "slow_headers", "delay_ms": flags["slow_delay_ms"]})
        if flags["slow_body"]:
            failures.append({"source": "page", "behaviour": "slow_body"})
        if flags["malformed_html"]:
            failures.append({"source": "page", "behaviour": "malformed_html"})
        if stream["fallback"]:
            failures.append({"source": "stream", "behaviour": "hls_fallback", "detail": stream["fallback"]})
        if not movie["available"]:
            failures.append({"source": "media", "behaviour": "media_missing"})
        if not movie["enabled"]:
            failures.append({"source": "page", "behaviour": "disabled", "expected_status": 410})

        return {
            "movie": slug, "title": movie["title"], "enabled": bool(movie["enabled"]),
            "available": bool(movie["available"]),
            "visitor": {"session_id": v.sid, "seed": v.seed, "mode": v.mode},
            "config_hash": a["config_hash"],
            "assignment": a,
            "expected_pages": self.expected_pages(movie),
            "expected_links": {
                "internal": {"related": [r["url"] for r in plan["related"]],
                             "broken_related": plan["broken_related"], "watch": stream["watch_url"]},
                "mirrors": mirrors,
                "advertisements": ads,
                "popup": popup,
                "streaming": stream,
                "tracking": plan["tracking"],
            },
            "expected_redirects": redirects,
            "expected_media": {
                "relpath": movie["relpath"], "filename": movie["filename"], "mime_type": movie["mime_type"],
                "size_bytes": movie["size_bytes"], "duration_s": movie["duration_s"],
                "width": movie["width"], "height": movie["height"], "video_codec": movie["video_codec"],
                "audio_codec": movie["audio_codec"], "frame_rate": movie["frame_rate"],
                "fingerprint": movie["fingerprint"],
                "urls": {"stream": stream["media_url"], "embed_stream": stream["embed_media_url"],
                         "hls": stream["hls_url"] if stream["hls_supported"] else None,
                         "files": [s.urls.url(h, f"/files/{slug}/{quote(movie['filename'])}")
                                   for h in s.settings.file.hosts.mirrors]},
            },
            "expected_failures": failures,
        }

    def summary(self) -> dict:
        s = self.svc
        cfg = s.scenarios.config()
        rows = s.db.query("SELECT slug, title, enabled, available FROM movies ORDER BY slug")
        return {"mode": cfg.mode, "seed": cfg.seed, "config_hash": s.scenarios.config_hash(),
                "config": s.scenarios.config_dict(), "movie_count": len(rows),
                "hosts": s.settings.file.hosts.model_dump(), "public_origin_example": s.urls.main("/"),
                "movies": rows}

    def behaviour_index(self, v: Visitor) -> dict:
        """Which movies use which mirror behaviour / player / popup type (handy for test runners)."""
        out: dict = {"mirrors": {}, "players": {}, "popups": {}, "link_styles": {}}
        for slug in self.svc.catalog.all_public_slugs():
            a = self.svc.scenarios.assignment(v.seed, slug)
            for m in a["mirrors"]:
                out["mirrors"].setdefault(m["behaviour"], []).append({"movie": slug, "mirror": m["index"],
                                                                      "host": m["host"], "style": m["link_style"]})
                out["link_styles"].setdefault(m["link_style"], []).append({"movie": slug, "mirror": m["index"]})
            out["players"].setdefault(a["streaming"]["player"], []).append(slug)
            out["popups"].setdefault(a["ads"]["popup"] or "none", []).append(slug)
        return out
