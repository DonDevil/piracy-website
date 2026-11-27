# FilmHub — synthetic piracy-website environment

A realistic, **LAN-only** movie streaming/download website used to test the Anti-Piracy V2 crawler.
One application simulates a movie portal (`filmhub.test`), its catalogue, three download mirrors,
three advertisement networks, two streaming providers, two link shorteners and two trackers — with
popups, redirect chains, countdowns, JavaScript-generated links, session/referer-bound downloads,
HTTP failures and HLS — all driven by a **reproducible scenario engine** and backed by a
**ground-truth API** describing exactly what was served.

It serves your **own local movie collection** (`MEDIA_ROOT`, mounted read-only). Nothing is fetched from
the internet, no real ad networks or file hosts are contacted, and the original files are never
modified, renamed, copied or transcoded.

> This is a testing environment, not a distribution platform. Only use media you have the rights to
> use, and keep it on a private network.

---

## Contents
1. [Purpose](#1-purpose) · 2. [Architecture](#2-architecture) · 3. [Technology stack](#3-technology-stack) ·
4. [Requirements](#4-requirements) · 5. [Installation](#5-installation) · 6. [Configuration](#6-configuration) ·
7. [Media directory](#7-media-directory-setup) · 8. [Domain resolution](#8-domain-resolution) ·
9. [Docker deployment](#9-docker-deployment) · 10. [Start / stop](#10-starting-and-stopping) ·
11. [Media indexing](#11-media-indexing) · 12. [Admin dashboard](#12-administration-dashboard) ·
13. [Scenarios](#13-scenario-configuration) · 14. [Testing](#14-testing) · 15. [Troubleshooting](#15-troubleshooting)

Detailed documentation: [architecture](docs/architecture.md) · [configuration](docs/configuration.md) ·
[deployment](docs/deployment.md) · [testing](docs/testing.md) · [scenarios](docs/scenarios.md) ·
**Step-by-step start/stop guide: [USAGE.md](USAGE.md)**

---

## 1. Purpose

Expose the crawler to realistic website behaviour and measure its weaknesses in fetching, browser
automation, extraction, filtering, discovery and media identification. Every behaviour is
deterministic for a given seed, recorded in SQLite (requests, events, redirect hops) and described by
the ground-truth API, so crawler observations can be compared with what the site actually did.

## 2. Architecture

```text
                 LAN clients / crawler
                          |
                          v
                   Caddy  :80   (hostname routing, serves /static/*)
                          |
            reverse_proxy (Host header preserved)
                          |
                          v
          FastAPI/Uvicorn :8000  (internal Docker network only)
   Host dispatch -> filmhub | catalog | ads-* | mirror-* | stream-* | shortlink-* | tracker-* | admin
                          |
        +-----------------+------------------+
        v                                    v
     SQLite (./data)                MEDIA_ROOT (read-only bind mount)
  movies, sessions, logs,           original films, streamed with Range
  chains, tokens, config            support; HLS remux on demand -> ./data/hls
```

Server-rendered Jinja2 HTML with vanilla JavaScript; one Python process serves all hostnames.
See [docs/architecture.md](docs/architecture.md).

## 3. Technology stack

| Component | Technology |
|---|---|
| Frontend | HTML5, CSS3, vanilla JavaScript (hls.js vendored locally for HLS) |
| Backend | Python 3.12, FastAPI, Uvicorn, Jinja2 |
| Reverse proxy | Caddy 2.10 |
| Database | SQLite (WAL mode, stdlib `sqlite3`) |
| Media | FFprobe (metadata), FFmpeg (poster frames, HLS remux) |
| Deployment | Docker Compose (2 containers: `app`, `caddy`) |
| Testing | Pytest, httpx, Playwright (Chromium) |
| Configuration | `.env` + `config/settings.yaml` + `config/scenarios.yaml` |

## 4. Requirements

* Linux (tested on Ubuntu 24.04), ~1 GB free RAM, a few hundred MB disk for the image and data.
* **Docker deployment:** Docker Engine with the Compose plugin.
* **Local (non-Docker) run / tests:** Python 3.12, `ffmpeg` (provides `ffprobe`), `python3-venv`.
* A directory of movies in a supported format: `.mp4 .mkv .avi .mov .webm .m4v .ts`.

```bash
sudo apt update && sudo apt install -y ffmpeg python3.12-venv docker.io docker-compose-v2
sudo usermod -aG docker "$USER"   # log out/in afterwards
```

## 5. Installation

```bash
git clone <this repository> piracy-website && cd piracy-website
cp .env.example .env
nano .env                       # set MEDIA_ROOT, ADMIN_PASSWORD, SECRET_KEY
```

The helper scripts, local runs and tests use a virtual environment:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium   # browser tests only
.venv/bin/python scripts/validate_environment.py  # pre-flight check: tools, config, media, hostnames
```

## 6. Configuration

Machine-specific values live in `.env` (never committed); behaviour lives in `config/`.

| Variable | Default | Meaning |
|---|---|---|
| `MEDIA_ROOT` | — (required) | Absolute path of the movie collection |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / — | Admin dashboard credentials (HTTP Basic) |
| `SECRET_KEY` | — (required) | Any long random string |
| `DATABASE_PATH` | `./data/mock_site.db` | SQLite file (relative to the repo) |
| `SCENARIO_MODE` | `deterministic` | `deterministic` or `randomized` |
| `SCENARIO_SEED` | `12345` | Seed for reproducible behaviour |
| `COUNTDOWN_SECONDS` | `10` | Mirror countdown length |
| `APP_ENV` | `development` | `production` refuses example credentials |
| `PUBLIC_PORT` | `80` | Port written into generated absolute URLs |
| `BIND_ADDRESS` / `HTTP_PORT` | `0.0.0.0` / `80` | Where Caddy listens on the host (Docker) |
| `APP_UID` / `APP_GID` | `1000` | User the app container runs as (must be able to read `MEDIA_ROOT`) |

Configuration is validated at startup; invalid values or an unavailable `MEDIA_ROOT` stop the
application with an explicit message — it never falls back to another directory. Full reference:
[docs/configuration.md](docs/configuration.md).

## 7. Media directory setup

Set `MEDIA_ROOT` to the collection, e.g.

```env
MEDIA_ROOT=/absolute/path/to/your/movies
```

* Sub-directories are scanned recursively; unsupported files (e.g. `.VOB`, `.txt`) are ignored.
* Docker mounts it **read-only** at `/media`; the app needs read permission only
  (`APP_UID` must be able to read the files).
* **Moving to another computer:** clone the repo, copy `.env.example` to `.env`, change `MEDIA_ROOT`
  (and `APP_UID`/`APP_GID` if your user id is not 1000), then `docker compose up -d --build`.
  No source code changes are needed. Slugs (`movie-001`, …) are assigned in case-insensitive path
  order on the first scan, so the same collection gets the same ids on every machine.

Optional operator metadata: place `<video name>.json` (keys `title, year, genre, language, description,
cast`) or a Kodi-style `<video name>.nfo` next to a file; local artwork `<video name>.jpg|png|webp`
(or `poster.jpg`/`folder.jpg` in a single-film directory) is used as the poster.

## 8. Domain resolution

All hostnames must resolve to the machine running Caddy. Either use the built-in DNS server or hosts files.

**Built-in DNS server (recommended for LAN clients):** set `COMPOSE_PROFILES=dns` and
`DNS_IP=<server LAN IP>` in `.env`, run `docker compose up -d --build`, then point clients (or the
router's DHCP) at `DNS_IP`. It answers every `*.test` name with `DNS_IP` and forwards everything else
to `DNS_UPSTREAM` (default `1.1.1.1`). Verify with
`python3 scripts/validate_environment.py --dns <server LAN IP>`. Client setup options
(router, `.test`-only split DNS on Linux/Windows): [USAGE.md §5](USAGE.md) and
[docs/deployment.md](docs/deployment.md).

**Hosts file:** print the line with:

```bash
.venv/bin/python scripts/validate_environment.py --print-hosts               # 127.0.0.1 ... (same machine)
.venv/bin/python scripts/validate_environment.py --print-hosts 192.168.1.50  # for other LAN machines
```

**Ubuntu / Linux:**
```bash
echo "127.0.0.1 filmhub.test www.filmhub.test catalog.filmhub.test admin.filmhub.test ads-one.test ads-two.test ads-three.test mirror-one.test mirror-two.test mirror-three.test stream-one.test stream-two.test shortlink-one.test shortlink-two.test tracker-one.test tracker-two.test" | sudo tee -a /etc/hosts
```

**Windows** (other LAN machines): open Notepad *as Administrator*, edit
`C:\Windows\System32\drivers\etc\hosts`, append the line printed with the server's LAN IP, save, then
run `ipconfig /flushdns` in an Administrator command prompt.

Domains: `filmhub.test`, `www.filmhub.test` (301 → filmhub.test), `catalog.filmhub.test`,
`admin.filmhub.test`, `ads-one/two/three.test`, `mirror-one/two/three.test`, `stream-one/two.test`,
`shortlink-one/two.test`, `tracker-one/two.test`. HTTP only; no public DNS or certificates.
Details and LAN firewall advice: [docs/deployment.md](docs/deployment.md).

## 9. Docker deployment

```bash
cp .env.example .env && nano .env      # MEDIA_ROOT, ADMIN_PASSWORD, SECRET_KEY
docker compose up -d --build           # build image, start app + caddy
docker compose ps                      # both services should become "healthy"
.venv/bin/python scripts/validate_environment.py --probe   # checks every hostname through Caddy
```

* `app` (FastAPI) is reachable only on the internal Compose network; only Caddy publishes a port.
* `MEDIA_ROOT` → `/media:ro`; `./data` (SQLite, posters, HLS cache) and `./logs` are bind mounts.
* Restart policy `unless-stopped`; health checks on both containers; container logs are capped
  (3 × 10 MB). The media collection is never part of the image or build context.

## 10. Starting and stopping

| Action | Command |
|---|---|
| Start (build if needed) | `docker compose up -d --build` |
| Stop | `docker compose down` |
| Restart app only | `docker compose restart app` |
| Logs | `docker compose logs -f app` / `docker compose logs -f caddy` |
| Status | `docker compose ps` |
| Local run without Docker | `.venv/bin/uvicorn --factory backend.main:create_app --host 127.0.0.1 --port 8000` (then use `PUBLIC_PORT=8000` and `curl -H 'Host: filmhub.test' http://127.0.0.1:8000/`) |

## 11. Media indexing

The app scans `MEDIA_ROOT` in the background at startup (only `stat` calls for unchanged files) and
from the dashboard (**Media → Rescan MEDIA_ROOT**). Manual scan:

```bash
.venv/bin/python scripts/scan_media.py              # scan + generate missing poster thumbnails
.venv/bin/python scripts/scan_media.py --no-posters
docker compose exec app python scripts/scan_media.py   # inside the container
```

The scanner detects new files, removed files (marked missing, slug never reused), changed files
(re-probed, edited metadata kept) and renamed/moved files (matched by a content fingerprint).
FFprobe provides duration, resolution, codecs, frame rate and bit rate. Posters: local artwork →
FFmpeg frame thumbnail (stored in `data/posters`) → generated placeholder.

## 12. Administration dashboard

`http://admin.filmhub.test/` — HTTP Basic auth (`ADMIN_USERNAME`/`ADMIN_PASSWORD`), served on its own
hostname and, through Caddy, only to private-network clients. Sections:

* **Overview** – indexed/available/missing movies, requests, redirects, ad/download/streaming requests,
  HTTP errors, status codes, events, last scan.
* **Media** – collection table, rescan, enable/disable, metadata editor, poster upload / thumbnail
  regeneration, technical properties.
* **Scenarios** – every value of `scenarios.yaml` (weights, probabilities, countdown, popups, redirect
  depth, JavaScript, mirror availability, failure probabilities, seed, mode); reset to file defaults.
* **Requests / Redirects / Sessions / Events** – live monitors (filters, auto-refresh).
* **Ground truth** – per-movie view and the JSON API under `/api/ground-truth/…` (see
  [docs/scenarios.md](docs/scenarios.md#ground-truth-api)).

## 13. Scenario configuration

`config/scenarios.yaml` defines weights for 12 download behaviours, 5 link presentations, 6 popup
types, 8 redirect kinds, ad final destinations, 3 streaming players and page-level failure
probabilities. **Deterministic mode**: one seed → identical behaviour for every visitor and every run.
**Randomized mode**: each session gets its own stored seed → behaviour varies between sessions but stays
coherent within a session. Changes made in the dashboard are stored in SQLite and apply immediately.
Full catalogue: [docs/scenarios.md](docs/scenarios.md).

## 14. Testing

```bash
.venv/bin/python -m pytest tests/unit                  # fast, no media needed
.venv/bin/python -m pytest tests                       # everything (starts a private server on the real MEDIA_ROOT)
FILMHUB_TEST_PORT=80 .venv/bin/python -m pytest tests/integration tests/browser   # against the running Docker stack
.venv/bin/python scripts/benchmark.py --mode docker    # resource measurements
```

The suite does not need `/etc/hosts` entries: HTTP tests send the `Host` header and Chromium maps
`*.test` to 127.0.0.1. See [docs/testing.md](docs/testing.md) for coverage and latest results.

## 15. Troubleshooting

| Symptom | Fix |
|---|---|
| `MEDIA_ROOT does not exist` at startup | Mount the drive / fix the path in `.env`; restart. |
| `docker compose up`: *required variable … is missing* | Set `MEDIA_ROOT`, `ADMIN_PASSWORD`, `SECRET_KEY` in `.env`. |
| App container unhealthy, `Permission denied` on media | Set `APP_UID`/`APP_GID` to a user that can read `MEDIA_ROOT` (`id -u`). |
| Browser shows "Unknown host" (421) | The hostname is not one of the configured domains, or a typo in the hosts file. |
| Browser cannot reach `filmhub.test` | Name does not resolve on that client; check `getent hosts filmhub.test`. With the DNS server: `nslookup filmhub.test <DNS_IP>`. |
| `dns` container does not start | `DNS_IP` is not this machine's LAN IP, or port 53 on it is taken (`sudo ss -lunp 'sport = :53'`). |
| Port 80 already in use | Set `HTTP_PORT=8080` (and links will include `:8080`). |
| Posters are placeholders | Thumbnails are generated in the background after a scan; check `docker compose logs app`. |
| Watch page plays no video | Browser lacks the codec (HEVC/AVI/MKV are served as-is, never transcoded). |
| HLS returns 503 | Only H.264 + AAC/MP3 sources can be remuxed; the page falls back to the direct player. |
| Admin returns 403 through Caddy | Admin is restricted to private-network clients. |

More in [docs/deployment.md](docs/deployment.md#troubleshooting).
