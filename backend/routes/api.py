"""Admin-host JSON API: ground truth, logs, sessions, scenario configuration, rescans.

Mounted only on admin.filmhub.test behind HTTP Basic authentication.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import ValidationError

from ..context import services
from ..services.ground_truth import GroundTruth

router = APIRouter(prefix="/api")


def _gt() -> GroundTruth:
    return GroundTruth(services())


def _visitor(session: str | None, seed: int | None):
    try:
        return _gt().visitor(session, seed)
    except KeyError:
        raise HTTPException(404, f"unknown session {session}") from None


def _rows(table: str, *, since_id: int, limit: int, session: str | None, extra: list[tuple[str, object]] = ()):
    where, params = ["id > ?"], [since_id]
    if session:
        where.append("session_id = ?")
        params.append(session)
    for clause, val in extra:
        if val is not None and val != "":
            where.append(clause)
            params.append(val)
    rows = services().db.query(
        f"SELECT * FROM {table} WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?", [*params, limit])
    for r in rows:
        if "detail" in r and r["detail"]:
            r["detail"] = json.loads(r["detail"])
    return rows


@router.get("/stats")
def stats():
    s = services()
    db = s.db
    q = db.scalar
    return {
        "movies_total": q("SELECT COUNT(*) FROM movies"),
        "movies_available": q("SELECT COUNT(*) FROM movies WHERE available=1"),
        "movies_missing": q("SELECT COUNT(*) FROM movies WHERE available=0"),
        "movies_disabled": q("SELECT COUNT(*) FROM movies WHERE enabled=0"),
        "requests_total": q("SELECT COUNT(*) FROM request_log"),
        "redirects_total": q("SELECT COUNT(*) FROM request_log WHERE status BETWEEN 300 AND 399")
                           + q("SELECT COUNT(*) FROM redirect_log WHERE status = 200"),
        "advertisement_requests": q("SELECT COUNT(*) FROM request_log WHERE host LIKE 'ads-%'"),
        "download_requests": q("SELECT COUNT(*) FROM request_log WHERE host LIKE 'mirror-%'"),
        "streaming_requests": q("SELECT COUNT(*) FROM request_log WHERE host LIKE 'stream-%'"),
        "http_errors": q("SELECT COUNT(*) FROM request_log WHERE status >= 400 OR outcome = 'aborted'"),
        "sessions": q("SELECT COUNT(*) FROM sessions"),
        "events": q("SELECT COUNT(*) FROM event_log"),
        "log_queue_dropped": s.events.dropped,
        "scan_running": s.scanner.running,
        "mode": s.scenarios.config().mode, "seed": s.scenarios.config().seed,
    }


# ------------------------------------------------------------------ ground truth
@router.get("/ground-truth")
def ground_truth_summary():
    return _gt().summary()


@router.get("/ground-truth/index")
def ground_truth_index(session: str | None = None, seed: int | None = None):
    v = _visitor(session, seed)
    return {"visitor": v.__dict__, **_gt().behaviour_index(v)}


@router.get("/ground-truth/movies/{slug}")
def ground_truth_movie(slug: str, session: str | None = None, seed: int | None = None):
    data = _gt().movie(slug, _visitor(session, seed))
    if data is None:
        raise HTTPException(404, "unknown movie")
    return data


@router.get("/ground-truth/export")
def ground_truth_export(session: str | None = None, seed: int | None = None):
    gt = _gt()
    v = _visitor(session, seed)
    summary = gt.summary()
    summary.pop("movies")
    return {**summary, "visitor": v.__dict__,
            "movies": [gt.movie(r["slug"], v) for r in services().db.query("SELECT slug FROM movies ORDER BY slug")]}


@router.get("/ground-truth/chains/{chain_id}")
def ground_truth_chain(chain_id: str):
    plan = services().redirects.get(chain_id)
    if not plan:
        raise HTTPException(404, "unknown chain")
    observed = services().db.query("SELECT * FROM redirect_log WHERE chain_id=? ORDER BY id", (chain_id,))
    return {**_gt().chain(plan), "observed_hops": observed}


# ------------------------------------------------------------------ logs
@router.post("/logs/flush")
def flush_logs():
    return {"flushed": services().events.flush(10)}


@router.post("/logs/prune")
def prune_logs():
    """Apply retention limits now (normally runs every prune_interval_minutes)."""
    return {"removed": services().events.prune()}


@router.get("/requests")
def requests_log(since_id: int = 0, limit: int = Query(200, le=5000), session: str | None = None,
                 host: str | None = None, status: int | None = None):
    return _rows("request_log", since_id=since_id, limit=limit, session=session,
                 extra=[("host = ?", host), ("status = ?", status)])


@router.get("/events")
def events_log(since_id: int = 0, limit: int = Query(200, le=5000), session: str | None = None,
               type: str | None = None, movie: str | None = None):
    return _rows("event_log", since_id=since_id, limit=limit, session=session,
                 extra=[("type = ?", type), ("movie_slug = ?", movie)])


@router.get("/redirects")
def redirects_log(since_id: int = 0, limit: int = Query(500, le=5000), session: str | None = None,
                  chain: str | None = None):
    return _rows("redirect_log", since_id=since_id, limit=limit, session=session, extra=[("chain_id = ?", chain)])


@router.get("/sessions")
def sessions(limit: int = Query(100, le=5000)):
    return services().db.query("SELECT * FROM sessions ORDER BY last_seen DESC LIMIT ?", (limit,))


@router.get("/sessions/{sid}")
def session_detail(sid: str):
    s = services()
    row = s.db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    if not row:
        raise HTTPException(404, "unknown session")
    v = _visitor(sid, None)
    return {"session": row, "effective_seed": v.seed, "mode": v.mode,
            "assignments": {slug: s.scenarios.assignment(v.seed, slug) for slug in s.catalog.all_public_slugs()}}


# ------------------------------------------------------------------ control
@router.get("/scenarios")
def get_scenarios():
    s = services()
    return {"effective": s.scenarios.config_dict(), "overrides": s.scenarios.overrides(),
            "file_defaults": s.settings.scenario_file, "config_hash": s.scenarios.config_hash()}


@router.put("/scenarios")
def put_scenarios(override: dict = Body(...)):
    try:
        cfg = services().scenarios.save_overrides(override, source="api")
    except ValidationError as exc:
        raise HTTPException(422, json.loads(exc.json())) from None
    return {"effective": cfg.model_dump(), "config_hash": services().scenarios.config_hash()}


@router.delete("/scenarios")
def reset_scenarios():
    services().scenarios.reset_overrides()
    return {"effective": services().scenarios.config_dict()}


@router.post("/rescan")
def rescan(wait: bool = False, posters: bool = True):
    s = services()
    if wait:
        try:
            return s.scanner.scan(generate_posters=posters).as_dict()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None
    return {"started": s.scanner.scan_in_background()}


@router.get("/movies")
def movies():
    return services().db.query("SELECT * FROM movies ORDER BY slug")
