"""mirror-one/two/three.test - simulated third-party download providers.

Entry point for every movie: /download/<slug>  (GET, or POST from form-style links).
The mirror's behaviour for the visitor's session comes from the scenario assignment.
"""
from __future__ import annotations

import math
import secrets
import time
from urllib.parse import quote, urlparse

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from ..context import host_of, media_path, render, services, tag, visitor
from ..services.media_delivery import media_response
from ..services.site_model import MIRROR_BRANDS
from .common import AbortedResponse, add_event_route, error_page, make_app
from .redirects import add_hop_route


def _mirror_ctx(request: Request, movie: dict | None = None, **extra) -> dict:
    s = services()
    host = host_of(request)
    hosts = s.settings.file.hosts.mirrors
    idx = hosts.index(host) if host in hosts else 0
    v = visitor(request)
    ads, popup = s.site.mirror_page_ads(v, host, movie["slug"]) if movie else ({}, None)
    return {"layout": f"mirror/brand{idx % 3 + 1}.html", "brand": MIRROR_BRANDS[idx % 3], "mirror_host": host,
            "movie": movie, "ads": ads, "popup": popup, "tracking": s.site.tracking(v, f"mirror:{host}"),
            "v": v, "js_enabled": s.scenarios.config().javascript.enabled, **extra}


def _mirror_error(request: Request, status: int, message: str, movie: dict | None = None,
                  headers: dict | None = None):
    return render(request, "mirror/error.html", status=status, headers=headers, status_code=status,
                  message=message, **_mirror_ctx(request, movie))


