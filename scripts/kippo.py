#!/usr/bin/env python3
"""kippo-cli — operator CLI for interacting with a running kippo instance via its REST API.

Install the wheel attached to the latest release: https://github.com/monkut/kippo/releases/latest

Subcommands:
  login             Sign in through the browser (Google) and store the login in the OS keyring.
  project-search    Find projects by name; prints JSON (id, name, customer, ...).
  project-show      Print one project's full record as JSON.
  project-details   Dump every ActiveKippoProject to a JSON or TOON file.

Authentication: JWT via /api/token/. Credentials and base URL are taken from CLI options,
then environment variables (KIPPO_USERNAME / KIPPO_PASSWORD / KIPPO_BASE_URL), then the
OS keyring entry written by `kippo-cli login`.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import getpass
import hashlib
import json
import os
import queue
import secrets
import sys
import threading
import time
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import keyring
import requests
from filelock import FileLock, Timeout
from keyring.errors import KeyringError
from toon import encode as toon_encode

# Distinct from the kippo Django package — this file is run as a script via `uv run`,
# never imported. The kippo package lives under <repo>/kippo/ and is not on sys.path
# when this script is invoked.
PROG = "kippo-cli"

JST = datetime.timezone(datetime.timedelta(hours=9))

TOKEN_PATH = "/api/token/"
TOKEN_REFRESH_PATH = "/api/token/refresh/"
CLI_TOKEN_PATH = "/api/token/cli/"
CLI_LOGIN_PAGE_PATH = "/accounts/cli-login/"
PROJECTS_PATH = "/api/projects/"
PROJECTS_SUMMARY_PATH = "/api/projects/summary/"
DEFAULT_PAGE_SIZE = 200  # matches CustomPageNumberPagination.max_page_size

# One keyring entry holds the login as JSON: base_url and username, with either
# access and refresh (browser login) or password (login --username).
KEYRING_SERVICE = "kippo-cli"
KEYRING_ENTRY = "default"

BROWSER_LOGIN_TIMEOUT_SECONDS = 300
ACCESS_TOKEN_MARGIN_SECONDS = 60
# kippo invalidates a refresh token when it is used, so only one kippo-cli process may refresh at a time.
REFRESH_LOCK_PATH = Path.home() / ".cache" / "kippo-cli" / "refresh.lock"
REFRESH_LOCK_TIMEOUT_SECONDS = 60


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    login = subparsers.add_parser(
        "login",
        help="Sign in and store the login in the OS keyring.",
        description=(
            "Opens kippo in the browser to sign in (Google) and approve kippo-cli, then stores the login in the OS keyring. "
            "With --username, asks for the account's kippo password instead. --base-url is only needed the first time."
        ),
    )
    _add_auth_arguments(login)
    # KIPPO_USERNAME is for the other commands: only an explicit --username selects the password login
    login.set_defaults(handler=handle_login, username=None)

    project_search = subparsers.add_parser(
        "project-search",
        help="Find projects by name; prints JSON.",
        description="Case-insensitive name search on /api/projects/summary/. Prints a JSON list ([] when nothing matches).",
    )
    _add_auth_arguments(project_search)
    project_search.add_argument("name", help="Part of the project name.")
    project_search.add_argument("--active", action="store_true", help="Only active, open projects (default: closed projects too).")
    project_search.set_defaults(handler=handle_project_search)

    project_show = subparsers.add_parser("project-show", help="Print one project's full record as JSON.")
    _add_auth_arguments(project_show)
    project_show.add_argument("project_id", type=uuid.UUID, help="Project ID (UUID), as returned by project-search.")
    project_show.set_defaults(handler=handle_project_show)

    project_details = subparsers.add_parser(
        "project-details",
        help="Dump every ActiveKippoProject to a JSON or TOON file.",
        description="Fetches /api/projects/?is_active=true (paginated) and writes the result to a file.",
    )
    _add_auth_arguments(project_details)
    project_details.add_argument(
        "--format",
        choices=("json", "toon"),
        default="json",
        help="Output format (default: json). 'toon' uses python-toon for token-efficient encoding.",
    )
    project_details.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output file path. Defaults to active_projects_<YYYYMMDD_HHMMSS>JST.<ext> in the cwd.",
    )
    project_details.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_PAGE_SIZE,
        help=f"Page size requested from the API (default: {DEFAULT_PAGE_SIZE}).",
    )
    project_details.set_defaults(handler=handle_project_details)

    return parser


def _add_auth_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--base-url",
        default=os.environ.get("KIPPO_BASE_URL"),
        help="Kippo base URL, e.g. https://kippo.example.com (env: KIPPO_BASE_URL)",
    )
    sub.add_argument(
        "--username",
        default=os.environ.get("KIPPO_USERNAME"),
        help="Kippo username (env: KIPPO_USERNAME)",
    )
    sub.add_argument(
        "--password",
        default=os.environ.get("KIPPO_PASSWORD"),
        help="Kippo password (env: KIPPO_PASSWORD; prompts via getpass if absent and stdin is a TTY)",
    )
    sub.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP request timeout in seconds (default: 30).",
    )


def load_stored_credentials() -> dict[str, str]:
    try:
        entry = keyring.get_password(KEYRING_SERVICE, KEYRING_ENTRY)
    except KeyringError as error:
        print(f"OS keyring unavailable: {error}", file=sys.stderr)
        return {}
    return json.loads(entry) if entry else {}


def apply_stored_credentials(args: argparse.Namespace) -> None:
    """Fill the options that were not given from the keyring entry.

    The entry is used only for the base URL and username it was stored for, so a
    different --base-url never receives the stored password or tokens.
    """
    if args.base_url and args.username and args.password:
        return
    stored = load_stored_credentials()
    if not stored:
        return
    if args.base_url and args.base_url.rstrip("/") != stored["base_url"]:
        return
    if args.username and args.username != stored["username"]:
        return
    args.base_url = stored["base_url"]
    args.username = stored["username"]
    args.password = args.password or stored.get("password")
    args.has_stored_tokens = not args.password and "refresh" in stored


def resolve_credentials(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    args.has_stored_tokens = False
    if args.handler is not handle_login:
        apply_stored_credentials(args)
    elif not args.username:
        args.base_url = (args.base_url or load_stored_credentials().get("base_url") or "").rstrip("/")
        if not args.base_url:
            parser.error("missing required argument: --base-url (or set KIPPO_BASE_URL)")
        return
    missing = [name for name, value in (("--base-url", args.base_url), ("--username", args.username)) if not value]
    if missing:
        parser.error(f"missing required argument(s): {', '.join(missing)} (or set the corresponding KIPPO_* env vars, or run `{PROG} login`)")
    if not args.password and not args.has_stored_tokens:
        # Prefer interactive prompt over --password on argv (visible in process listings)
        if not sys.stdin.isatty():
            parser.error("missing --password (or set KIPPO_PASSWORD); stdin is not a TTY so cannot prompt")
        args.password = getpass.getpass(f"Password for {args.username}: ")
    args.base_url = args.base_url.rstrip("/")


def obtain_access_token(base_url: str, username: str, password: str, timeout: float) -> str:
    response = requests.post(
        f"{base_url}{TOKEN_PATH}",
        json={"username": username, "password": password},
        timeout=timeout,
    )
    if response.status_code != HTTPStatus.OK:
        raise SystemExit(f"authentication failed ({response.status_code}): {response.text.strip()[:500]}")
    return response.json()["access"]


def store_login(entry: dict[str, str]) -> None:
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_ENTRY, json.dumps(entry))
    except KeyringError as error:
        raise SystemExit(f"could not store the login in the OS keyring: {error}") from error


def is_access_token_usable(access_token: str) -> bool:
    payload = access_token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return claims["exp"] > time.time() + ACCESS_TOKEN_MARGIN_SECONDS


def load_stored_tokens() -> dict[str, str]:
    login = load_stored_credentials()
    if "refresh" not in login:
        raise SystemExit(f"no stored login: run `{PROG} login`")
    return login


def obtain_stored_access_token(timeout: float) -> str:
    """The browser login's access token, refreshed when it is about to expire."""
    login = load_stored_tokens()
    if is_access_token_usable(login["access"]):
        return login["access"]
    REFRESH_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(REFRESH_LOCK_PATH, timeout=REFRESH_LOCK_TIMEOUT_SECONDS):
            return refresh_stored_access_token(timeout)
    except Timeout:
        raise SystemExit(f"another {PROG} process is still refreshing the login; stop it and try again") from None


