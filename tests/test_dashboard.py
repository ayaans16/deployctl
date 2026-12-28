import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from app import dashboard, status  # noqa: E402

TOKEN = "test-token"


@pytest.fixture(scope="module")
def url():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(dashboard.create_app(TOKEN), log_level="critical"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    for _ in range(500):
        if server.started:
            break
        time.sleep(0.01)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    server.should_exit = True
    thread.join(timeout=5)


def call(url, token=None, body=None, host=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Deployctl-Token"] = token
    if host:
        headers["Host"] = host
    data = json.dumps(body).encode() if body else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers)) as response:
            return response.status, response.read().decode(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers


def test_page_carries_the_token_and_security_headers(url):
    code, body, headers = call(url + "/")

    assert code == 200 and TOKEN in body and "__TOKEN__" not in body
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]


@pytest.mark.parametrize("token", [None, "wrong"])
def test_api_needs_the_token(url, monkeypatch, token):
    monkeypatch.setattr(status, "roll_back_to", lambda release: pytest.fail("should not run"))

    assert call(url + "/api/rollback", token=token, body={"release": "x"})[0] == 403


def test_other_host_names_are_rejected(url):
    assert call(url + "/", host="evil.example")[0] == 400


def test_overview_and_rollback(url, monkeypatch):
    monkeypatch.setattr(status, "overview", lambda: {"project": "myapp"})
    monkeypatch.setattr(status, "roll_back_to", lambda release: (True, f"Rolled back to {release}"))

    assert json.loads(call(url + "/api/overview", TOKEN)[1]) == {"project": "myapp"}
    code, body, _ = call(url + "/api/rollback", TOKEN, {"release": "r1"})
    assert (code, json.loads(body)) == (200, {"ok": True, "output": "Rolled back to r1"})


def test_status_errors_are_shown(url, monkeypatch):
    def fail():
        raise status.StatusError("Could not connect to the VPS.")

    monkeypatch.setattr(status, "logs", fail)

    code, body, _ = call(url + "/api/logs", TOKEN)

    assert (code, json.loads(body)) == (502, {"error": "Could not connect to the VPS."})
