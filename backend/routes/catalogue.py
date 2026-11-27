"""catalog.filmhub.test - full catalogue with filters, sorting and server-side pagination."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import Query, Request
from starlette.exceptions import HTTPException

from ..context import render, services
from ..services.catalog import QUALITY_SQL, SORTS
from .common import add_event_route, make_app
from .website import _base

SORT_LABELS = {"added": "Recently added", "title": "Title A-Z", "year": "Release year", "popular": "Most viewed",
               "runtime": "Longest", "size": "Largest file"}


def build_app():
    app = make_app("site")
    add_event_route(app)

    def listing(request: Request, *, base_path: str, heading: str, q=None, genre=None, year=None, language=None,
                quality=None, sort="added", page=1):
        s = services()
        if sort not in SORTS:
            sort = "added"
        if quality and quality not in QUALITY_SQL:
            raise HTTPException(404)
        result = s.catalog.list(q=q, genre=genre, year=year, language=language, quality=quality, sort=sort,
                                page=page, size=s.settings.file.site.page_size)
        if page > result.pages:
            raise HTTPException(404, "This page does not exist.")
        params = {k: v for k, v in {"q": q, "sort": sort if sort != "added" else None}.items() if v}
        if base_path == "/":
            params.update({k: v for k, v in {"genre": genre, "year": year, "language": language,
                                             "quality": quality}.items() if v})

        def page_url(n: int) -> str:
            p = dict(params)
            if n > 1:
                p["page"] = n
            return base_path + (("?" + urlencode(p)) if p else "")
        ctx = _base(request, f"catalog:{base_path}")
        return render(request, "catalog/index.html", conditional=True, heading=heading, result=result,
                      page_url=page_url, sort=sort, sort_labels=SORT_LABELS, q=q or "", sel_genre=genre,
                      sel_year=year, sel_language=language, sel_quality=quality, base_path=base_path, **ctx)

    @app.get("/")
    def index(request: Request, q: str | None = Query(None, max_length=100), genre: str | None = None,
              year: int | None = None, language: str | None = None, quality: str | None = None,
              sort: str = "added", page: int = Query(1, ge=1, le=10000)):
        return listing(request, base_path="/", heading="All Movies", q=q, genre=genre, year=year,
                       language=language, quality=quality, sort=sort, page=page)

    @app.get("/genre/{genre}")
    def by_genre(request: Request, genre: str, sort: str = "added", page: int = Query(1, ge=1, le=10000)):
        return listing(request, base_path=f"/genre/{genre}", heading=f"{genre} Movies", genre=genre, sort=sort,
                       page=page)

    @app.get("/year/{year}")
    def by_year(request: Request, year: int, sort: str = "added", page: int = Query(1, ge=1, le=10000)):
        return listing(request, base_path=f"/year/{year}", heading=f"Movies from {year}", year=year, sort=sort,
                       page=page)

    @app.get("/language/{language}")
    def by_language(request: Request, language: str, sort: str = "added", page: int = Query(1, ge=1, le=10000)):
        return listing(request, base_path=f"/language/{language}", heading=f"{language} Movies",
                       language=language, sort=sort, page=page)

    @app.get("/quality/{quality}")
    def by_quality(request: Request, quality: str, sort: str = "added", page: int = Query(1, ge=1, le=10000)):
        return listing(request, base_path=f"/quality/{quality}", heading=f"{quality} Movies", quality=quality,
                       sort=sort, page=page)

    return app
