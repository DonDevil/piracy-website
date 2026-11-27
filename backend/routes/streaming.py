"""stream-one/two.test - streaming providers: media endpoint, embeddable player, HLS test mode."""
from __future__ import annotations

from fastapi import Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from ..context import host_of, media_path, render, services, tag, visitor
from ..services.hls import HlsUnavailable
from ..services.media_delivery import media_response
from .common import add_event_route, make_app

CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Expose-Headers": "Content-Length, Content-Range"}


def _movie(slug: str) -> dict:
    movie = services().catalog.get(slug)
    if not movie or not movie["enabled"]:
        raise HTTPException(404, "Video not found.")
    return movie


def build_app():
    app = make_app("stream")
    add_event_route(app)

    @app.get("/")
    def home(request: Request):
        return render(request, "stream/home.html", host=host_of(request))

    @app.get("/embed/{slug}")
    def embed(request: Request, slug: str):
        s = services()
        movie = _movie(slug)
        v = visitor(request)
        tag(request, scenario_id=f"{v.seed}/{slug}/stream/iframe", movie=slug)
        s.events.event("embed_player", host=host_of(request), session_id=v.sid, movie_slug=slug,
                       page=request.headers.get("referer"))
        return render(request, "stream/embed.html", movie=movie,
                      media_url=s.urls.url(host_of(request), f"/media/{slug}"), host=host_of(request))

    @app.api_route("/media/{slug}", methods=["GET", "HEAD"])
    def media(request: Request, slug: str):
        s = services()
        movie = _movie(slug)
        path = media_path(movie)
        if not movie["available"] or not path.is_file():
            tag(request, outcome="media_missing", movie=slug)
            raise HTTPException(404, "Video file unavailable.")
        tag(request, scenario_id=f"media/{slug}", movie=slug)
        resp = media_response(request, path, movie["mime_type"], chunk_size=s.settings.file.downloads.chunk_size,
                              extra_headers=CORS)
        rng = getattr(request.state, "media_range", None)
        sid = request.state.session.sid
        if rng:
            s.events.event("media_range", host=host_of(request), session_id=sid, movie_slug=slug, start=rng[0],
                           end=rng[1], size=rng[2], method=request.method)
        if not rng or rng[0] == 0:
            s.events.event("stream_request", host=host_of(request), session_id=sid, movie_slug=slug,
                           method=request.method, status=resp.status_code)
        return resp

    @app.get("/hls/{slug}/index.m3u8")
    def hls_playlist(request: Request, slug: str):
        s = services()
        movie = _movie(slug)
        tag(request, scenario_id=f"hls/{slug}", movie=slug)
        try:
            playlist = s.hls.ensure(movie)
        except HlsUnavailable as exc:
            tag(request, outcome="hls_unavailable")
            s.events.event("hls_unavailable", host=host_of(request), session_id=request.state.session.sid,
                           movie_slug=slug, reason=str(exc))
            return Response(f"HLS unavailable: {exc}\n", status_code=503, media_type="text/plain",
                            headers={**CORS, "Retry-After": "10"})
        s.events.event("hls_playlist", host=host_of(request), session_id=request.state.session.sid, movie_slug=slug)
        return Response(playlist.read_text(), media_type="application/vnd.apple.mpegurl",
                        headers={**CORS, "Cache-Control": "no-cache"})

    @app.get("/hls/{slug}/{segment}")
    def hls_segment(request: Request, slug: str, segment: str):
        s = services()
        path = s.hls.segment_path(slug, segment)
        if path is None:
            raise HTTPException(404)
        tag(request, scenario_id=f"hls/{slug}/segment", movie=slug)
        return media_response(request, path, "video/mp2t", extra_headers=CORS)

    return app
