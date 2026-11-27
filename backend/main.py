"""Application factory.

One ASGI process serves every simulated hostname. Caddy forwards the original Host header and
Starlette `Host` routes dispatch to one FastAPI sub-application per role:

    filmhub.test / www          -> routes.website        catalog.filmhub.test -> routes.catalogue
    ads-*.test                  -> routes.advertisements mirror-*.test        -> routes.downloads
    stream-*.test               -> routes.streaming      shortlink-*.test     -> routes.redirects
    tracker-*.test              -> routes.advertisements (tracking)
    admin.filmhub.test          -> routes.admin + routes.api (HTTP Basic auth)

Run:  uvicorn --factory backend.main:create_app
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import logging.handlers
import sys
import time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs

from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Host, Mount, Route
from starlette.staticfiles import StaticFiles

from .config import ConfigError, Settings, load_settings
from .context import STATIC_DIR, Services, SimulatedAbort, set_services

log = logging.getLogger("filmhub")


def setup_logging(settings: Settings) -> None:
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not any(getattr(h, "_filmhub", False) for h in root.handlers):
        fh = logging.handlers.RotatingFileHandler(
            settings.logs_dir / "app.log", maxBytes=settings.file.logging.app_log_max_bytes,
            backupCount=settings.file.logging.app_log_backups, encoding="utf-8")
        fh.setFormatter(fmt)
        fh._filmhub = True  # type: ignore[attr-defined]
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh._filmhub = True  # type: ignore[attr-defined]
        root.addHandler(fh)
        root.addHandler(sh)


class SiteMiddleware:
    """Pure ASGI middleware: session resolution, Set-Cookie, request logging with byte counts."""

    def __init__(self, app, svc: Services):
        self.app = app
        self.svc = svc
        self.admin_host = svc.settings.file.hosts.admin
        self.cookie_name = svc.settings.file.sessions.cookie_name
        self.log_static = svc.settings.file.logging.log_static_requests

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start = time.perf_counter()
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = headers.get("host", "").split(":")[0].lower()
        path = scope.get("path", "")
        query = scope.get("query_string", b"").decode("latin-1")
        is_static = path.startswith("/static/")
        is_internal = host == self.admin_host or path == "/healthz"
        client_ip = headers.get("x-forwarded-for", "").split(",")[0].strip() or \
            (scope.get("client") or ("", 0))[0]
        state = scope.setdefault("state", {})

        session = None
        if not is_internal and not is_static:
            cookie_sid = None
            if "cookie" in headers:
                try:
                    c = SimpleCookie()
                    c.load(headers["cookie"])
                    if self.cookie_name in c:
                        cookie_sid = c[self.cookie_name].value
                except Exception:  # noqa: BLE001 - malformed cookie header from a client
                    cookie_sid = None
            query_sid = (parse_qs(query).get("s") or [None])[0]
            session = self.svc.sessions.resolve(host, cookie_sid, query_sid, client_ip, headers.get("user-agent"))
            state["session"] = session

        info = {"status": None, "bytes": 0, "location": None}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                info["status"] = message["status"]
                hdrs = list(message.get("headers", []))
                for k, v in hdrs:
                    if k.lower() == b"location":
                        info["location"] = v.decode("latin-1")
                if session is not None and session.set_cookie:
                    hdrs.append((b"set-cookie", self.svc.sessions.cookie_header(session.sid)))
                message = {**message, "headers": hdrs}
            elif message["type"] == "http.response.body":
                info["bytes"] += len(message.get("body", b""))
            await send(message)

        outcome = None
        try:
            await self.app(scope, receive, send_wrapper)
        except SimulatedAbort:
            outcome = "aborted"  # returning without completing the response makes uvicorn drop the connection
        finally:
            if not is_internal and (self.log_static or not is_static):
                rng = state.get("media_range")
                self.svc.events.request(
                    ts=time.time(), host=host, path=path, query=query[:1000], method=scope.get("method"),
                    status=info["status"], referer=headers.get("referer"), user_agent=headers.get("user-agent"),
                    session_id=session.sid if session else None, scenario_id=state.get("scenario_id"),
                    redirect_to=info["location"], duration_ms=round((time.perf_counter() - start) * 1000, 2),
                    bytes_sent=info["bytes"], client_ip=client_ip, range_header=headers.get("range"),
                    outcome=outcome or state.get("outcome") or ("range" if rng else None))


async def healthz(request):
    from .context import services
    svc = services()
    try:
        n = svc.db.scalar("SELECT COUNT(*) FROM movies")
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"status": "error", "error": str(exc)}, status_code=503)
    return JSONResponse({"status": "ok", "movies": n, "media_root_ok": svc.settings.media_root.is_dir(),
                         "uptime_s": round(time.time() - svc.started_at, 1)})


async def unknown_host(request):
    return PlainTextResponse("Unknown host. Check your hosts file / Caddy configuration.", status_code=421)


async def _periodic(svc: Services):
    while True:
        await asyncio.sleep(300)
        try:
            await asyncio.to_thread(svc.hls.sweep)
        except Exception:  # noqa: BLE001
            log.exception("HLS sweep failed")


def create_app(settings: Settings | None = None) -> Starlette:
    try:
        settings = settings or load_settings()
    except ConfigError as exc:
        print(f"\n*** FilmHub configuration error ***\n{exc}\n", file=sys.stderr)
        raise SystemExit(2) from None
    setup_logging(settings)
    svc = Services.build(settings)
    set_services(svc)

    from .routes import admin, advertisements, catalogue, downloads, redirects, streaming, website

    hosts = settings.file.hosts
    ads_app, tracker_app = advertisements.build_ads_app(), advertisements.build_tracker_app()
    mirror_app, stream_app = downloads.build_app(), streaming.build_app()
    short_app = redirects.build_app()
    routes = [
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
        Route("/healthz", healthz),
        Host(hosts.main, app=website.build_app()),
        Host(hosts.main_alias, app=website.build_alias_app()),
        Host(hosts.catalog, app=catalogue.build_app()),
        Host(hosts.admin, app=admin.build_app()),
        *[Host(h, app=ads_app) for h in hosts.ads],
        *[Host(h, app=tracker_app) for h in hosts.trackers],
        *[Host(h, app=mirror_app) for h in hosts.mirrors],
        *[Host(h, app=stream_app) for h in hosts.streams],
        *[Host(h, app=short_app) for h in hosts.shortlinks],
        Route("/{path:path}", unknown_host, methods=["GET", "HEAD", "POST"]),
    ]

    @contextlib.asynccontextmanager
    async def lifespan(app):
        svc.events.start()
        svc.scenarios.record_run("startup")
        count = svc.db.scalar("SELECT COUNT(*) FROM movies")
        log.info("FilmHub starting: MEDIA_ROOT=%s, %s movies indexed, mode=%s seed=%s",
                 settings.media_root, count, svc.scenarios.config().mode, svc.scenarios.config().seed)
        if settings.file.media.scan_on_startup:
            svc.scanner.scan_in_background()
        task = asyncio.create_task(_periodic(svc))
        yield
        task.cancel()
        svc.hls.stop_all()
        svc.events.stop()

    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.services = svc
    return SiteMiddleware(app, svc)  # type: ignore[return-value]
