"""Real browser behaviour (Chromium via Playwright)."""
import re
import time

import pytest

from tests.browser.util import dismiss_overlay, find


def test_js_generated_links(context, client, truth_index):
    item = find(truth_index, style="js_generated")
    m = next(m for m in client.truth(item["movie"])["expected_links"]["mirrors"] if m["index"] == item["mirror"])
    page = context.new_page()
    page.goto(client.url("filmhub.test", f"/movie/{item['movie']}"))
    link = page.locator(f'a.btn-dl[data-mirror="{item["mirror"]}"]')
    link.wait_for()
    page.wait_for_function("""(i) => !document.querySelector(`a.btn-dl[data-mirror="${i}"]`).hasAttribute('data-x')""",
                           arg=str(item["mirror"]))
    assert link.get_attribute("href") == m["entry_url"]


def test_window_open_button_opens_mirror(context, client, truth_index):
    item = find(truth_index, style="onclick_window_open")
    m = next(m for m in client.truth(item["movie"])["expected_links"]["mirrors"] if m["index"] == item["mirror"])
    page = context.new_page()
    page.goto(client.url("filmhub.test", f"/movie/{item['movie']}"))
    requested = []
    context.on("request", lambda r: requested.append(r.url))
    with context.expect_page() as new:
        page.click(f'button[data-mirror="{item["mirror"]}"]')
    new.value.wait_for_load_state()
    assert m["entry_url"] in requested  # the new window navigated to the mirror (which may redirect onward)


@pytest.mark.parametrize("ptype", ["window_open", "popunder", "multiple", "popup_redirect"])
def test_popups(context, client, truth_index, ptype):
    slugs = truth_index["popups"].get(ptype)
    if not slugs:
        pytest.skip(f"no {ptype} popup scenario")
    t = client.truth(slugs[0])
    p = t["expected_links"]["popup"]
    page = context.new_page()
    page.goto(client.url("filmhub.test", f"/movie/{slugs[0]}"))
    opened = []
    context.on("page", lambda pg: opened.append(pg))
    page.click("h1")  # any first click on the page triggers the popup
    page.wait_for_timeout(1500)
    assert opened, "no popup window was opened"
    first = opened[0]
    first.wait_for_load_state()
    if ptype == "popup_redirect":
        first.wait_for_url(lambda u: "/pop/" not in u, timeout=10000)  # popup redirects onward after 2s
    hosts = re.findall(r"//([^/:]+)", first.url)
    assert hosts and (hosts[0].startswith("ads-") or hosts[0].startswith("mirror-")), first.url
    if ptype == "multiple":
        assert len(opened) == len(p["urls"]) or len(opened) == 1  # 2nd attempt may be popup-blocked
    client.flush()
    ev = client.admin_get("/api/events", params={"type": "popup_attempt", "movie": slugs[0]}).json()
    assert len(ev) >= len(p["urls"])


def test_self_closing_popup(context, client, truth_index):
    slugs = truth_index["popups"].get("self_closing")
    if not slugs:
        pytest.skip("no self-closing popup scenario")
    page = context.new_page()
    page.goto(client.url("filmhub.test", f"/movie/{slugs[0]}"))
    with context.expect_page() as pop:
        page.click("h1")
    popup = pop.value
    popup.wait_for_load_state()
    assert "/pop/" in popup.url
    popup.wait_for_event("close", timeout=10000)
    assert popup.is_closed()


def test_overlay_new_tab(context, client, truth_index):
    slugs = truth_index["popups"].get("overlay_target_blank")
    if not slugs:
        pytest.skip("no overlay scenario")
    page = context.new_page()
    page.goto(client.url("filmhub.test", f"/movie/{slugs[0]}"))
    with context.expect_page() as tab:
        page.mouse.click(400, 400)
    assert "ads-" in tab.value.url or "/r/" in tab.value.url
    page.wait_for_timeout(200)
    assert page.locator("#fh-overlay").count() == 0  # second click reaches the page


