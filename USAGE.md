# Usage guide

Step-by-step instructions for getting FilmHub running on an Ubuntu machine, and for stopping,
restarting and updating it. Run every command from the repository directory unless stated otherwise.

* [1. Install the prerequisites](#1-install-the-prerequisites)
* [2. Clone the repository](#2-clone-the-repository)
* [3. Configure `.env`](#3-configure-env)
* [4. Start the server](#4-start-the-server)
* [5. Make the hostnames resolve](#5-make-the-hostnames-resolve)
* [6. Open the site](#6-open-the-site)
* [7. Stop the server](#7-stop-the-server)
* [8. Restart the server](#8-restart-the-server)
* [9. Update after code changes](#9-update-after-code-changes)
* [10. Optional: Python tools and tests](#10-optional-python-tools-and-tests)
* [11. Optional: run without Docker](#11-optional-run-without-docker)
* [12. Common problems](#12-common-problems)

---

## 1. Install the prerequisites

```bash
sudo apt update
sudo apt install -y git docker.io docker-compose-v2
sudo usermod -aG docker "$USER"
```

Log out and back in (or reboot) so the `docker` group takes effect, then check:

```bash
docker --version
docker compose version
docker run --rm hello-world
```

If `docker run` says *permission denied*, the group change has not taken effect yet.

FFmpeg and Python are **not** needed on the host for normal use. The Docker image contains its own
FFmpeg. You only need them for the optional tools in [section 10](#10-optional-python-tools-and-tests).

## 2. Clone the repository

```bash
git clone <repository url> piracy-website
cd piracy-website
```

## 3. Configure `.env`

```bash
cp .env.example .env
nano .env
```

Change at least these values:

| Variable | What to put |
|---|---|
| `MEDIA_ROOT` | Absolute path of the folder holding your movies, e.g. the mount point of the drive. Subfolders are included. |
| `ADMIN_PASSWORD` | Password for the admin dashboard. |
| `SECRET_KEY` | A long random string. Generate one with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` |
| `APP_UID` / `APP_GID` | Output of `id -u` and `id -g` for a user who can read `MEDIA_ROOT` (usually `1000`). |
| `BIND_ADDRESS` | `0.0.0.0` = reachable from the whole LAN; `127.0.0.1` = this machine only. |

Check that the media folder exists and is readable:

```bash
source .env && ls "$MEDIA_ROOT" | head
```

The media is mounted **read-only** and is never copied, renamed or modified.

## 4. Start the server

```bash
docker compose up -d --build
```

* `--build` builds the app image. It is only needed the first time and after code changes.
* `-d` runs the containers in the background, so you can close the terminal.

Check that both containers are healthy (this takes about 10 seconds):

```bash
docker compose ps
```

```text
NAME              ...   STATUS
filmhub-app-1     ...   Up 15 seconds (healthy)
filmhub-caddy-1   ...   Up 15 seconds (healthy)
```

On the first start the app scans `MEDIA_ROOT` and generates a poster for each movie in the
background. Follow the progress with:

```bash
docker compose logs -f app       # Ctrl+C stops following; the server keeps running
```

The containers have `restart: unless-stopped`, so they also come back automatically after a reboot
until you stop them (section 7).

## 5. Make the hostnames resolve

The site serves 17 hostnames (`filmhub.test`, `mirror-one.test`, `ads-two.test`, ...) on one port and
tells them apart by the name in the address bar. Opening the bare IP (`http://127.0.0.1/` or
`http://192.168.x.x/`) shows **"Unknown host" (421)**. This is expected.

Every computer that should open the site must resolve these names to the server. There are two
ways; use **A** for a LAN with several computers and **B** for a quick single-machine setup. For an Ubuntu
client whose server is on another PC, **C** is the most reliable.

### A. Built-in DNS server (recommended for LAN clients)

The stack contains an optional DNS server (`dns` service, dnsmasq). It answers every `*.test`
name with the server's IP and forwards all other names to normal DNS, so clients keep internet access.

1. Give the server a fixed LAN IP (a DHCP reservation in your router), then find it with `hostname -I`
   (the first address, usually `192.168.x.x`).
2. Add to `.env`:

   ```bash
   COMPOSE_PROFILES=dns
   DNS_IP=192.168.1.50        # the server's LAN IP from step 1
   DNS_UPSTREAM=1.1.1.1       # optional: where other lookups go (your router's IP also works)
   ```

3. Start it: `docker compose up -d --build`. `docker compose ps` now also lists `dns`.
4. Firewall: Docker-published ports bypass ufw, so normally nothing is needed. Other firewalls
   (or a router with client isolation) must allow UDP/TCP port 53 to the server.
5. Check it from any machine:

   ```bash
   nslookup filmhub.test 192.168.1.50                                       # Linux / Windows
   python3 scripts/validate_environment.py --dns 192.168.1.50              # all hostnames at once
   ```

Then point the clients at it. Pick **one**:

| Option | How | Note |
|---|---|---|
| Whole LAN | Router admin page → DHCP / LAN settings → *DNS server* = `192.168.1.50`. Clients pick it up on reconnect. | If the server is off, these clients lose **all** DNS. |
| One client, `.test` only (safest) | **Linux:** `sudo resolvectl dns <iface> 192.168.1.50 && sudo resolvectl domain <iface> '~test'` (lasts until reconnect; for a permanent setting add the DNS server and the search domain `~test` to the connection in NetworkManager). **Windows** (Administrator PowerShell): `Add-DnsClientNrptRule -Namespace ".test" -NameServers "192.168.1.50"` | Only `*.test` lookups go to the server; nothing else changes. |
| One client, all DNS | Network settings → DNS server = `192.168.1.50`. | Same caveat as "Whole LAN" for that client. |

Undo: remove the router setting, run `sudo resolvectl revert <iface>` (Linux), or
`Get-DnsClientNrptRule | Where Namespace -eq ".test" | Remove-DnsClientNrptRule -Force` (Windows).
To stop the DNS server, remove `COMPOSE_PROFILES=dns` from `.env` and run `docker compose --profile dns stop dns`.

### B. Hosts file (single machine or a few clients)

Print the line to add:

```bash
docker compose exec app python scripts/validate_environment.py --print-hosts               # this machine
docker compose exec app python scripts/validate_environment.py --print-hosts 192.168.1.50  # other LAN PCs: use the server's IP
```

**Ubuntu / Linux client:** add the printed line, then verify:

```bash
echo "<printed line>" | sudo tee -a /etc/hosts
getent hosts filmhub.test
```

**Windows client:**

1. Run Notepad as Administrator.
2. Open `C:\Windows\System32\drivers\etc\hosts`.
3. Append the printed line (with the server's LAN IP) and save.
4. In an Administrator command prompt run `ipconfig /flushdns`, then `ping filmhub.test`.

To undo it later, delete that line from the hosts file again.

### C. Ubuntu client with a local `.test` forwarder (most reliable, server on another machine)

> **Use this when the server runs on another PC (example: `192.168.29.136`) and this Ubuntu client must
> keep working internet even when that server is off.** It forwards **only** `*.test` to the server.
> All other names keep using your router's DNS, so nothing else is affected.

Why not the one-line `resolvectl dns <iface> <server>` from option A? That adds the server to the
connection's DNS list **next to** the router's DNS. `systemd-resolved` then switches between them after a
timeout, and when it lands on the router, `.test` returns "not found" even though the server is fine.
Pinning the server as the *only* DNS fixes that but kills all DNS whenever the server is off. This
setup avoids both problems.

**Step 0: remove old workarounds (the hosts file wins over DNS).**

```bash
grep test /etc/hosts                       # any line like "127.0.0.1 filmhub.test ..." must go
sudo sed -i.bak '/filmhub\.test/d' /etc/hosts   # deletes it, backup in /etc/hosts.bak
```

If you had pinned DNS on the connection earlier, reset it (replace `<connection>` with the name from
`nmcli con show --active`):

```bash
nmcli con mod <connection> ipv4.dns '' ipv4.dns-search '' ipv4.ignore-auto-dns no ipv6.ignore-auto-dns no
nmcli con up <connection>
```

**Step 1: the forwarder config.** Replace `192.168.29.136` with your server's IP everywhere below.

```bash
sudo tee /etc/test-dnsmasq.conf >/dev/null <<'CONF'
port=5300
listen-address=127.0.0.1
bind-interfaces
no-resolv
no-hosts
cache-size=0
server=/test/192.168.29.136
CONF
```

Port 5300 is used because 5353 is taken by mDNS (avahi). `/usr/sbin/dnsmasq` comes with
`dnsmasq-base`, which Ubuntu Desktop already has (`sudo apt install dnsmasq-base` otherwise).
Do **not** install or enable the full `dnsmasq` service; it would fight for port 53.

**Step 2: run it as a service (starts at boot, restarts on failure).**

```bash
sudo tee /etc/systemd/system/test-dnsmasq.service >/dev/null <<'UNIT'
[Unit]
Description=Local forwarder for .test -> FilmHub DNS
After=network.target
Before=systemd-resolved.service

[Service]
ExecStart=/usr/sbin/dnsmasq --keep-in-foreground --conf-file=/etc/test-dnsmasq.conf --user=nobody --pid-file=
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now test-dnsmasq
```

**Step 3: tell `systemd-resolved` to send only `.test` to it.**

```bash
sudo mkdir -p /etc/systemd/resolved.conf.d
sudo tee /etc/systemd/resolved.conf.d/test-split.conf >/dev/null <<'CONF'
[Resolve]
DNS=127.0.0.1:5300
Domains=~test
CONF
sudo systemctl restart systemd-resolved
```

**Step 4: verify.**

```bash
systemctl is-active test-dnsmasq        # active
resolvectl status | head -8             # Global: DNS Servers 127.0.0.1:5300, DNS Domain ~test
getent hosts filmhub.test               # -> the server's IP
curl -I http://filmhub.test/            # HTTP 200
getent hosts example.com                # internet still resolves
```

Check the "server is off" case: `.test` fails right away while `example.com` still resolves. Stop the
server's `dns` container (or block it with `sudo iptables -I OUTPUT -d <server-ip> -p udp --dport 53 -j DROP`
and delete the rule with `-D` afterwards) to see it.

**Caveats and maintenance**

* The forwarder keeps no records. While the server is down, `.test` sites do not load; they work again
  as soon as it is back.
* If the server's IP changes, edit `server=/test/<ip>` in `/etc/test-dnsmasq.conf` and run
  `sudo systemctl restart test-dnsmasq`. A DHCP reservation for the server avoids this.
* Browsers with "Secure DNS" (DNS-over-HTTPS) bypass this; turn it off for the browser.

**Undo everything:**

```bash
sudo systemctl disable --now test-dnsmasq
sudo rm /etc/systemd/system/test-dnsmasq.service /etc/test-dnsmasq.conf /etc/systemd/resolved.conf.d/test-split.conf
sudo systemctl daemon-reload && sudo systemctl restart systemd-resolved
```

## 6. Open the site

Start here:

| What | URL |
|---|---|
| Movie website | <http://filmhub.test/> |
| Catalogue | <http://catalog.filmhub.test/> |
| Admin dashboard | <http://admin.filmhub.test/> (user `ADMIN_USERNAME`, password `ADMIN_PASSWORD` from `.env`) |

### All sites

All of these run in the same server and are reached by following links from `filmhub.test`. Each
one also has its own home page, so you can open any of them directly.

| Site | Simulates | Main paths |
|---|---|---|
| <http://filmhub.test/> | The piracy movie site: home, movie pages, search, watch page | `/movie/<id>`, `/watch/<id>`, `/search?q=`, `/browse`, `/latest`, `/genres`, `/top-rated`, `/sitemap.xml`, `/robots.txt` |
| <http://www.filmhub.test/> | Alias of the main site | Always answers `301` → `filmhub.test` |
| <http://catalog.filmhub.test/> | Full catalogue with filters, sorting and pages | `/`, `/genre/<g>`, `/year/<y>`, `/language/<l>`, `/quality/<q>` |
| <http://admin.filmhub.test/> | **Not part of the fake site.** Admin dashboard and ground-truth API, password protected, LAN only | `/`, `/media`, `/scenarios`, `/requests`, `/redirects`, `/sessions`, `/events`, `/ground-truth/<id>`, `/api/...` |
| <http://mirror-one.test/> | Download host "FastFile" (Download Mirror 1) | `/download/<id>`, `/wait/<id>`, `/dl/<token>`, `/files/<id>/<file>` |
| <http://mirror-two.test/> | Download host "MegaDrop" (Download Mirror 2) | same as mirror-one, different page layout |
| <http://mirror-three.test/> | Download host "UploadVault" (Download Mirror 3) | same as mirror-one, different page layout |
| <http://stream-one.test/> | Video host for the direct and HLS players | `/media/<id>` (original file, Range support), `/hls/<id>/index.m3u8` |
| <http://stream-two.test/> | Video host for the embedded (iframe) player | `/embed/<id>`, `/media/<id>` |
| <http://ads-one.test/> | Advertisement network 1 | `/r/<chain>/<hop>` (redirect hops), `/creative/...svg` (banners), `/landing/<campaign>`, `/pop/<chain>` (popups) |
| <http://ads-two.test/> | Advertisement network 2 | same as ads-one |
| <http://ads-three.test/> | Advertisement network 3, also serves the ad iframes | same as ads-one, plus `/frame/<chain>` |
| <http://shortlink-one.test/> | Link shortener (direct `301` or a 5-second "Get Link" page) | `/<code>` |
| <http://shortlink-two.test/> | Link shortener 2 | `/<code>` |
| <http://tracker-one.test/> | Tracking script loaded by every page | `/t.js` |
| <http://tracker-two.test/> | Tracking collector | `/pixel.gif`, `/collect` |

There is also `dead-ads.invalid`. It is deliberately **not** served and not in the hosts file: some ad
redirect chains end there to simulate a dead advertisement domain. Do not add it to the hosts file.

Movie ids look like `movie-001`. Which download behaviour, link style, player and ads each movie gets
is set by the scenario engine. See [docs/scenarios.md](docs/scenarios.md), or the admin page `http://admin.filmhub.test/ground-truth/<id>`.
**Ground truth** page.

Type the `http://` the first time, otherwise the browser may search for the name instead. If the
page still does not load, turn off any browser proxy or "secure DNS / DNS over HTTPS" setting, or try
a private window.

Quick check from the terminal:

```bash
curl -I http://filmhub.test/     # HTTP/1.1 200 OK
```

## 7. Stop the server

```bash
docker compose down
```

This stops and removes both containers. It **keeps** everything that matters:

* the database, posters and generated HLS files in `./data`
* the logs in `./logs`
* your media (never touched)

Check that nothing is running any more:

```bash
docker compose ps        # empty list
```

Other ways to stop:

| Command | Effect |
|---|---|
| `docker compose stop` | Pauses the containers without removing them. `docker compose start` resumes them. |
| `docker compose down` | Stops and removes the containers (recommended). Data is kept. |
| `docker compose down --rmi local` | Same, and also deletes the built app image (frees about 880 MB; the next start rebuilds it). |
| `docker compose down && rm -rf data/* logs/*` | Full reset: deletes the database, posters and logs. The next start rescans from scratch. Media is untouched. |

After `docker compose down` the server stays off, including after a reboot, until you start it again.

## 8. Restart the server

```bash
docker compose restart           # restart both containers
docker compose restart app       # restart only the app (e.g. after editing config/*.yaml)
```

`restart` does **not** re-read `.env`. After changing `.env` (e.g. a new password or `MEDIA_ROOT`),
recreate the containers instead:

```bash
docker compose up -d
```

To start again after a `docker compose down`:

```bash
docker compose up -d
```

| You changed | Run |
|---|---|
| Nothing (just want a fresh process) | `docker compose restart` |
| `config/settings.yaml`, `config/scenarios.yaml` | `docker compose restart app` |
| `proxy/Caddyfile` | `docker compose restart caddy` |
| `.env` | `docker compose up -d` |
| Python code, templates, `requirements.txt`, `Dockerfile` | `docker compose up -d --build` |
| Movies added/removed in `MEDIA_ROOT` | Dashboard **Media → Rescan**, or `docker compose exec app python scripts/scan_media.py` |

Scenario settings changed in the dashboard take effect immediately and need no restart.

## 9. Update after code changes

```bash
git pull
docker compose up -d --build
```

The database is kept, and movies keep their ids (`movie-001`, ...).

## 10. Optional: Python tools and tests

These run on the host and need Python 3.12 and FFmpeg:

```bash
sudo apt install -y python3.12-venv ffmpeg
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium        # only for browser tests
```

| Task | Command |
|---|---|
| Check the configuration and probe the running site | `.venv/bin/python scripts/validate_environment.py --probe` |
| Unit tests | `.venv/bin/python -m pytest tests/unit` |
| Full test suite (starts its own private server on a random port) | `.venv/bin/python -m pytest` |
| Tests against the running Docker site | `FILMHUB_TEST_PORT=80 .venv/bin/python -m pytest tests/integration tests/browser` |
| Benchmark the running Docker site | `.venv/bin/python scripts/benchmark.py --mode docker` |

Running tests against the running site resets scenario changes made in the dashboard and adds rows
to the logs.

## 11. Optional: run without Docker

Useful for development. Requires the Python setup from section 10.

**Start** (stop the Docker stack first if it uses the same media/database):

```bash
.venv/bin/python scripts/scan_media.py
PUBLIC_PORT=8000 .venv/bin/uvicorn --factory backend.main:create_app --host 127.0.0.1 --port 8000
```

With the names resolving (section 5) open <http://filmhub.test:8000/>. Without them use
`curl -H 'Host: filmhub.test' http://127.0.0.1:8000/`.

**Stop:** press `Ctrl+C` in that terminal.

**Restart:** press `Ctrl+C`, then run the `uvicorn` command again. Add `--reload` to restart
automatically whenever a Python file changes.

## 12. Common problems

| Symptom | Fix |
|---|---|
| "Unknown host" (421) page | You opened the IP address. Make the names resolve (section 5) and use `http://filmhub.test/`. |
| Browser: "site can't be reached" for `filmhub.test` | That computer does not resolve the name, or resolves it to the wrong IP. Check with `getent hosts filmhub.test` (Linux) or `ping filmhub.test` (Windows). With the DNS server: `nslookup filmhub.test <server IP>` must answer; if it does, the client is not using that DNS server yet. |
| Works on the server, not from other PCs | Their hosts line / `DNS_IP` must be the server's LAN IP, not `127.0.0.1`. `BIND_ADDRESS` must be `0.0.0.0` or that LAN IP. Check the server's firewall. |
| `dns` container fails: "address already in use" / "cannot assign requested address" | `DNS_IP` is not an address of this machine (`hostname -I`), or another DNS server already listens on it (`sudo ss -lunp 'sport = :53'`). |
| `nslookup filmhub.test <server IP>` times out | `dns` not running (`docker compose ps`), `COMPOSE_PROFILES=dns` missing, or a firewall blocks port 53 (step A.4). |
| Browser still opens a search page for `filmhub.test` | Chrome/Edge "Secure DNS" (DNS-over-HTTPS) bypasses the LAN DNS server. Turn it off (Settings → Privacy → Security → Use secure DNS), or use the `.test`-only option. |
| `docker compose up` fails with "port is already allocated" | Something else uses port 80 (`sudo ss -ltnp 'sport = :80'`). Stop it, or set `HTTP_PORT=8080` in `.env` and use `http://filmhub.test:8080/`. |
| `app` container is not healthy | `docker compose logs app`. Usually a wrong `MEDIA_ROOT` (drive not mounted) or a missing `.env` value. |
| 0 movies shown | `MEDIA_ROOT` is wrong or unreadable by `APP_UID`, or the file types are not in `media.extensions` (`config/settings.yaml`). |
| Admin asks for a password repeatedly | Wrong credentials. They come from `.env`; after changing them run `docker compose up -d`. |
| Video does not play | The browser lacks the codec (HEVC, old AVI). Files are never transcoded. |

More detail: [docs/deployment.md](docs/deployment.md), [docs/configuration.md](docs/configuration.md).
