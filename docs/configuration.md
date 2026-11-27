# Configuration

Three layers, lowest to highest precedence:

1. `config/settings.yaml` and `config/scenarios.yaml` (tracked defaults),
2. environment variables / `.env` (machine-specific; `.env` is git-ignored),
3. scenario overrides saved from the admin dashboard or `PUT /api/scenarios` (stored in SQLite;
   **Scenarios → Reset** or `DELETE /api/scenarios` returns to layers 1+2).

Everything is validated at startup (pydantic models in `backend/config.py`). Errors are printed as
`*** FilmHub configuration error ***` with the offending key, and the process exits with code 2.

## Environment variables

| Variable | Default | Notes |
|---|---|---|
| `MEDIA_ROOT` | — | **Required.** Absolute path, must exist and be readable. In Docker it is the host path of the read-only bind mount (the container sees `/media`). |
| `ADMIN_USERNAME` | `admin` | |
| `ADMIN_PASSWORD` | — | **Required.** |
| `SECRET_KEY` | — | **Required.** |
| `APP_ENV` | `development` | `development`, `test` or `production` (production rejects the example password/secret). |
| `APP_HOST`, `APP_PORT` | `127.0.0.1`, `8000` | Used by local runs; Docker always listens on `0.0.0.0:8000` inside the private network. |
| `DATABASE_PATH` | `./data/mock_site.db` | Relative paths are resolved from the repository root. |
| `DATA_DIR` | `./data` | Posters, uploaded posters, HLS cache. |
| `LOGS_DIR` | `./logs` | Rotating `app.log` (5 MB × 3 by default). |
| `SCENARIO_MODE` | from `scenarios.yaml` | `deterministic` / `randomized`. |
| `SCENARIO_SEED` | from `scenarios.yaml` | Integer. |
| `COUNTDOWN_SECONDS` | from `scenarios.yaml` | 0–600. |
| `LOG_LEVEL` | `INFO` | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL`. |
| `PUBLIC_SCHEME`, `PUBLIC_PORT` | `http`, `80` | Used in generated absolute URLs. Port 80 is omitted from URLs. |
| `GENERATE_THUMBNAILS` | from `settings.yaml` | `true`/`false`. |
| `SCAN_ON_STARTUP` | from `settings.yaml` | `true`/`false`. |
| `ENV_FILE` | `./.env` | Alternative env file (the Compose service sets `/dev/null`; values come from Compose). |
| `BIND_ADDRESS`, `HTTP_PORT` | `0.0.0.0`, `80` | Compose only: where Caddy is published on the host. `HTTP_PORT` is also used as `PUBLIC_PORT` in Docker. |
| `APP_UID`, `APP_GID` | `1000` | Compose only: user of the app container. |
| `COMPOSE_PROFILES` | – | Compose only: `dns` enables the built-in LAN DNS server (`dns` service). |
| `DNS_IP` | `127.0.0.1` | Compose only, `dns` profile: this machine's LAN IP. Port 53 is published on it and every `*.test` name resolves to it. |
| `DNS_UPSTREAM` | `1.1.1.1` | Compose only, `dns` profile: resolver for all non-`.test` names (e.g. your router). |

## `config/settings.yaml`

| Key | Meaning |
|---|---|
| `site.name`, `site.tagline` | Branding. |
| `site.page_size`, `site.home_section_size`, `site.related_count` | Listing sizes. |
| `hosts.*` | Every simulated hostname (main, main_alias, catalog, admin, ads[], mirrors[3+], streams[], shortlinks[], trackers[], dead_host). `proxy/Caddyfile` must list the same names (checked by `scripts/validate_environment.py` and a test). |
| `media.extensions` | Supported video extensions (case-insensitive). Add `.vob`/`.mpg` here to include them. |
| `media.ffprobe_timeout_seconds`, `media.probe_workers` | Scan tuning. |
| `media.scan_on_startup` | Background rescan at startup. |
| `posters.*` | Thumbnail size (320×480), position (`seek_fraction`, `max_seek_seconds`), timeout, workers. |
| `hls.enabled`, `segment_seconds`, `max_duration_seconds` | HLS test mode remuxes only the first N seconds. |
| `hls.cache_max_items`, `cache_ttl_minutes` | Disk usage limits for generated HLS. |
| `hls.copy_video_codecs`, `copy_audio_codecs` | Codecs that can be stream-copied (default H.264 + AAC/MP3). |
| `logging.*_max_rows`, `retention_days`, `prune_interval_minutes` | SQLite log retention. |
| `logging.log_static_requests` | Log `/static/*` requests served by the app (Caddy serves them in Docker). |
| `logging.app_log_max_bytes`, `app_log_backups` | Rotating text log. |
| `downloads.token_ttl_minutes` | Lifetime of generated download URLs. |
| `downloads.temporary_failure_attempts`, `temporary_failure_retry_after` | 503 behaviour. |
| `downloads.rate_limit_retry_after` | 429 behaviour. |
| `downloads.chunk_size` | Streaming read size. |
| `sessions.cookie_name`, `sessions.max_age_days` | Session cookie. |

## `config/scenarios.yaml`

All weights are relative and must not all be zero; probabilities are 0–1. See
[scenarios.md](scenarios.md) for what each value does.

```yaml
scenarios:
  mode: deterministic | randomized
  seed: 12345
  download:
    countdown_seconds: 10
    behaviours: {instant, countdown, button_triggered, advertisement_redirect, redirect_chain,
                 session_dependent, referer_dependent, temporary_failure, rate_limited, expired,
                 not_found, broken}            # weights
    link_styles: {html_anchor, js_generated, shortlink, onclick_window_open, form_post}  # weights
    broken_mode: abort | error
    mirrors: {mirror-one.test: {enabled: true}, ...}   # disabled mirror => every link "broken"
  advertisements:
    enabled, popup_probability, popup_types{window_open, popunder, multiple, self_closing,
    popup_redirect, overlay_target_blank}, nested_redirect_probability, max_redirect_depth (1-10),
    redirect_kinds{http_301, http_302, http_303, http_307, http_308, javascript, meta_refresh,
    delayed_javascript}, final_destinations{landing, download_provider, failure},
    failure_kinds{http_404, http_500, dead_host}, fake_download_button_probability,
    iframe_probability, tracking_enabled
  streaming:
    players: {direct, iframe, hls}
  javascript:
    enabled, delayed_render_ms
  failures:
    enabled, slow_page_probability, slow_page_delay_ms, slow_body_probability,
    slow_body_chunk_delay_ms, malformed_html_probability, broken_link_probability,
    search_rate_limit_per_minute, server_error_probability, legacy_redirects
```

## Changing scenarios at runtime

* Dashboard: **Scenarios** page (every value above; values differing from the file are marked).
* API (HTTP Basic):

```bash
A="-u admin:$ADMIN_PASSWORD -H Host:admin.filmhub.test http://127.0.0.1"
curl $A/api/scenarios                                              # effective, overrides, defaults
curl -X PUT $A/api/scenarios -H 'Content-Type: application/json' \
     -d '{"mode":"randomized","download":{"countdown_seconds":5}}'  # merge overrides
curl -X DELETE $A/api/scenarios                                    # back to file + env
```

Every change is recorded in `scenario_runs` (mode, seed, config hash, source).