def test_countdown_then_download(context, client, truth_index):
    item = find(truth_index, "countdown", avoid_popup=False)
    m = next(m for m in client.truth(item["movie"])["expected_links"]["mirrors"] if m["index"] == item["mirror"])
    page = context.new_page()
    page.goto(m["entry_url"])
    dismiss_overlay(page)
    btn = page.locator("#download-now")
    assert "disabled" in btn.get_attribute("class") and btn.get_attribute("href") is None
    assert page.locator("#countdown").inner_text() == "10"
    t0 = time.time()
    page.wait_for_function("() => document.getElementById('download-now').hasAttribute('href')", timeout=15000)
    assert time.time() - t0 >= 8.5
    with page.expect_download() as dl:
        btn.click()
    d = dl.value
    assert "/dl/" in d.url and d.suggested_filename
    d.cancel()
    client.flush()
    ev = client.admin_get("/api/events", params={"type": "countdown_complete", "movie": item["movie"]}).json()
    assert ev and ev[0]["source"] == "client"


def test_button_triggered_download(context, client, truth_index):
    item = find(truth_index, "button_triggered", avoid_popup=False)
    m = next(m for m in client.truth(item["movie"])["expected_links"]["mirrors"] if m["index"] == item["mirror"])
    page = context.new_page()
    page.goto(m["entry_url"])
    dismiss_overlay(page)
    with page.expect_response(lambda r: r.url.endswith("/api/download/create") and r.request.method == "POST") as resp, \
            page.expect_download() as dl:
        page.click("#create-link")
    data = resp.value.json()
    assert resp.value.status == 200 and "/dl/" in data["url"]
    assert dl.value.url == data["url"]
    dl.value.cancel()
    cookies = {c["domain"]: c["value"] for c in context.cookies() if c["name"] == "fhsid"}
    assert item["host"] in cookies or any(item["host"] in d for d in cookies)


def test_javascript_and_meta_redirects(context, client):
    for i in range(1, 60):
        t = client.truth(f"movie-{i:03d}")
        for r in t["expected_redirects"]:
            kinds = {h["kind"] for h in r["hops"]}
            if r["source"].startswith("ad:") and r["final"]["type"] == "landing" and \
                    {"javascript", "meta_refresh"} & kinds:
                page = context.new_page()
                page.goto(r["entry_url"])
                page.wait_for_url(r["final"]["url"], timeout=20000)
                assert "Sponsored" in page.content()
                return
    pytest.skip("no JS/meta redirect chain ending on a landing page")


def test_session_cookies(context, client):
    page = context.new_page()
    page.goto(client.url("filmhub.test", "/"))
    c = [c for c in context.cookies() if c["name"] == "fhsid"]
    assert c and c[0]["httpOnly"] and c[0]["sameSite"] == "Lax"
    sid = c[0]["value"]
    page.goto(client.url("filmhub.test", "/movie/movie-001"))
    assert [c for c in context.cookies() if c["name"] == "fhsid"][0]["value"] == sid


def test_dynamic_content(context, client):
    page = context.new_page()
    page.goto(client.url("filmhub.test", "/"))
    assert page.locator("#popular .card").count() == 0          # rendered later by JS
    page.wait_for_selector("#popular .card", timeout=10000)
    page.wait_for_selector("#latest-additions .card")
    lazy = page.locator(".section img.lazy[data-src]").count()
    page.mouse.wheel(0, 20000)
    page.wait_for_timeout(800)
    assert page.locator(".section img.lazy[data-src]").count() < lazy  # posters loaded on scroll

    page.goto(client.url("filmhub.test", "/browse"))
    page.wait_for_selector("#infinite .card")
    before = page.locator("#infinite .card").count()
    for _ in range(6):
        page.mouse.wheel(0, 5000)
        page.wait_for_timeout(400)
    assert page.locator("#infinite .card").count() > before

    page.goto(client.url("filmhub.test", "/latest"))
    page.wait_for_selector("#ajax-list .card")
    first = page.locator("#ajax-list .card-title").first.inner_text()
    page.click('#ajax-pager a[data-page="2"]')
    page.wait_for_url(re.compile(r"\?page=2$"))
    page.wait_for_function("(t) => document.querySelector('#ajax-list .card-title').innerText !== t", arg=first)


