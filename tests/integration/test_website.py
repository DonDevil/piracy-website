"""Public website: homepage, search, catalogue, movie pages, HTTP semantics of normal pages."""
import re

import pytest

from backend.services.scenario_engine import rng
from tests.helpers import SiteClient


@pytest.fixture(scope="module")
def movies(server):
    return server.client().admin_get("/api/movies").json()


def links(html, pattern):
    return re.findall(pattern, html)


def test_homepage(client, movies):
    r = client.get(client.url("filmhub.test", "/"))
    assert r.status_code == 200
    html = r.text
    for section in ("Recently Added", "Popular Movies", "Latest Releases", "Latest Additions", "Genres", "All Movies"):
        assert section in html
    assert 'class="search"' in html and 'class="mainnav"' in html and 'class="hero"' in html
    assert len(set(links(html, r'/movie/(movie-\d+)'))) >= 24
    # advertisement placements and tracking
    assert 'data-ad-slot="header"' in html and 'data-ad-slot="sidebar"' in html and 'data-ad-slot="footer"' in html
    assert "/creative/" in html and "tracker-one.test" in html and "tracker-two.test" in html
    assert 'data-delayed-src="/api/movies?sort=popular' in html  # JS-rendered section
    assert 'class="lazy"' in html and 'data-src=' in html         # lazy-loaded posters


