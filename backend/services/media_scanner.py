"""Recursive, read-only media scanner that keeps the `movies` table in sync with MEDIA_ROOT.

- New files get the next sequential slug (movie-001, movie-002, ...). On the very first scan
  files are numbered in case-insensitive path order, so the same collection gets the same ids
  on every machine.
- Changed files (size/mtime) are re-probed; editable metadata is preserved.
- Removed files are marked unavailable (never deleted) so their slug is never reused.
- A file that disappears and re-appears elsewhere with the same content fingerprint keeps its record.
Original media files are only ever opened read-only.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Settings
from ..database import Database
from . import metadata_extractor as mx

log = logging.getLogger(__name__)


@dataclass
class ScanResult:
    files_seen: int = 0
    added: int = 0
    updated: int = 0
    removed: int = 0
    renamed: int = 0
    restored: int = 0
    ignored: int = 0
    errors: int = 0
    duration_s: float = 0.0
    ignored_files: list[str] = field(default_factory=list)
    error_files: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


class MediaScanner:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.root = settings.media_root
        self.exts = set(settings.file.media.extensions)
        self._lock = threading.Lock()
        self.last_result: ScanResult | None = None
        self.running = False

    # ------------------------------------------------------------------ discovery
    def discover(self) -> tuple[list[Path], list[str]]:
        videos, ignored = [], []
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in filenames:
                if name.startswith("."):
                    continue
                p = Path(dirpath, name)
                if p.suffix.lower() in self.exts:
                    videos.append(p)
                elif p.suffix.lower() not in mx.ARTWORK_EXTS + (".json", ".nfo", ".srt", ".sub", ".txt"):
                    ignored.append(str(p.relative_to(self.root)))
        videos.sort(key=lambda p: str(p.relative_to(self.root)).casefold())
        return videos, ignored

    # ------------------------------------------------------------------ main entry
    def scan(self, generate_posters: bool | None = None) -> ScanResult:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("A scan is already running")
        self.running = True
        started = time.time()
        res = ScanResult()
        try:
            mx_root_ok = self.root.is_dir()
            if not mx_root_ok:
                raise RuntimeError(f"MEDIA_ROOT is not accessible: {self.root}")
            videos, ignored = self.discover()
            res.ignored, res.ignored_files = len(ignored), ignored
            res.files_seen = len(videos)

            existing = {r["relpath"]: r for r in self.db.query("SELECT * FROM movies")}
            seen: set[str] = set()
            to_probe: list[tuple[Path, str, os.stat_result, dict | None]] = []
            for p in videos:
                rel = str(p.relative_to(self.root))
                seen.add(rel)
                try:
                    st = p.stat()
                except OSError as exc:
                    res.errors += 1
                    res.error_files.append(f"{rel}: {exc}")
                    continue
                row = existing.get(rel)
                if row and row["size_bytes"] == st.st_size and row["mtime_ns"] == st.st_mtime_ns:
                    if not row["available"]:
                        self.db.execute("UPDATE movies SET available=1, missing_since=NULL, updated_at=? WHERE id=?",
                                        (time.time(), row["id"]))
                        res.restored += 1
                    continue
                to_probe.append((p, rel, st, row))

            workers = self.settings.file.media.probe_workers
            with ThreadPoolExecutor(max_workers=workers) as pool:
                probed = list(pool.map(self._probe_one, to_probe))

            missing_rows = {r["fingerprint"]: r for rel, r in existing.items() if rel not in seen}
            for (p, rel, st, row), info in zip(to_probe, probed):
                if info is None:
                    res.errors += 1
                    res.error_files.append(rel)
                    continue
                if row:
                    self._update_technical(row["id"], info, st)
                    res.updated += 1
                    continue
                moved = missing_rows.pop(info["fingerprint"], None)
                if moved:
                    self.db.execute(
                        "UPDATE movies SET relpath=?, filename=?, available=1, missing_since=NULL, updated_at=? WHERE id=?",
                        (rel, p.name, time.time(), moved["id"]))
                    self._update_technical(moved["id"], info, st)
                    seen.add(moved["relpath"])  # do not mark the old path as removed
                    res.renamed += 1
                    continue
                self._insert(p, rel, st, info)
                res.added += 1

            now = time.time()
            for rel, row in existing.items():
                if rel not in seen and row["available"]:
                    self.db.execute("UPDATE movies SET available=0, missing_since=?, updated_at=? WHERE id=?",
                                    (now, now, row["id"]))
                    res.removed += 1

            res.duration_s = round(time.time() - started, 2)
            self.db.execute(
                "INSERT INTO scan_runs(started_at, finished_at, media_root, files_seen, added, updated, removed,"
                " renamed, restored, ignored, errors, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (started, time.time(), str(self.root), res.files_seen, res.added, res.updated, res.removed,
                 res.renamed, res.restored, res.ignored, res.errors,
                 json.dumps({"ignored": ignored[:200], "errors": res.error_files[:200]})))
            self.last_result = res
            log.info("Media scan finished: %s", {k: v for k, v in res.as_dict().items() if not k.endswith("files")})
        finally:
            self.running = False
            self._lock.release()

        gen = self.settings.file.posters.generate_thumbnails if generate_posters is None else generate_posters
        if gen:
            self.generate_missing_posters()
        return res

    # ------------------------------------------------------------------ helpers
    def _probe_one(self, item) -> dict | None:
        p, rel, st, _row = item
        try:
            fp = mx.fingerprint(p, st.st_size)
        except OSError as exc:
            log.warning("Cannot read %s: %s", rel, exc)
            return None
        probe = mx.ffprobe(p, self.settings.file.media.ffprobe_timeout_seconds)
        if probe.error:
            log.warning("ffprobe failed for %s: %s", rel, probe.error)
        return {"fingerprint": fp, "probe": probe}

    def _update_technical(self, movie_id: int, info: dict, st: os.stat_result) -> None:
        pr: mx.ProbeResult = info["probe"]
        self.db.execute(
            "UPDATE movies SET fingerprint=?, size_bytes=?, mtime_ns=?, container=?, duration_s=?, width=?,"
            " height=?, video_codec=?, audio_codec=?, frame_rate=?, bit_rate=?, probe_error=?, available=1,"
            " missing_since=NULL, updated_at=? WHERE id=?",
            (info["fingerprint"], st.st_size, st.st_mtime_ns, pr.container, pr.duration_s, pr.width, pr.height,
             pr.video_codec, pr.audio_codec, pr.frame_rate, pr.bit_rate, pr.error, time.time(), movie_id))

    def _next_slug(self) -> str:
        n = self.db.scalar("SELECT MAX(CAST(SUBSTR(slug, 7) AS INTEGER)) FROM movies WHERE slug LIKE 'movie-%'") or 0
        return f"movie-{n + 1:03d}"

    def _insert(self, p: Path, rel: str, st: os.stat_result, info: dict) -> None:
        pr: mx.ProbeResult = info["probe"]
        parsed = mx.parse_filename(p.name)
        sidecar = mx.read_sidecar(p)
        languages = parsed.languages or pr.audio_languages
        year = parsed.year
        tag_date = pr.tags.get("date") or pr.tags.get("year")
        if not year and tag_date and str(tag_date)[:4].isdigit():
            year = int(str(tag_date)[:4])
        values = {
            "title": sidecar.get("title") or parsed.title,
            "year": sidecar.get("year") or year,
            "genre": sidecar.get("genre") or pr.tags.get("genre") or "Uncategorized",
            "language": sidecar.get("language") or (", ".join(languages) if languages else "Unknown"),
            "description": sidecar.get("description") or mx.describe(parsed, pr),
            "cast_info": sidecar.get("cast") or "",
            "metadata_source": "sidecar" if sidecar else "filename+ffprobe",
        }
        now = time.time()
        self.db.execute(
            "INSERT INTO movies(slug, relpath, filename, extension, fingerprint, size_bytes, mtime_ns, container,"
            " mime_type, duration_s, width, height, video_codec, audio_codec, frame_rate, bit_rate, probe_error,"
            " title, year, genre, language, description, cast_info, metadata_source, added_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self._next_slug(), rel, p.name, p.suffix.lower(), info["fingerprint"], st.st_size, st.st_mtime_ns,
             pr.container, mx.MIME_TYPES.get(p.suffix.lower(), "application/octet-stream"), pr.duration_s,
             pr.width, pr.height, pr.video_codec, pr.audio_codec, pr.frame_rate, pr.bit_rate, pr.error,
             values["title"], values["year"], values["genre"], values["language"], values["description"],
             values["cast_info"], values["metadata_source"], now, now))

    # ------------------------------------------------------------------ posters
    def poster_dir(self) -> Path:
        return self.settings.data_dir / "posters"

    def refresh_poster(self, movie: dict, force_thumbnail: bool = False) -> str:
        """Apply poster priority: local artwork > generated thumbnail > placeholder."""
        video = self.root / movie["relpath"]
        if movie["poster_source"] == "upload" and not force_thumbnail:
            return "upload"
        if not video.is_file():
            return movie["poster_source"]
        siblings = [f for f in video.parent.iterdir() if f.suffix.lower() in self.exts]
        art = mx.find_local_artwork(video, single_video_in_dir=len(siblings) == 1)
        if art and not force_thumbnail:
            # stored relative to MEDIA_ROOT so the record works on the host and inside Docker
            self._set_poster(movie["id"], "media:" + str(art.relative_to(self.root)), "artwork")
            return "artwork"
        pc = self.settings.file.posters
        out = self.poster_dir() / f"{movie['slug']}.jpg"
        if mx.generate_thumbnail(video, out, movie.get("duration_s"), pc.width, pc.height,
                                 pc.seek_fraction, pc.max_seek_seconds, pc.timeout_seconds):
            self._set_poster(movie["id"], str(out.relative_to(self.settings.data_dir)), "thumbnail")
            return "thumbnail"
        self._set_poster(movie["id"], None, "placeholder")
        return "placeholder"

    def _set_poster(self, movie_id: int, path: str | None, source: str) -> None:
        self.db.execute("UPDATE movies SET poster_path=?, poster_source=?, updated_at=? WHERE id=?",
                        (path, source, time.time(), movie_id))

    def generate_missing_posters(self) -> int:
        rows = self.db.query(
            "SELECT * FROM movies WHERE available=1 AND (poster_source='placeholder' OR poster_path IS NULL)"
            " AND poster_source != 'upload'")
        if not rows:
            return 0
        with ThreadPoolExecutor(max_workers=self.settings.file.posters.workers) as pool:
            results = list(pool.map(self.refresh_poster, rows))
        log.info("Posters refreshed for %d movies: %s", len(rows),
                 {s: results.count(s) for s in set(results)})
        return len(rows)

    def scan_in_background(self) -> bool:
        if self.running:
            return False
        threading.Thread(target=self._safe_scan, name="media-scan", daemon=True).start()
        return True

    def _safe_scan(self) -> None:
        try:
            self.scan()
        except Exception:  # noqa: BLE001 - background thread must not die silently
            log.exception("Background media scan failed")