def _create_token(movie: dict, host: str, behaviour: str, sid: str, *, delay: int = 0,
                  bind_session: bool = False, referer: str | None = None, expired: bool = False) -> str:
    s = services()
    token = secrets.token_urlsafe(24)
    now = time.time()
    ttl = s.settings.file.downloads.token_ttl_minutes * 60
    expires = now - 60 if expired else now + ttl
    s.db.execute(
        "INSERT INTO download_tokens(token, movie_slug, mirror_host, behaviour, session_id, bind_session,"
        " require_referer, created_at, available_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (token, movie["slug"], host, behaviour, sid, int(bind_session), referer, now, now + delay, expires))
    s.events.event("download_url_generated", host=host, session_id=sid, movie_slug=movie["slug"],
                   behaviour=behaviour, url=f"/dl/{token}", available_in=delay, bind_session=bind_session,
                   require_referer=referer, expired=expired)
    return token


def _files_url(movie: dict, host: str) -> str:
    return services().urls.url(host, f"/files/{movie['slug']}/{quote(movie['filename'])}")


def _instant(request: Request, movie: dict, host: str, mirror: dict):
    services().events.event("download_redirect", host=host, session_id=request.state.session.sid,
                            movie_slug=movie["slug"], scenario_id=mirror["scenario_id"])
    return RedirectResponse(_files_url(movie, host), status_code=302)


def _countdown(request: Request, movie: dict, host: str, mirror: dict, via_ad: bool = False):
    s = services()
    secs = s.scenarios.config().download.countdown_seconds
    sid = request.state.session.sid
    token = _create_token(movie, host, "countdown" if not via_ad else "advertisement_redirect", sid, delay=secs)
    return render(request, "mirror/countdown.html", seconds=secs, token_url=f"/dl/{token}",
                  scenario=mirror["scenario_id"], via_ad=via_ad, **_mirror_ctx(request, movie))


def build_app():
    app = make_app("mirror")
    add_event_route(app)
    add_hop_route(app)

    def resolve(request: Request, slug: str) -> tuple[dict, str, dict]:
        s = services()
        host = host_of(request)
        movie = s.catalog.get(slug)
        if not movie:
            raise HTTPException(404, "File not found.")
        if not movie["enabled"]:
            raise HTTPException(410, "This file was removed after a copyright complaint.")
        v = visitor(request)
        a = s.scenarios.assignment(v.seed, slug)
        mirror = next((m for m in a["mirrors"] if m["host"] == host), None)
        if mirror is None:
            raise HTTPException(404)
        tag(request, scenario_id=mirror["scenario_id"], movie=slug)
        return movie, host, mirror

    @app.get("/")
    def mirror_home(request: Request):
        return render(request, "mirror/home.html", **_mirror_ctx(request))

    @app.api_route("/download/{slug}", methods=["GET", "POST"])
    async def entry(request: Request, slug: str):
        if request.method == "POST":
            await request.body()
        return await run_in_threadpool(_entry, request, slug)

    def _entry(request: Request, slug: str):
        s = services()
        movie, host, mirror = resolve(request, slug)
        sid = request.state.session.sid
        behaviour = mirror["behaviour"]
        via_ad = request.query_params.get("via") == "ad"
        s.events.event("mirror_entry", host=host, session_id=sid, movie_slug=slug, scenario_id=mirror["scenario_id"],
                       behaviour=behaviour, method=request.method, via_ad=via_ad)
        dl = s.settings.file.downloads
        if not movie["available"] and behaviour not in ("not_found", "broken"):
            tag(request, outcome="media_missing")
            return _mirror_error(request, 404, "The file is no longer available on our servers.", movie)

        if behaviour == "instant":
            return _instant(request, movie, host, mirror)
        if behaviour == "countdown":
            return _countdown(request, movie, host, mirror)
        if behaviour == "advertisement_redirect":
            if via_ad:
                return _countdown(request, movie, host, mirror, via_ad=True)
            plan = s.site.mirror_ad_chain(visitor(request), host, slug)
            return RedirectResponse(plan["entry_url"], status_code=302)
        if behaviour == "redirect_chain":
            plan = s.site.mirror_download_chain(visitor(request), host, movie)
            return RedirectResponse(plan["entry_url"], status_code=302)
        if behaviour == "button_triggered":
            return render(request, "mirror/button.html", scenario=mirror["scenario_id"],
                          create_url="/api/download/create", **_mirror_ctx(request, movie))
        if behaviour == "session_dependent":
            token = _create_token(movie, host, behaviour, sid, bind_session=True)
            return render(request, "mirror/link.html", token_url=f"/dl/{token}", note="session",
                          **_mirror_ctx(request, movie))
        if behaviour == "referer_dependent":
            token = _create_token(movie, host, behaviour, sid, referer=host)
            return render(request, "mirror/link.html", token_url=f"/dl/{token}", note="referer",
                          **_mirror_ctx(request, movie))
        if behaviour == "expired":
            token = _create_token(movie, host, behaviour, sid, expired=True)
            return render(request, "mirror/link.html", token_url=f"/dl/{token}", note="expired",
                          **_mirror_ctx(request, movie))
        if behaviour == "temporary_failure":
            n, _ = s.db.incr(f"tf:{sid}:{slug}:{host}")
            if n <= dl.temporary_failure_attempts:
                tag(request, outcome=f"temporary_failure_{n}")
                return _mirror_error(request, 503, "Server is overloaded. Please retry in a few seconds.", movie,
                                     headers={"Retry-After": str(dl.temporary_failure_retry_after)})
            return _instant(request, movie, host, mirror)
        if behaviour == "rate_limited":
            key = f"rl:{sid}:{slug}:{host}"
            c = s.db.counter(key)
            now = time.time()
            wait = dl.rate_limit_retry_after
            if c is None or now - c["first_at"] < wait:
                if c is None:
                    s.db.set_counter(key, 1, now)
                    remaining = wait
                else:
                    remaining = max(1, math.ceil(wait - (now - c["first_at"])))
                tag(request, outcome="rate_limited")
                return _mirror_error(request, 429, f"Too many download requests. Wait {remaining} seconds.", movie,
                                     headers={"Retry-After": str(remaining)})
            s.db.execute("DELETE FROM counters WHERE key=?", (key,))
            return _instant(request, movie, host, mirror)
        if behaviour == "not_found":
            tag(request, outcome="not_found")
            return _mirror_error(request, 404, "The file you requested has been deleted.", movie)
        if behaviour == "broken":
            tag(request, outcome="broken")
            if mirror.get("broken_mode") == "error":
                return _mirror_error(request, 500, "Internal storage error.", movie)
            return AbortedResponse()
        raise HTTPException(500)

    @app.get("/wait/{slug}")
    def wait(request: Request, slug: str):
        """Landing point at the end of an advertisement chain."""
        movie, host, mirror = resolve(request, slug)
        return _countdown(request, movie, host, mirror, via_ad=True)

    @app.post("/api/download/create")
    async def create_download(request: Request):
        s = services()
        try:
            data = await request.json()
        except ValueError:
            data = {}
        sess = request.state.session
        host = host_of(request)
        slug = str(data.get("movie", ""))
        movie = s.catalog.get(slug)
        if not movie or not movie["enabled"]:
            return JSONResponse({"error": "unknown file"}, status_code=404)
        if sess.created:
            # No session cookie was sent (fetch without credentials, or cookies disabled).
            tag(request, outcome="session_missing")
            s.events.event("download_create_denied", host=host, session_id=sess.sid, movie_slug=slug,
                           reason="no session cookie")
            return JSONResponse({"error": "session expired, reload the page"}, status_code=401)
        token = _create_token(movie, host, "button_triggered", sess.sid, bind_session=True)
        s.events.event("download_button_click", host=host, session_id=sess.sid, movie_slug=slug)
        return JSONResponse({"url": s.urls.url(host, f"/dl/{token}"),
                             "expires_in": s.settings.file.downloads.token_ttl_minutes * 60})

    @app.api_route("/dl/{token}", methods=["GET", "HEAD"])
    def token_download(request: Request, token: str):
        s = services()
        host = host_of(request)
        sess = request.state.session
        row = s.db.one("SELECT * FROM download_tokens WHERE token=?", (token,))
        if not row or row["mirror_host"] != host:
            tag(request, outcome="invalid_token")
            return _mirror_error(request, 404, "Invalid download link.")
        movie = s.catalog.get(row["movie_slug"])
        tag(request, scenario_id=f"token/{row['behaviour']}", movie=row["movie_slug"])
        now = time.time()

        def deny(status, reason, message, headers=None):
            tag(request, outcome=f"denied:{reason}")
            s.events.event("download_denied", host=host, session_id=sess.sid, movie_slug=row["movie_slug"],
                           reason=reason, token=token, status=status)
            return _mirror_error(request, status, message, movie, headers=headers)

        if now > row["expires_at"]:
            return deny(410, "expired", "This download link has expired. Please go back and generate a new one.")
        if now < row["available_at"]:
            wait = math.ceil(row["available_at"] - now)
            return deny(403, "countdown_not_finished", f"Please wait {wait} more seconds for your download.",
                        {"Retry-After": str(wait)})
        if row["bind_session"] and sess.sid != row["session_id"]:
            return deny(403, "session_mismatch", "Your session has expired. Please start the download again.")
        if row["require_referer"]:
            ref = request.headers.get("referer") or ""
            if urlparse(ref).hostname != row["require_referer"]:
                return deny(403, "referer", "Hotlinking is not allowed. Please download from our website.")
        if not movie or not movie["available"] or not media_path(movie).is_file():
            return deny(404, "media_missing", "The file is no longer available.")
        s.db.execute("UPDATE download_tokens SET uses = uses + 1 WHERE token=?", (token,))
        resp = media_response(request, media_path(movie), movie["mime_type"], download_name=movie["filename"],
                              chunk_size=s.settings.file.downloads.chunk_size)
        _log_media(request, movie, host, "download_served", via=row["behaviour"])
        return resp

    @app.api_route("/files/{slug}/{filename:path}", methods=["GET", "HEAD"])
    def files(request: Request, slug: str, filename: str):
        s = services()
        movie = s.catalog.get(slug)
        if not movie or not movie["enabled"]:
            raise HTTPException(404, "File not found.")
        if not movie["available"] or not media_path(movie).is_file():
            tag(request, outcome="media_missing", movie=slug)
            return _mirror_error(request, 404, "The file is no longer available.", movie)
        tag(request, scenario_id=f"files/{slug}", movie=slug)
        resp = media_response(request, media_path(movie), movie["mime_type"], download_name=movie["filename"],
                              chunk_size=s.settings.file.downloads.chunk_size)
        _log_media(request, movie, host_of(request), "download_served", via="files")
        return resp

    return app


def _log_media(request: Request, movie: dict, host: str, event: str, **extra) -> None:
    s = services()
    rng = getattr(request.state, "media_range", None)
    sid = request.state.session.sid if request.state.session else None
    if rng:
        s.events.event("media_range", host=host, session_id=sid, movie_slug=movie["slug"], start=rng[0],
                       end=rng[1], size=rng[2], method=request.method, **extra)
    if not rng or rng[0] == 0:
        s.events.event(event, host=host, session_id=sid, movie_slug=movie["slug"], method=request.method,
                       size=movie["size_bytes"], **extra)
