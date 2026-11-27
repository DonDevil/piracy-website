import copy
from collections import Counter

import pytest

from backend.config import ScenarioCfg, load_settings
from backend.database import Database
from backend.services.scenario_engine import ScenarioEngine, rng, weighted


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", str(tmp_path))
    monkeypatch.setenv("ADMIN_PASSWORD", "x")
    monkeypatch.setenv("SECRET_KEY", "x")
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.setenv("SCENARIO_MODE", "deterministic")
    monkeypatch.setenv("SCENARIO_SEED", "12345")
    settings = load_settings()
    db = Database(tmp_path / "t.db")
    db.init_schema()
    return ScenarioEngine(settings, db)


def test_rng_is_reproducible():
    assert [rng(1, "a").random() for _ in range(3)] == [rng(1, "a").random() for _ in range(3)]
    assert rng(1, "a").random() != rng(2, "a").random()


def test_same_seed_same_assignment(engine):
    a = engine.assignment(12345, "movie-001")
    engine.invalidate()
    assert engine.assignment(12345, "movie-001") == a


def test_different_seed_changes_assignments(engine):
    slugs = [f"movie-{i:03d}" for i in range(1, 51)]
    a = [engine.assignment(1, s)["mirrors"] for s in slugs]
    b = [engine.assignment(2, s)["mirrors"] for s in slugs]
    assert a != b


def test_mirrors_never_all_identical(engine):
    for i in range(1, 400):
        behaviours = {m["behaviour"] for m in engine.assignment(i, f"movie-{i:03d}")["mirrors"]}
        assert len(behaviours) > 1


def test_weights_are_respected(engine):
    counts = Counter()
    for seed in range(3000):
        for m in engine.assignment(seed, "movie-001")["mirrors"]:
            counts[m["behaviour"]] += 1
    w = engine.config().download.behaviours
    total = sum(counts.values())
    for b, weight in w.items():
        expected = weight / sum(w.values())
        assert abs(counts[b] / total - expected) < 0.04, (b, counts[b] / total, expected)


def test_override_changes_and_reset(engine):
    before = engine.assignment(12345, "movie-001")
    engine.save_overrides({"download": {"behaviours": {k: (100 if k == "countdown" else 0) for k in
                                                       engine.config().download.behaviours}}})
    after = engine.assignment(12345, "movie-001")
    assert {m["behaviour"] for m in after["mirrors"]} == {"countdown"} or len(
        {m["behaviour"] for m in after["mirrors"]}) == 1
    engine.reset_overrides()
    assert engine.assignment(12345, "movie-001") == before


def test_disabling_js_only_changes_js_features(engine):
    base = engine.assignment(7, "movie-010")
    engine.save_overrides({"javascript": {"enabled": False}})
    nojs = engine.assignment(7, "movie-010")
    assert [m["configured_behaviour"] for m in base["mirrors"]] == [m["configured_behaviour"] for m in nojs["mirrors"]]
    assert all(m["link_style"] not in ("js_generated", "onclick_window_open") for m in nojs["mirrors"])
    assert nojs["ads"]["popup"] is None


def test_disabled_mirror_is_broken(engine):
    engine.save_overrides({"download": {"mirrors": {"mirror-two.test": {"enabled": False}}}})
    for i in range(1, 30):
        a = engine.assignment(12345, f"movie-{i:03d}")
        assert a["mirrors"][1]["behaviour"] == "broken"


def test_invalid_weights_rejected(engine):
    with pytest.raises(ValueError):
        engine.save_overrides({"download": {"behaviours": {"teleport": 5}}})
    cfg = copy.deepcopy(engine.settings.scenario_file)
    cfg["streaming"]["players"] = {"direct": 0, "iframe": 0, "hls": 0}
    with pytest.raises(ValueError):
        ScenarioCfg.model_validate(cfg)


def test_weighted_choice_skips_zero():
    r = rng(1, "x")
    assert {weighted(r, {"a": 0, "b": 1}) for _ in range(50)} == {"b"}
