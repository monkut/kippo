from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

import keyring
from filelock import FileLock
from keyring.backend import KeyringBackend

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import kippo

PASSWORD = "correct-password"
PROJECT_ID = "11111111-1111-4111-8111-111111111111"


def fake_jwt(name: str, lifetime_seconds: int = 3600) -> str:
    payload = json.dumps({"exp": int(time.time()) + lifetime_seconds, "name": name}).encode()
    return f"h.{base64.urlsafe_b64encode(payload).rstrip(b'=').decode()}.s"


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
        if self.path == "/api/token/cli/":
            challenge = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if body["code"] != f"code-for-{challenge}":
                self.reply(403, {"detail": "no"})
                return
            self.reply(200, self.server.new_tokens())
            return
        if self.path == "/api/token/refresh/":
            if body["refresh"] != self.server.tokens.get("refresh"):  # used or unknown
                self.reply(401, {"detail": "no"})
                return
            tokens = self.server.new_tokens()
            self.reply(200, {"access": tokens["access"], "refresh": tokens["refresh"]})
            return
        self.server.logins.append(body)
        if body["password"] != PASSWORD:
            self.reply(401, {"detail": "no"})
            return
        self.reply(200, {"access": "token"})

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        self.server.queries.append(query)
        if self.headers["Authorization"] not in ("Bearer token", f"Bearer {self.server.tokens.get('access')}"):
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


class KippoApiServer(HTTPServer):
    access_lifetime_seconds = 3600

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), KippoApiHandler)
        self.base_url = f"http://127.0.0.1:{self.server_port}"
        self.logins: list[dict] = []
        self.queries: list[dict] = []
        self.tokens: dict[str, str] = {}
        self.issued_count = 0

    def new_tokens(self) -> dict[str, str]:
        """A new token pair; like kippo, only the newest refresh token works."""
        self.issued_count += 1
        self.tokens = {
            "username": "alice",
            "access": fake_jwt(f"access-{self.issued_count}", self.access_lifetime_seconds),
            "refresh": f"refresh-{self.issued_count}",
        }
        return self.tokens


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

        lock_directory = tempfile.TemporaryDirectory()
        self.addCleanup(lock_directory.cleanup)
        lock_patcher = mock.patch.object(kippo, "REFRESH_LOCK_PATH", Path(lock_directory.name) / "refresh.lock")
        lock_patcher.start()
        self.addCleanup(lock_patcher.stop)

        self.server = self.start_server()

    def start_server(self) -> KippoApiServer:
        server = KippoApiServer()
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

    def browser_login(self, *argv: str, wrong_state_first: bool = False) -> str:
        """Run `login`; a fake browser approves on the page kippo-cli opens."""
        opened_urls = []

        def approve(url: str) -> None:
            opened_urls.append(url)
            query = {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}
            callback = f"http://127.0.0.1:{query['port']}/callback?code=code-for-{query['code_challenge']}&state="
            if wrong_state_first:
                with self.assertRaises(urllib.error.HTTPError):
                    urllib.request.urlopen(callback.replace("code-for-", "attacker-") + "wrong")
            urllib.request.urlopen(callback + query["state"]).close()

        with mock.patch.object(kippo.webbrowser, "open", approve):
            self.run_cli("login", *argv)
        return opened_urls[0]

    def test_browser_login_then_search(self) -> None:
        url = self.browser_login("--base-url", f"{self.server.base_url}/")
        self.assertTrue(url.startswith(f"{self.server.base_url}/accounts/cli-login/?"), url)
        self.assertEqual(len(json.loads(self.run_cli("project-search", "x"))), 2)
        self.assertEqual(self.server.logins, [])  # no password login
        self.assertEqual(self.server.issued_count, 1)  # the stored access token was reused

        self.browser_login()  # the base URL is remembered
        self.assertEqual(self.server.issued_count, 2)

    def test_browser_login_ignores_a_callback_with_another_state(self) -> None:
        self.browser_login("--base-url", self.server.base_url, wrong_state_first=True)
        self.assertEqual(self.server.issued_count, 1)

    def test_browser_login_without_approval_times_out(self) -> None:
        with (
            mock.patch.object(kippo, "BROWSER_LOGIN_TIMEOUT_SECONDS", 0.1),
            mock.patch.object(kippo.webbrowser, "open"),
            self.assertRaises(SystemExit),
        ):
            self.run_cli("login", "--base-url", self.server.base_url)
        self.assertEqual(self.keyring.entries, {})

    def test_expired_access_token_is_refreshed_once_by_parallel_commands(self) -> None:
        self.server.access_lifetime_seconds = 0
        self.browser_login("--base-url", self.server.base_url)
        self.server.access_lifetime_seconds = 3600
        with ThreadPoolExecutor(4) as executor:
            tokens = set(executor.map(lambda _: kippo.obtain_stored_access_token(timeout=5), range(4)))
        self.assertEqual(tokens, {self.server.tokens["access"]})
        self.assertEqual(self.server.issued_count, 2)
        self.assertEqual(len(json.loads(self.run_cli("project-search", "x"))), 2)

    def test_expired_login_asks_to_login_again(self) -> None:
        self.server.access_lifetime_seconds = 0
        self.browser_login("--base-url", self.server.base_url)
        self.server.tokens = {}
        with self.assertRaisesRegex(SystemExit, "kippo-cli login"):
            self.run_cli("project-search", "x")

    def test_a_stuck_refresh_blocks_only_expired_logins(self) -> None:
        self.browser_login("--base-url", self.server.base_url)
        with FileLock(kippo.REFRESH_LOCK_PATH), mock.patch.object(kippo, "REFRESH_LOCK_TIMEOUT_SECONDS", 0.1):
            self.assertEqual(kippo.obtain_stored_access_token(timeout=5), self.server.tokens["access"])
            with mock.patch.object(kippo, "is_access_token_usable", return_value=False), self.assertRaisesRegex(SystemExit, "another kippo-cli"):
                kippo.obtain_stored_access_token(timeout=5)

    def test_missing_keyring_entry_asks_to_login(self) -> None:
        with self.assertRaisesRegex(SystemExit, "kippo-cli login"):
            kippo.obtain_stored_access_token(timeout=5)

    def test_username_variable_does_not_select_the_password_login(self) -> None:
        os.environ["KIPPO_USERNAME"] = "bob"
        self.browser_login("--base-url", self.server.base_url)
        self.assertEqual(self.server.logins, [])

    def test_stored_tokens_are_not_sent_to_another_base_url(self) -> None:
        self.browser_login("--base-url", self.server.base_url)
        other = self.start_server()
        with self.assertRaises(SystemExit):
            self.run_cli("project-search", "x", "--base-url", other.base_url)
        self.assertEqual((other.logins, other.queries), ([], []))


if __name__ == "__main__":
    unittest.main()
