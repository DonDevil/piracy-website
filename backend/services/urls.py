"""Absolute URL construction for the simulated hosts."""
from __future__ import annotations

from urllib.parse import quote, urlencode

from ..config import Settings


class UrlBuilder:
    def __init__(self, settings: Settings):
        self.scheme = settings.public_scheme
        port = settings.public_port
        self.port_suffix = "" if (self.scheme, port) in (("http", 80), ("https", 443)) else f":{port}"
        self.hosts = settings.file.hosts

    def origin(self, host: str) -> str:
        return f"{self.scheme}://{host}{self.port_suffix}"

    def url(self, host: str, path: str = "/", **query) -> str:
        q = {k: v for k, v in query.items() if v is not None}
        return self.origin(host) + path + (("?" + urlencode(q)) if q else "")

    # Convenience shortcuts
    def main(self, path: str = "/", **q) -> str:
        return self.url(self.hosts.main, path, **q)

    def catalog(self, path: str = "/", **q) -> str:
        return self.url(self.hosts.catalog, path, **q)

    def poster(self, slug: str) -> str:
        return self.main(f"/poster/{slug}")

    def movie(self, slug: str) -> str:
        return self.main(f"/movie/{slug}")

    def file_path(self, slug: str, filename: str) -> str:
        return f"/files/{slug}/{quote(filename)}"
