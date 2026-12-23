from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

import keyring
from keyring.backend import KeyringBackend

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import kippo

PASSWORD = "correct-password"
PROJECT_ID = "11111111-1111-4111-8111-111111111111"


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.entries[service, username] = password


class KippoApiHandler(BaseHTTPRequestHandler):
    """Token endpoint, a two-page project summary and one project."""

    def log_message(self, *args: object) -> None:
        pass

    def reply(self, status: int, payload: dict) -> None:
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.logins.append(body)
        if body["password"] != PASSWORD:
            self.reply(401, {"detail": "no"})
            return
        self.reply(200, {"access": "token"})

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        self.server.queries.append(query)
        if self.headers["Authorization"] != "Bearer token":
            self.reply(401, {"detail": "no"})
            return
        if url.path == f"/api/projects/{PROJECT_ID}/":
            self.reply(200, {"id": PROJECT_ID, "name": "会議"})
            return
        if url.path != "/api/projects/summary/":
            self.reply(404, {"detail": "not found"})
            return
        if "page" in query:
            self.reply(200, {"results": [{"id": "b"}], "next": None})
            return
        self.reply(200, {"results": [{"id": "a"}], "next": f"{self.server.base_url}/api/projects/summary/?page=2"})


class KippoCliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.keyring = MemoryKeyring()
        previous_keyring = keyring.get_keyring()
        keyring.set_keyring(self.keyring)
        self.addCleanup(keyring.set_keyring, previous_keyring)

        environ = {key: value for key, value in os.environ.items() if not key.startswith("KIPPO_")}
        patcher = mock.patch.dict(os.environ, environ, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.server = self.start_server()

    def start_server(self) -> HTTPServer:
        server = HTTPServer(("127.0.0.1", 0), KippoApiHandler)
        server.base_url = f"http://127.0.0.1:{server.server_port}"
        server.logins = []
        server.queries = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def run_cli(self, *argv: str) -> str:
        """Run the CLI with no terminal on stdin; returns stdout."""
        stdout = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["kippo-cli", *argv]),
            mock.patch.object(sys, "stdin", io.StringIO()),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            kippo.main()
        return stdout.getvalue()

    def login(self, password: str = PASSWORD) -> str:
        return self.run_cli("login", "--base-url", f"{self.server.base_url}/", "--username", "alice", "--password", password)

    def test_search_uses_stored_credentials_and_reads_every_page(self) -> None:
        self.login()
        self.assertEqual(json.loads(self.run_cli("project-search", "会議")), [{"id": "a"}, {"id": "b"}])
        self.assertEqual(self.server.queries[0]["search"], ["会議"])
        self.assertNotIn("is_active", self.server.queries[0])

    def test_search_active(self) -> None:
        self.login()
        self.run_cli("project-search", "x", "--active")
        self.assertEqual(self.server.queries[0]["is_active"], ["true"])

    def test_show(self) -> None:
        self.login()
        self.assertEqual(json.loads(self.run_cli("project-show", PROJECT_ID))["name"], "会議")

    def test_show_rejects_non_uuid(self) -> None:
        self.login()
        with self.assertRaises(SystemExit):
            self.run_cli("project-show", "../token")
        self.assertEqual(self.server.queries, [])

    def test_failed_login_stores_nothing(self) -> None:
        with self.assertRaises(SystemExit):
            self.login(password="wrong")  # noqa: S106
        self.assertEqual(self.keyring.entries, {})

    def test_login_does_not_print_the_password(self) -> None:
        self.assertNotIn(PASSWORD, self.login())

    def test_stored_password_is_not_sent_to_another_base_url(self) -> None:
        self.login()
        other = self.start_server()
        with self.assertRaises(SystemExit):
            self.run_cli("project-search", "x", "--base-url", other.base_url, "--username", "alice")
        self.assertEqual(other.logins, [])

    def test_environment_takes_precedence_over_keyring(self) -> None:
        self.login()
        other = self.start_server()
        os.environ.update({"KIPPO_BASE_URL": other.base_url, "KIPPO_USERNAME": "bob", "KIPPO_PASSWORD": PASSWORD})
        self.run_cli("project-search", "x")
        self.assertEqual(other.logins[0]["username"], "bob")

    def test_missing_credentials(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_cli("project-search", "x")


if __name__ == "__main__":
    unittest.main()
