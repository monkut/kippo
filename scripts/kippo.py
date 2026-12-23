#!/usr/bin/env python3
"""kippo-cli — operator CLI for interacting with a running kippo instance via its REST API.

This file is the source for the ``kippo-cli`` console script. Dependencies are
declared in scripts/pyproject.toml; install with:

    uvx --from git+https://github.com/monkut/kippo.git#subdirectory=scripts kippo-cli --help

Subcommands:
  login             Check credentials and store them in the OS keyring.
  project-search    Find projects by name; prints JSON (id, name, customer, ...).
  project-show      Print one project's full record as JSON.
  project-details   Dump every ActiveKippoProject to a JSON or TOON file.

Authentication: JWT via /api/token/. Credentials and base URL are taken from CLI options,
then environment variables (KIPPO_USERNAME / KIPPO_PASSWORD / KIPPO_BASE_URL), then the
OS keyring entry written by `kippo-cli login`.
"""

from __future__ import annotations

import argparse
import datetime
import getpass
import json
import os
import sys
import uuid
from http import HTTPStatus
from pathlib import Path
from typing import Any

import keyring
import requests
from keyring.errors import KeyringError
from toon import encode as toon_encode

# Distinct from the kippo Django package — this file is run as a script via `uv run`,
# never imported. The kippo package lives under <repo>/kippo/ and is not on sys.path
# when this script is invoked.
PROG = "kippo-cli"

JST = datetime.timezone(datetime.timedelta(hours=9))

TOKEN_PATH = "/api/token/"
PROJECTS_PATH = "/api/projects/"
PROJECTS_SUMMARY_PATH = "/api/projects/summary/"
DEFAULT_PAGE_SIZE = 200  # matches CustomPageNumberPagination.max_page_size

# One keyring entry holds base_url, username and password together as JSON.
KEYRING_SERVICE = "kippo-cli"
KEYRING_ENTRY = "default"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    login = subparsers.add_parser(
        "login",
        help="Check credentials and store them in the OS keyring.",
        description="Requests a token to check the credentials, then stores base URL, username and password in the OS keyring.",
    )
    _add_auth_arguments(login)
    login.set_defaults(handler=handle_login)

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
    different --base-url never receives the stored password.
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
    args.password = args.password or stored["password"]


def resolve_credentials(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.handler is not handle_login:
        apply_stored_credentials(args)
    missing = [name for name, value in (("--base-url", args.base_url), ("--username", args.username)) if not value]
    if missing:
        parser.error(f"missing required argument(s): {', '.join(missing)} (or set the corresponding KIPPO_* env vars, or run `{PROG} login`)")
    if not args.password:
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
    obtain_access_token(args.base_url, args.username, args.password, args.timeout)
    entry = json.dumps({"base_url": args.base_url, "username": args.username, "password": args.password})
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_ENTRY, entry)
    except KeyringError as error:
        raise SystemExit(f"could not store credentials in the OS keyring: {error}") from error
    print(f"stored credentials for {args.username} at {args.base_url} in the OS keyring", file=sys.stderr)
    return 0


def handle_project_search(args: argparse.Namespace) -> int:
    token = obtain_access_token(args.base_url, args.username, args.password, args.timeout)
    params = {"search": args.name, "page_size": DEFAULT_PAGE_SIZE}
    if args.active:
        params["is_active"] = "true"
    print_json(fetch_all_pages(f"{args.base_url}{PROJECTS_SUMMARY_PATH}", token, params, args.timeout))
    return 0


def handle_project_show(args: argparse.Namespace) -> int:
    token = obtain_access_token(args.base_url, args.username, args.password, args.timeout)
    print_json(get_json(f"{args.base_url}{PROJECTS_PATH}{args.project_id}/", token, args.timeout))
    return 0


def handle_project_details(args: argparse.Namespace) -> int:
    token = obtain_access_token(args.base_url, args.username, args.password, args.timeout)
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
