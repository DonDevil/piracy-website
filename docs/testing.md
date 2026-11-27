# Testing

## Suites

| Suite | Path | Needs | What it covers |
|---|---|---|---|
| Unit | `tests/unit` | Python, FFmpeg | filename parsing, Range parsing, quality labels, placeholder posters, scenario engine (reproducibility, weights, never-identical mirrors, overrides, JS toggle, mirror availability, validation), configuration errors, scanner on a generated fixture collection (metadata, sidecars, thumbnails, add / remove / rename / modify / restore, originals unchanged) |
| Integration | `tests/integration` | the real `MEDIA_ROOT` | environment (tools, Caddyfile validation in Docker, `docker compose config`, routing of all 16 hostnames, admin isolation), media (every file indexed with probe data, stable slugs, idempotent rescan, nothing copied into the repo, `MEDIA_ROOT` byte-for-byte unchanged at the end), website (home, pagination, search, 429 rate limit, catalogue sort/filters/pagination, every movie page, related movies, status-code catalogue, 500/403/410, ETag/304, sitemap/robots, AJAX API, slow headers, slow body, malformed HTML, broken links, no ground truth leaked into HTML), downloads (all 12 mirror behaviours and 5 link styles incl. server-side countdown enforcement, session- and referer-bound URLs, mirror availability toggle), advertisements (every redirect kind and destination checked hop by hop against the ground truth, hop logging, creatives, iframes, fake buttons, popup config, popup pages, delayed redirects, tracking), streaming (HEAD, Range/206/416, seeking, content types, 304/If-Range, 400 MiB stream with bounded server memory, players per assignment, HLS generation, unsupported codec), ground truth (structure, pages really list the movie, HTML matches truth, deterministic reproducibility, randomized-mode variation and coherence incl. cross-host session adoption, seeds, export, stored chain plans equal truth), admin (all pages, metadata edit, poster upload/reset, scenario form, rescan), logging (all request fields, Range rows, client events, retention) |
| Browser | `tests/browser` | Chromium (Playwright) | JS-generated links, `window.open` buttons, popups (window_open, popunder, multiple, popup_redirect, self-closing), click-jacking overlay/new tab, 10-second countdown then download, button-triggered download with observed POST + generated URL, JS/meta redirect chains, session cookies, delayed rendering, lazy posters, infinite scrolling, AJAX pagination, dynamic iframes, direct/iframe/HLS playback with seeking, mobile layout, **end-to-end journey** |

The end-to-end test walks Homepage → *Movies* → catalogue pages (until the page predicted by the ground
truth) → movie → mirror with advertisement redirect (ad hops → countdown → download endpoint) → mirror
with button interaction (generated download) → *Watch Online* → playback, then checks that
`mirror_entry`, `ad_click`, `download_url_generated`, `countdown_complete`, `download_button_click`,
`download_served`, `stream_page` and `video_play` events and every planned redirect hop were recorded.

## Running

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium

.venv/bin/python -m pytest tests/unit          # ~2 s
.venv/bin/python -m pytest tests               # everything, ~3 min
.venv/bin/python -m pytest tests/browser -k e2e
```

Integration and browser tests start their own uvicorn on a free port with a temporary database that
indexes the real `MEDIA_ROOT` (from the environment or `.env`; skipped if it is not mounted).
Thumbnails are disabled there for speed. No hosts-file entries are required: the HTTP client sends the
`Host` header to 127.0.0.1 and Chromium runs with `--host-resolver-rules="MAP *.test 127.0.0.1"`.

**Against a running deployment** (Docker + Caddy):

```bash
FILMHUB_TEST_PORT=80 .venv/bin/python -m pytest tests/integration tests/browser
```

This uses `ADMIN_USERNAME`/`ADMIN_PASSWORD` from `.env`. Tests that change settings restore them
(`DELETE /api/scenarios` resets **all** dashboard scenario overrides). The in-process memory test is
skipped in this mode; use the benchmark instead.

## Resource measurements

```bash
.venv/bin/python scripts/benchmark.py --mode docker   # restarts the app container, measures through Caddy
.venv/bin/python scripts/benchmark.py --mode local    # private uvicorn process
```

Reported: startup time, idle RSS (app + Caddy), sequential and 8-way concurrent latency over a mix of
home/catalogue/search/API/movie pages (movie pages with deliberate slow-response scenarios excluded),
CPU use under load, and streaming 1 GiB from `/media/<largest movie>` (throughput, CPU, RSS growth).

## Latest results (2026-11-28)

Reference machine: 16 logical CPUs, 15.4 GB RAM, Ubuntu, media on an ext4 HDD
(external drive). An i5 3rd-gen will be slower per request; the memory figures carry over.

| Run | Result |
|---|---|
| `pytest tests` (private server, real collection of 100 films) | **182 passed** in 162 s |
| `FILMHUB_TEST_PORT=80 pytest tests/integration tests/browser` (Docker + Caddy) | **139 passed, 1 skipped** (in-process memory test) in 158 s |

`scripts/benchmark.py --mode docker`:

| Metric | Value |
|---|---|
| App restart → healthy through Caddy | 1.4 s (first-ever start also runs the scan, ≈14 s for 100 files, in the background) |
| Idle memory | app 61 MB RSS, Caddy 53 MB RSS (`docker stats`: 53 MiB / 22 MiB) |
| Sequential requests | 238 req/s, p50 3.5 ms, p95 5.1 ms |
| 8 concurrent clients | 98 req/s, p50 87 ms, p95 113 ms, 0 errors (single worker, CPU/GIL bound) |
| RSS after load | 69 MB |
| Streaming 1 GiB of the largest film | 603 MB/s from page cache (≈100 MB/s cold from the HDD), 45 % of one core, RSS +0.8 MB |

The suite's own memory test streams 400 MiB from the private server and asserts RSS growth < 64 MiB.
No transcoding happens during normal operation; FFmpeg runs only for poster frames (once per film) and
for HLS test mode (stream copy of the first 5 minutes, on request).
