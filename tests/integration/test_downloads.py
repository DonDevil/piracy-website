"""Download mirrors: every behaviour, verified against the ground truth."""
import base64
import re
import time
from urllib.parse import urlparse

import httpx
import pytest

from tests.helpers import SiteClient


def pick(truth_index, behaviour, n=0):
    items = truth_index["mirrors"].get(behaviour) or []
    if len(items) <= n:
        pytest.skip(f"no movie with mirror behaviour {behaviour}")
    return items[n]


def mirror_truth(client, item):
    t = client.truth(item["movie"])
    return t, next(m for m in t["expected_links"]["mirrors"] if m["index"] == item["mirror"])


def fresh(server) -> SiteClient:
    return server.client()  # new cookie jar = new visitor session


def test_detail_page_link_styles_match_truth(client, truth_index):
    seen = set()
    for style, items in truth_index["link_styles"].items():
        item = items[0]
        t, m = mirror_truth(client, item)
        html = client.get(client.url("filmhub.test", f"/movie/{item['movie']}")).text
        if style == "html_anchor":
            assert f'href="{m["entry_url"]}"' in html  # plain <a href="http://mirror-x.test/download/movie-x">
        elif style == "shortlink":
            assert f'href="{m["shortlink_url"]}"' in html
            res = client.follow(m["shortlink_url"])
            assert any(h.url == m["entry_url"] or h.location == m["entry_url"] for h in res.hops) or \
                m["shortlink_mode"] == "interstitial"
            if m["shortlink_mode"] == "interstitial":
                page = client.get(m["shortlink_url"]).text
                assert f'data-href="{m["entry_url"]}"' in page
        elif style == "js_generated":
            enc = re.search(r'data-x="([^"]+)"[^>]*data-mirror="%d"' % m["index"], html).group(1)
            assert base64.b64decode(enc).decode()[::-1] == m["entry_url"]
            assert f'href="{m["entry_url"]}"' not in html
        elif style == "onclick_window_open":
            assert re.search(r'data-open="[^"]+" data-mirror="%d"' % m["index"], html)
        elif style == "form_post":
            assert f'action="{m["entry_url"]}"' in html and 'method="post"' in html
            if m["behaviour"] != "broken":
                r = client.request("POST", m["entry_url"], data=m["form"]["fields"])
                assert r.status_code == m["expected"]["entry_status"], (item, m["behaviour"])
        seen.add(style)
    assert seen == set(truth_index["link_styles"])


def test_instant_download(client, truth_index):
    t, m = mirror_truth(client, pick(truth_index, "instant"))
    r = client.get(m["entry_url"])
    assert r.status_code == 302 and r.headers["location"] == m["final_url"]
    head = client.request("HEAD", m["final_url"])
    media = t["expected_media"]
    assert head.status_code == 200 and int(head.headers["content-length"]) == media["size_bytes"]
    assert head.headers["content-type"] == media["mime_type"]
    assert "attachment" in head.headers["content-disposition"]
    rr = client.get(m["final_url"], headers={"Range": "bytes=0-1023"})
    assert rr.status_code == 206 and len(rr.content) == 1024


def test_countdown_server_side_enforcement(server, truth_index):
    c = fresh(server)
    t, m = mirror_truth(c, pick(truth_index, "countdown"))
    page = c.get(m["entry_url"])
    assert page.status_code == 200
    assert "Your download will be ready in" in page.text and ">10<" in page.text
    token_url = re.search(r'data-href="(/dl/[^"]+)"', page.text).group(1)
    assert f' href="{token_url}"' not in page.text  # link only becomes active through JavaScript
    full = c.url(urlparse(m["entry_url"]).hostname, token_url)
    early = c.get(full, headers={"Range": "bytes=0-99"})
    assert early.status_code == 403 and 8 <= int(early.headers["retry-after"]) <= 10
    time.sleep(5)
    mid = c.get(full, headers={"Range": "bytes=0-99"})
    assert mid.status_code == 403, "server released the file before the countdown finished"
    time.sleep(int(mid.headers["retry-after"]) + 0.3)
    ok = c.get(full, headers={"Range": "bytes=0-99"})
    assert ok.status_code == 206 and len(ok.content) == 100


def test_button_triggered_session_dependent_url(server, truth_index):
    a, b = fresh(server), fresh(server)
    t, m = mirror_truth(a, pick(truth_index, "button_triggered"))
    host = urlparse(m["entry_url"]).hostname
    page = a.get(m["entry_url"])
    assert page.status_code == 200 and 'id="create-link"' in page.text and "/api/download/create" in page.text
    create = a.url(host, "/api/download/create")
    # no session cookie -> session failure
    assert fresh(server).request("POST", create, json={"movie": t["movie"]}).status_code == 401
    url_a = a.request("POST", create, json={"movie": t["movie"]}).json()["url"]
    b.get(m["entry_url"])
    url_b = b.request("POST", create, json={"movie": t["movie"]}).json()["url"]
    assert url_a != url_b
    assert a.get(url_a, headers={"Range": "bytes=0-9"}).status_code == 206
    assert b.get(url_a, headers={"Range": "bytes=0-9"}).status_code == 403  # bound to session A
    assert a.get(url_a, cookies=False, headers={"Range": "bytes=0-9"}).status_code == 403


