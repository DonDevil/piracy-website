"""Advertisement networks, redirect chains of every kind, popups, iframes, tracking."""
import json
import re
from collections import Counter
from urllib.parse import urlparse

import pytest

MECH = {"meta_refresh": "meta", "javascript": "js", "delayed_javascript": "js"}


@pytest.fixture(scope="module")
def truths(server):
    c = server.client()
    return [c.truth(f"movie-{i:03d}") for i in range(1, 41)]


def test_ad_chains_match_ground_truth(client, truths):
    kinds, finals, depths = Counter(), Counter(), Counter()
    for t in truths[:25]:
        for r in t["expected_redirects"]:
            if not r["source"].startswith("ad:"):
                continue
            res = client.follow(r["entry_url"])
            hops = res.hops[:len(r["hops"])]
            assert [h.url for h in hops] == [h["url"] for h in r["hops"]], r["chain_id"]
            for h, exp in zip(hops, r["hops"]):
                assert h.mechanism == MECH.get(exp["kind"], "http")
                if exp["mechanism"] == "http":
                    assert h.status == exp["status"]
                kinds[exp["kind"]] += 1
            final = r["final"]
            finals[final["type"]] += 1
            depths[r["depth"]] += 1
            if final["type"] == "download_provider":
                assert res.hops[len(r["hops"])].url == final["url"]  # chain hands over to a mirror
            else:
                assert res.final_url == final["url"]
            if final.get("failure") == "dead_host":
                assert res.hops[-1].mechanism == "unresolvable"
            elif final["type"] == "failure":
                assert res.response.status_code == final["expected_status"]
            elif final["type"] == "landing":
                assert res.response.status_code == 200 and "Sponsored" in res.response.text
    # the sample must cover nested chains, every HTTP code and JS/meta redirects
    assert {"http_301", "http_302", "http_303", "http_307", "http_308", "javascript", "meta_refresh",
            "delayed_javascript"} <= set(kinds), kinds
    assert {"landing", "failure"} <= set(finals) and max(depths) >= 2, (finals, depths)


def test_chain_hops_are_logged(client, truths):
    r = next(r for t in truths for r in t["expected_redirects"] if r["depth"] >= 3)
    client.follow(r["entry_url"])
    client.flush()
    data = client.admin_get(f"/api/ground-truth/chains/{r['chain_id']}").json()
    observed = data["observed_hops"]
    assert len({h["hop"] for h in observed}) == r["depth"]
    events = client.admin_get("/api/events", params={"type": "ad_click", "limit": 5000}).json()
    assert any(e["detail"]["chain_id"] == r["chain_id"] for e in events)


def test_banner_creatives_and_iframe(client, truths):
    t = next(t for t in truths if "sidebar_iframe" in t["expected_links"]["advertisements"])
    ads = t["expected_links"]["advertisements"]
    for slot in ("header", "sidebar", "footer"):
        r = client.get(ads[slot]["creative_url"])
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    frame = client.get(ads["sidebar_iframe"]["frame_url"])
    assert frame.status_code == 200 and ads["sidebar_iframe"]["entry_url"] in frame.text
    html = client.get(client.url("filmhub.test", f"/movie/{t['movie']}")).text
    assert f'data-frame-src="{ads["sidebar_iframe"]["frame_url"]}"' in html  # iframe is created by JS
    for slot in ("header", "sidebar", "footer", "inline"):
        assert f'href="{ads[slot]["entry_url"]}" target="_blank"' in html


def test_fake_download_button(client, truths):
    t = next(t for t in truths if "fake_download" in t["expected_links"]["advertisements"])
    html = client.get(client.url("filmhub.test", f"/movie/{t['movie']}")).text
    fake = t["expected_links"]["advertisements"]["fake_download"]
    assert f'class="btn btn-fake" href="{fake["entry_url"]}"' in html


def test_popup_configuration_in_page(client, truths):
    found = Counter()
    for t in truths:
        p = t["expected_links"]["popup"]
        if not p:
            continue
        html = client.get(client.url("filmhub.test", f"/movie/{t['movie']}")).text
        cfg = json.loads(re.search(r'<script type="application/json" id="fh-cfg">(.*?)</script>', html).group(1))
        assert cfg["pu"] == {"t": p["type"], "u": p["urls"]}
        if p["type"] == "overlay_target_blank":
            assert 'id="fh-overlay"' in html and 'target="_blank"' in html
        found[p["type"]] += 1
    assert found, "no popup scenario in sample"


def test_popup_pages(client, truths):
    t = next(t for t in truths if t["expected_links"]["popup"])
    cid = t["expected_links"]["popup"]["chain_ids"][0]
    r = client.get(client.url("ads-two.test", f"/pop/{cid}?autoclose=4"))
    assert r.status_code == 200 and "window.close()" in r.text
    r = client.get(client.url("ads-two.test", f"/pop/{cid}?then=redirect"))
    assert "setTimeout(function(){window.location.href=" in r.text


def test_delayed_redirect_page(client, truths):
    for t in truths:
        for r in t["expected_redirects"]:
            for h in r["hops"]:
                if h["kind"] == "delayed_javascript":
                    page = client.get(h["url"])
                    assert page.status_code == 200 and "redirected in" in page.text and "setInterval" in page.text
                    return
    pytest.skip("no delayed redirect in sample")


def test_tracking(client):
    js = client.get(client.url("tracker-one.test", "/t.js"))
    assert js.status_code == 200 and "sendBeacon" in js.text and "tracker-two.test" in js.text
    px = client.get(client.url("tracker-two.test", "/pixel.gif?e=pageview&p=test-probe"))
    assert px.status_code == 200 and px.headers["content-type"] == "image/gif" and len(px.content) < 100
    c = client.request("POST", client.url("tracker-two.test", "/collect"), content=b'{"t":"pageview","probe":1}')
    assert c.status_code == 204
    client.flush()
    types = {e["type"] for e in client.admin_get("/api/events", params={"limit": 500}).json()}
    assert {"tracking_pixel", "tracking_beacon"} <= types


def test_shortlink_unknown(client):
    assert client.get(client.url("shortlink-one.test", "/nope123")).status_code == 404
