"""Shared fixtures.

Integration and browser tests start a real uvicorn process on a free port, backed by a temporary
SQLite database that indexes the *actual* MEDIA_ROOT collection (from the environment or .env).
Generated absolute URLs include that port (PUBLIC_PORT), and Chromium resolves every *.test host
to 127.0.0.1 via --host-resolver-rules, so no /etc/hosts changes are needed to run the suite.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.config import load_dotenv  # noqa: E402
from tests.helpers import SiteClient  # noqa: E402

load_dotenv(Path(os.environ.get("ENV_FILE", ROOT / ".env")))
# FILMHUB_TEST_PORT=80 runs the suite against an already running deployment (e.g. docker compose
# behind Caddy) instead of starting a private uvicorn process.
EXTERNAL_PORT = os.environ.get("FILMHUB_TEST_PORT")
ADMIN = ((os.environ.get("ADMIN_USERNAME", "admin"), os.environ.get("ADMIN_PASSWORD", ""))
         if EXTERNAL_PORT else ("admin", "test-admin-pass"))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, port: int, tmp: Path | None, proc: subprocess.Popen | None, env: dict):
        self.port, self.tmp, self.proc, self.env = port, tmp, proc, env
        self.media_root = Path(env["MEDIA_ROOT"])

    def client(self) -> SiteClient:
        return SiteClient(self.port, ADMIN)


@pytest.fixture(scope="session")
def media_root() -> Path:
    mr = os.environ.get("MEDIA_ROOT")
    if not mr or not Path(mr).is_dir():
        pytest.skip("MEDIA_ROOT is not set or not mounted - integration tests need the real collection")
    return Path(mr)


def media_snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture(scope="session")
def server(media_root, tmp_path_factory):
    snapshot = media_snapshot(media_root)
    if EXTERNAL_PORT:
        srv = Server(int(EXTERNAL_PORT), None, None, {**os.environ, "MEDIA_ROOT": str(media_root)})
        srv.media_snapshot = snapshot
        r = httpx.get(f"http://127.0.0.1:{EXTERNAL_PORT}/healthz", headers={"Host": "filmhub.test"}, timeout=5)
        assert r.status_code == 200, "external deployment is not healthy"
        yield srv
        return
    port = _free_port()
    tmp = tmp_path_factory.mktemp("filmhub")
    env = {**os.environ,
           "ENV_FILE": str(tmp / "no.env"), "MEDIA_ROOT": str(media_root),
           "DATABASE_PATH": str(tmp / "test.db"), "DATA_DIR": str(tmp / "data"), "LOGS_DIR": str(tmp / "logs"),
           "PUBLIC_PORT": str(port), "APP_ENV": "test", "ADMIN_USERNAME": ADMIN[0], "ADMIN_PASSWORD": ADMIN[1],
           "SECRET_KEY": "test-secret", "SCENARIO_MODE": "deterministic", "SCENARIO_SEED": "12345",
           "COUNTDOWN_SECONDS": "10", "GENERATE_THUMBNAILS": "false", "SCAN_ON_STARTUP": "false",
           "LOG_LEVEL": "WARNING"}
    scan = subprocess.run([sys.executable, str(ROOT / "scripts" / "scan_media.py"), "--no-posters"],
                          env=env, cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert scan.returncode == 0, scan.stderr + scan.stdout
    log = open(tmp / "uvicorn.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "backend.main:create_app",
                             "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                            env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    else:
        proc.terminate()
        raise RuntimeError("server did not start: " + (tmp / "uvicorn.log").read_text()[-2000:])
    srv = Server(port, tmp, proc, env)
    srv.media_snapshot = snapshot
    yield srv
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


@pytest.fixture
def client(server) -> SiteClient:
    return server.client()


@pytest.fixture(scope="session")
def truth_index(server):
    return server.client().admin_get("/api/ground-truth/index").json()


# --------------------------------------------------------------------------- Playwright
@pytest.fixture(scope="session")
def browser(server):
    pw_mod = pytest.importorskip("playwright.sync_api")
    pw = pw_mod.sync_playwright().start()
    try:
        b = pw.chromium.launch(args=["--host-resolver-rules=MAP *.test 127.0.0.1",
                                     "--autoplay-policy=no-user-gesture-required"])
    except Exception as exc:  # noqa: BLE001
        pw.stop()
        pytest.skip(f"Chromium not available for Playwright: {exc}")
    yield b
    b.close()
    pw.stop()


@pytest.fixture
def context(browser):
    ctx = browser.new_context(accept_downloads=True, viewport={"width": 1366, "height": 900})
    yield ctx
    ctx.close()
