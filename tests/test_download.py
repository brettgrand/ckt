import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ckt import kernel_series
from ckt.download import fetch


class Server(HTTPServer):
    content = "'26.04':\n  codename: resolute\n"
    etag = '"1"'
    status = 200
    # Claims to send more than it does.
    missing = 0

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}/series.yaml"
        self.answers = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        same = server.etag and self.headers["If-None-Match"] == server.etag
        status = 304 if same and server.status == 200 else server.status
        server.answers.append(status)
        body = server.content.encode() if status == 200 else b""
        self.send_response(status)
        if server.etag:
            self.send_header("ETag", server.etag)
        self.send_header("Content-Length", str(len(body) + server.missing))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    with Server() as server:
        monkeypatch.setattr(kernel_series, "KERNEL_SERIES_URL", server.url)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def test_downloads_only_changes(ckt, server):
    for _ in range(2):
        assert ckt("kernel", "series") == (0, server.content, "")
    server.content, server.etag = "'25.10':\n  codename: questing\n", '"2"'
    assert ckt("kernel", "series") == (0, server.content, "")
    assert server.answers == [200, 304, 200]


def test_current_directory_reads_once(ckt, server, tmp_path, monkeypatch):
    (tmp_path / "resolute").mkdir()
    monkeypatch.chdir(tmp_path / "resolute")
    assert ckt("kernel", "series", ".")[0] == 0
    assert server.answers == [200]


@pytest.mark.parametrize("problem", [{"status": 503}, {"missing": 5, "etag": '"2"'}])
def test_falls_back_to_the_copy(ckt, server, problem):
    ckt("kernel", "series")
    vars(server).update(problem)
    for _ in range(2):
        code, out, err = ckt("kernel", "series")
        assert (code, out) == (0, server.content)
        assert f"warning: cannot read {server.url}" in err
        assert "using the copy from 20" in err


def test_no_copy_to_fall_back_to(ckt, server):
    server.status = 503
    code, out, err = ckt("kernel", "series")
    assert (code, out) == (1, "")
    assert f"error: cannot read {server.url}" in err


def test_no_etag(server):
    server.etag = None
    assert [fetch(server.url), fetch(server.url)] == [server.content] * 2
    assert server.answers == [200, 200]


def test_damaged_or_unwritable_copy(server, tmp_path):
    fetch(server.url)
    (copy,) = (tmp_path / "cache/ckt").iterdir()
    copy.write_text("{")
    assert fetch(server.url) == server.content
    copy.unlink()
    copy.mkdir()
    assert fetch(server.url) == server.content
    assert server.answers == [200, 200, 200]