def test_dynamic_iframe(context, client):
    for i in range(1, 40):
        t = client.truth(f"movie-{i:03d}")
        ad = t["expected_links"]["advertisements"].get("sidebar_iframe")
        if ad:
            page = context.new_page()
            page.goto(client.url("filmhub.test", f"/movie/{t['movie']}"))
            frame = page.wait_for_selector(f'iframe[src="{ad["frame_url"]}"]', timeout=5000)
            assert frame.content_frame().query_selector("a img")
            return
    pytest.skip("no ad iframe in sample")


def _play(page, selector="#player", frame=None):
    target = frame or page
    target.wait_for_selector(selector)
    target.evaluate(f"() => {{ const v = document.querySelector('{selector}'); v.muted = true; return v.play(); }}")
    target.wait_for_function(f"() => document.querySelector('{selector}').currentTime > 1", timeout=30000)
    target.evaluate(f"() => {{ const v = document.querySelector('{selector}'); v.currentTime = v.duration / 2; }}")
    target.wait_for_function(f"() => {{ const v = document.querySelector('{selector}'); "
                             f"return !v.seeking && v.readyState >= 2 && v.currentTime > v.duration / 2 - 5; }}",
                             timeout=30000)


def _player_movie(client, truth_index, player):
    movies = {m["slug"]: m for m in client.admin_get("/api/movies").json()}
    for slug in truth_index["players"].get(player, []):
        m = movies[slug]
        if m["video_codec"] == "h264" and m["audio_codec"] == "aac" and m["extension"] == ".mp4":
            return slug
    pytest.skip(f"no browser-playable movie with {player} player")


def test_direct_player_playback_and_seek(context, client, truth_index):
    slug = _player_movie(client, truth_index, "direct")
    page = context.new_page()
    ranges = []
    page.on("response", lambda r: ranges.append(r.status) if "/media/" in r.url else None)
    page.goto(client.url("filmhub.test", f"/watch/{slug}"))
    _play(page)
    assert 206 in ranges


def test_iframe_player_playback(context, client, truth_index):
    slug = _player_movie(client, truth_index, "iframe")
    page = context.new_page()
    page.goto(client.url("filmhub.test", f"/watch/{slug}"))
    el = page.wait_for_selector("#embed-holder iframe")
    frame = el.content_frame()
    assert "stream-two.test" in frame.url
    _play(page, frame=frame)


def test_hls_player_playback(context, client, truth_index):
    slug = _player_movie(client, truth_index, "hls")
    page = context.new_page()
    seen = []
    page.on("response", lambda r: seen.append(r.url) if "/hls/" in r.url else None)
    page.goto(client.url("filmhub.test", f"/watch/{slug}"))
    page.wait_for_selector("#player")
    page.evaluate("() => { const v = document.querySelector('#player'); v.muted = true; return v.play(); }")
    page.wait_for_function("() => document.querySelector('#player').currentTime > 1", timeout=60000)
    assert any(u.endswith(".m3u8") for u in seen) and any(u.endswith(".ts") for u in seen)


def test_mobile_layout(browser, client):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    for path in ("/", "/movie/movie-001", "/watch/movie-001"):
        page.goto(client.url("filmhub.test", path))
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"), path
    page.goto(client.url("filmhub.test", "/"))
    assert not page.locator(".mainnav").is_visible() and page.locator(".nav-toggle").is_visible()
    page.click(".nav-toggle")
    assert page.locator(".mainnav").is_visible()
    page.goto(client.url("catalog.filmhub.test", "/"))
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
    ctx.close()
