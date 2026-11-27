"""End-to-end journey in a real browser:

Homepage -> Catalogue -> Movie detail
    -> Mirror (advertisement chain -> countdown -> download endpoint)
    -> Mirror (button interaction -> generated download)
    -> Watch Online -> streaming page -> video playback
and the expected events are recorded for the browser's session.
"""
import re

import pytest

from tests.browser.util import dismiss_overlay


def choose_movie(client, truth_index):
    movies = {m["slug"]: m for m in client.admin_get("/api/movies").json()}
    ad = {i["movie"]: i for i in truth_index["mirrors"].get("advertisement_redirect", [])}
    btn = {i["movie"]: i for i in truth_index["mirrors"].get("button_triggered", [])}
    playable = {s for s, m in movies.items() if m["video_codec"] == "h264" and m["audio_codec"] == "aac"}
    both = [s for s in ad if s in btn and s in playable]
    if not both:
        pytest.skip("no movie combining advertisement_redirect + button_triggered mirrors")
    slug = sorted(both)[0]
    return slug, ad[slug], btn[slug]


def click_mirror(page, context, mirror_index, style):
    """Activate a mirror link however it is presented; return the page that navigated."""
    sel = f'[data-mirror="{mirror_index}"]'
    if style == "onclick_window_open":
        with context.expect_page() as new:
            page.click(sel)
        return new.value
    page.click(sel)
    return page


def test_end_to_end_journey(context, client, truth_index):
    slug, ad_item, btn_item = choose_movie(client, truth_index)
    truth = client.truth(slug)
    page = context.new_page()
    stray = []  # advertisement popups opened during the journey
    context.on("page", lambda p: stray.append(p))

    # Homepage -> Catalogue
    page.goto(client.url("filmhub.test", "/"))
    page.click("nav.mainnav >> text=Movies")
    page.wait_for_url(re.compile(r"catalog\.filmhub\.test"))
    cat = next(p for p in truth["expected_pages"] if p["page"] == "catalogue")
    while page.locator(f'a.card-link[href$="/movie/{slug}"]').count() == 0:
        page.click('.pagination a[rel="next"]')
        page.wait_for_load_state()
    assert page.url == cat["url"]  # found on the catalogue page the ground truth predicted

    # Catalogue -> Movie detail
    page.click(f'a.card-link[href$="/movie/{slug}"]')
    page.wait_for_url(re.compile(f"/movie/{slug}$"))
    assert truth["title"] in page.locator("h1").inner_text()
    movie_url = page.url
    dismiss_overlay(page)

    # Mirror with advertisement redirect -> countdown -> download endpoint
    target = click_mirror(page, context, ad_item["mirror"], ad_item["style"])
    target.wait_for_url(re.compile(r"mirror-.*\.test.*/wait/"), timeout=30000)  # after ads-* hops
    dismiss_overlay(target)
    target.wait_for_function("() => document.getElementById('download-now').hasAttribute('href')", timeout=20000)
    with target.expect_download() as dl:
        target.click("#download-now")
    assert "/dl/" in dl.value.url
    dl.value.cancel()

    # Mirror with button interaction
    page.goto(movie_url)
    dismiss_overlay(page)
    target = click_mirror(page, context, btn_item["mirror"], btn_item["style"])
    target.wait_for_selector("#create-link")
    dismiss_overlay(target)
    with target.expect_download() as dl:
        target.click("#create-link")
    assert "/dl/" in dl.value.url
    dl.value.cancel()

    # Watch online -> streaming page -> playback
    page.goto(movie_url)
    dismiss_overlay(page)
    page.click("a.btn-watch")
    page.wait_for_url(re.compile(f"/watch/{slug}$"))
    if truth["expected_links"]["streaming"]["player"] == "iframe":
        frame = page.wait_for_selector("#embed-holder iframe").content_frame()
    else:
        frame = page
    frame.wait_for_selector("#player")
    frame.evaluate("() => { const v = document.querySelector('#player'); v.muted = true; return v.play(); }")
    frame.wait_for_function("() => document.querySelector('#player').currentTime > 1", timeout=60000)

    # Expected events for this browser session
    sid = next(c["value"] for c in context.cookies() if c["name"] == "fhsid" and "filmhub.test" in c["domain"])
    client.flush()
    events = client.admin_get("/api/events", params={"limit": 5000}).json()
    mine = [e for e in events if e["movie_slug"] == slug]
    types = {e["type"] for e in mine}
    expected = {"mirror_entry", "ad_click", "download_url_generated", "countdown_complete", "download_button_click",
                "download_served", "stream_page", "video_play"}
    assert expected <= types, expected - types
    reqs = client.admin_get("/api/requests", params={"session": sid, "limit": 5000}).json()
    assert any(r["path"] == f"/movie/{slug}" for r in reqs)
    chain = truth["expected_redirects"][[r["source"] for r in truth["expected_redirects"]].index(
        f"mirror{ad_item['mirror']}")]
    observed = client.admin_get(f"/api/ground-truth/chains/{chain['chain_id']}").json()["observed_hops"]
    assert {h["hop"] for h in observed} == set(range(chain["depth"]))
