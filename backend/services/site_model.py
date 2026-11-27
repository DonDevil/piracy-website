"""Page plans: everything a public page links to, computed once and used both by the Jinja
templates (to render HTML) and by the ground-truth API (to report what was served).
Keeping a single code path guarantees the ground truth matches the actual HTML.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote

from .scenario_engine import BEHAVIOUR_OUTCOMES

if TYPE_CHECKING:
    from ..context import Services

MIRROR_BRANDS = ["FastFile", "MegaDrop", "UploadVault"]
AD_SIZES = {"header": (728, 90), "footer": (728, 90), "sidebar": (300, 250), "sidebar_iframe": (300, 250),
            "fake_download": (468, 60), "inline": (468, 60)}


@dataclass
class Visitor:
    sid: str
    seed: int           # effective scenario seed for this visitor
    mode: str           # deterministic | randomized

    @property
    def link_sid(self) -> str | None:
        """Session id carried on cross-host links (only needed when sessions have their own seed)."""
        return self.sid if self.mode == "randomized" else None


def encode_url(url: str) -> str:
    """Obfuscation used by JS-generated links: base64 of the reversed URL."""
    return base64.b64encode(url[::-1].encode()).decode()


class SiteModel:
    def __init__(self, svc: "Services"):
        self.svc = svc
        self.urls = svc.urls
        self.hosts = svc.settings.file.hosts

    def brand(self, mirror_host: str) -> str:
        try:
            return MIRROR_BRANDS[self.hosts.mirrors.index(mirror_host) % len(MIRROR_BRANDS)]
        except ValueError:
            return "Mirror"

    # ------------------------------------------------------------------ advertisements
    def ad(self, v: Visitor, page_key: str, slot: str, movie_slug: str | None = None, **kw) -> dict:
        plan = self.svc.redirects.ad_chain(v.seed, page_key, slot, v.sid, movie_slug, **kw)
        w, h = AD_SIZES.get(slot, (300, 250))
        first = plan["hops"][0]["host"]
        return {"slot": slot, "chain_id": plan["chain_id"], "entry_url": plan["entry_url"],
                "campaign": plan["campaign"], "width": w, "height": h, "host": first,
                "creative_url": self.urls.url(first, f"/creative/{plan['campaign']}/{w}x{h}.svg"),
                "frame_url": self.urls.url(self.hosts.ads[-1], f"/frame/{plan['chain_id']}"),
                "plan": plan}

    def page_ads(self, v: Visitor, page_key: str, movie_slug: str | None = None) -> dict:
        cfg = self.svc.scenarios.config().advertisements
        if not cfg.enabled:
            return {}
        return {slot: self.ad(v, page_key, slot, movie_slug) for slot in ("header", "sidebar", "footer")}

    def tracking(self, v: Visitor, page_key: str) -> dict | None:
        if not self.svc.scenarios.config().advertisements.tracking_enabled:
            return None
        t1, t2 = self.hosts.trackers[0], self.hosts.trackers[-1]
        return {"script_url": self.urls.url(t1, "/t.js"),
                "pixel_url": self.urls.url(t2, "/pixel.gif", e="pageview", p=page_key, sid=v.sid),
                "collect_url": self.urls.url(t2, "/collect")}

    def popup(self, v: Visitor, movie_slug: str, popup_type: str | None) -> dict | None:
        if not popup_type:
            return None
        page_key = f"movie:{movie_slug}"
        ads_host = self.hosts.ads[1 % len(self.hosts.ads)]
        main = self.ad(v, page_key, "popup", movie_slug)
        out = {"type": popup_type, "chain_ids": [main["chain_id"]], "urls": [main["entry_url"]],
               "close_after": None}
        if popup_type == "multiple":
            second = self.ad(v, page_key, "popup2", movie_slug)
            out["urls"].append(second["entry_url"])
            out["chain_ids"].append(second["chain_id"])
        elif popup_type == "self_closing":
            out["urls"] = [self.urls.url(ads_host, f"/pop/{main['chain_id']}", autoclose=4)]
            out["close_after"] = 4
        elif popup_type == "popup_redirect":
            out["urls"] = [self.urls.url(ads_host, f"/pop/{main['chain_id']}", then="redirect")]
        return out

    def mirror_page_ads(self, v: Visitor, host: str, slug: str) -> tuple[dict, dict | None]:
        """Ads and popup shown on a mirror's download pages (stable per visitor/movie/mirror)."""
        from .scenario_engine import rng, weighted
        cfg = self.svc.scenarios.config()
        ac = cfg.advertisements
        if not ac.enabled:
            return {}, None
        page_key = f"mirror:{host}:{slug}"
        ads = {"header": self.ad(v, page_key, "header", slug),
               "fake_download": self.ad(v, page_key, "fake_download", slug)}
        r = rng(v.seed, slug, host, "mirror-popup")
        roll, ptype = r.random(), weighted(r, ac.popup_types)
        popup = None
        if cfg.javascript.enabled and roll < ac.popup_probability:
            popup = self.popup(v, f"{slug}@{host}", ptype)
        return ads, popup

    # ------------------------------------------------------------------ downloads
    def mirror_entry_url(self, v: Visitor, host: str, slug: str) -> str:
        return self.urls.url(host, f"/download/{slug}", s=v.link_sid)

    def mirror_links(self, v: Visitor, movie: dict, assignment: dict) -> list[dict]:
        links = []
        for m in assignment["mirrors"]:
            entry = self.mirror_entry_url(v, m["host"], movie["slug"])
            link = {**m, "label": f"Download Mirror {m['index']}", "brand": self.brand(m["host"]),
                    "entry_url": entry, "encoded": None, "shortlink_url": None, "form": None}
            style = m["link_style"]
            if style == "shortlink":
                link["shortlink_url"] = self.svc.redirects.shortlink(
                    m["shortlink_host"], entry, m["shortlink_mode"], v.seed, f"{movie['slug']}:{m['host']}",
                    movie["slug"])
                link["html_href"] = link["dom_href"] = link["shortlink_url"]
            elif style == "js_generated":
                link["encoded"] = encode_url(entry)
                link["html_href"], link["dom_href"] = None, entry
            elif style == "onclick_window_open":
                link["encoded"] = encode_url(entry)
                link["html_href"], link["dom_href"] = None, None
            elif style == "form_post":
                link["form"] = {"action": entry, "method": "post",
                                "fields": {"movie": movie["slug"], "mirror": str(m["index"])}}
                link["html_href"], link["dom_href"] = None, None
            else:
                link["html_href"] = link["dom_href"] = entry
            links.append(link)
        return links

    # ------------------------------------------------------------------ streaming
    def stream_plan(self, v: Visitor, movie: dict, assignment: dict) -> dict:
        st = dict(assignment["streaming"])
        s_hosts = self.hosts.streams
        direct_host = s_hosts[0]
        embed_host = s_hosts[-1]
        hls_ok, hls_reason = self.svc.hls.supported(movie)
        plan = {
            "player": st["player"], "scenario_id": st["scenario_id"],
            "watch_url": self.urls.main(f"/watch/{movie['slug']}"),
            "media_url": self.urls.url(direct_host, f"/media/{movie['slug']}"),
            "embed_url": self.urls.url(embed_host, f"/embed/{movie['slug']}", s=v.link_sid),
            "embed_media_url": self.urls.url(embed_host, f"/media/{movie['slug']}"),
            "hls_url": self.urls.url(direct_host, f"/hls/{movie['slug']}/index.m3u8"),
            "hls_supported": hls_ok, "hls_reason": hls_reason, "fallback": None,
            "mime_type": movie["mime_type"],
        }
        if plan["player"] == "hls" and not hls_ok:
            plan["player"] = "direct"
            plan["fallback"] = f"hls unavailable ({hls_reason}) -> direct"
        return plan

    # ------------------------------------------------------------------ pages
    def movie_page(self, v: Visitor, movie: dict) -> dict:
        a = self.svc.scenarios.assignment(v.seed, movie["slug"])
        page_key = f"movie:{movie['slug']}"
        ads = self.page_ads(v, page_key, movie["slug"])
        if a["ads"]["enabled"]:
            ads["inline"] = self.ad(v, page_key, "inline", movie["slug"])
        if a["ads"]["enabled"] and a["ads"]["iframe"]:
            ads["sidebar_iframe"] = self.ad(v, page_key, "sidebar_iframe", movie["slug"])
        if a["ads"]["enabled"] and a["ads"]["fake_download_button"]:
            ads["fake_download"] = self.ad(v, page_key, "fake_download", movie["slug"])
        related = self.svc.catalog.related(movie, self.svc.settings.file.site.related_count)
        broken = None
        if a["page"]["broken_related_link"]:
            broken = {"title": f"{movie['title']} (Extended Cut)",
                      "url": self.urls.movie(f"movie-9{movie['slug'][-2:]}x")}
        return {
            "assignment": a, "ads": ads, "tracking": self.tracking(v, page_key),
            "popup": self.popup(v, movie["slug"], a["ads"]["popup"]),
            "mirrors": self.mirror_links(v, movie, a),
            "stream": self.stream_plan(v, movie, a),
            "related": related, "broken_related": broken,
            "page_flags": a["page"],
        }

    # ------------------------------------------------------------------ ground truth helpers
    def mirror_chain_plans(self, v: Visitor, movie: dict, mirror: dict) -> dict | None:
        """Redirect plan a mirror will use for chain-type behaviours (same call the mirror makes)."""
        host, slug = mirror["host"], movie["slug"]
        if mirror["behaviour"] == "advertisement_redirect":
            return self.mirror_ad_chain(v, host, slug)
        if mirror["behaviour"] == "redirect_chain":
            return self.mirror_download_chain(v, host, movie)
        return None

    def mirror_ad_chain(self, v: Visitor, host: str, slug: str) -> dict:
        wait_url = self.urls.url(host, f"/wait/{slug}", via="ad", s=v.link_sid)
        return self.svc.redirects.ad_chain(
            v.seed, f"{slug}:{host}", "mirror-interstitial", v.sid, slug,
            final_override={"type": "download_provider", "url": wait_url, "expected_status": 200},
            min_depth=2)

    def mirror_download_chain(self, v: Visitor, host: str, movie: dict) -> dict:
        final = self.urls.url(host, f"/files/{movie['slug']}/{quote(movie['filename'])}")
        return self.svc.redirects.download_chain(v.seed, movie["slug"], host, final, v.sid)

    def expected_outcome(self, behaviour: str) -> dict:
        return dict(BEHAVIOUR_OUTCOMES[behaviour])
