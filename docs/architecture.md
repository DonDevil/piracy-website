# Architecture

## Components

```text
piracy-website/
├── backend/
│   ├── main.py                 app factory, Host dispatch, logging/session ASGI middleware, lifespan
│   ├── config.py               .env + YAML loading and validation (pydantic models)
│   ├── database.py             SQLite schema, per-thread connections (WAL)
│   ├── context.py              service container + request helpers (render, visitor, tag)
│   ├── routes/
│   │   ├── website.py          filmhub.test (home, movie, watch, search, browse, latest, posters, sitemap)
│   │   ├── catalogue.py        catalog.filmhub.test (filters, sorting, pagination)
│   │   ├── downloads.py        mirror-*.test (entry, countdown, button API, tokens, files)
│   │   ├── streaming.py        stream-*.test (media with Range, embed player, HLS)
│   │   ├── advertisements.py   ads-*.test (creatives, iframes, landing, popups) + tracker-*.test
│   │   ├── redirects.py        redirect hops (/r/<chain>/<hop>) + shortlink-*.test
│   │   ├── admin.py            admin.filmhub.test dashboard (HTTP Basic)
│   │   ├── api.py              admin JSON API incl. ground truth
│   │   └── common.py           themed errors, client event beacon, slow/aborted responses
│   ├── services/
│   │   ├── media_scanner.py    recursive read-only scan, change/rename/removal detection, posters
│   │   ├── metadata_extractor.py filename parsing, ffprobe, sidecars, thumbnails, placeholders
│   │   ├── scenario_engine.py  seeded assignments, config overrides
│   │   ├── site_model.py       page plans shared by templates and ground truth
│   │   ├── redirect_engine.py  redirect-chain and shortlink plans
│   │   ├── session_manager.py  visitor sessions across hostnames
│   │   ├── event_logger.py     batched writer thread for requests/events/redirects + retention
│   │   ├── ground_truth.py     expected pages/links/redirects/media/failures
│   │   ├── media_delivery.py   HEAD/Range/206/304 streaming responses
│   │   ├── hls.py              on-demand HLS remux with LRU/TTL cache
│   │   ├── catalog.py          listing/search/facet queries
│   │   └── urls.py             absolute URL builder (scheme/port aware)
│   └── templates/              site/, catalog/, mirror/ (3 brands), ads/, stream/, shortlink/, admin/, common/
├── frontend/static/            css/, js/ (site.js, mirror.js, player.js, vendor/hls.light.min.js), images/
├── proxy/Caddyfile             hostname routing
├── config/                     settings.yaml, scenarios.yaml
├── scripts/                    scan_media.py, validate_environment.py, benchmark.py
├── tests/                      unit/, integration/, browser/ (Playwright), expected_results/
└── docs/
```

The suggested `backend/models/` package was not created: there is no ORM, and the few data shapes
are plain dicts/dataclasses next to the code using them. `routes/common.py`, `services/site_model.py`,
`services/catalog.py`, `services/ground_truth.py`, `services/media_delivery.py`, `services/hls.py`
and `services/urls.py` were added because each holds logic shared by several hosts.

## Request flow

1. Caddy matches the `Host` header. `/static/*` is answered from `frontend/static`; everything else is
   proxied to `app:8000` with the original Host. `www.filmhub.test` is redirected (301) by Caddy;
   `admin.filmhub.test` is limited to private-network clients; unknown hosts get 421.
2. `SiteMiddleware` (pure ASGI) resolves the visitor session from the `fhsid` cookie or a `?s=` parameter,
   adds `Set-Cookie` when needed, counts response bytes and queues a `request_log` row
   (host, path, status, referer, UA, session, scenario id, redirect target, duration, bytes, Range).
3. Starlette `Host` routes dispatch to one FastAPI sub-app per role.
4. Handlers read the visitor's **assignment** from the scenario engine, build a **page plan** in
   `SiteModel`, render it with Jinja2 and tag the request with a scenario id.

## Key design decisions

* **One process for all hostnames.** All roles share the database, session store and scenario engine,
  which keeps cross-host behaviour coherent and the footprint small (≈60 MB RSS idle). Uvicorn runs a
  single worker; this is sufficient for crawler testing on an older machine (see measurements in
  [testing.md](testing.md)).
* **Single source of truth for links.** `SiteModel` computes every link a page shows (mirror URLs and
  their presentation, ad chain entries, popups, stream URLs, related movies). Templates render that plan
  and the ground-truth API serialises the *same* plan, so they cannot drift apart. A regression test
  compares stored redirect plans with ground-truth plans.
* **Deterministic randomness.** Every decision uses `random.Random("<seed>:<subject>:<category>")`
  (SHA-512 seeding, independent of `PYTHONHASHSEED`). Draws happen in a fixed order even for disabled
  features, so toggling one feature does not reshuffle the others.
* **Redirect chains as stored plans.** A chain id is a hash of every input (seed, page, slot, movie,
  config hash, public origin). The plan is upserted the first time a process serves it, so any host can
  answer `/r/<id>/<hop>` and stale plans from older runs are replaced.
* **Sessions across hosts.** Cookies are per hostname, so cross-host links carry `?s=<session id>` in
  randomized mode; the receiving host adopts that session and sets its own cookie.
* **Writes off the request path.** Request/event/redirect logs, session creation/touches and popularity
  counters go through a queue to one writer thread that commits in batches; request handlers only write
  for things that must be immediately consistent (download tokens, rate-limit counters, admin edits).
* **Efficient media.** Files are streamed in 256 KiB chunks read in a worker thread; memory does not grow
  with file size. HEAD, single-range requests (206/416), `If-Range`, `ETag` and `Last-Modified`
  (304) are implemented. Multi-range requests receive the full entity (allowed by RFC 9110).
* **No transcoding.** HLS mode stream-copies (remuxes) only the first N seconds of H.264/AAC sources into
  `DATA_DIR/hls/<slug>` on first request, with an LRU limit and TTL. Other codecs fall back to the
  direct player.
* **Read-only media.** The scanner and server open media files read-only; Docker mounts them `:ro`.
  Generated data (DB, posters, HLS) lives in `DATA_DIR`.

## Data model (SQLite)

| Table | Purpose |
|---|---|
| `movies` | one row per media file: stable slug, relpath, fingerprint, technical + editable metadata, poster, enabled/available |
| `scan_runs` | history of scans |
| `sessions` | visitor sessions with their random seed |
| `scenario_runs` / `config_overrides` | configuration history (mode, seed, hash) and dashboard overrides |
| `download_tokens` | generated download URLs (availability time, expiry, session/referer binding) |
| `redirect_chains` / `shortlinks` | stored redirect plans and short codes |
| `counters` | temporary-failure / rate-limit / search counters |
| `request_log`, `event_log`, `redirect_log` | observability, pruned by age and row limits |