def refresh_stored_access_token(timeout: float) -> str:
    """Call only while holding the refresh lock."""
    login = load_stored_tokens()  # read again: another process may have refreshed it
    if is_access_token_usable(login["access"]):
        return login["access"]
    response = requests.post(f"{login['base_url']}{TOKEN_REFRESH_PATH}", json={"refresh": login["refresh"]}, timeout=timeout)
    if response.status_code == HTTPStatus.UNAUTHORIZED:
        raise SystemExit(f"login expired: run `{PROG} login`")
    if response.status_code != HTTPStatus.OK:
        raise SystemExit(f"could not refresh the login ({response.status_code}): {response.text.strip()[:500]}")
    store_login({**login, **response.json()})
    return response.json()["access"]


def get_access_token(args: argparse.Namespace) -> str:
    if args.has_stored_tokens:
        return obtain_stored_access_token(args.timeout)
    return obtain_access_token(args.base_url, args.username, args.password, args.timeout)


def wait_for_browser_approval(base_url: str, code_challenge: str) -> str:
    """Open kippo's approval page and return the code it sends to this computer (kippo: accounts/cli_login.py)."""
    state = secrets.token_urlsafe(32)
    codes: queue.Queue[str] = queue.Queue()

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            """Keep the code out of the terminal."""

        def do_GET(self) -> None:
            url = urlparse(self.path)
            query = parse_qs(url.query)
            is_approval = url.path == "/callback" and "code" in query and secrets.compare_digest(query.get("state", [""])[0].encode(), state.encode())
            self.send_response(HTTPStatus.OK if is_approval else HTTPStatus.NOT_FOUND)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if is_approval:
                self.wfile.write(b"kippo-cli received the approval. Close this tab and return to the terminal.\n")
                codes.put(query["code"][0])

    with ThreadingHTTPServer(("127.0.0.1", 0), CallbackHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        query = urlencode({"port": server.server_port, "state": state, "code_challenge": code_challenge})
        url = f"{base_url}{CLI_LOGIN_PAGE_PATH}?{query}"
        print(f"Approve {PROG} in the browser on this computer. If it does not open, go to:\n{url}", file=sys.stderr)
        webbrowser.open(url)
        try:
            return codes.get(timeout=BROWSER_LOGIN_TIMEOUT_SECONDS)
        except queue.Empty:
            raise SystemExit(f"no approval received within {BROWSER_LOGIN_TIMEOUT_SECONDS // 60} minutes") from None
        finally:
            server.shutdown()


def login_with_browser(base_url: str, timeout: float) -> dict[str, str]:
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
    code = wait_for_browser_approval(base_url, code_challenge)
    response = requests.post(f"{base_url}{CLI_TOKEN_PATH}", json={"code": code, "code_verifier": code_verifier}, timeout=timeout)
    if response.status_code != HTTPStatus.OK:
        raise SystemExit(f"login failed ({response.status_code}): {response.text.strip()[:500]}")
    tokens = response.json()
    return {"base_url": base_url, "username": tokens["username"], "access": tokens["access"], "refresh": tokens["refresh"]}


def get_json(url: str, token: str, timeout: float, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params, timeout=timeout)
    if response.status_code != HTTPStatus.OK:
        raise SystemExit(f"fetch failed ({response.status_code}): {response.text.strip()[:500]}")
    return response.json()


def fetch_all_pages(url: str, token: str, params: dict[str, Any], timeout: float) -> list[dict[str, Any]]:
    payload = get_json(url, token, timeout, params)
    results = list(payload["results"])
    while payload.get("next"):
        payload = get_json(payload["next"], token, timeout)
        results.extend(payload["results"])
    return results


def fetch_active_projects(base_url: str, token: str, page_size: int, timeout: float) -> list[dict[str, Any]]:
    return fetch_all_pages(f"{base_url}{PROJECTS_PATH}", token, {"is_active": "true", "page_size": page_size}, timeout)


def print_json(data: Any) -> None:  # noqa: ANN401
    print(json.dumps(data, indent=2, ensure_ascii=False))


def default_output_path(fmt: str) -> Path:
    stamp = datetime.datetime.now(tz=JST).strftime("%Y%m%d_%H%M%S")
    return Path.cwd() / f"active_projects_{stamp}JST.{fmt}"


def serialize(projects: list[dict[str, Any]], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(projects, indent=2, ensure_ascii=False, default=str)
    # TOON: key each project by "{name}({id})" instead of the default [N] array marker,
    # so each project is directly addressable. id and name are dropped from the body
    # since they're now in the key.
    keyed = {f"{p['name']}({p['id']})": {k: v for k, v in p.items() if k not in ("id", "name")} for p in projects}
    return toon_encode(keyed)


def handle_login(args: argparse.Namespace) -> int:
    if args.username:
        obtain_access_token(args.base_url, args.username, args.password, args.timeout)
        login = {"base_url": args.base_url, "username": args.username, "password": args.password}
    else:
        login = login_with_browser(args.base_url, args.timeout)
    store_login(login)
    print(f"stored the login of {login['username']} at {login['base_url']} in the OS keyring", file=sys.stderr)
    return 0


def handle_project_search(args: argparse.Namespace) -> int:
    token = get_access_token(args)
    params = {"search": args.name, "page_size": DEFAULT_PAGE_SIZE}
    if args.active:
        params["is_active"] = "true"
    print_json(fetch_all_pages(f"{args.base_url}{PROJECTS_SUMMARY_PATH}", token, params, args.timeout))
    return 0


def handle_project_show(args: argparse.Namespace) -> int:
    token = get_access_token(args)
    print_json(get_json(f"{args.base_url}{PROJECTS_PATH}{args.project_id}/", token, args.timeout))
    return 0


def handle_project_details(args: argparse.Namespace) -> int:
    token = get_access_token(args)
    projects = fetch_active_projects(args.base_url, token, args.page_size, args.timeout)

    output_path = args.output or default_output_path(args.format)
    output_path.write_text(serialize(projects, args.format), encoding="utf-8")
    print(f"wrote {len(projects)} project(s) to {output_path}", file=sys.stderr)
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    resolve_credentials(parser, args)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
