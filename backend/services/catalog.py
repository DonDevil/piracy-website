"""Read-side queries over the movie collection used by the public sites."""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from ..database import Database
from .metadata_extractor import quality_label
from .urls import UrlBuilder

PUBLIC = "enabled=1 AND available=1"
SORTS = {
    "added": "added_at DESC, slug",
    "title": "title COLLATE NOCASE ASC, slug",
    "year": "COALESCE(year, 0) DESC, title COLLATE NOCASE",
    "popular": "views DESC, slug",
    "runtime": "COALESCE(duration_s, 0) DESC, slug",
    "size": "size_bytes DESC, slug",
    "id": "slug ASC",
}
_EH = "MAX(height, CAST(COALESCE(width, 0) * 9 / 16 AS INTEGER))"  # effective height, see quality_label()
QUALITY_SQL = {
    "4K": f"{_EH} >= 2000", "1080p": f"{_EH} >= 1000 AND {_EH} < 2000", "720p": f"{_EH} >= 700 AND {_EH} < 1000",
    "480p": f"{_EH} >= 470 AND {_EH} < 700", "SD": f"height IS NOT NULL AND {_EH} < 470",
}


def human_size(n: int | None) -> str:
    if not n:
        return "Unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return str(n)


def human_runtime(seconds: float | None) -> str:
    if not seconds:
        return "Unknown"
    m = int(round(seconds / 60))
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m} min"


@dataclass
class Page:
    items: list[dict]
    total: int
    page: int
    size: int

    @property
    def pages(self) -> int:
        return max(1, math.ceil(self.total / self.size))


class Catalog:
    def __init__(self, db: Database, urls: UrlBuilder):
        self.db = db
        self.urls = urls

    def enrich(self, m: dict) -> dict:
        m = dict(m)
        m["quality"] = quality_label(m.get("height"), m.get("width"))
        m["runtime"] = human_runtime(m.get("duration_s"))
        m["size_human"] = human_size(m.get("size_bytes"))
        m["resolution"] = f"{m['width']}x{m['height']}" if m.get("width") and m.get("height") else "Unknown"
        m["display_year"] = m.get("year") or "Unknown"
        m["poster_url"] = self.urls.poster(m["slug"])
        m["url"] = self.urls.movie(m["slug"])
        m["genres"] = [g.strip() for g in (m.get("genre") or "").split(",") if g.strip()]
        return m

    def get(self, slug: str) -> dict | None:
        row = self.db.one("SELECT * FROM movies WHERE slug=?", (slug,))
        return self.enrich(row) if row else None

    def list(self, *, q: str | None = None, genre: str | None = None, year: int | None = None,
             language: str | None = None, quality: str | None = None, sort: str = "added",
             page: int = 1, size: int = 24) -> Page:
        where, params = [PUBLIC], []
        if q:
            where.append("(title LIKE ? OR filename LIKE ? OR cast_info LIKE ?)")
            params += [f"%{q}%"] * 3
        if genre:
            where.append("(',' || REPLACE(genre, ', ', ',') || ',') LIKE ?")
            params.append(f"%,{genre},%")
        if year:
            where.append("year = ?")
            params.append(year)
        if language:
            where.append("language LIKE ?")
            params.append(f"%{language}%")
        if quality in QUALITY_SQL:
            where.append(QUALITY_SQL[quality])
        clause = " AND ".join(where)
        total = self.db.scalar(f"SELECT COUNT(*) FROM movies WHERE {clause}", params)
        page = max(1, page)
        rows = self.db.query(
            f"SELECT * FROM movies WHERE {clause} ORDER BY {SORTS.get(sort, SORTS['added'])} LIMIT ? OFFSET ?",
            [*params, size, (page - 1) * size])
        return Page([self.enrich(r) for r in rows], total, page, size)

    def featured(self, n: int = 5) -> list[dict]:
        rows = self.db.query(f"SELECT * FROM movies WHERE {PUBLIC} AND {_EH} >= 700 ORDER BY slug")
        rows = sorted(rows, key=lambda r: hashlib.md5(r["slug"].encode()).hexdigest())[:n]
        return [self.enrich(r) for r in rows]

    def related(self, movie: dict, n: int) -> list[dict]:
        rows = self.db.query(f"SELECT * FROM movies WHERE {PUBLIC} AND slug != ?", (movie["slug"],))

        def score(r):
            s = 0
            if r["genre"] == movie["genre"] and movie["genre"] != "Uncategorized":
                s += 3
            if r["language"] == movie["language"] and movie["language"] != "Unknown":
                s += 2
            if r["year"] and movie.get("year") and abs(r["year"] - movie["year"]) <= 2:
                s += 1
            tie = hashlib.md5(f"{movie['slug']}:{r['slug']}".encode()).hexdigest()
            return (-s, tie)
        return [self.enrich(r) for r in sorted(rows, key=score)[:n]]

    def facets(self) -> dict:
        rows = self.db.query(f"SELECT genre, year, language, width, height FROM movies WHERE {PUBLIC}")
        genres, years, langs, quals = {}, {}, {}, {}
        for r in rows:
            for g in (r["genre"] or "").split(","):
                g = g.strip()
                if g:
                    genres[g] = genres.get(g, 0) + 1
            if r["year"]:
                years[r["year"]] = years.get(r["year"], 0) + 1
            for l in (r["language"] or "").split(","):
                l = l.strip()
                if l and l != "Unknown":
                    langs[l] = langs.get(l, 0) + 1
            q = quality_label(r["height"], r["width"])
            quals[q] = quals.get(q, 0) + 1
        return {"genres": sorted(genres.items()), "years": sorted(years.items(), reverse=True),
                "languages": sorted(langs.items()), "qualities": sorted(quals.items())}

    def all_public_slugs(self) -> list[str]:
        return [r["slug"] for r in self.db.query(f"SELECT slug FROM movies WHERE {PUBLIC} ORDER BY slug")]

    def position(self, slug: str, sort: str = "added") -> int | None:
        slugs = [r["slug"] for r in self.db.query(
            f"SELECT slug FROM movies WHERE {PUBLIC} ORDER BY {SORTS.get(sort, SORTS['added'])}")]
        return slugs.index(slug) if slug in slugs else None
