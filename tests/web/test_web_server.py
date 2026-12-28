"""The web UI on its real server: security headers, refusals before any handler, the redirect, and stopping."""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from wealthbraid.book.book import Book
from wealthbraid.book.config import init_book
from wealthbraid.web.app import SECURITY_HEADERS

# The command as a user runs it, with two extra pages: one that fails, and one that records that it ran.
LAUNCHER = """
import sys
from pathlib import Path
from wealthbraid.web import app as web

create_app = web.create_app
ran = Path(sys.argv.pop(1))

def with_test_pages(book, *, port):
    app = create_app(book, port=port)

    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    @app.get("/ran")
    @app.post("/ran")
    def record():
        ran.touch()
        return {}

    return app

web.create_app = with_test_pages
from wealthbraid.cli.main import run
run()
"""
FORM = {"content-type": "application/x-www-form-urlencoded"}


class Server:
    """A running ``wealthbraid serve`` and what is needed to talk to it."""

    def __init__(self, folder: Path) -> None:
        self.root = init_book(folder / "book", name="Test book", currency="EUR", user="alice")
        book = Book(self.root)
        self.evidence, _ = book.add_evidence(b"x", filename="x.html", actor="agent:claude")
        # Something to review, so that the review page has a form with the token.
        account = {"kind": "account.open", "data": {"account": "Assets:Bank", "date": "2026-01-01"}}
        book.propose(actor="agent:claude", tool="t", summary="s", changes=[account], reasoning="r", confidence=1.0)
        self.ran = folder / "ran"
        self.errors = folder / "stderr"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.process = self.start()
        try:
            self.wait_until_ready()
        except BaseException:
            self.stop()
            raise

    def wait_until_ready(self) -> None:
        """Wait for the first answer, and read the form token from it."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and self.process.poll() is None:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", self.port)) == 0:
                    break
            time.sleep(0.05)
        else:
            raise AssertionError(self.errors.read_text())
        self.origin = f"http://127.0.0.1:{self.port}"
        page = self.send("GET", "/review")[2].decode()
        self.token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)

    def stop(self) -> None:
        """End the server, if it still runs."""
        self.process.kill()
        self.process.wait(20)

    def start(self) -> subprocess.Popen:
        """Start the command on this server's port."""
        with self.errors.open("ab") as errors:
            return subprocess.Popen(  # noqa: S603 - this interpreter, with arguments made here
                [sys.executable, "-c", LAUNCHER, self.ran, "--book", self.root, "serve", "--port", str(self.port)],
                stderr=errors,
                stdout=subprocess.DEVNULL,
            )

    def send(self, method: str, path: str, body: str | None = None, **headers: str) -> tuple[int, dict, bytes]:
        """Send one request; ``None`` as a header's value leaves the header out."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        sent = {"origin": self.origin, **(FORM if body is not None else {}), **headers}
        try:
            connection.request(method, path, body=body, headers={k: v for k, v in sent.items() if v is not None})
            response = connection.getresponse()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
        finally:
            connection.close()


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    server = Server(tmp_path_factory.mktemp("server"))
    yield server
    server.stop()


CASES = [
    (200, "GET", "/", None),
    (200, "GET", "/static/app.css", None),
    (200, "GET", "/static/htmx.min.js", None),
    (200, "GET", "/evidence/{evidence}", None),
    (204, "GET", "/favicon.ico", None),
    (303, "POST", "/review/reject-obsolete", "csrf={token}"),
    (307, "GET", "/review/", None),
    (307, "POST", "/review/reject-obsolete/", "csrf={token}"),
    (400, "GET", "/reports?start=x", None),
    (403, "POST", "/review/reject-obsolete", "csrf=wrong"),
    (404, "GET", "/nowhere", None),
    (404, "GET", "/static/..%2Fapp.py", None),
    (404, "GET", "/trace/nope", None),
    (404, "GET", "/evidence/nope", None),
    (405, "POST", "/review", "csrf={token}"),
    (403, "PUT", "/review", "csrf={token}"),
    (405, "HEAD", "/", None),
    (405, "OPTIONS", "/", None),
    (405, "OPTIONS", "/review", None),
    (405, "OPTIONS", "/operations/x/decide", None),
    (413, "POST", "/review/approve-all", "csrf={token}&note=" + "x" * 2_000_000),
    (422, "POST", "/operations/x/decide", "csrf={token}"),
    (422, "POST", "/operations/x/decide", "csrf={token}&verdict="),
    (422, "POST", "/operations/x/decide", "csrf={token}&verdict=approve&verdict="),
    (422, "POST", "/lines/x/categorize", "csrf={token}"),
    (500, "GET", "/boom", None),
    (501, "BREW", "/", None),
]


@pytest.mark.parametrize(
    ("status", "method", "path", "body"), CASES, ids=[f"{c[0]}-{c[1]}-{c[2]}-{(c[3] or '')[:40]}" for c in CASES]
)
def test_every_kind_of_reply_carries_the_security_headers(server, status, method, path, body):
    body = body and body.replace("{token}", server.token)
    got, headers, _ = server.send(method, path.replace("{evidence}", server.evidence), body)
    assert got == status
    assert {name: headers.get(name.lower()) for name in SECURITY_HEADERS} == SECURITY_HEADERS


REFUSED = {
    "wrong host": (400, "GET", None, {"host": "evil.example"}),
    "wrong port": (400, "GET", None, {"host": "127.0.0.1:1"}),
    "wrong host on a form": (400, "POST", "csrf={token}", {"host": "evil.example"}),
    "forwarded for another machine": (403, "GET", None, {"x-forwarded-for": "192.168.1.20"}),
    "forwarded, claiming to be local": (403, "GET", None, {"x-forwarded-for": "127.0.0.1, 192.168.1.20"}),
    "forwarded for no address": (403, "GET", None, {"x-forwarded-for": "unknown"}),
    "forwarded for another machine, other header": (403, "GET", None, {"x-real-ip": "192.168.1.20"}),
    "forwarded for no address, other header": (403, "GET", None, {"x-real-ip": "unknown"}),
    "forwarding headers that disagree": (
        403,
        "GET",
        None,
        {"x-forwarded-for": "127.0.0.1", "x-real-ip": "192.168.1.20"},
    ),
    "no token": (403, "POST", "note=x", {}),
    "wrong token": (403, "POST", "csrf=wrong", {}),
    "no form": (403, "POST", None, {}),
    "token in another kind of body": (403, "POST", "csrf={token}", {"content-type": "text/plain"}),
    "token in a body of no named kind": (403, "POST", "csrf={token}", {"content-type": None}),
    "no origin": (403, "POST", "csrf={token}", {"origin": None}),
    "foreign origin": (403, "POST", "csrf={token}", {"origin": "http://evil.example"}),
    "broken origin": (403, "POST", "csrf={token}", {"origin": "http://["}),
    "foreign referer": (403, "POST", "csrf={token}", {"origin": None, "referer": "http://evil.example/"}),
}


@pytest.mark.parametrize("case", REFUSED)
def test_bad_requests_are_refused_before_any_handler_runs(server, case):
    status, method, body, changed = REFUSED[case]
    server.ran.unlink(missing_ok=True)
    got, headers, _ = server.send(method, "/ran", body and body.replace("{token}", server.token), **changed)
    assert got == status
    assert not server.ran.exists()
    assert {name: headers.get(name.lower()) for name in SECURITY_HEADERS} == SECURITY_HEADERS


@pytest.mark.parametrize(
    ("name", "values", "status"),
    [
        ("X-Forwarded-For", ["127.0.0.1", "192.168.1.20"], 403),
        ("X-Forwarded-For", ["192.168.1.20", "127.0.0.1"], 403),
        ("X-Real-IP", ["127.0.0.1", "192.168.1.20"], 403),
        # One header with several addresses is checked in full, also when it is the last of two.
        ("X-Forwarded-For", ["192.168.1.20, ::1"], 403),
        ("X-Forwarded-For", ["::1", "192.168.1.20, ::1"], 403),
        ("X-Real-IP", ["192.168.1.20, 127.0.0.1"], 403),
        # Not wanted, but django-bolt does not show the first header; docs/architecture.md says so.
        ("X-Forwarded-For", ["192.168.1.20", "::1"], 200),
        ("X-Real-IP", ["192.168.1.20", "127.0.0.1"], 200),
    ],
)
def test_forwarding_headers_are_checked_as_far_as_documented(server, name, values, status):
    lines = [f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{server.port}", *(f"{name}: {value}" for value in values)]
    with socket.create_connection(("127.0.0.1", server.port), timeout=20) as connection:
        connection.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        assert connection.makefile("rb").readline().startswith(f"HTTP/1.1 {status} ".encode())


def test_good_requests_reach_the_handler(server):
    for method, body, changed in (
        ("GET", None, {}),
        ("POST", f"csrf={server.token}", {}),
        ("POST", f"csrf={server.token}", {"origin": None, "referer": server.origin + "/review"}),
    ):
        server.ran.unlink(missing_ok=True)
        assert server.send(method, "/ran", body, **changed)[0] == 200
        assert server.ran.exists()


@pytest.mark.parametrize(
    ("path", "location"),
    [
        ("/entries/?account=Assets%3ABank&x=1", "/entries?account=Assets%3ABank&x=1"),
        ("//evil.example/", "/evil.example"),
        ("/%2F%2Fevil.example/", "/evil.example"),
        ("/%5Cevil.example/", "/%5Cevil.example"),
        ("/x%0D%0ASet-Cookie:a=b/", "/x%0D%0ASet-Cookie%3Aa%3Db"),
    ],
)
def test_the_redirect_of_a_trailing_slash_stays_on_this_server(server, path, location):
    status, headers, _ = server.send("GET", path)
    assert (status, headers["location"]) == (307, location)
    assert "set-cookie" not in headers


def test_only_a_server_error_is_logged_and_its_reply_says_nothing_about_it(server):
    before = len(server.errors.read_text())
    for status, method, path, body in CASES:
        if status != 500:
            server.send(method, path, body and body.replace("{token}", server.token))
    server.send("GET", "/entries?account=Assets:Secret")
    assert server.errors.read_text()[before:] == ""
    assert server.send("GET", "/boom?secret=1")[2] == b"Internal Server Error"
    logged = server.errors.read_text()[before:]
    assert "RuntimeError: boom" in logged
    assert "secret" not in logged


def test_a_request_that_is_not_valid_http_leaves_none_of_its_content_in_the_log(server):
    before = len(server.errors.read_text())
    host = f"Host: 127.0.0.1:{server.port}\r\n"
    with socket.create_connection(("127.0.0.1", server.port), timeout=20) as connection:
        connection.sendall(f"GET /secret?secret HTTP/1.1\r\n{host}{host}X-A: secret\r\n\r\n".encode())
        assert connection.makefile("rb").readline().startswith(b"HTTP/1.1 400 ")
    assert "secret" not in server.errors.read_text()[before:]


def test_an_approve_all_form_over_the_size_limit_records_nothing(server):
    operations = Book(server.root).state().operations
    [proposal] = [name for name, operation in operations.items() if operation.status == "pending"]
    # A form of the size that the page sends for so many proposals; only the first one exists.
    form = f"csrf={server.token}&note=&operation={proposal}"
    other = f"&operation={'opr_' + '0' * 32}"
    assert server.send("POST", "/review/approve-all", form + other * 22_000)[0] == 409
    assert server.send("POST", "/review/approve-all", form + other * 23_000)[0] == 413
    assert Book(server.root).state().operations[proposal].status == "pending"


def test_a_multipart_form_is_refused_with_the_type_that_is_read(server):
    body = f'--b\r\nContent-Disposition: form-data; name="csrf"\r\n\r\n{server.token}\r\n--b--\r\n'
    headers = {"content-type": "multipart/form-data; boundary=b"}
    status, _, reply = server.send("POST", "/review/reject-obsolete", body, **headers)
    assert (status, FORM["content-type"] in json.loads(reply)["detail"]) == (403, True)


def test_a_websocket_request_reaches_no_handler(server):
    server.ran.unlink(missing_ok=True)
    key = {"sec-websocket-version": "13", "sec-websocket-key": base64.b64encode(bytes(16)).decode()}
    status, _, body = server.send("GET", "/ran", connection="Upgrade", upgrade="websocket", **key)
    assert (status, body) == (404, b"WebSocket endpoint not found")
    assert not server.ran.exists()


def test_pages_are_not_compressed(server):
    _, headers, body = server.send("GET", "/review", **{"accept-encoding": "gzip, br"})
    assert "content-encoding" not in headers
    assert server.token.encode() in body


def test_missing_form_field_is_named(server):
    body = server.send("POST", "/operations/x/decide", f"csrf={server.token}")[2]
    assert "verdict" in json.loads(body)["detail"]


@pytest.mark.skipif(os.name == "nt", reason="Windows lets two servers share a port")
def test_a_taken_port_is_reported_without_a_traceback(server):
    before = len(server.errors.read_text())
    second = server.start()
    try:
        assert second.wait(60) == 1
    finally:
        second.kill()
        second.wait(20)
    message = server.errors.read_text()[before:]
    assert f"could not serve on port {server.port}" in message
    assert "Traceback" not in message


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such signals")
@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT"])
def test_the_server_stops_cleanly(tmp_path, name):
    server = Server(tmp_path)
    try:
        server.process.send_signal(getattr(signal, name))
        assert server.process.wait(40) == 0
        assert "Traceback" not in server.errors.read_text()
    finally:
        server.stop()
