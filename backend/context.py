"""Service container shared by all host applications, plus small request helpers."""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime
from email.utils import formatdate
from pathlib import Path

from fastapi.templating import Jinja2Templates
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from .config import PROJECT_ROOT, Settings
from .database import Database
from .services.catalog import Catalog
from .services.event_logger import EventLogger
from .services.hls import HlsManager
from .services.media_scanner import MediaScanner
from .services.redirect_engine import RedirectEngine
from .services.scenario_engine import ScenarioEngine
from .services.session_manager import SessionManager
from .services.site_model import SiteModel, Visitor
from .services.urls import UrlBuilder

TEMPLATE_DIR = PROJECT_ROOT / "backend" / "templates"
STATIC_DIR = PROJECT_ROOT / "frontend" / "static"


@dataclass
class Services:
    settings: Settings
    db: Database
    urls: UrlBuilder
    scenarios: ScenarioEngine
    events: EventLogger
    sessions: SessionManager
    redirects: RedirectEngine
    catalog: Catalog
    scanner: MediaScanner
    hls: HlsManager
    templates: Jinja2Templates
    site: SiteModel = None  # type: ignore[assignment]
    started_at: float = 0.0

    @classmethod
    def build(cls, settings: Settings) -> "Services":
        db = Database(settings.database_path)
        db.init_schema()
        urls = UrlBuilder(settings)
        scenarios = ScenarioEngine(settings, db)
        events = EventLogger(settings, db)
        sessions = SessionManager(settings, db, events, scenarios)
        redirects = RedirectEngine(settings, db, scenarios, urls)
        templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
        svc = cls(settings=settings, db=db, urls=urls, scenarios=scenarios, events=events, sessions=sessions,
                  redirects=redirects, catalog=Catalog(db, urls), scanner=MediaScanner(settings, db),
                  hls=HlsManager(settings), templates=templates, started_at=time.time())
        svc.site = SiteModel(svc)
        env = templates.env
        env.globals.update(urls=urls, hosts=settings.file.hosts, site_cfg=settings.file.site)
        env.filters["ts"] = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else ""
        env.filters["bool"] = lambda v: "yes" if v else "no"
        return svc


class SimulatedAbort(Exception):
    """Raised by responses that deliberately break the connection mid-body."""


_services: Services | None = None


def set_services(svc: Services) -> None:
    global _services
    _services = svc


def services() -> Services:
    if _services is None:
        raise RuntimeError("Application services not initialised")
    return _services


# --------------------------------------------------------------------------- request helpers
def visitor(request: Request) -> Visitor:
    svc = services()
    sess = request.state.session
    cfg = svc.scenarios.config()
    return Visitor(sid=sess.sid, seed=svc.scenarios.effective_seed(sess.random_seed), mode=cfg.mode)


def host_of(request: Request) -> str:
    return (request.headers.get("host") or "").split(":")[0].lower()


def tag(request: Request, scenario_id: str | None = None, movie: str | None = None,
        outcome: str | None = None) -> None:
    """Attach scenario information to the request log row."""
    if scenario_id:
        request.state.scenario_id = scenario_id
    if movie:
        request.state.movie_slug = movie
    if outcome:
        request.state.outcome = outcome


def render(request: Request, template: str, status: int = 200, headers: dict | None = None,
           conditional: bool = False, **ctx) -> Response:
    """Render a template. With conditional=True a weak ETag is added and 304 honoured."""
    svc = services()
    html = svc.templates.get_template(template).render(request=request, **ctx)
    hdrs = dict(headers or {})
    if conditional and status == 200:
        etag = 'W/"' + hashlib.sha1(html.encode()).hexdigest()[:20] + '"'
        hdrs["ETag"] = etag
        if "last_modified" in ctx and ctx["last_modified"]:
            hdrs["Last-Modified"] = formatdate(ctx["last_modified"], usegmt=True)
        inm = request.headers.get("if-none-match")
        if inm and etag in [t.strip() for t in inm.split(",")]:
            return Response(status_code=304, headers=hdrs)
    return HTMLResponse(html, status_code=status, headers=hdrs)


def render_text(template: str, request: Request, **ctx) -> str:
    return services().templates.get_template(template).render(request=request, **ctx)


def media_path(movie: dict) -> Path:
    return services().settings.media_root / movie["relpath"]
