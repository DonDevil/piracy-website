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
    r = subprocess.run(["docker", "compose", "--env-file", "/dev/null", "--profile", "dns", "config", "--quiet"],
                       cwd=ROOT, capture_output=True, text=True, env={**env, "DNS_IP": "192.168.1.50"}, timeout=60)
    assert r.returncode == 0, r.stderr


@pytest.fixture
def local_dnsmasq(tmp_path):
    """Run proxy/dnsmasq.conf with the host's dnsmasq binary on a free unprivileged port."""
    import socket
    import time
    exe = shutil.which("dnsmasq") or "/usr/sbin/dnsmasq"
    if not Path(exe).is_file():
        pytest.skip("dnsmasq not installed")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    import getpass
    proc = subprocess.Popen([exe, "--keep-in-foreground", f"--conf-file={ROOT / 'proxy' / 'dnsmasq.conf'}",
                             "--address=/test/10.9.8.7", "--server=127.0.0.1#9", f"--port={port}",
                             "--listen-address=127.0.0.1", "--bind-interfaces", f"--user={getpass.getuser()}",
                             f"--pid-file={tmp_path / 'dnsmasq.pid'}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    from scripts.validate_environment import dns_query_a
    for _ in range(50):
        try:
            dns_query_a("filmhub.test", "127.0.0.1", port, timeout=0.2)
            break
        except OSError:
            if proc.poll() is not None:
                pytest.fail(f"dnsmasq exited: {proc.stderr.read().decode()[-1000:]}")
            time.sleep(0.1)
    yield port
    proc.terminate()
    proc.wait(timeout=5)


def test_dnsmasq_answers_every_configured_host(local_dnsmasq):
    from scripts.validate_environment import dns_query_a
    settings = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text())["hosts"]
    hosts = [settings["main"], settings["main_alias"], settings["catalog"], settings["admin"],
             *settings["ads"], *settings["mirrors"], *settings["streams"], *settings["shortlinks"],
             *settings["trackers"]]
    for h in hosts:
        assert dns_query_a(h, "127.0.0.1", local_dnsmasq) == ["10.9.8.7"], h
    # the simulated dead ad host must stay unresolvable
    assert dns_query_a(settings["dead_host"], "127.0.0.1", local_dnsmasq) == []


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
