# Deployment

Target: an older Ubuntu PC (i5 3rd gen, 12 GB RAM) on a private LAN. Two containers: `caddy` (port 80)
and `app` (FastAPI, internal network only).

## 1. Prepare the machine (Ubuntu)

```bash
sudo apt update
sudo apt install -y git ffmpeg python3.12-venv docker.io docker-compose-v2
sudo usermod -aG docker "$USER"     # then log out and back in
docker compose version
```

`ffmpeg`/Python are only needed on the host for local runs, the validator and tests; the Docker image
contains its own FFmpeg.

## 2. Get the code and configure

```bash
git clone <repository url> piracy-website
cd piracy-website
cp .env.example .env
```

Edit `.env`:

```env
MEDIA_ROOT=/absolute/path/to/your/movies
ADMIN_PASSWORD=<choose one>
SECRET_KEY=<output of: python3 -c 'import secrets; print(secrets.token_urlsafe(32))'>
APP_UID=1000            # `id -u` of a user that can read MEDIA_ROOT
APP_GID=1000            # `id -g`
```

Check permissions: `ls -ld "$MEDIA_ROOT"` must allow read + execute for that uid.

## 3. Start

```bash
docker compose up -d --build
docker compose ps            # app and caddy -> (healthy)
docker compose logs -f app   # first start: scan + poster thumbnails run in the background
```

On the first start the app indexes the collection (≈14 s for 100 files on the reference machine;
ffprobe reads only headers) and then extracts one poster frame per movie in the background.

## 4. Hostname resolution

Every client (including the server itself, if you browse there) must resolve the hostnames to the
server. Use the built-in DNS server (4a) for LAN clients, or hosts files (4b).

### 4a. Built-in DNS server (dnsmasq)

`docker-compose.yml` has an optional `dns` service in the `dns` profile (image built from
`proxy/dnsmasq.Dockerfile`, config `proxy/dnsmasq.conf`):

* `*.test` → `DNS_IP` (wildcard, so new hosts in `config/settings.yaml` need no DNS change; names
  that Caddy does not know get its 421 page). `.test` is never forwarded.
* `*.invalid` (the simulated `dead-ads.invalid`) → NXDOMAIN, answered locally.
* Everything else → forwarded to `DNS_UPSTREAM` (default `1.1.1.1`) and cached.
* Port 53 (UDP+TCP) is published on `DNS_IP` only. systemd-resolved keeps `127.0.0.53:53`, so it
  does not need to be disabled.

Enable it in `.env` and start:

```bash
COMPOSE_PROFILES=dns
DNS_IP=192.168.1.50          # this machine's LAN IP (hostname -I); give it a DHCP reservation
DNS_UPSTREAM=1.1.1.1         # optional
```

```bash
docker compose up -d --build
docker compose ps                                          # dns -> (healthy)
python3 scripts/validate_environment.py --dns 192.168.1.50 # queries every hostname directly
docker compose logs -f dns                                 # every query is logged
```

