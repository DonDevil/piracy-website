"""filmhub.test - the main movie website."""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone

from fastapi import Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException

from ..context import render, render_text, services, tag, visitor
from ..services.media_delivery import media_response
from ..services.metadata_extractor import placeholder_svg
from ..services.scenario_engine import rng
from .common import add_event_route, error_page, make_app, slow_html


def _base(request: Request, page_key: str, ads: bool = True, **extra) -> dict:
    svc = services()
    v = visitor(request)
    cfg = svc.scenarios.config()
    return {"v": v, "page_key": page_key, "ads": svc.site.page_ads(v, page_key) if ads else {},
            "tracking": svc.site.tracking(v, page_key), "facets": svc.catalog.facets(),
            "js_enabled": cfg.javascript.enabled, "delayed_ms": cfg.javascript.delayed_render_ms,
            "site": svc.settings.file.site, **extra}


def card_json(m: dict) -> dict:
    return {"slug": m["slug"], "title": m["title"], "year": m["year"], "quality": m["quality"],
            "runtime": m["runtime"], "poster": m["poster_url"], "url": m["url"], "genre": m["genre"]}


def build_app():
    app = make_app("site")
    add_event_route(app)
    svc = services()
    site = svc.settings.file.site

    @app.get("/")
    def home(request: Request, page: int = Query(1, ge=1, le=10000)):
        cat = services().catalog
        n = site.home_section_size
        ctx = _base(request, "home")
        js = ctx["js_enabled"]
        all_movies = cat.list(sort="title", page=page, size=site.page_size)
        if page > all_movies.pages and all_movies.total:
            raise HTTPException(404)
        return render(request, "site/home.html", conditional=True, **ctx,
                      featured=cat.featured(5), recent=cat.list(sort="added", size=n).items,
                      latest=cat.list(sort="year", size=n).items,
                      popular=None if js else cat.list(sort="popular", size=n).items,
                      all_movies=all_movies)

    @app.get("/movie/{slug}")
    def movie_detail(request: Request, slug: str):
        s = services()
        movie = s.catalog.get(slug)
        if not movie:
            raise HTTPException(404, "This movie does not exist.")
        tag(request, movie=slug)
        if not movie["enabled"]:
            tag(request, scenario_id=f"{slug}/disabled", outcome="gone")
            return error_page(request, 410, "This title has been removed following a copyright complaint.")
        ctx = _base(request, f"movie:{slug}", ads=False)  # the movie plan provides the ads
        plan = s.site.movie_page(ctx["v"], movie)
        ctx["ads"] = plan["ads"]
        ctx["tracking"] = plan["tracking"]
        flags = plan["page_flags"]
        tag(request, scenario_id=f"{ctx['v'].seed}/{slug}/page")
        s.events.movie_view(slug)
        if flags["slow_delay_ms"]:
            time.sleep(flags["slow_delay_ms"] / 1000)  # delayed headers
        if flags["slow_body"]:
            html = render_text("site/movie.html", request, movie=movie, plan=plan, **ctx)
            return slow_html(html, s.scenarios.config().failures.slow_body_chunk_delay_ms)
        return render(request, "site/movie.html", conditional=True, movie=movie, plan=plan,
                      last_modified=movie["updated_at"], **ctx)

    @app.get("/watch/{slug}")
    def watch(request: Request, slug: str):
        s = services()
        movie = s.catalog.get(slug)
        if not movie or not movie["enabled"]:
            raise HTTPException(404 if not movie else 410)
        ctx = _base(request, f"watch:{slug}")
        a = s.scenarios.assignment(ctx["v"].seed, slug)
        stream = s.site.stream_plan(ctx["v"], movie, a)
        tag(request, scenario_id=stream["scenario_id"], movie=slug)
        s.events.event("stream_page", host=s.settings.file.hosts.main, session_id=ctx["v"].sid, movie_slug=slug,
                       scenario_id=stream["scenario_id"], player=stream["player"], fallback=stream["fallback"])
        return render(request, "site/watch.html", movie=movie, stream=stream, **ctx)

    @app.get("/search")
    def search(request: Request, q: str = Query("", max_length=100), page: int = Query(1, ge=1, le=10000)):
        s = services()
        ctx = _base(request, "search")
        limit = s.scenarios.config().failures.search_rate_limit_per_minute
        minute = int(time.time() // 60)
        count, _ = s.db.incr(f"search:{ctx['v'].sid}:{minute}")
        if s.scenarios.config().failures.enabled and count > limit:
            retry = 60 - int(time.time() % 60)
            tag(request, scenario_id="search/rate_limited", outcome="rate_limited")
            return error_page(request, 429, f"You are searching too fast. Try again in {retry} seconds.",
                              headers={"Retry-After": str(retry)})
        results = s.catalog.list(q=q.strip(), sort="title", page=page, size=site.page_size) if q.strip() else None
        return render(request, "site/search.html", q=q, results=results, **ctx)

    @app.get("/browse")
    def browse(request: Request):
        """Infinite scrolling list - content is loaded only by JavaScript."""
        return render(request, "site/browse.html", **_base(request, "browse"))

    @app.get("/latest")
    def latest(request: Request):
        """AJAX pagination - server returns an empty shell, pages are fetched from /api/movies."""
        return render(request, "site/latest.html", **_base(request, "latest"))

    @app.get("/genres")
    def genres(request: Request):
        return render(request, "site/genres.html", **_base(request, "genres"))

    @app.get("/top-rated")
    def top_rated(request: Request):
        s = services()
        ctx = _base(request, "top-rated")
        fc = s.scenarios.config().failures
        if fc.enabled and s.scenarios.session_flag(ctx["v"].seed, "top-rated", fc.server_error_probability):
            tag(request, scenario_id=f"{ctx['v'].seed}/top-rated/server_error", outcome="server_error")
            return error_page(request, 500, "Database connection lost. Please try again later.")
        movies = s.catalog.list(sort="popular", size=site.page_size)
        return render(request, "site/listing.html", heading="Top Rated", movies=movies, base_url="/top-rated", **ctx)

    @app.get("/premium")
    def premium(request: Request):
        tag(request, outcome="forbidden")
        return error_page(request, 403, "Premium members only. Log in to access 4K downloads.")

    @app.get("/random")
    def random_movie(request: Request):
        s = services()
        v = visitor(request)
        slugs = s.catalog.all_public_slugs()
        if not slugs:
            raise HTTPException(404)
        n, _ = s.db.incr(f"random:{v.sid}")
        return RedirectResponse(s.urls.movie(rng(v.seed, v.sid, n, "random").choice(slugs)), status_code=302)

    # Legacy URL patterns -> various redirect status codes
    @app.get("/film/{slug}")
    def legacy_film(slug: str):
        _legacy_enabled()
        return RedirectResponse(f"/movie/{slug}", status_code=301)

    @app.get("/movies/{slug}")
    def legacy_movies(slug: str):
        _legacy_enabled()
        return RedirectResponse(f"/movie/{slug}", status_code=308)

    @app.get("/go/{slug}")
    def go(slug: str):
        _legacy_enabled()
        return RedirectResponse(f"/movie/{slug}", status_code=302)

    @app.get("/genre/{genre}")
    def genre_redirect(genre: str):
        return RedirectResponse(services().urls.catalog(f"/genre/{genre}"), status_code=301)

    @app.get("/year/{year}")
    def year_redirect(year: int):
        return RedirectResponse(services().urls.catalog(f"/year/{year}"), status_code=302)

    @app.get("/request-movie")
    def request_form(request: Request, sent: int = 0):
        return render(request, "site/page.html", page="request", sent=sent, **_base(request, "request"))

    @app.post("/request-movie")
    async def request_submit(request: Request):
        await request.body()
        return RedirectResponse("/request-movie?sent=1", status_code=303)  # Post/Redirect/Get

    @app.get("/{page}.html")
    def static_page(request: Request, page: str):
        if page not in ("dmca", "faq", "contact", "privacy"):
            raise HTTPException(404)
        return render(request, "site/page.html", page=page, sent=0, **_base(request, page))

    # ------------------------------------------------------------------ JSON for AJAX features
    @app.get("/api/movies")
    def api_movies(request: Request, page: int = Query(1, ge=1, le=10000), size: int = Query(24, ge=1, le=60),
                   sort: str = "added", q: str | None = None, genre: str | None = None, year: int | None = None):
        p = services().catalog.list(q=q, genre=genre, year=year, sort=sort, page=page, size=size)
        return JSONResponse({"page": p.page, "pages": p.pages, "total": p.total,
                             "items": [card_json(m) for m in p.items]},
                            headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------ posters / crawl helpers
    @app.get("/poster/{slug}")
    def poster(request: Request, slug: str):
        s = services()
        row = s.db.one("SELECT slug, title, year, poster_path, poster_source, updated_at FROM movies WHERE slug=?",
                       (slug,))
        if not row:
            raise HTTPException(404)
        path = None
        if row["poster_path"]:
            if row["poster_path"].startswith("media:"):
                path = s.settings.media_root / row["poster_path"][6:]
            else:
                path = s.settings.data_dir / row["poster_path"]
        if path and path.is_file():
            mime = {".png": "image/png", ".webp": "image/webp"}.get(path.suffix.lower(), "image/jpeg")
            return media_response(request, path, mime)
        svg = placeholder_svg(row["title"], row["year"])
        etag = '"ph-' + hashlib.md5(svg.encode()).hexdigest()[:16] + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        return Response(svg, media_type="image/svg+xml", headers={"ETag": etag, "Cache-Control": "public, max-age=600"})

    @app.get("/robots.txt")
    def robots():
        return PlainTextResponse("User-agent: *\nDisallow: /premium\nDisallow: /api/\n"
                                 f"Sitemap: {services().urls.main('/sitemap.xml')}\n")

    @app.get("/sitemap.xml")
    def sitemap():
        s = services()
        rows = s.db.query("SELECT slug, updated_at FROM movies WHERE enabled=1 AND available=1 ORDER BY slug")
        urls = [(s.urls.main("/"), None), (s.urls.catalog("/"), None), (s.urls.main("/genres"), None)]
        urls += [(s.urls.movie(r["slug"]), r["updated_at"]) for r in rows]
        body = ['<?xml version="1.0" encoding="UTF-8"?>',
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for u, ts in urls:
            lm = f"<lastmod>{datetime.fromtimestamp(ts, timezone.utc).date().isoformat()}</lastmod>" if ts else ""
            body.append(f"<url><loc>{u}</loc>{lm}</url>")
        body.append("</urlset>")
        return Response("\n".join(body), media_type="application/xml")

    @app.get("/favicon.ico")
    def favicon():
        return RedirectResponse("/static/images/favicon.svg", status_code=301)

    return app


def _legacy_enabled():
    if not services().scenarios.config().failures.legacy_redirects:
        raise HTTPException(404)


def build_alias_app():
    """www.filmhub.test -> filmhub.test (Caddy normally does this; kept for direct uvicorn runs)."""
    app = make_app("site")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"])
    def to_main(request: Request, path: str):
        target = services().urls.main("/" + path)
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(target, status_code=301)

    return app
