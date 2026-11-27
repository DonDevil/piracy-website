"""The real collection is indexed correctly and never modified or copied."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".ts"}


def test_scanner_discovers_actual_files(client, media_root):
    on_disk = sorted(str(p.relative_to(media_root)) for p in media_root.rglob("*")
                     if p.is_file() and p.suffix.lower() in VIDEO_EXT and not p.name.startswith("."))
    movies = client.admin_get("/api/movies").json()
    assert sorted(m["relpath"] for m in movies) == on_disk
    assert all(m["available"] for m in movies)


def test_metadata_extracted(client, media_root):
    movies = client.admin_get("/api/movies").json()
    for m in movies:
        assert m["size_bytes"] == (media_root / m["relpath"]).stat().st_size
        assert m["mime_type"].startswith("video/")
        assert m["probe_error"] is None, (m["relpath"], m["probe_error"])
        assert m["duration_s"] and m["duration_s"] > 60
        assert m["width"] and m["height"] and m["video_codec"]
        assert m["title"]


def test_slugs_are_stable_and_sequential(client):
    slugs = [m["slug"] for m in client.admin_get("/api/movies").json()]
    assert slugs == [f"movie-{i:03d}" for i in range(1, len(slugs) + 1)]


def test_rescan_is_idempotent(client):
    before = client.admin_get("/api/movies").json()
    res = client.admin("POST", "/api/rescan", params={"wait": "true", "posters": "false"}).json()
    assert res["added"] == res["removed"] == res["updated"] == 0
    after = client.admin_get("/api/movies").json()
    assert [(m["slug"], m["relpath"]) for m in before] == [(m["slug"], m["relpath"]) for m in after]


def test_media_not_in_repository():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert not [f for f in tracked if Path(f).suffix.lower() in VIDEO_EXT | {".vob", ".m3u8", ".db"}]
    big = [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts and ".venv" not in p.parts
           and "data" not in p.parts and p.stat().st_size > 5_000_000]
    assert not big, f"unexpected large files in repository: {big}"

