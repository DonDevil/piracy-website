"""admin.filmhub.test - administration dashboard (HTTP Basic auth)."""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import ValidationError
from starlette.exceptions import HTTPException
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import ScenarioCfg
from ..context import render, services
from ..services.ground_truth import GroundTruth
from .api import router as api_router
from .api import stats as api_stats

security = HTTPBasic(realm="FilmHub admin")


def require_admin(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    st = services().settings
    ok_user = secrets.compare_digest(credentials.username.encode(), st.admin_username.encode())
    ok_pass = secrets.compare_digest(credentials.password.encode(), st.admin_password.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(401, "Invalid credentials", headers={"WWW-Authenticate": 'Basic realm="FilmHub admin"'})
    return credentials.username


def _flatten(d: dict, prefix: str = "") -> list[tuple[str, object]]:
    """Nested dict -> [("download/mirrors/mirror-one.test/enabled", True), ...] ('/' because hosts contain dots)."""
    out = []
    for k, v in d.items():
        path = f"{prefix}{k}"
        if isinstance(v, dict):
            out += _flatten(v, path + "/")
        else:
            out.append((path, v))
    return out


def _set(d: dict, path: str, value) -> None:
    parts = path.split("/")
    for p in parts[:-1]:
        d = d.setdefault(p, {})
    d[parts[-1]] = value


def _diff(new: dict, base: dict) -> dict:
    out = {}
    for k, v in new.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            sub = _diff(v, base[k])
            if sub:
                out[k] = sub
        elif base.get(k) != v:
            out[k] = v
    return out


def build_app():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(require_admin)])
    app.include_router(api_router)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    def page(request: Request, template: str, **ctx):
        return render(request, f"admin/{template}", nav=template.split(".")[0], **ctx)

    @app.get("/")
    def overview(request: Request):
        s = services()
        last_scan = s.db.one("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1")
        status_counts = s.db.query("SELECT status, COUNT(*) AS n FROM request_log GROUP BY status ORDER BY status")
        hosts = s.db.query("SELECT host, COUNT(*) AS n FROM request_log GROUP BY host ORDER BY n DESC")
        event_counts = s.db.query("SELECT type, COUNT(*) AS n FROM event_log GROUP BY type ORDER BY n DESC")
        return page(request, "overview.html", stats=api_stats(), last_scan=last_scan, status_counts=status_counts,
                    hosts=hosts, event_counts=event_counts, media_root=str(s.settings.media_root),
                    scenario_hash=s.scenarios.config_hash())

    # ------------------------------------------------------------------ media
    @app.get("/media")
    def media_list(request: Request, q: str = "", show: str = "all"):
        s = services()
        where, params = ["1=1"], []
        if q:
            where.append("(title LIKE ? OR filename LIKE ? OR slug LIKE ?)")
            params += [f"%{q}%"] * 3
        if show == "missing":
            where.append("available=0")
        elif show == "disabled":
            where.append("enabled=0")
        rows = [s.catalog.enrich(r) for r in
                s.db.query(f"SELECT * FROM movies WHERE {' AND '.join(where)} ORDER BY slug", params)]
        return page(request, "media.html", movies=rows, q=q, show=show, scanning=s.scanner.running,
                    last=s.scanner.last_result)

    @app.post("/media/rescan")
    def media_rescan():
        services().scanner.scan_in_background()
        return RedirectResponse("/media?rescan=1", status_code=303)

    @app.get("/media/{slug}")
    def media_edit(request: Request, slug: str, saved: int = 0):
        s = services()
        movie = s.catalog.get(slug)
        if not movie:
            raise HTTPException(404)
        return page(request, "media_edit.html", movie=movie, saved=saved,
                    media_file=str(s.settings.media_root / movie["relpath"]),
                    hls=s.hls.supported(movie))

    @app.post("/media/{slug}")
    def media_save(slug: str, title: str = Form(...), year: str = Form(""), genre: str = Form(""),
                   language: str = Form(""), description: str = Form(""), cast_info: str = Form(""),
                   enabled: str | None = Form(None)):
        s = services()
        if not s.catalog.get(slug):
            raise HTTPException(404)
        yr = int(year) if year.strip().isdigit() else None
        s.db.execute(
            "UPDATE movies SET title=?, year=?, genre=?, language=?, description=?, cast_info=?, enabled=?,"
            " metadata_source='manual', updated_at=? WHERE slug=?",
            (title.strip() or slug, yr, genre.strip() or "Uncategorized", language.strip() or "Unknown",
             description.strip(), cast_info.strip(), 1 if enabled else 0, time.time(), slug))
        return RedirectResponse(f"/media/{slug}?saved=1", status_code=303)

    @app.post("/media/{slug}/toggle")
    def media_toggle(slug: str):
        services().db.execute("UPDATE movies SET enabled = 1 - enabled, updated_at=? WHERE slug=?", (time.time(), slug))
        return RedirectResponse("/media", status_code=303)

    @app.post("/media/{slug}/poster")
    async def media_poster(slug: str, action: str = Form("upload"), file: UploadFile | None = File(None)):
        s = services()
        movie = s.db.one("SELECT * FROM movies WHERE slug=?", (slug,))
        if not movie:
            raise HTTPException(404)
        if action == "upload":
            if file is None or not file.filename:
                raise HTTPException(400, "No file uploaded")
            ext = Path(file.filename).suffix.lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                raise HTTPException(400, "Poster must be JPG, PNG or WebP")
            data = await file.read(10_000_001)
            if len(data) > 10_000_000:
                raise HTTPException(400, "Poster larger than 10 MB")
            out = s.settings.data_dir / "posters" / "uploads" / f"{slug}{ext}"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            s.db.execute("UPDATE movies SET poster_path=?, poster_source='upload', updated_at=? WHERE slug=?",
                         (str(out.relative_to(s.settings.data_dir)), time.time(), slug))
        elif action in ("regenerate", "auto"):
            if action == "auto":
                s.db.execute("UPDATE movies SET poster_source='placeholder' WHERE slug=?", (slug,))
                movie["poster_source"] = "placeholder"
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(s.scanner.refresh_poster, movie, action == "regenerate")
        return RedirectResponse(f"/media/{slug}?saved=1", status_code=303)

    # ------------------------------------------------------------------ scenarios
    @app.get("/scenarios")
    def scenarios_form(request: Request, saved: int = 0, error: str = ""):
        s = services()
        cfg = s.scenarios.config_dict()
        return page(request, "scenarios.html", fields=_flatten(cfg), overrides=_flatten(s.scenarios.overrides()),
                    saved=saved, error=error, config_hash=s.scenarios.config_hash(),
                    runs=s.db.query("SELECT id, created_at, mode, seed, config_hash, source FROM scenario_runs "
                                    "ORDER BY id DESC LIMIT 10"))

    @app.post("/scenarios")
    async def scenarios_save(request: Request):
        s = services()
        form = await request.form()
        current = s.scenarios.config_dict()
        new: dict = {}
        for path, old in _flatten(current):
            raw = form.get(path)
            if isinstance(old, bool):
                val = raw is not None
            elif raw is None:
                val = old
            elif isinstance(old, int):
                try:
                    val = int(float(str(raw)))
                except ValueError:
                    val = old
            elif isinstance(old, float):
                try:
                    val = float(str(raw))
                except ValueError:
                    val = old
            else:
                val = str(raw)
            _set(new, path, val)
        base = ScenarioCfg.model_validate(s.settings.scenario_file).model_dump()
        try:
            ScenarioCfg.model_validate(new)
            diff = _diff(new, base)
            if diff:
                s.scenarios.save_overrides(diff, source="admin", replace=True)
            else:
                s.scenarios.reset_overrides()
        except ValidationError as exc:
            msg = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            from urllib.parse import quote
            return RedirectResponse(f"/scenarios?error={quote(msg)}", status_code=303)
        return RedirectResponse("/scenarios?saved=1", status_code=303)

    @app.post("/scenarios/reset")
    def scenarios_reset():
        services().scenarios.reset_overrides()
        return RedirectResponse("/scenarios?saved=1", status_code=303)

    # ------------------------------------------------------------------ monitors
    @app.get("/requests")
    def requests_monitor(request: Request, host: str = "", status: str = "", session: str = "", path: str = "",
                         live: int = 0):
        s = services()
        s.events.flush(2)
        where, params = ["1=1"], []
        for col, val in (("host", host), ("session_id", session)):
            if val:
                where.append(f"{col} = ?")
                params.append(val)
        if status.isdigit():
            where.append("status = ?")
            params.append(int(status))
        if path:
            where.append("path LIKE ?")
            params.append(f"%{path}%")
        rows = s.db.query(f"SELECT * FROM request_log WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT 300", params)
        return page(request, "requests.html", rows=rows, f={"host": host, "status": status, "session": session,
                                                            "path": path}, live=live)

    @app.get("/redirects")
    def redirect_monitor(request: Request, session: str = ""):
        s = services()
        s.events.flush(2)
        where, params = "", []
        if session:
            where, params = "WHERE session_id = ?", [session]
        rows = s.db.query(f"SELECT * FROM redirect_log {where} ORDER BY id DESC LIMIT 1500", params)
        chains: dict[str, dict] = {}
        for r in reversed(rows):
            key = f"{r['chain_id']}|{r['session_id']}"
            c = chains.setdefault(key, {"chain_id": r["chain_id"], "session_id": r["session_id"],
                                        "movie": r["movie_slug"], "hops": [], "last": r["ts"]})
            c["hops"].append(r)
            c["last"] = r["ts"]
        ordered = sorted(chains.values(), key=lambda c: c["last"], reverse=True)[:150]
        for c in ordered:
            plan = s.redirects.get(c["chain_id"]) if not c["chain_id"].startswith("short:") else None
            c["final"] = plan["final"] if plan else None
            c["planned_depth"] = len(plan["hops"]) if plan else 1
        return page(request, "redirects.html", chains=ordered, session=session)

    @app.get("/sessions")
    def session_monitor(request: Request):
        s = services()
        s.events.flush(2)
        rows = s.db.query("SELECT * FROM sessions ORDER BY last_seen DESC LIMIT 200")
        return page(request, "sessions.html", rows=rows, mode=s.scenarios.config().mode,
                    seed=s.scenarios.config().seed, now=time.time())

    @app.get("/sessions/{sid}")
    def session_view(request: Request, sid: str):
        s = services()
        s.events.flush(2)
        row = s.db.one("SELECT * FROM sessions WHERE id=?", (sid,))
        if not row:
            raise HTTPException(404)
        seed = s.scenarios.effective_seed(row["seed"])
        movies = s.catalog.all_public_slugs()
        assignments = [s.scenarios.assignment(seed, m) for m in movies]
        reqs = s.db.query("SELECT * FROM request_log WHERE session_id=? ORDER BY id DESC LIMIT 100", (sid,))
        evts = s.db.query("SELECT * FROM event_log WHERE session_id=? ORDER BY id DESC LIMIT 100", (sid,))
        return page(request, "session_detail.html", sess=row, seed=seed, assignments=assignments, reqs=reqs,
                    evts=evts)

    @app.get("/events")
    def events_monitor(request: Request, type: str = "", session: str = ""):
        s = services()
        s.events.flush(2)
        where, params = ["1=1"], []
        if type:
            where.append("type = ?")
            params.append(type)
        if session:
            where.append("session_id = ?")
            params.append(session)
        rows = s.db.query(f"SELECT * FROM event_log WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT 300", params)
        types = [r["type"] for r in s.db.query("SELECT DISTINCT type FROM event_log ORDER BY type")]
        return page(request, "events.html", rows=rows, types=types, f={"type": type, "session": session})

    @app.get("/ground-truth/{slug}")
    def ground_truth_view(request: Request, slug: str, session: str = ""):
        gt = GroundTruth(services())
        try:
            v = gt.visitor(session or None)
        except KeyError:
            raise HTTPException(404, "unknown session") from None
        data = gt.movie(slug, v)
        if data is None:
            raise HTTPException(404)
        return page(request, "ground_truth.html", data=data, pretty=json.dumps(data, indent=2, default=str),
                    slug=slug, session=session)

    return app
