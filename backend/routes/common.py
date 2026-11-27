"""Helpers shared by the public host applications."""
from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI, Request
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response, StreamingResponse

from ..context import SimulatedAbort, host_of, render, services

CLIENT_EVENTS = {
    "popup_attempt", "popup_blocked", "popup_opened", "countdown_complete", "download_click", "mirror_click",
    "video_play", "video_error", "video_seek", "fake_download_click", "overlay_click", "ajax_page",
    "infinite_scroll", "delayed_render", "link_generated", "popup_closed", "redirect_js",
}

ERROR_TITLES = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Page Not Found", 405: "Method Not Allowed",
                410: "Gone", 429: "Too Many Requests", 500: "Internal Server Error", 503: "Service Unavailable"}


def make_app(kind: str) -> FastAPI:
    """A FastAPI sub-app without docs/openapi, with themed error pages."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return error_page(request, exc.status_code, exc.detail if isinstance(exc.detail, str) else None, kind,
                          headers=getattr(exc, "headers", None))

    return app


def error_page(request: Request, status: int, message: str | None = None, kind: str = "site",
               headers: dict | None = None) -> Response:
    title = ERROR_TITLES.get(status, "Error")
    if message in (None, "", title, "Not Found"):
        message = None
    return render(request, "common/error.html", status=status, headers=headers, status_code=status,
                  title=title, message=message, kind=kind, host=host_of(request))


def add_event_route(app: FastAPI) -> None:
    @app.post("/api/event", include_in_schema=False)
    async def client_event(request: Request):
        """Beacon endpoint used by page scripts (navigator.sendBeacon, text/plain JSON)."""
        svc = services()
        raw = await request.body()
        try:
            data = json.loads(raw[:8192] or b"{}")
        except ValueError:
            return Response(status_code=400)
        etype = str(data.pop("type", ""))
        if etype not in CLIENT_EVENTS:
            return Response(status_code=400)
        sess = request.state.session
        svc.events.event(etype, host=host_of(request), session_id=sess.sid if sess else None,
                         movie_slug=str(data.pop("movie", "") or "") or None, source="client",
                         page=request.headers.get("referer"), **{k: v for k, v in list(data.items())[:20]})
        return Response(status_code=204)


def slow_html(html: str, chunk_delay_ms: int, status: int = 200, headers: dict | None = None) -> Response:
    """Send an HTML page in small chunks with pauses (slow response body)."""
    data = html.encode()
    step = max(1024, len(data) // 8)

    async def gen():
        for i in range(0, len(data), step):
            yield data[i:i + step]
            await asyncio.sleep(chunk_delay_ms / 1000)
    return StreamingResponse(gen(), status_code=status, headers=headers, media_type="text/html; charset=utf-8")


class AbortedResponse(Response):
    """Promises a large body, sends part of it, then drops the connection (incomplete response)."""

    def __init__(self, content_type: str = "application/octet-stream", promised: int = 50_000_000):
        super().__init__(status_code=200, media_type=content_type)
        self.promised = promised

    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", self.media_type.encode()),
                                (b"content-length", str(self.promised).encode())]})
        await send({"type": "http.response.body", "body": b"\0" * 65536, "more_body": True})
        await asyncio.sleep(0.2)
        raise SimulatedAbort()
