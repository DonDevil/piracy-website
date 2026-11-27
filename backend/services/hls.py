"""On-demand HLS test mode.

When a client first requests a movie's playlist, FFmpeg *remuxes* (stream copy, no transcoding)
the first `max_duration_seconds` of the original file into MPEG-TS segments under
DATA_DIR/hls/<slug>/. The playlist is an EVENT playlist that grows while FFmpeg runs and is closed
with #EXT-X-ENDLIST. Only sources whose codecs can be copied into HLS (H.264 + AAC/MP3 by default)
are offered. Output is cached LRU with a TTL; originals are never touched.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ..config import Settings

log = logging.getLogger(__name__)
SEGMENT_RE = re.compile(r"^seg_\d{5}\.ts$")


class HlsUnavailable(Exception):
    pass


class HlsManager:
    def __init__(self, settings: Settings):
        self.cfg = settings.file.hls
        self.root = settings.data_dir / "hls"
        self.media_root = settings.media_root
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def supported(self, movie: dict) -> tuple[bool, str]:
        if not self.cfg.enabled:
            return False, "HLS test mode disabled in settings"
        if shutil.which("ffmpeg") is None:
            return False, "ffmpeg not installed"
        if (movie.get("video_codec") or "") not in self.cfg.copy_video_codecs:
            return False, f"video codec {movie.get('video_codec')} cannot be stream-copied to HLS"
        ac = movie.get("audio_codec")
        if ac and ac not in self.cfg.copy_audio_codecs:
            return False, f"audio codec {ac} cannot be stream-copied to HLS"
        return True, "ok"

    def dir_for(self, slug: str) -> Path:
        return self.root / slug

    def is_running(self, slug: str) -> bool:
        p = self._procs.get(slug)
        return p is not None and p.poll() is None

    def ensure(self, movie: dict) -> Path:
        """Start (if needed) and wait until the playlist has at least one segment."""
        ok, reason = self.supported(movie)
        if not ok:
            raise HlsUnavailable(reason)
        slug = movie["slug"]
        out = self.dir_for(slug)
        playlist = out / "index.m3u8"
        with self._lock:
            done_marker = out / ".complete"
            if not (done_marker.exists() or self.is_running(slug)):
                if out.exists():
                    shutil.rmtree(out, ignore_errors=True)
                self._evict(exclude=slug)
                out.mkdir(parents=True, exist_ok=True)
                self._start(movie, out)
        deadline = time.time() + self.cfg.startup_timeout_seconds
        while time.time() < deadline:
            if playlist.exists() and "#EXTINF" in playlist.read_text(errors="ignore"):
                (out / ".last_access").touch()
                return playlist
            p = self._procs.get(slug)
            if p is not None and p.poll() not in (None, 0):
                raise HlsUnavailable(f"ffmpeg exited with code {p.returncode}")
            time.sleep(0.2)
        raise HlsUnavailable("timed out waiting for the first HLS segment")

    def _start(self, movie: dict, out: Path) -> None:
        src = self.media_root / movie["relpath"]
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-t", str(self.cfg.max_duration_seconds), "-i", str(src),
               "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-sn", "-dn",
               "-f", "hls", "-hls_time", str(self.cfg.segment_seconds),
               "-hls_playlist_type", "event", "-hls_flags", "independent_segments",
               "-hls_segment_filename", str(out / "seg_%05d.ts"), str(out / "index.m3u8")]
        log.info("Starting HLS remux for %s", movie["slug"])
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self._procs[movie["slug"]] = proc

        def wait():
            _, err = proc.communicate()
            if proc.returncode == 0:
                (out / ".complete").touch()
                log.info("HLS remux finished for %s", movie["slug"])
            else:
                log.warning("HLS remux failed for %s: %s", movie["slug"], err.decode(errors="replace")[:300])
        threading.Thread(target=wait, daemon=True, name=f"hls-{movie['slug']}").start()

    def segment_path(self, slug: str, name: str) -> Path | None:
        if not SEGMENT_RE.match(name):
            return None
        p = self.dir_for(slug) / name
        if p.is_file():
            (self.dir_for(slug) / ".last_access").touch()
            return p
        return None

    def _entries(self) -> list[tuple[float, Path]]:
        if not self.root.exists():
            return []
        out = []
        for d in self.root.iterdir():
            if d.is_dir():
                marker = d / ".last_access"
                out.append((marker.stat().st_mtime if marker.exists() else d.stat().st_mtime, d))
        return sorted(out)

    def _evict(self, exclude: str | None = None) -> None:
        entries = [(t, d) for t, d in self._entries() if d.name != exclude and not self.is_running(d.name)]
        while len(entries) >= self.cfg.cache_max_items:
            _, d = entries.pop(0)
            shutil.rmtree(d, ignore_errors=True)
            log.info("Evicted HLS cache for %s", d.name)

    def sweep(self) -> int:
        cutoff = time.time() - self.cfg.cache_ttl_minutes * 60
        n = 0
        for t, d in self._entries():
            if t < cutoff and not self.is_running(d.name):
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        return n

    def stop_all(self) -> None:
        for p in self._procs.values():
            if p.poll() is None:
                p.terminate()
