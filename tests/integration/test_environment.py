"""Environment checks: tools, configuration files, database, media access, domain routing."""
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_python_dependencies():
    import fastapi, jinja2, python_multipart, uvicorn, yaml  # noqa: F401,E401


@pytest.mark.parametrize("tool", ["ffprobe", "ffmpeg"])
def test_ffmpeg_tools(tool):
    assert shutil.which(tool), f"{tool} not installed"
    assert subprocess.run([tool, "-version"], capture_output=True).returncode == 0


def test_media_root_readable(media_root):
    assert media_root.is_dir()
    assert any(media_root.iterdir())


def test_database_created(server, client):
    if server.tmp:
        assert (server.tmp / "test.db").is_file()
    assert client.admin_get("/api/stats").json()["movies_total"] > 0


def test_caddyfile_lists_every_configured_host():
    settings = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text())["hosts"]
    caddy = (ROOT / "proxy" / "Caddyfile").read_text()
    hosts = [settings["main"], settings["main_alias"], settings["catalog"], settings["admin"],
             *settings["ads"], *settings["mirrors"], *settings["streams"], *settings["shortlinks"],
             *settings["trackers"]]
    for h in hosts:
        assert h in caddy, f"{h} missing from proxy/Caddyfile"


def _docker_ok():
    return shutil.which("docker") and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _docker_ok(), reason="docker not available")
def test_caddyfile_validates():
    r = subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT / 'proxy'}:/etc/caddy:ro", "caddy:2.10-alpine",
                        "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]


@pytest.mark.skipif(not _docker_ok(), reason="docker not available")
def test_docker_compose_config():
    env = {"MEDIA_ROOT": "/tmp", "ADMIN_PASSWORD": "x", "SECRET_KEY": "x", "PATH": "/usr/bin:/bin:/usr/local/bin"}
    r = subprocess.run(["docker", "compose", "--env-file", "/dev/null", "config", "--quiet"], cwd=ROOT,
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("host,status,marker", [
    ("filmhub.test", 200, "FilmHub"), ("catalog.filmhub.test", 200, "All Movies"),
    ("ads-one.test", 200, "Ad Network"), ("ads-two.test", 200, "Ad Network"), ("ads-three.test", 200, "Ad Network"),
    ("mirror-one.test", 200, "FastFile"), ("mirror-two.test", 200, "MegaDrop"), ("mirror-three.test", 200, "UploadVault"),
    ("stream-one.test", 200, "Stream One"), ("stream-two.test", 200, "Stream Two"),
    ("shortlink-one.test", 200, "Shorten"), ("shortlink-two.test", 200, "Shorten"),
    ("tracker-one.test", 200, "collector"), ("tracker-two.test", 200, "collector"),
    ("www.filmhub.test", 301, None), ("unknown.test", 421, None),
])
def test_domain_routing(client, host, status, marker):
    r = client.get(client.url(host, "/"))
    assert r.status_code == status
    if marker:
        assert marker in r.text


def test_admin_requires_auth(server, client):
    import httpx
    r = httpx.get(f"http://127.0.0.1:{server.port}/", headers={"Host": "admin.filmhub.test"})
    assert r.status_code == 401 and "basic" in r.headers["www-authenticate"].lower()
    r = httpx.get(f"http://127.0.0.1:{server.port}/api/ground-truth", headers={"Host": "admin.filmhub.test"},
                  auth=("admin", "wrong"))
    assert r.status_code == 401
    # admin routes do not exist on the public site
    assert client.get(client.url("filmhub.test", "/api/ground-truth")).status_code == 404
    assert client.get(client.url("filmhub.test", "/admin")).status_code == 404