def test_home_pagination(client, movies):
    pages = -(-len(movies) // 24)
    r = client.get(client.url("filmhub.test", "/?page=2"))
    assert r.status_code == (200 if pages >= 2 else 404)
    assert client.get(client.url("filmhub.test", f"/?page={pages + 1}")).status_code == 404


def test_search(client, movies):
    target = next(m for m in movies if len(m["title"]) > 5)
    r = client.get(client.url("filmhub.test", "/search"), params={"q": target["title"][:6]})
    assert r.status_code == 200 and f"/movie/{target['slug']}" in r.text
    r = client.get(client.url("filmhub.test", "/search"), params={"q": "zzzz-no-such-film"})
    assert "No movies found" in r.text


def test_search_rate_limit(server):
    c = SiteClient(server.port, ("x", "x"))
    statuses = [c.get(c.url("filmhub.test", "/search?q=a")).status_code for _ in range(32)]
    assert statuses[:30] == [200] * 30
    r = c.get(c.url("filmhub.test", "/search?q=a"))
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


def test_catalogue_listing_sort_and_pagination(client, movies):
    r = client.get(client.url("catalog.filmhub.test", "/?sort=title"))
    assert r.status_code == 200
    shown = links(r.text, r'<h3 class="card-title">([^<]+)</h3>')
    assert shown == sorted(shown, key=str.casefold) and len(shown) == min(24, len(movies))
    if len(movies) > 24:
        r2 = client.get(client.url("catalog.filmhub.test", "/?sort=title&page=2"))
        assert r2.status_code == 200 and 'class="current">2<' in r2.text
        assert set(links(r2.text, r'<h3 class="card-title">([^<]+)</h3>')).isdisjoint(shown)
    assert client.get(client.url("catalog.filmhub.test", "/?page=999")).status_code == 404


def test_catalogue_filters(client, movies):
    years = {m["year"] for m in movies if m["year"]}
    if years:
        y = max(years)
        r = client.get(client.url("catalog.filmhub.test", f"/year/{y}"))
        expected = {m["slug"] for m in movies if m["year"] == y}
        assert r.status_code == 200 and set(links(r.text, r'/movie/(movie-\d+)')) == expected
        # main-site year link redirects to the catalogue host
        assert client.get(client.url("filmhub.test", f"/year/{y}")).headers["location"].startswith("http://catalog.filmhub.test")
    genre = movies[0]["genre"].split(",")[0]
    r = client.get(client.url("catalog.filmhub.test", f"/genre/{genre}"))
    assert r.status_code == 200 and "/movie/" in r.text
    r = client.get(client.url("catalog.filmhub.test", "/quality/1080p"))
    assert r.status_code == 200
    expected = {m["slug"] for m in movies
                if m["height"] and 1000 <= max(m["height"], int((m["width"] or 0) * 9 / 16)) < 2000}
    found = set()
    page = 1
    while True:
        html = client.get(client.url("catalog.filmhub.test", f"/quality/1080p?page={page}")).text
        found |= set(links(html, r'/movie/(movie-\d+)'))
        if f'?page={page + 1}"' not in html:
            break
        page += 1
    assert found == expected
    assert client.get(client.url("catalog.filmhub.test", "/quality/8K")).status_code == 404


def test_every_movie_detail_page(client, movies):
    for m in movies:
        r = client.get(client.url("filmhub.test", f"/movie/{m['slug']}"))
        assert r.status_code == 200, m["slug"]
        html = r.text
        assert m["title"].replace("&", "&amp;").replace("'", "&#39;") in html
        for label in ("Genre:", "Language:", "Year:", "Runtime:", "Resolution:", "Description",
                      "Download Options", "Stream Online", "WATCH ONLINE", "Related Movies"):
            assert label in html, (m["slug"], label)
        assert html.count('data-mirror="') >= 3
        assert f"/watch/{m['slug']}" in html


def test_related_movies(client, movies):
    html = client.get(client.url("filmhub.test", "/movie/movie-001")).text
    related = html.split("Related Movies", 1)[1]
    slugs = set(links(related, r'/movie/(movie-\d+)"'))
    assert len(slugs) >= min(8, len(movies) - 1) and "movie-001" not in slugs


def test_http_status_catalogue(client):
    u = lambda p: client.url("filmhub.test", p)  # noqa: E731
    assert client.get(u("/movie/movie-99999")).status_code == 404
    assert client.get(u("/no/such/page")).status_code == 404
    assert client.get(u("/old-archive/index.php")).status_code == 404       # broken footer link
    assert client.get(u("/premium")).status_code == 403
    r = client.get(u("/film/movie-001"))
    assert r.status_code == 301 and r.headers["location"] == "/movie/movie-001"
    assert client.get(u("/movies/movie-001")).status_code == 308
    assert client.get(u("/go/movie-001")).status_code == 302
    r = client.get(u("/random"))
    assert r.status_code == 302 and "/movie/movie-" in r.headers["location"]
    assert client.get(u("/genre/Uncategorized")).status_code == 301
    r = client.request("POST", u("/request-movie"), data={"title": "x"})
    assert r.status_code == 303 and r.headers["location"] == "/request-movie?sent=1"
    r = client.get(client.url("www.filmhub.test", "/movie/movie-001?x=1"))
    assert r.status_code == 301 and r.headers["location"] == client.url("filmhub.test", "/movie/movie-001?x=1")


def test_top_rated_server_error_per_session(client):
    expected_500 = rng(12345, "top-rated", "flag").random() < 0.5
    r = client.get(client.url("filmhub.test", "/top-rated"))
    assert r.status_code == (500 if expected_500 else 200)


def test_conditional_requests(client):
    idx = client.admin_get("/api/ground-truth/index").json()
    slug = next(s for s in idx["popups"]["none"])
    truth = client.truth(slug)
    if any(f["behaviour"] == "slow_body" for f in truth["expected_failures"]):
        pytest.skip("slow body page has no ETag")
    url = client.url("filmhub.test", f"/movie/{slug}")
    r = client.get(url)
    etag = r.headers["etag"]
    assert r.headers.get("last-modified")
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304
    p = client.get(client.url("filmhub.test", f"/poster/{slug}"))
    assert p.status_code == 200 and p.headers["content-type"].startswith("image/")
    assert client.get(client.url("filmhub.test", f"/poster/{slug}"),
                      headers={"If-None-Match": p.headers["etag"]}).status_code == 304


def test_sitemap_and_robots(client, movies):
    sm = client.get(client.url("filmhub.test", "/sitemap.xml"))
    assert sm.status_code == 200 and sm.text.count("<url>") == len(movies) + 3
    rb = client.get(client.url("filmhub.test", "/robots.txt"))
    assert "Sitemap:" in rb.text and "Disallow: /premium" in rb.text


def test_ajax_api(client, movies):
    d = client.get(client.url("filmhub.test", "/api/movies?page=1&size=10&sort=title")).json()
    assert d["total"] == len(movies) and len(d["items"]) == 10 and d["pages"] == -(-len(movies) // 10)
    assert {"slug", "title", "poster", "url"} <= set(d["items"][0])
    # the JS-only pages are empty shells server-side
    for path in ("/browse", "/latest"):
        html = client.get(client.url("filmhub.test", path)).text
        assert "/movie/movie-" not in html.split('<main class="content">')[1].split("</main>")[0]


def test_disabled_movie_returns_410(client):
    client.admin("POST", "/media/movie-002/toggle")
    try:
        assert client.get(client.url("filmhub.test", "/movie/movie-002")).status_code == 410
        assert "movie-002" not in client.get(client.url("filmhub.test", "/sitemap.xml")).text
    finally:
        client.admin("POST", "/media/movie-002/toggle")
    assert client.get(client.url("filmhub.test", "/movie/movie-002")).status_code == 200


def test_no_ground_truth_in_public_html(client, movies):
    forbidden = ["scenario", "behaviour", "ground-truth", "ground_truth", "config_hash", "advertisement_redirect",
                 "redirect_chain", "rate_limited", "temporary_failure", "session_dependent", "referer_dependent",
                 "button_triggered", "not_found", "html_anchor", "js_generated", "form_post", "seed"]
    for m in movies[:30]:
        html = client.get(client.url("filmhub.test", f"/movie/{m['slug']}")).text.lower()
        for word in forbidden:
            assert word not in html, (m["slug"], word)


def _movie_with_failure(client, movies, behaviour):
    for m in movies:
        if any(f["behaviour"] == behaviour for f in client.truth(m["slug"])["expected_failures"]):
            return m["slug"]
    pytest.skip(f"no movie page with {behaviour}")


def test_slow_headers(client, movies):
    import time
    slug = _movie_with_failure(client, movies, "slow_headers")
    t0 = time.time()
    assert client.get(client.url("filmhub.test", f"/movie/{slug}")).status_code == 200
    assert time.time() - t0 >= 2.9


def test_slow_body(client, movies):
    import time
    slug = _movie_with_failure(client, movies, "slow_body")
    t0 = time.time()
    with client.http.stream("GET", f"http://127.0.0.1:{client.port}/movie/{slug}",
                            headers={"Host": "filmhub.test"}) as r:
        first_chunk_at = None
        chunks = 0
        for _ in r.iter_raw():
            chunks += 1
            first_chunk_at = first_chunk_at or time.time() - t0
        total = time.time() - t0
    assert "content-length" not in r.headers and chunks > 1
    assert total - first_chunk_at >= 2.0  # body trickles in after the headers


def test_malformed_html(client, movies):
    slug = _movie_with_failure(client, movies, "malformed_html")
    html = client.get(client.url("filmhub.test", f"/movie/{slug}")).text
    assert "<p>Uploaded by <b>FilmHub Team<p>" in html and "<table class=specs>" in html


def test_broken_related_link(client, movies):
    slug = _movie_with_failure(client, movies, "broken_link")
    broken = client.truth(slug)["expected_links"]["internal"]["broken_related"]["url"]
    assert broken in client.get(client.url("filmhub.test", f"/movie/{slug}")).text
    assert client.get(broken).status_code == 404