def test_session_dependent(server, truth_index):
    c = fresh(server)
    t, m = mirror_truth(c, pick(truth_index, "session_dependent"))
    page = c.get(m["entry_url"])
    assert page.status_code == 200 and "set-cookie" in page.headers
    url = c.url(urlparse(m["entry_url"]).hostname, re.search(r'href="(/dl/[^"]+)"', page.text).group(1))
    assert c.get(url, headers={"Range": "bytes=0-9"}).status_code == 206
    assert c.get(url, cookies=False, headers={"Range": "bytes=0-9"}).status_code == 403


def test_referer_dependent(server, truth_index):
    c = fresh(server)
    t, m = mirror_truth(c, pick(truth_index, "referer_dependent"))
    page = c.get(m["entry_url"])
    url = c.url(urlparse(m["entry_url"]).hostname, re.search(r'href="(/dl/[^"]+)"', page.text).group(1))
    assert c.get(url, headers={"Range": "bytes=0-9"}).status_code == 403
    assert c.get(url, headers={"Range": "bytes=0-9", "Referer": "http://evil.example/"}).status_code == 403
    assert c.get(url, headers={"Range": "bytes=0-9", "Referer": m["entry_url"]}).status_code == 206


def test_expired_link(server, truth_index):
    c = fresh(server)
    t, m = mirror_truth(c, pick(truth_index, "expired"))
    page = c.get(m["entry_url"])
    assert page.status_code == 200
    url = c.url(urlparse(m["entry_url"]).hostname, re.search(r'href="(/dl/[^"]+)"', page.text).group(1))
    r = c.get(url)
    assert r.status_code == 410 and "expired" in r.text


def test_temporary_failure_503(server, truth_index):
    c = fresh(server)
    t, m = mirror_truth(c, pick(truth_index, "temporary_failure"))
    for _ in range(m["failures_before_success"]):
        r = c.get(m["entry_url"])
        assert r.status_code == 503 and r.headers["retry-after"] == str(m["retry_after"])
    r = c.get(m["entry_url"])
    assert r.status_code == 302 and r.headers["location"] == m["final_url"]


def test_rate_limited_429(server, truth_index):
    c = fresh(server)
    t, m = mirror_truth(c, pick(truth_index, "rate_limited"))
    r = c.get(m["entry_url"])
    assert r.status_code == 429 and int(r.headers["retry-after"]) == m["retry_after"]
    assert c.get(m["entry_url"]).status_code == 429  # retrying too early
    time.sleep(m["retry_after"] + 0.2)
    r = c.get(m["entry_url"])
    assert r.status_code == 302 and r.headers["location"] == m["final_url"]


def test_not_found_404(client, truth_index):
    t, m = mirror_truth(client, pick(truth_index, "not_found"))
    assert client.get(m["entry_url"]).status_code == 404


def test_broken_mirror(client, truth_index):
    t, m = mirror_truth(client, pick(truth_index, "broken"))
    if m.get("broken_mode") == "error":
        assert client.get(m["entry_url"]).status_code == 500
    else:
        with pytest.raises(httpx.RemoteProtocolError):
            client.get(m["entry_url"])


def test_redirect_chain(client, truth_index):
    t, m = mirror_truth(client, pick(truth_index, "redirect_chain"))
    chain = next(r for r in t["expected_redirects"] if r["chain_id"] == m["redirect_chain"])
    res = client.follow(m["entry_url"])
    observed = res.hops[1:-1]  # skip the entry 302 and the final response
    assert [h.url for h in observed] == [h["url"] for h in chain["hops"]]
    assert [h.mechanism for h in observed] == [
        "http" if x["mechanism"] == "http" else ("meta" if x["kind"] == "meta_refresh" else "js") for x in chain["hops"]]
    assert res.final_url == m["final_url"] and res.response.status_code == 206
    assert len(chain["hops"]) >= 2


def test_advertisement_redirect_then_countdown(client, truth_index):
    t, m = mirror_truth(client, pick(truth_index, "advertisement_redirect"))
    chain = next(r for r in t["expected_redirects"] if r["chain_id"] == m["redirect_chain"])
    res = client.follow(m["entry_url"])
    hosts = [urlparse(h.url).hostname for h in res.hops[1:-1]]
    assert all(h.startswith("ads-") for h in hosts) and len(hosts) == chain["depth"] >= 2
    assert urlparse(res.final_url).hostname == m["host"] and "/wait/" in res.final_url
    assert res.response.status_code == 200 and "Your download will be ready in" in res.response.text


def test_mirror_availability_toggle(client):
    client.admin("PUT", "/api/scenarios", json={"download": {"mirrors": {"mirror-two.test": {"enabled": False}}}})
    try:
        t = client.truth("movie-001")
        m2 = next(m for m in t["expected_links"]["mirrors"] if m["host"] == "mirror-two.test")
        assert m2["behaviour"] == "broken" and m2["mirror_enabled"] is False
    finally:
        client.admin("DELETE", "/api/scenarios")
    assert client.truth("movie-001")["expected_links"]["mirrors"][1]["mirror_enabled"] is True


def test_invalid_tokens_and_unknown_files(client):
    assert client.get(client.url("mirror-one.test", "/dl/not-a-token")).status_code == 404
    assert client.get(client.url("mirror-one.test", "/download/movie-99999")).status_code == 404
    assert client.get(client.url("mirror-one.test", "/files/movie-99999/x.mp4")).status_code == 404
