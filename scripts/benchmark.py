#!/usr/bin/env python3
"""Resource measurements: startup time, memory, CPU, request latency and media streaming overhead.

    python scripts/benchmark.py --mode docker      # measure the running docker compose stack (via Caddy :80)
    python scripts/benchmark.py --mode local       # start a private uvicorn process and measure it

Needs psutil + httpx (requirements-dev.txt). Prints a JSON report.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psutil

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from backend.config import load_dotenv  # noqa: E402


def wait_healthy(port: int, timeout: float = 60) -> float:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", headers={"Host": "filmhub.test"}, timeout=1).status_code == 200:
                return time.time() - t0
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    raise RuntimeError("server did not become healthy")


def container_pid(name: str) -> int:
    return int(subprocess.check_output(["docker", "inspect", "-f", "{{.State.Pid}}", name], text=True).strip())


def proc_tree(pid: int) -> list[psutil.Process]:
    p = psutil.Process(pid)
    return [p, *p.children(recursive=True)]


def rss_mb(pid: int) -> float:
    return round(sum(p.memory_info().rss for p in proc_tree(pid)) / 2**20, 1)


def cpu_seconds(pid: int) -> float:
    return sum(sum(p.cpu_times()[:2]) for p in proc_tree(pid))


def latency(port: int, paths: list[tuple[str, str]], concurrency: int, rounds: int) -> dict:
    client = httpx.Client(timeout=30)

    def one(hp):
        host, path = hp
        t0 = time.perf_counter()
        r = client.get(f"http://127.0.0.1:{port}{path}", headers={"Host": host})
        return (time.perf_counter() - t0) * 1000, r.status_code

    work = paths * rounds
    t0 = time.time()
    with ThreadPoolExecutor(concurrency) as pool:
        results = list(pool.map(one, work))
    elapsed = time.time() - t0
    ms = sorted(r[0] for r in results)
    return {"requests": len(ms), "concurrency": concurrency, "rps": round(len(ms) / elapsed, 1),
            "p50_ms": round(statistics.median(ms), 1), "p95_ms": round(ms[int(len(ms) * 0.95) - 1], 1),
            "max_ms": round(ms[-1], 1), "errors_5xx": sum(1 for r in results if r[1] >= 500)}


def stream(port: int, slug: str, limit_mb: int, pid: int) -> dict:
    rss0, cpu0, t0 = rss_mb(pid), cpu_seconds(pid), time.time()
    total = 0
    with httpx.stream("GET", f"http://127.0.0.1:{port}/media/{slug}", headers={"Host": "stream-one.test"},
                      timeout=120) as r:
        for chunk in r.iter_bytes(1 << 20):
            total += len(chunk)
            if total >= limit_mb << 20:
                break
    dt = time.time() - t0
    return {"movie": slug, "streamed_mb": total >> 20, "seconds": round(dt, 2),
            "throughput_mb_s": round((total >> 20) / dt, 1),
            "server_cpu_percent_of_one_core": round((cpu_seconds(pid) - cpu0) / dt * 100, 1),
            "server_rss_before_mb": rss0, "server_rss_after_mb": rss_mb(pid)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["docker", "local"], default="docker")
    ap.add_argument("--stream-mb", type=int, default=1024)
    ap.add_argument("--rounds", type=int, default=10)
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")
    report: dict = {"mode": args.mode, "cpu": psutil.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1)}
    proc = None
    if args.mode == "docker":
        port = int(os.environ.get("HTTP_PORT", "80"))
        t0 = time.time()
        subprocess.run(["docker", "compose", "restart", "app"], cwd=ROOT, check=True, capture_output=True)
        report["startup_seconds"] = round(time.time() - t0 + wait_healthy(port), 2)
        pid = container_pid("filmhub-app-1")
        caddy_pid = container_pid("filmhub-caddy-1")
    else:
        port = 18765
        env = {**os.environ, "PUBLIC_PORT": str(port), "SCAN_ON_STARTUP": "false", "LOG_LEVEL": "WARNING"}
        t0 = time.time()
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "backend.main:create_app", "--host",
                                 "127.0.0.1", "--port", str(port), "--no-access-log"], cwd=ROOT, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        report["startup_seconds"] = round(wait_healthy(port), 2)
        pid, caddy_pid = proc.pid, None
    try:
        time.sleep(1)
        report["idle_rss_mb"] = rss_mb(pid)
        if caddy_pid:
            report["caddy_idle_rss_mb"] = rss_mb(caddy_pid)
        movies = httpx.get(f"http://127.0.0.1:{port}/api/movies?size=60", headers={"Host": "filmhub.test"}).json()["items"]
        auth = (os.environ.get("ADMIN_USERNAME", "admin"), os.environ.get("ADMIN_PASSWORD", ""))
        slow = set()
        for m in movies[:20]:
            t = httpx.get(f"http://127.0.0.1:{port}/api/ground-truth/movies/{m['slug']}",
                          headers={"Host": "admin.filmhub.test"}, auth=auth, timeout=30)
            if t.status_code == 200 and any(f["behaviour"] in ("slow_headers", "slow_body")
                                            for f in t.json()["expected_failures"]):
                slow.add(m["slug"])
        report["deliberately_slow_pages_excluded"] = sorted(slow)
        slugs = [m["slug"] for m in movies if m["slug"] not in slow][:20]
        paths = [("filmhub.test", "/"), ("catalog.filmhub.test", "/"), ("catalog.filmhub.test", "/?page=2"),
                 ("filmhub.test", "/search?q=th"), ("filmhub.test", "/api/movies?page=2")]
        paths += [("filmhub.test", f"/movie/{s}") for s in slugs]
        cpu0, t0 = cpu_seconds(pid), time.time()
        report["latency_sequential"] = latency(port, paths, 1, max(1, args.rounds // 3))
        report["latency_concurrent"] = latency(port, paths, 8, args.rounds)
        report["load_cpu_percent_of_one_core"] = round((cpu_seconds(pid) - cpu0) / (time.time() - t0) * 100, 1)
        report["rss_after_load_mb"] = rss_mb(pid)
        big = httpx.get(f"http://127.0.0.1:{port}/api/movies?size=1&sort=size", headers={"Host": "filmhub.test"}).json()["items"][0]
        report["streaming"] = stream(port, big["slug"], args.stream_mb, pid)
    finally:
        if proc:
            proc.terminate()
            proc.wait(10)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
