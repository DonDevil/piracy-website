"""Scanner behaviour on a small fixture collection generated with ffmpeg (unit-test data only;
the real catalogue is exercised by the integration tests)."""
import hashlib
import shutil
import subprocess

import pytest

from backend.config import load_settings
from backend.database import Database
from backend.services.media_scanner import MediaScanner

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")


def make_clip(path, seconds=2, size="320x240"):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=duration={seconds}:size={size}:rate=25", "-f", "lavfi", "-i",
                    f"sine=duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(path)], check=True)


def digest(root):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = (p.stat().st_mtime_ns, hashlib.sha1(p.read_bytes()).hexdigest())
    return out


@pytest.fixture
def setup(tmp_path, monkeypatch):
    media = tmp_path / "media"
    make_clip(media / "Some Film (2019) 1080p.mp4")
    make_clip(media / "Another_Movie_2021_720p.mkv", size="640x360")
    make_clip(media / "sub" / "Third Film.mp4", seconds=3)
    (media / "notes.txt").write_text("ignore me")
    (media / "clip.VOB").write_bytes(b"\0" * 100)
    (media / "sub" / "Third Film.json").write_text('{"genre": "Drama", "cast": ["A", "B"]}')
    monkeypatch.setenv("MEDIA_ROOT", str(media))
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.setenv("ADMIN_PASSWORD", "x")
    monkeypatch.setenv("SECRET_KEY", "x")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    settings = load_settings()
    db = Database(tmp_path / "t.db")
    db.init_schema()
    return media, MediaScanner(settings, db), db


def test_scan_discovers_and_extracts(setup):
    media, scanner, db = setup
    before = digest(media)
    res = scanner.scan(generate_posters=True)
    assert (res.files_seen, res.added, res.ignored) == (3, 3, 1)  # .txt/.VOB ignored, .json is a sidecar
    rows = {r["relpath"]: r for r in db.query("SELECT * FROM movies")}
    a = rows["Another_Movie_2021_720p.mkv"]
    assert a["slug"] == "movie-001" and a["title"] == "Another Movie" and a["year"] == 2021
    assert (a["width"], a["height"], a["video_codec"], a["audio_codec"]) == (640, 360, "h264", "aac")
    assert a["mime_type"] == "video/x-matroska" and 1.5 < a["duration_s"] < 2.5 and a["frame_rate"] == 25
    s = rows["Some Film (2019) 1080p.mp4"]
    assert s["title"] == "Some Film" and s["year"] == 2019 and s["mime_type"] == "video/mp4"
    t = rows["sub/Third Film.mp4"]
    assert t["genre"] == "Drama" and t["cast_info"] == "A, B" and t["metadata_source"] == "sidecar"
    assert all(r["poster_source"] == "thumbnail" for r in rows.values())
    assert digest(media) == before, "scanner must never modify media files"


def test_rescan_detects_changes(setup):
    media, scanner, db = setup
    scanner.scan(generate_posters=False)
    db.execute("UPDATE movies SET title='Edited' WHERE relpath='Some Film (2019) 1080p.mp4'")
    # removed file
    (media / "sub" / "Third Film.mp4").rename(media.parent / "moved-away.mp4")
    # new file
    make_clip(media / "New Arrival 2024.mp4")
    # renamed file keeps its record
    (media / "Another_Movie_2021_720p.mkv").rename(media / "Another Movie (2021).mkv")
    # modified file -> technical metadata updated, edited metadata preserved
    make_clip(media / "Some Film (2019) 1080p.mp4", seconds=4)
    res = scanner.scan(generate_posters=False)
    assert (res.added, res.removed, res.renamed, res.updated) == (1, 1, 1, 1)
    rows = {r["slug"]: r for r in db.query("SELECT * FROM movies")}
    assert rows["movie-001"]["relpath"] == "Another Movie (2021).mkv" and rows["movie-001"]["available"] == 1
    assert rows["movie-002"]["title"] == "Edited" and rows["movie-002"]["duration_s"] > 3.5
    assert rows["movie-003"]["available"] == 0 and rows["movie-003"]["missing_since"]
    assert rows["movie-004"]["relpath"] == "New Arrival 2024.mp4"
    # restore the removed file
    (media.parent / "moved-away.mp4").rename(media / "sub" / "Third Film.mp4")
    res = scanner.scan(generate_posters=False)
    assert res.restored == 1
    assert db.one("SELECT available FROM movies WHERE slug='movie-003'")["available"] == 1
