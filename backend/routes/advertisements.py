"""ads-one/two/three.test (advertisement networks) and tracker-one/two.test (tracking)."""
from __future__ import annotations

import base64
import hashlib
import html
import json

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException

from ..context import host_of, render, services, tag
from ..services.redirect_engine import CAMPAIGNS
from .common import add_event_route, make_app
from .redirects import add_hop_route

CAMPAIGN_COPY = {
    "speedvpn": ("SpeedVPN", "Your IP is exposed! Protect yourself now", "#0f9d58", "Get VPN - 85% OFF"),
    "turbo-downloader": ("Turbo Downloader", "Download 10x faster - free HD accelerator", "#1a73e8", "Install Now"),
    "galaxy-quest": ("Galaxy Quest", "The #1 space strategy game of the year", "#8e24aa", "Play Free"),
    "cleaner-pro": ("Cleaner Pro", "Warning: 3 viruses may be slowing your device", "#e53935", "Scan Now"),
    "prize-survey": ("Prize Survey", "Congratulations! You have been selected", "#f9a825", "Claim Reward"),
    "hd-player": ("HD Player", "Your video player is out of date", "#ff6d00", "Update Player"),
}
PIXEL_GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


def creative_svg(campaign: str, w: int, h: int) -> str:
    name, line, color, cta = CAMPAIGN_COPY.get(campaign, CAMPAIGN_COPY["speedvpn"])
    big = h >= 200
    fs_title, fs_line = (26, 15) if big else (min(22, h // 3), min(13, h // 5))
    btn_w, btn_h = (180, 44) if big else (max(90, w // 5), max(22, h // 2))
    btn_x, btn_y = (w - btn_w) / 2 if big else w - btn_w - 12, h - btn_h - 18 if big else (h - btn_h) / 2
    tx = w / 2 if big else 14
    anchor = "middle" if big else "start"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            f'<defs><linearGradient id="g" x1="0" x2="1"><stop offset="0" stop-color="{color}"/>'
            f'<stop offset="1" stop-color="#111"/></linearGradient></defs>'
            f'<rect width="{w}" height="{h}" fill="url(#g)"/>'
            f'<text x="{tx}" y="{h * 0.3 if big else h * 0.42}" fill="#fff" font-family="Arial" font-size="{fs_title}" '
            f'font-weight="bold" text-anchor="{anchor}">{html.escape(name)}</text>'
            f'<text x="{tx}" y="{h * 0.45 if big else h * 0.75}" fill="#ffe" font-family="Arial" font-size="{fs_line}" '
            f'text-anchor="{anchor}">{html.escape(line)}</text>'
            f'<rect x="{btn_x}" y="{btn_y}" width="{btn_w}" height="{btn_h}" rx="5" fill="#ffeb3b"/>'
            f'<text x="{btn_x + btn_w / 2}" y="{btn_y + btn_h / 2 + 5}" fill="#111" font-family="Arial" '
            f'font-size="{14 if big else 12}" font-weight="bold" text-anchor="middle">{html.escape(cta)}</text>'
            f'<text x="{w - 4}" y="10" fill="#fff" fill-opacity=".6" font-family="Arial" font-size="8" '
            f'text-anchor="end">Ad</text></svg>')


def build_ads_app():
    app = make_app("ads")
    add_event_route(app)
    add_hop_route(app)

    @app.get("/")
    def network_home(request: Request):
        return render(request, "ads/home.html", host=host_of(request))

    @app.get("/creative/{campaign}/{size}.svg")
    def creative(request: Request, campaign: str, size: str):
        try:
            w, h = (int(x) for x in size.split("x"))
        except ValueError:
            raise HTTPException(404) from None
        if campaign not in CAMPAIGN_COPY or not (20 <= w <= 1200 and 20 <= h <= 1200):
            raise HTTPException(404)
        svg = creative_svg(campaign, w, h)
        etag = '"' + hashlib.md5(svg.encode()).hexdigest()[:16] + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        services().events.event("ad_impression", host=host_of(request), session_id=request.state.session.sid,
                                campaign=campaign, size=size, page=request.headers.get("referer"))
        return Response(svg, media_type="image/svg+xml", headers={"ETag": etag, "Cache-Control": "max-age=300"})

    @app.get("/frame/{chain_id}")
    def frame(request: Request, chain_id: str):
        plan = services().redirects.get(chain_id)
        if not plan:
            raise HTTPException(404)
        tag(request, scenario_id=f"ad-frame/{chain_id}", movie=plan.get("movie_slug"))
        return render(request, "ads/frame.html", plan=plan, w=300, h=250,
                      creative=services().urls.url(host_of(request), f"/creative/{plan['campaign']}/300x250.svg"))

    @app.get("/landing/{campaign}")
    def landing(request: Request, campaign: str, c: str | None = None):
        if campaign not in CAMPAIGN_COPY:
            raise HTTPException(404)
        s = services()
        plan = s.redirects.get(c) if c else None
        tag(request, scenario_id=f"ad-landing/{campaign}", movie=plan.get("movie_slug") if plan else None)
        s.events.event("ad_chain_complete", host=host_of(request), session_id=request.state.session.sid,
                       movie_slug=plan.get("movie_slug") if plan else None, chain_id=c, campaign=campaign,
                       outcome="landing")
        name, line, color, cta = CAMPAIGN_COPY[campaign]
        return render(request, "ads/landing.html", campaign=campaign, name=name, line=line, color=color, cta=cta,
                      host=host_of(request), others=[x for x in CAMPAIGNS if x != campaign][:3])

    @app.get("/pop/{chain_id}")
    def pop(request: Request, chain_id: str, autoclose: int = 0, then: str | None = None):
        s = services()
        plan = s.redirects.get(chain_id)
        if not plan:
            raise HTTPException(404)
        s.events.event("popup_page", host=host_of(request), session_id=request.state.session.sid,
                       movie_slug=plan.get("movie_slug"), chain_id=chain_id, autoclose=autoclose, then=then)
        name, line, color, cta = CAMPAIGN_COPY[plan["campaign"]]
        return render(request, "ads/pop.html", plan=plan, autoclose=autoclose, then=then, name=name, line=line,
                      color=color, cta=cta)

    @app.get("/offer/{code}/{chain_id}")
    def failed_offer(request: Request, code: int, chain_id: str):
        s = services()
        plan = s.redirects.get(chain_id)
        s.events.event("ad_chain_complete", host=host_of(request), session_id=request.state.session.sid,
                       movie_slug=plan.get("movie_slug") if plan else None, chain_id=chain_id,
                       outcome=f"failure_{code}")
        tag(request, scenario_id=f"ad-failure/{code}", outcome="ad_failure")
        raise HTTPException(500 if code == 500 else 404, "This offer is no longer available.")

    return app


def build_tracker_app():
    app = make_app("tracker")

    @app.get("/t.js")
    def tracker_js(request: Request):
        s = services()
        collect = s.urls.url(s.settings.file.hosts.trackers[-1], "/collect")
        js = ("(function(){try{var d={t:'pageview',u:location.href,r:document.referrer,"
              "w:screen.width,h:screen.height,ts:Date.now()};"
              f"var u={json.dumps(collect)};"
              "if(navigator.sendBeacon){navigator.sendBeacon(u,new Blob([JSON.stringify(d)],{type:'text/plain'}));}"
              "else{var i=new Image();i.src=u+'?d='+encodeURIComponent(JSON.stringify(d));}"
              "document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a');"
              "if(a&&a.href){navigator.sendBeacon&&navigator.sendBeacon(u,new Blob([JSON.stringify("
              "{t:'click',u:location.href,href:a.href,ts:Date.now()})],{type:'text/plain'}));}},true);"
              "}catch(e){}})();")
        return Response(js, media_type="application/javascript", headers={"Cache-Control": "max-age=60"})

    @app.get("/pixel.gif")
    def pixel(request: Request):
        sess = request.state.session
        services().events.event("tracking_pixel", host=host_of(request), session_id=sess.sid if sess else None,
                                params=dict(request.query_params), page=request.headers.get("referer"))
        return Response(PIXEL_GIF, media_type="image/gif", headers={"Cache-Control": "no-store"})

    @app.api_route("/collect", methods=["GET", "POST"])
    async def collect(request: Request):
        body = (await request.body())[:4096].decode(errors="replace") if request.method == "POST" else \
            request.query_params.get("d", "")
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            data = {"raw": body[:200]}
        sess = request.state.session
        services().events.event("tracking_beacon", host=host_of(request), session_id=sess.sid if sess else None,
                                data=data)
        return Response(status_code=204, headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/")
    def tracker_home():
        return JSONResponse({"service": "analytics collector", "status": "ok"})

    return app
