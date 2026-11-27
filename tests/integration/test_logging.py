"""Structured request/event logging."""
import time


def test_request_rows_have_all_fields(client):
    ua = f"probe-agent-{time.time()}"
    client.get(client.url("filmhub.test", "/movie/movie-001"), headers={"User-Agent": ua, "Referer": "http://ref.test/x"})
    client.get(client.url("filmhub.test", "/go/movie-001"), headers={"User-Agent": ua})
    client.flush()
    sid = client.sid("filmhub.test")
    rows = client.admin_get("/api/requests", params={"session": sid}).json()
    page = next(r for r in rows if r["path"] == "/movie/movie-001")
    assert page["host"] == "filmhub.test" and page["method"] == "GET" and page["status"] == 200
    assert page["referer"] == "http://ref.test/x" and page["user_agent"] == ua and page["session_id"] == sid
    assert page["scenario_id"] == "12345/movie-001/page" and page["duration_ms"] > 0 and page["bytes_sent"] > 1000
    redirect = next(r for r in rows if r["path"] == "/go/movie-001")
    assert redirect["status"] == 302 and redirect["redirect_to"] == "/movie/movie-001"


def test_range_requests_logged(client):
    client.get(client.url("stream-one.test", "/media/movie-001"), headers={"Range": "bytes=10-19"})
    client.flush()
    rows = client.admin_get("/api/requests", params={"host": "stream-one.test"}).json()
    r = next(r for r in rows if r["range_header"] == "bytes=10-19")
    assert r["status"] == 206 and r["bytes_sent"] == 10 and r["outcome"] == "range"


def test_client_events(client):
    client.get(client.url("filmhub.test", "/"))
    r = client.request("POST", client.url("filmhub.test", "/api/event"),
                       content=b'{"type":"popup_attempt","movie":"movie-001","kind":"window_open","n":1}')
    assert r.status_code == 204
    assert client.request("POST", client.url("filmhub.test", "/api/event"), content=b'{"type":"bogus"}').status_code == 400
    client.flush()
    ev = client.admin_get("/api/events", params={"type": "popup_attempt", "session": client.sid("filmhub.test")}).json()
    assert ev and ev[0]["source"] == "client" and ev[0]["detail"]["kind"] == "window_open"


def test_retention_prune(client):
    r = client.admin("POST", "/api/logs/prune").json()
    assert set(r["removed"]) >= {"request_log", "event_log", "redirect_log", "sessions"}
