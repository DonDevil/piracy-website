"""Redirect hops (served on ads, shortlink and mirror hosts) and the link-shortener sites."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException

from ..context import host_of, render, services, tag, visitor
from ..services.redirect_engine import HTTP_KINDS
from .common import add_event_route, make_app


def add_hop_route(app: FastAPI) -> None:
    @app.api_route("/r/{chain_id}/{hop}", methods=["GET", "POST", "HEAD"])
    def hop(request: Request, chain_id: str, hop: int):
        s = services()
        plan = s.redirects.get(chain_id)
        if not plan or not 0 <= hop < len(plan["hops"]) or plan["hops"][hop]["host"] != host_of(request):
            tag(request, outcome="unknown_chain")
            raise HTTPException(404, "This link is no longer valid.")
        step = plan["hops"][hop]
        kind = step["kind"]
        target = s.redirects.next_url(plan, hop)
        sid = request.state.session.sid if request.state.session else None
        status = HTTP_KINDS.get(kind, 200)
        tag(request, scenario_id=f"chain/{chain_id}/{hop}/{kind}", movie=plan.get("movie_slug"))
        s.events.redirect(chain_id=chain_id, hop=hop, kind=kind, status=status, from_url=str(request.url),
                          to_url=target, session_id=sid, movie_slug=plan.get("movie_slug"))
        if hop == 0 and plan["kind"] == "advertisement":
            s.events.event("ad_click", host=host_of(request), session_id=sid, movie_slug=plan.get("movie_slug"),
                           chain_id=chain_id, campaign=plan.get("campaign"), depth=len(plan["hops"]))
        if kind in HTTP_KINDS:
            return RedirectResponse(target, status_code=status)
        mode = {"javascript": "js", "meta_refresh": "meta", "delayed_javascript": "delayed"}[kind]
        return render(request, "common/redirect.html", target=target, mode=mode, delay=3,
                      chain_kind=plan["kind"], campaign=plan.get("campaign"))


def build_app():
    """shortlink-one/two.test"""
    app = make_app("shortlink")
    add_event_route(app)
    add_hop_route(app)

    @app.get("/")
    def home(request: Request):
        return render(request, "shortlink/home.html", host=host_of(request))

    @app.get("/{code}")
    def resolve(request: Request, code: str):
        s = services()
        row = s.db.one("SELECT * FROM shortlinks WHERE code=? AND host=?", (code, host_of(request)))
        if not row:
            tag(request, outcome="unknown_shortlink")
            raise HTTPException(404, "This short link does not exist or has been removed.")
        tag(request, scenario_id=f"shortlink/{code}/{row['mode']}", movie=row["movie_slug"])
        sid = request.state.session.sid if request.state.session else None
        s.events.redirect(chain_id=f"short:{code}", hop=0, kind=f"shortlink_{row['mode']}",
                          status=301 if row["mode"] == "direct" else 200, from_url=str(request.url),
                          to_url=row["target"], session_id=sid, movie_slug=row["movie_slug"])
        if row["mode"] == "direct":
            return RedirectResponse(row["target"], status_code=301)
        ads = s.site.page_ads(visitor(request), f"short:{code}")
        return render(request, "shortlink/interstitial.html", target=row["target"], seconds=5, ads=ads,
                      host=host_of(request))

    return app

