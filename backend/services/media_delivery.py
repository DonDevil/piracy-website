"""Efficient file delivery with HEAD, Range (206), If-Range, ETag / Last-Modified (304).

Files are streamed in fixed-size chunks read in a worker thread, so memory use is independent of
file size and the event loop is never blocked on disk I/O.
"""
from __future__ import annotations

import os
import re
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import anyio
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def etag_for(st: os.stat_result) -> str:
    return f'"{st.st_size:x}-{st.st_mtime_ns:x}"'


def parse_range(header: str, size: int) -> tuple[int, int] | None | str:
    """Return (start, end) inclusive, None when the header should be ignored, or 'invalid' (416)."""
    m = RANGE_RE.match(header.strip().replace(" ", ""))
    if not m:
        # Multi-range or malformed: serve the full entity (allowed by RFC 9110).
        return None
    a, b = m.groups()
    if a == "" and b == "":
        return "invalid"
    if a == "":
        length = int(b)
        if length == 0:
            return "invalid"
        return max(0, size - length), size - 1
    start = int(a)
    end = int(b) if b else size - 1
    if start >= size or end < start:
        return "invalid"
    return start, min(end, size - 1)


def not_modified(request: Request, etag: str, mtime: float) -> bool:
    inm = request.headers.get("if-none-match")
    if inm:
        tags = [t.strip() for t in inm.split(",")]
        return "*" in tags or etag in tags or f"W/{etag}" in tags
    ims = request.headers.get("if-modified-since")
    if ims:
        try:
            return int(mtime) <= int(parsedate_to_datetime(ims).timestamp())
        except (TypeError, ValueError):
            return False
    return False


async def _file_chunks(path: Path, start: int, length: int, chunk: int):
    fh = await anyio.to_thread.run_sync(open, path, "rb")
    try:
        await anyio.to_thread.run_sync(fh.seek, start)
        remaining = length
        while remaining > 0:
            data = await anyio.to_thread.run_sync(fh.read, min(chunk, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data
    finally:
        await anyio.to_thread.run_sync(fh.close)


def media_response(request: Request, path: Path, mime: str, *, download_name: str | None = None,
                   chunk_size: int = 262144, extra_headers: dict | None = None) -> Response:
    st = path.stat()
    size = st.st_size
    etag = etag_for(st)
    headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Last-Modified": formatdate(st.st_mtime, usegmt=True),
        "Cache-Control": "private, max-age=3600",
    }
    if download_name:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"
    else:
        headers["Content-Disposition"] = "inline"
    headers.update(extra_headers or {})

    if not_modified(request, etag, st.st_mtime):
        return Response(status_code=304, headers=headers)

    status, start, end = 200, 0, size - 1
    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if range_header and (not if_range or if_range == etag or if_range == headers["Last-Modified"]):
        rng = parse_range(range_header, size)
        if rng == "invalid":
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        if rng is not None:
            start, end = rng
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    length = end - start + 1 if size else 0
    headers["Content-Length"] = str(length)
    request.state.media_range = (start, end, size) if status == 206 else None
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers, media_type=mime)
    return StreamingResponse(_file_chunks(path, start, length, chunk_size), status_code=status,
                             headers=headers, media_type=mime)
