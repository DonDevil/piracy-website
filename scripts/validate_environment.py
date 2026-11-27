#!/usr/bin/env python3
"""Check that this machine is ready to run FilmHub, and (optionally) that a running deployment answers.

    python3 scripts/validate_environment.py            # configuration, tools, media, hostnames
    python3 scripts/validate_environment.py --probe    # + query every hostname through Caddy (HTTP_PORT)
    python3 scripts/validate_environment.py --print-hosts 192.168.1.50   # hosts-file line for LAN clients

Exit code 0 when every required check passes. Only uses the Python standard library + PyYAML.
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OK, WARN, FAIL = "\033[32mOK  \033[0m", "\033[33mWARN\033[0m", "\033[31mFAIL\033[0m"
failures = 0


def report(status: str, msg: str) -> None:
    global failures
    if status == FAIL:
        failures += 1
    print(f"[{status}] {msg}")


def local_addresses() -> set[str]:
    addrs = {"127.0.0.1", "::1"}
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
        addrs.update(out)
    except FileNotFoundError:
        pass
    return addrs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true", help="probe each hostname through the running proxy")
    ap.add_argument("--print-hosts", metavar="IP", nargs="?", const="127.0.0.1",
                    help="print the hosts-file line for all hostnames (default IP 127.0.0.1) and exit")
    args = ap.parse_args()
    if args.print_hosts:
        import yaml
        h = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text())["hosts"]
        names = [h["main"], h["main_alias"], h["catalog"], h["admin"], *h["ads"], *h["mirrors"], *h["streams"],
                 *h["shortlinks"], *h["trackers"]]
        print(f"{args.print_hosts} {' '.join(names)}")
        return 0

    # Python + dependencies
    v = sys.version_info
    report(OK if v >= (3, 12) else WARN, f"Python {v.major}.{v.minor}.{v.micro} (3.12 recommended)")
    for mod in ("fastapi", "uvicorn", "jinja2", "yaml", "multipart", "pydantic"):
        try:
            __import__(mod if mod != "multipart" else "python_multipart")
            report(OK, f"python module {mod}")
        except ImportError:
            report(FAIL, f"python module {mod} missing - pip install -r requirements.txt")

    # External tools
    for tool in ("ffprobe", "ffmpeg"):
        path = shutil.which(tool)
        report(OK if path else FAIL, f"{tool}: {path or 'not found (sudo apt install ffmpeg)'}")
    docker = shutil.which("docker")
    if docker:
        compose = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
        report(OK if compose.returncode == 0 else WARN, f"docker compose: {compose.stdout.strip() or compose.stderr.strip()}")
    else:
        report(WARN, "docker not found (only needed for the Docker deployment)")

    # Configuration (.env + YAML) incl. MEDIA_ROOT
    from backend.config import ConfigError, load_settings
    try:
        settings = load_settings()
        report(OK, "configuration valid (.env + config/settings.yaml + config/scenarios.yaml)")
    except ConfigError as exc:
        report(FAIL, f"configuration error:\n{exc}")
        return 1
    root = settings.media_root
    exts = set(settings.file.media.extensions)
    videos = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in exts]
    other = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() not in exts]
    report(OK if videos else FAIL, f"MEDIA_ROOT {root}: {len(videos)} supported video files "
                                   f"({len(other)} other files ignored)")
    unreadable = [p for p in videos if not os.access(p, os.R_OK)]
    report(OK if not unreadable else FAIL, f"all video files readable ({len(unreadable)} unreadable)")
    if os.environ.get("APP_UID"):
        st = root.stat()
        report(OK, f"MEDIA_ROOT owner uid={st.st_uid} mode={oct(st.st_mode)[-3:]} (container runs as uid "
                   f"{os.environ['APP_UID']})")

    db_dir = settings.database_path.parent
    db_dir.mkdir(parents=True, exist_ok=True)
    report(OK if os.access(db_dir, os.W_OK) else FAIL, f"database directory writable: {db_dir}")
    report(WARN if settings.admin_password == "change-this" else OK,
           "ADMIN_PASSWORD " + ("still has the example value" if settings.admin_password == "change-this" else "set"))

    # Caddyfile <-> settings.yaml hostnames
    hosts = settings.file.hosts
    all_hosts = [hosts.admin, *hosts.all_public()]
    caddy = (ROOT / "proxy" / "Caddyfile").read_text()
    missing = [h for h in all_hosts if h not in caddy]
    report(OK if not missing else FAIL, "proxy/Caddyfile lists every hostname" + (f" (missing {missing})" if missing else ""))

    # Hostname resolution
    local = local_addresses()
    unresolved = []
    for h in all_hosts:
        try:
            ip = socket.gethostbyname(h)
            if ip not in local and not ip.startswith("127."):
                report(WARN, f"{h} resolves to {ip}, which is not this machine")
        except socket.gaierror:
            unresolved.append(h)
    if unresolved:
        report(WARN, f"{len(unresolved)} hostnames do not resolve yet - add them to /etc/hosts "
                     f"(see docs/deployment.md): {' '.join(unresolved)}")
    else:
        report(OK, f"all {len(all_hosts)} hostnames resolve")

    # Optional live probe through Caddy (does not need DNS: sends the Host header to 127.0.0.1)
    if args.probe:
        port = int(os.environ.get("HTTP_PORT", "80"))

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **kw):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        for h in all_hosts:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": h})
            try:
                status = opener.open(req, timeout=5).status
            except urllib.error.HTTPError as exc:
                status = exc.code
            except OSError as exc:
                report(FAIL, f"probe {h}: {exc}")
                continue
            expected = {hosts.main_alias: 301, hosts.admin: 401}.get(h, 200)
            report(OK if status == expected else FAIL, f"probe http://{h}/ -> {status} (expected {expected})")

    print(f"\n{failures} failing check(s)." if failures else "\nAll required checks passed.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