No ufw rule is needed (Docker-published ports bypass ufw's INPUT chain, see §5); `DNS_IP` limits it to
the LAN interface.

Point clients at it, one of:

* *Router:* set the DHCP DNS server to `DNS_IP`; every LAN device uses it after reconnecting. Devices
  lose all DNS while the server is off.
* *Ubuntu client, `.test` only:* `sudo resolvectl dns <iface> 192.168.1.50` and
  `sudo resolvectl domain <iface> '~test'` (temporary), or permanently:
  `nmcli con mod <connection> ipv4.dns 192.168.1.50 ipv4.dns-search '~test' && nmcli con up <connection>`.
* *Windows client, `.test` only* (Administrator PowerShell):
  `Add-DnsClientNrptRule -Namespace ".test" -NameServers "192.168.1.50"`; check with
  `Resolve-DnsName filmhub.test`.
* Browsers with DNS-over-HTTPS ("Secure DNS") enabled bypass the LAN resolver; disable it on clients.

*Crawler in Docker on the same host:* add `dns: [192.168.1.50]` to its compose service (or keep the
`extra_hosts` entries below).

### 4b. Hosts files

```bash
.venv/bin/python scripts/validate_environment.py --print-hosts                 # same machine
.venv/bin/python scripts/validate_environment.py --print-hosts 192.168.1.50    # server's LAN IP
```

*Ubuntu client:* `echo "<line>" | sudo tee -a /etc/hosts`, verify with `getent hosts filmhub.test`.

*Windows client:* run Notepad as Administrator → open `C:\Windows\System32\drivers\etc\hosts` →
append the line → save → `ipconfig /flushdns` in an Administrator prompt → `ping filmhub.test`.

*Crawler in Docker on the same host:* add `extra_hosts` entries (`filmhub.test:host-gateway`, …) to the
crawler's compose service, or point it at the host's LAN IP.

*Browser automation without hosts file:* Chromium accepts
`--host-resolver-rules="MAP *.test 127.0.0.1"` (this is what the test suite uses).

### 4c. Ubuntu client with a local `.test` forwarder

For a client whose server is on another PC and that must keep internet DNS while the server is off: a
local dnsmasq (`127.0.0.1:5300`) forwards only `*.test` to the server and `systemd-resolved` routes
`~test` to it. Exact manual steps, verification and undo: [USAGE.md §5 C](../USAGE.md).

## 5. Keep it on the LAN

* Caddy publishes `${BIND_ADDRESS}:${HTTP_PORT}` (default `0.0.0.0:80`). To restrict it to one
  interface set `BIND_ADDRESS` to the server's LAN IP (or `127.0.0.1` for single-machine use).
* Do **not** port-forward port 80 on your router.
* Optional firewall: `sudo ufw allow from 192.168.1.0/24 to any port 80 proto tcp` (Docker-published
  ports bypass ufw's INPUT chain, so prefer `BIND_ADDRESS` for real isolation).
* FastAPI is never published; `admin.filmhub.test` additionally answers only private-network clients
  through Caddy and always requires HTTP Basic auth.

## 6. Verify

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # once
.venv/bin/python -m playwright install chromium                                    # browser tests
.venv/bin/python scripts/validate_environment.py --probe
FILMHUB_TEST_PORT=80 .venv/bin/python -m pytest tests/integration tests/browser   # full suite through Caddy
```

## 7. Operations

| Task | Command |
|---|---|
| Stop / start | `docker compose down` / `docker compose up -d` |
| Update after `git pull` | `docker compose up -d --build` |
| Rescan media | dashboard **Media → Rescan**, or `docker compose exec app python scripts/scan_media.py` |
| Backup state | copy `data/mock_site.db` (+ `data/posters/uploads`) while stopped |
| Reset all state | `docker compose down && rm -rf data/* logs/*` (media is untouched) |
| Disk usage | `du -sh data logs`; HLS cache is limited by `hls.cache_max_items` × `hls.max_duration_seconds` |

## 8. Moving to another computer

1. Clone the repository on the new machine.
2. `cp .env.example .env` and set `MEDIA_ROOT` (and `APP_UID/APP_GID`, passwords).
3. `docker compose up -d --build`, add hosts entries, run `scripts/validate_environment.py --probe`.

No code changes are required. The database is per machine (`./data`); slugs are assigned by
case-insensitive relative path on the first scan, so an identical collection gets identical ids.
To keep manually edited metadata, copy `data/mock_site.db` along (paths are stored relative to
`MEDIA_ROOT`, so a different mount point is fine).

## Local run without Docker

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/scan_media.py
PUBLIC_PORT=8000 .venv/bin/uvicorn --factory backend.main:create_app --host 127.0.0.1 --port 8000
curl -H 'Host: filmhub.test' http://127.0.0.1:8000/
```

Without Caddy the app also serves `/static/*` itself and redirects `www.filmhub.test`.

## Troubleshooting

| Problem | Cause / fix |
|---|---|
| App exits with `MEDIA_ROOT does not exist` | Drive not mounted or wrong path. `ls "$MEDIA_ROOT"`, fix `.env`, `docker compose up -d`. |
| `docker compose` complains about required variables | `MEDIA_ROOT`, `ADMIN_PASSWORD`, `SECRET_KEY` must be set in `.env`. |
| `app` unhealthy | `docker compose logs app`; usually configuration or permissions. |
| 0 movies indexed | Extensions not in `media.extensions`, or files unreadable by `APP_UID`. |
| `Permission denied` writing `data/` | `sudo chown -R $(id -u):$(id -g) data logs` or set `APP_UID/APP_GID`. |
| Port 80 in use | `sudo ss -ltnp 'sport = :80'`; set `HTTP_PORT=8080` (URLs then include `:8080`). |
| Pages load but links point to `:8000` | `PUBLIC_PORT` must equal the port clients use (Compose sets it from `HTTP_PORT`). |
| "Unknown host" 421 | Hostname typo or not configured in `settings.yaml`/Caddyfile. |
| Admin 403 | Request did not come from a private IP range (Caddy rule). |
| Video does not play | The browser lacks the codec (HEVC, MPEG-4 ASF in AVI, AC3/EAC3 audio). Files are never transcoded; HLS needs H.264+AAC/MP3. |
| Disk filling | Lower `logging.*_max_rows`/`retention_days`, `hls.cache_max_items`; container logs are capped at 30 MB each. |
