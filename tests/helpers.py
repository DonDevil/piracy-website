"""HTTP helper that talks to the local server while presenting the original Host header,
keeps cookies per hostname, and can follow HTTP, meta-refresh and JavaScript redirects."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx

META_RE = re.compile(r'http-equiv="refresh"\s+content="\d+;url=([^"]+)"', re.I)
JS_RE = re.compile(r'window\.location\.(?:replace\(|href\s*=\s*)("(?:[^"\\]|\\.)*")')


@dataclass
class Hop:
    url: str
    status: int | None
    mechanism: str          # http | meta | js | final | unresolvable
    location: str | None = None


@dataclass
class FollowResult:
    hops: list[Hop] = field(default_factory=list)
    final_url: str = ""
    response: httpx.Response | None = None


class SiteClient:
    def __init__(self, port: int, admin_auth: tuple[str, str]):
        self.port = port
        self.admin_auth = admin_auth
        self.jar: dict[str, dict[str, str]] = {}
        self.http = httpx.Client(timeout=60)

    # ------------------------------------------------------------------ core
    def request(self, method: str, url: str, *, headers: dict | None = None, cookies: bool = True,
                **kw) -> httpx.Response:
        u = urlparse(url)
        host = u.hostname
        local = f"http://127.0.0.1:{self.port}{u.path or '/'}" + (f"?{u.query}" if u.query else "")
        h = {"Host": host, "User-Agent": "filmhub-tests/1.0", **(headers or {})}
        if cookies and self.jar.get(host):
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.jar[host].items())
        r = self.http.request(method, local, headers=h, follow_redirects=False, **kw)
        self.http.cookies.clear()  # cookies are managed per hostname in self.jar, never by httpx
        for sc in r.headers.get_list("set-cookie"):
            name, _, rest = sc.partition("=")
            self.jar.setdefault(host, {})[name.strip()] = rest.split(";")[0]
        return r

    def get(self, url: str, **kw) -> httpx.Response:
        return self.request("GET", url, **kw)

    def url(self, host: str, path: str = "/") -> str:
        return f"http://{host}{'' if self.port == 80 else f':{self.port}'}{path}"

    def sid(self, host: str) -> str | None:
        return self.jar.get(host, {}).get("fhsid")

    # ------------------------------------------------------------------ admin
    def admin_get(self, path: str, **kw) -> httpx.Response:
        return self.http.get(f"http://127.0.0.1:{self.port}{path}", headers={"Host": "admin.filmhub.test"},
                             auth=self.admin_auth, timeout=120, **kw)

    def admin(self, method: str, path: str, **kw) -> httpx.Response:
        return self.http.request(method, f"http://127.0.0.1:{self.port}{path}",
                                 headers={"Host": "admin.filmhub.test"}, auth=self.admin_auth, timeout=120, **kw)

    def flush(self) -> None:
        self.admin("POST", "/api/logs/flush")

    def truth(self, slug: str, session: str | None = None) -> dict:
        params = {"session": session} if session else {}
        r = self.admin_get(f"/api/ground-truth/movies/{slug}", params=params)
        r.raise_for_status()
        return r.json()

    # ------------------------------------------------------------------ redirects
    def follow(self, url: str, max_hops: int = 20, method: str = "GET", headers: dict | None = None,
               **kw) -> FollowResult:
        """Follow a redirect chain. A Range header is always sent so a media file at the end of the
        chain answers with a small 206 instead of streaming the whole movie."""
        res = FollowResult()
        hdrs = {"Range": "bytes=0-1023", **(headers or {})}
        current = url
        for _ in range(max_hops):
            host = urlparse(current).hostname or ""
            if not host.endswith(".test"):
                res.hops.append(Hop(current, None, "unresolvable"))
                res.final_url = current
                return res
            r = self.request(method, current, headers=hdrs, **kw)
            method, kw = "GET", {}
            if r.status_code in (301, 302, 303, 307, 308):
                nxt = urljoin(current, r.headers["location"])
                res.hops.append(Hop(current, r.status_code, "http", nxt))
                current = nxt
                continue
            body = r.text if "text/html" in r.headers.get("content-type", "") else ""
            m = META_RE.search(body)
            if m:
                nxt = html.unescape(m.group(1))
                res.hops.append(Hop(current, r.status_code, "meta", nxt))
                current = nxt
                continue
            m = JS_RE.search(body)
            if m and "redirect-page" in body:
                import json
                nxt = json.loads(m.group(1))
                res.hops.append(Hop(current, r.status_code, "js", nxt))
                current = nxt
                continue
            res.hops.append(Hop(current, r.status_code, "final"))
            res.final_url = current
            res.response = r
            return res
        raise AssertionError(f"too many redirects starting at {url}")
