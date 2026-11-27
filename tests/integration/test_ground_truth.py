"""Ground-truth API consistency and scenario reproducibility (deterministic + randomized modes)."""
import re
from urllib.parse import parse_qs, urlparse

from tests.helpers import SiteClient


def mirror_hrefs(html):
    return re.findall(r'data-mirror="(\d)"', html)


def test_summary_and_movie_record(client):
    s = client.admin_get("/api/ground-truth").json()
    assert s["mode"] == "deterministic" and s["seed"] == 12345 and s["movie_count"] == len(s["movies"])
    t = client.truth("movie-001")
    assert {"expected_pages", "expected_links", "expected_redirects", "expected_media", "expected_failures",
            "assignment"} <= set(t)
    pages = {p["page"] for p in t["expected_pages"]}
    assert {"movie_detail", "watch", "homepage", "catalogue"} <= pages
    assert len(t["expected_links"]["mirrors"]) == 3
    assert t["expected_media"]["mime_type"].startswith("video/") and t["expected_media"]["size_bytes"] > 0


def test_expected_pages_really_list_the_movie(client):
    t = client.truth("movie-007")
    for p in t["expected_pages"]:
        if p["page"] in ("homepage", "catalogue", "genre", "year", "quality") and "?page" not in p["url"]:
            html = client.get(p["url"]).text
            assert "/movie/movie-007" in html, p


def test_html_matches_ground_truth(client):
    for slug in ("movie-001", "movie-010", "movie-020", "movie-030"):
        t = client.truth(slug)
        html = client.get(client.url("filmhub.test", f"/movie/{slug}")).text
        for m in t["expected_links"]["mirrors"]:
            if m["html_href"]:
                assert f'href="{m["html_href"]}"' in html
        for slot, ad in t["expected_links"]["advertisements"].items():
            if slot != "sidebar_iframe":
                assert ad["entry_url"] in html
        for url in t["expected_links"]["internal"]["related"]:
            assert url in html


def test_deterministic_mode_is_reproducible(server):
    a, b = SiteClient(server.port, ()), SiteClient(server.port, ())
    for slug in ("movie-003", "movie-015"):
        ha = a.get(a.url("filmhub.test", f"/movie/{slug}")).text
        hb = b.get(b.url("filmhub.test", f"/movie/{slug}")).text
        strip = lambda h: re.sub(r'fhsid|sid=[\w-]+', "", h)  # noqa: E731
        assert strip(ha).split('<section class="downloads"')[1].split("</section>")[0] == \
            strip(hb).split('<section class="downloads"')[1].split("</section>")[0]
    sa, sb = a.sid("filmhub.test"), b.sid("filmhub.test")
    assert sa != sb
    c = server.client()
    c.flush()
    assert c.truth("movie-003", sa)["assignment"] == c.truth("movie-003", sb)["assignment"]


def test_randomized_mode_varies_between_sessions_but_is_coherent(server):
    admin = server.client()
    admin.admin("PUT", "/api/scenarios", json={"mode": "randomized"}).raise_for_status()
    try:
        visitors = [SiteClient(server.port, ()) for _ in range(3)]
        for v in visitors:
            v.get(v.url("filmhub.test", "/"))
        admin.flush()
        sids = [v.sid("filmhub.test") for v in visitors]
        assign = [[admin.truth(f"movie-{i:03d}", sid)["assignment"]["mirrors"] for i in range(1, 11)] for sid in sids]
        assert assign[0] != assign[1] or assign[0] != assign[2]
        # within one session the page is stable and cross-host links carry the session id
        v = visitors[0]
        h1 = v.get(v.url("filmhub.test", "/movie/movie-004")).text
        h2 = v.get(v.url("filmhub.test", "/movie/movie-004")).text
        assert h1.split('<section class="downloads"')[1].split("</section>")[0] == \
            h2.split('<section class="downloads"')[1].split("</section>")[0]
        t = admin.truth("movie-004", sids[0])
        m = next(m for m in t["expected_links"]["mirrors"] if m["behaviour"] not in ("broken",))
        assert parse_qs(urlparse(m["entry_url"]).query)["s"] == [sids[0]]
        r = v.get(m["entry_url"])
        assert r.status_code == m["expected"]["entry_status"]
        assert v.sid(m["host"]) == sids[0]  # mirror adopted the visitor's session
    finally:
        admin.admin("DELETE", "/api/scenarios")
    assert admin.admin_get("/api/ground-truth").json()["mode"] == "deterministic"


def test_seed_changes_assignment(client):
    a = client.admin_get("/api/ground-truth/movies/movie-001", params={"seed": 1}).json()["assignment"]
    b = client.admin_get("/api/ground-truth/movies/movie-001", params={"seed": 2}).json()["assignment"]
    a2 = client.admin_get("/api/ground-truth/movies/movie-001", params={"seed": 1}).json()["assignment"]
    assert a == a2 and (a["mirrors"] != b["mirrors"] or a["streaming"] != b["streaming"] or a["ads"] != b["ads"])


def test_export(client):
    d = client.admin_get("/api/ground-truth/export").json()
    assert len(d["movies"]) == d["movie_count"] and d["config_hash"]


def test_scenario_runs_recorded(client):
    client.admin("PUT", "/api/scenarios", json={"seed": 777})
    try:
        assert client.admin_get("/api/scenarios").json()["effective"]["seed"] == 777
    finally:
        client.admin("DELETE", "/api/scenarios")
    html = client.admin_get("/scenarios").text
    assert "777" in html and "reset" in html


def test_served_chain_plans_equal_ground_truth(client):
    """Regression: the plan a hop endpoint serves (stored) must equal the ground-truth plan (computed)."""
    for i in range(1, 21):
        slug = f"movie-{i:03d}"
        client.get(client.url("filmhub.test", f"/movie/{slug}"))
        for r in client.truth(slug)["expected_redirects"]:
            stored = client.admin_get(f"/api/ground-truth/chains/{r['chain_id']}").json()
            assert stored["hops"] == r["hops"] and stored["final"] == r["final"], (slug, r["source"])
