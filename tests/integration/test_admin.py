"""Administration dashboard pages and controls."""
import base64
import re

import pytest

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


@pytest.mark.parametrize("path", ["/", "/media", "/media?show=missing", "/media/movie-001", "/scenarios", "/requests",
                                  "/requests?live=1", "/redirects", "/sessions", "/events", "/ground-truth/movie-001",
                                  "/api/stats", "/api/sessions", "/api/requests", "/api/events", "/api/redirects"])
def test_pages_render(client, path):
    client.get(client.url("filmhub.test", "/"))  # make sure there is some traffic
    r = client.admin_get(path)
    assert r.status_code == 200, r.text[:500]


def test_overview_counts(client):
    html = client.admin_get("/").text
    for label in ("Indexed movies", "Available files", "Missing files", "Requests", "Redirects", "Ad requests",
                  "Download requests", "Streaming requests", "HTTP errors"):
        assert label in html


def test_session_detail(client):
    client.get(client.url("filmhub.test", "/"))
    client.flush()
    sid = client.sid("filmhub.test")
    r = client.admin_get(f"/sessions/{sid}")
    assert r.status_code == 200 and "movie-001" in r.text
    assert client.admin_get(f"/api/sessions/{sid}").json()["assignments"]["movie-001"]["mirrors"]


def test_edit_metadata(client):
    original = client.admin_get("/api/movies").json()[4]
    slug = original["slug"]
    form = {"title": "Edited Title QA", "year": "1999", "genre": "Drama, Thriller", "language": "Tamil",
            "description": "Edited description.", "cast_info": "Someone", "enabled": "on"}
    assert client.admin("POST", f"/media/{slug}", data=form).status_code == 303
    html = client.get(client.url("filmhub.test", f"/movie/{slug}")).text
    assert "Edited Title QA" in html and "Drama, Thriller" in html and "1999" in html
    genre_page = client.get(client.url("catalog.filmhub.test", "/genre/Thriller")).text
    assert f"/movie/{slug}" in genre_page
    restore = {k: (original[k] if original[k] is not None else "") for k in
               ("title", "genre", "language", "description", "cast_info")}
    restore.update(year=str(original["year"] or ""), enabled="on")
    client.admin("POST", f"/media/{slug}", data=restore)
    assert client.admin_get("/api/movies").json()[4]["title"] == original["title"]


def test_poster_upload_and_reset(client):
    slug = "movie-003"
    r = client.admin("POST", f"/media/{slug}/poster", data={"action": "upload"},
                     files={"file": ("p.png", PNG, "image/png")})
    assert r.status_code == 303
    p = client.get(client.url("filmhub.test", f"/poster/{slug}"))
    assert p.headers["content-type"] == "image/png" and p.content == PNG
    client.admin("POST", f"/media/{slug}/poster", data={"action": "auto"})
    src = next(m for m in client.admin_get("/api/movies").json() if m["slug"] == slug)["poster_source"]
    assert src in ("thumbnail", "artwork", "placeholder")


def test_scenario_form(client):
    html = client.admin_get("/scenarios").text
    fields = dict(re.findall(r'name="([\w./-]+)" value="([^"]*)"', html))
    checks = re.findall(r'type="checkbox" name="([\w./-]+)" checked', html)
    form = {**fields, **{c: "on" for c in checks}, "mode": "deterministic", "download/broken_mode": "abort",
            "download/countdown_seconds": "7"}
    assert client.admin("POST", "/scenarios", data=form).status_code == 303
    try:
        eff = client.admin_get("/api/scenarios").json()
        assert eff["effective"]["download"]["countdown_seconds"] == 7
        assert eff["overrides"] == {"download": {"countdown_seconds": 7}}
        bad = {**form, "advertisements/popup_probability": "5"}
        r = client.admin("POST", "/scenarios", data=bad)
        assert "error=" in r.headers["location"]
    finally:
        client.admin("POST", "/scenarios/reset")
    assert client.admin_get("/api/scenarios").json()["overrides"] == {}


def test_rescan_button(client):
    r = client.admin("POST", "/media/rescan")
    assert r.status_code == 303
