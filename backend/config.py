"""Configuration loading and validation.

Precedence (lowest -> highest):
    config/*.yaml  ->  environment variables / .env  ->  admin overrides (SQLite, scenarios only)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", PROJECT_ROOT / "config"))


class ConfigError(RuntimeError):
    """Raised when configuration is missing or invalid. Message is shown to the operator."""


# --------------------------------------------------------------------------- settings.yaml
class SiteCfg(BaseModel):
    name: str = "FilmHub"
    tagline: str = ""
    page_size: int = Field(24, ge=1, le=200)
    home_section_size: int = Field(12, ge=1, le=100)
    related_count: int = Field(8, ge=0, le=50)


class HostsCfg(BaseModel):
    main: str
    main_alias: str
    catalog: str
    admin: str
    ads: list[str] = Field(min_length=1)
    mirrors: list[str] = Field(min_length=3)
    streams: list[str] = Field(min_length=1)
    shortlinks: list[str] = Field(min_length=1)
    trackers: list[str] = Field(min_length=1)
    dead_host: str = "dead-ads.invalid"

    def all_public(self) -> list[str]:
        return [self.main, self.main_alias, self.catalog, *self.ads, *self.mirrors,
                *self.streams, *self.shortlinks, *self.trackers]


class MediaCfg(BaseModel):
    extensions: list[str]
    ffprobe_timeout_seconds: int = 30
    probe_workers: int = Field(3, ge=1, le=16)
    scan_on_startup: bool = True

    @field_validator("extensions")
    @classmethod
    def _norm(cls, v: list[str]) -> list[str]:
        return [e.lower() if e.startswith(".") else "." + e.lower() for e in v]


class PosterCfg(BaseModel):
    generate_thumbnails: bool = True
    width: int = 320
    height: int = 480
    seek_fraction: float = Field(0.18, ge=0, le=0.95)
    max_seek_seconds: int = 900
    timeout_seconds: int = 60
    workers: int = Field(2, ge=1, le=8)


class HlsCfg(BaseModel):
    enabled: bool = True
    segment_seconds: int = Field(6, ge=1, le=30)
    max_duration_seconds: int = Field(300, ge=10)
    cache_max_items: int = Field(2, ge=1)
    cache_ttl_minutes: int = Field(60, ge=1)
    startup_timeout_seconds: int = 30
    copy_video_codecs: list[str] = ["h264"]
    copy_audio_codecs: list[str] = ["aac", "mp3"]


class LoggingCfg(BaseModel):
    request_log_max_rows: int = Field(200000, ge=1000)
    event_log_max_rows: int = Field(200000, ge=1000)
    redirect_log_max_rows: int = Field(100000, ge=1000)
    session_max_rows: int = Field(50000, ge=100)
    retention_days: int = Field(7, ge=1)
    prune_interval_minutes: int = Field(10, ge=1)
    log_static_requests: bool = False
    app_log_max_bytes: int = 5_000_000
    app_log_backups: int = 3


class DownloadsCfg(BaseModel):
    token_ttl_minutes: int = Field(60, ge=1)
    temporary_failure_attempts: int = Field(2, ge=1)
    temporary_failure_retry_after: int = Field(3, ge=0)
    rate_limit_retry_after: int = Field(5, ge=1)
    chunk_size: int = Field(262144, ge=4096)


class SessionsCfg(BaseModel):
    cookie_name: str = "fhsid"
    max_age_days: int = 7


class FileSettings(BaseModel):
    site: SiteCfg
    hosts: HostsCfg
    media: MediaCfg
    posters: PosterCfg = PosterCfg()
    hls: HlsCfg = HlsCfg()
    logging: LoggingCfg = LoggingCfg()
    downloads: DownloadsCfg = DownloadsCfg()
    sessions: SessionsCfg = SessionsCfg()


# --------------------------------------------------------------------------- scenarios.yaml
DOWNLOAD_BEHAVIOURS = (
    "instant", "countdown", "button_triggered", "advertisement_redirect", "redirect_chain",
    "session_dependent", "referer_dependent", "temporary_failure", "rate_limited",
    "expired", "not_found", "broken",
)
LINK_STYLES = ("html_anchor", "js_generated", "shortlink", "onclick_window_open", "form_post")
POPUP_TYPES = ("window_open", "popunder", "multiple", "self_closing", "popup_redirect",
               "overlay_target_blank")
REDIRECT_KINDS = ("http_301", "http_302", "http_303", "http_307", "http_308",
                  "javascript", "meta_refresh", "delayed_javascript")
FINAL_DESTINATIONS = ("landing", "download_provider", "failure")
FAILURE_KINDS = ("http_404", "http_500", "dead_host")
PLAYERS = ("direct", "iframe", "hls")


def _check_weights(v: dict[str, float], allowed: tuple[str, ...], name: str) -> dict[str, float]:
    unknown = set(v) - set(allowed)
    if unknown:
        raise ValueError(f"unknown {name}: {sorted(unknown)} (allowed: {list(allowed)})")
    if any(w < 0 for w in v.values()):
        raise ValueError(f"{name} weights must be >= 0")
    if sum(v.values()) <= 0:
        raise ValueError(f"{name} weights must not all be zero")
    return {k: float(w) for k, w in v.items()}


class MirrorCfg(BaseModel):
    enabled: bool = True


class DownloadScn(BaseModel):
    countdown_seconds: int = Field(10, ge=0, le=600)
    behaviours: dict[str, float]
    link_styles: dict[str, float]
    broken_mode: Literal["abort", "error"] = "abort"
    mirrors: dict[str, MirrorCfg] = {}

    @field_validator("behaviours")
    @classmethod
    def _b(cls, v):
        return _check_weights(v, DOWNLOAD_BEHAVIOURS, "download behaviours")

    @field_validator("link_styles")
    @classmethod
    def _l(cls, v):
        return _check_weights(v, LINK_STYLES, "link styles")


class AdsScn(BaseModel):
    enabled: bool = True
    popup_probability: float = Field(0.35, ge=0, le=1)
    popup_types: dict[str, float]
    nested_redirect_probability: float = Field(0.3, ge=0, le=1)
    max_redirect_depth: int = Field(5, ge=1, le=10)
    redirect_kinds: dict[str, float]
    final_destinations: dict[str, float]
    failure_kinds: dict[str, float]
    fake_download_button_probability: float = Field(0.6, ge=0, le=1)
    iframe_probability: float = Field(0.5, ge=0, le=1)
    tracking_enabled: bool = True

    @model_validator(mode="after")
    def _w(self):
        _check_weights(self.popup_types, POPUP_TYPES, "popup types")
        _check_weights(self.redirect_kinds, REDIRECT_KINDS, "redirect kinds")
        _check_weights(self.final_destinations, FINAL_DESTINATIONS, "final destinations")
        _check_weights(self.failure_kinds, FAILURE_KINDS, "failure kinds")
        return self


class StreamingScn(BaseModel):
    players: dict[str, float]

    @field_validator("players")
    @classmethod
    def _p(cls, v):
        return _check_weights(v, PLAYERS, "streaming players")


class JavascriptScn(BaseModel):
    enabled: bool = True
    delayed_render_ms: int = Field(1500, ge=0, le=30000)


class FailureScn(BaseModel):
    enabled: bool = True
    slow_page_probability: float = Field(0.08, ge=0, le=1)
    slow_page_delay_ms: int = Field(3000, ge=0, le=60000)
    slow_body_probability: float = Field(0.05, ge=0, le=1)
    slow_body_chunk_delay_ms: int = Field(400, ge=0, le=10000)
    malformed_html_probability: float = Field(0.1, ge=0, le=1)
    broken_link_probability: float = Field(0.2, ge=0, le=1)
    search_rate_limit_per_minute: int = Field(30, ge=1)
    server_error_probability: float = Field(0.5, ge=0, le=1)
    legacy_redirects: bool = True


class ScenarioCfg(BaseModel):
    mode: Literal["deterministic", "randomized"] = "deterministic"
    seed: int = 12345
    download: DownloadScn
    advertisements: AdsScn
    streaming: StreamingScn
    javascript: JavascriptScn = JavascriptScn()
    failures: FailureScn = FailureScn()


# --------------------------------------------------------------------------- environment
class Settings(BaseModel):
    app_env: Literal["development", "production", "test"]
    app_host: str
    app_port: int
    media_root: Path
    database_path: Path
    data_dir: Path
    logs_dir: Path
    admin_username: str
    admin_password: str
    secret_key: str
    log_level: str
    public_scheme: str = "http"
    public_port: int = 80
    file: FileSettings
    scenario_file: dict  # raw "scenarios" mapping from scenarios.yaml (+ env overrides)

    model_config = {"arbitrary_types_allowed": True}


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, does not override real environment variables."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def _resolve(p: str) -> Path:
    path = Path(p).expanduser()
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _read_yaml(name: str) -> dict:
    path = CONFIG_DIR / name
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    return data


def _format_validation(exc: ValidationError, source: str) -> str:
    lines = [f"Invalid configuration in {source}:"]
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"])
        lines.append(f"  - {loc}: {err['msg']}")
    return "\n".join(lines)


def check_media_root(media_root: Path) -> None:
    hint = ("Set MEDIA_ROOT in .env (copy .env.example) to the absolute path of your movie "
            "collection, make sure the drive is mounted and readable by this user, then restart.")
    if not str(media_root).strip():
        raise ConfigError("MEDIA_ROOT is not set.\n" + hint)
    if not media_root.exists():
        raise ConfigError(f"MEDIA_ROOT does not exist: {media_root}\n" + hint)
    if not media_root.is_dir():
        raise ConfigError(f"MEDIA_ROOT is not a directory: {media_root}\n" + hint)
    if not os.access(media_root, os.R_OK | os.X_OK):
        raise ConfigError(f"MEDIA_ROOT is not readable by the current user: {media_root}\n" + hint)


def load_settings(check_media: bool = True) -> Settings:
    load_dotenv(Path(os.environ.get("ENV_FILE", PROJECT_ROOT / ".env")))
    env = os.environ

    try:
        file_settings = FileSettings.model_validate(_read_yaml("settings.yaml"))
    except ValidationError as exc:
        raise ConfigError(_format_validation(exc, "config/settings.yaml")) from exc

    def _flag(name: str) -> bool | None:
        raw = env.get(name)
        return None if raw is None or raw == "" else raw.strip().lower() in ("1", "true", "yes", "on")
    if _flag("GENERATE_THUMBNAILS") is not None:
        file_settings.posters.generate_thumbnails = _flag("GENERATE_THUMBNAILS")
    if _flag("SCAN_ON_STARTUP") is not None:
        file_settings.media.scan_on_startup = _flag("SCAN_ON_STARTUP")

    scen_raw = _read_yaml("scenarios.yaml").get("scenarios")
    if not isinstance(scen_raw, dict):
        raise ConfigError("config/scenarios.yaml must contain a top-level 'scenarios:' mapping")
    # Environment overrides for the scenario file defaults.
    try:
        if env.get("SCENARIO_MODE"):
            scen_raw["mode"] = env["SCENARIO_MODE"].strip().lower()
        if env.get("SCENARIO_SEED"):
            scen_raw["seed"] = int(env["SCENARIO_SEED"])
        if env.get("COUNTDOWN_SECONDS"):
            scen_raw.setdefault("download", {})["countdown_seconds"] = int(env["COUNTDOWN_SECONDS"])
        ScenarioCfg.model_validate(scen_raw)
    except ValueError as exc:  # includes ValidationError
        msg = (_format_validation(exc, "config/scenarios.yaml + environment")
               if isinstance(exc, ValidationError) else f"Invalid scenario environment value: {exc}")
        raise ConfigError(msg) from exc

    media_root = env.get("MEDIA_ROOT", "")
    app_env = env.get("APP_ENV", "development").strip().lower()
    try:
        settings = Settings(
            app_env=app_env,
            app_host=env.get("APP_HOST", "127.0.0.1"),
            app_port=int(env.get("APP_PORT", "8000")),
            media_root=Path(media_root).expanduser() if media_root else Path(""),
            database_path=_resolve(env.get("DATABASE_PATH", "./data/mock_site.db")),
            data_dir=_resolve(env.get("DATA_DIR", "./data")),
            logs_dir=_resolve(env.get("LOGS_DIR", "./logs")),
            admin_username=env.get("ADMIN_USERNAME", "admin"),
            admin_password=env.get("ADMIN_PASSWORD", ""),
            secret_key=env.get("SECRET_KEY", ""),
            log_level=env.get("LOG_LEVEL", "INFO").upper(),
            public_scheme=env.get("PUBLIC_SCHEME", "http"),
            public_port=int(env.get("PUBLIC_PORT", "80")),
            file=file_settings,
            scenario_file=scen_raw,
        )
    except (ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            raise ConfigError(_format_validation(exc, "environment (.env)")) from exc
        raise ConfigError(f"Invalid environment value: {exc}") from exc

    if not media_root:
        raise ConfigError("MEDIA_ROOT is not set. Copy .env.example to .env and set MEDIA_ROOT.")
    if not settings.media_root.is_absolute():
        raise ConfigError(f"MEDIA_ROOT must be an absolute path, got: {media_root}")
    if check_media:
        check_media_root(settings.media_root)
    if not settings.admin_password:
        raise ConfigError("ADMIN_PASSWORD is not set (see .env.example).")
    if not settings.secret_key:
        raise ConfigError("SECRET_KEY is not set (see .env.example).")
    if settings.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        raise ConfigError(f"LOG_LEVEL must be DEBUG/INFO/WARNING/ERROR/CRITICAL, got {settings.log_level}")
    if app_env == "production" and (settings.admin_password == "change-this"
                                     or settings.secret_key.startswith("change-this")):
        raise ConfigError("APP_ENV=production but ADMIN_PASSWORD/SECRET_KEY still have the example values.")
    return settings
