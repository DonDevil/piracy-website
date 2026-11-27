import pytest

from backend.config import ConfigError, load_settings


@pytest.fixture
def base_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.setenv("ADMIN_PASSWORD", "x")
    monkeypatch.setenv("SECRET_KEY", "x")
    monkeypatch.delenv("APP_ENV", raising=False)
    return tmp_path


def test_missing_media_root_is_a_clear_error(base_env, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", str(base_env / "does-not-exist"))
    with pytest.raises(ConfigError, match="MEDIA_ROOT does not exist"):
        load_settings()


def test_unset_media_root(base_env, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", "")
    with pytest.raises(ConfigError, match="MEDIA_ROOT is not set"):
        load_settings()


def test_relative_media_root_rejected(base_env, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", "movies")
    with pytest.raises(ConfigError, match="absolute"):
        load_settings()


def test_invalid_scenario_mode(base_env, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", str(base_env))
    monkeypatch.setenv("SCENARIO_MODE", "chaos")
    with pytest.raises(ConfigError, match="mode"):
        load_settings()


def test_production_refuses_example_credentials(base_env, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", str(base_env))
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ADMIN_PASSWORD", "change-this")
    with pytest.raises(ConfigError, match="production"):
        load_settings()


def test_env_overrides(base_env, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", str(base_env))
    monkeypatch.setenv("SCENARIO_MODE", "randomized")
    monkeypatch.setenv("SCENARIO_SEED", "99")
    monkeypatch.setenv("COUNTDOWN_SECONDS", "4")
    monkeypatch.setenv("DATABASE_PATH", "./data/x.db")
    s = load_settings()
    assert s.scenario_file["mode"] == "randomized" and s.scenario_file["seed"] == 99
    assert s.scenario_file["download"]["countdown_seconds"] == 4
    assert s.database_path.is_absolute()
