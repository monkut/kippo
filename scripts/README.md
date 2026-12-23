# kippo-cli

Operator CLI for interacting with a running kippo instance via its REST API.

This directory is a **standalone Python project** — it has its own
`pyproject.toml` and is **not** packaged with the kippo Django project. Its
dependencies (`keyring`, `requests`, `python-toon`) are not part of kippo's runtime deps.

## Install

Every [kippo release](https://github.com/monkut/kippo/releases/latest) has the
CLI attached as a wheel, `kippo_cli-<version>-py3-none-any.whl`. Install it with
[uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
# 1. Download the wheel of the latest release into an empty directory
#    (or download it in a browser from the release page)
gh release download --repo monkut/kippo --pattern "kippo_cli-*.whl" --dir kippo-cli-wheel

# 2. Install; `kippo-cli` lands on PATH
uv tool install kippo-cli-wheel/kippo_cli-*.whl
kippo-cli --help
```

Then [store your credentials](#store-credentials-once-login) and, for Claude Code,
[install the skill](#claude-code-skill).

To update, download the new wheel into an empty directory and run
`uv tool install --reinstall <wheel>`. Every merge to `main` makes a release, so
most releases have the same `kippo-cli` version as the one before.

### Unreleased commit (`uvx`)

Runs a branch, tag or commit without installing it:

```bash
uvx --from "git+https://github.com/monkut/kippo.git@<branch-tag-or-sha>#subdirectory=scripts" kippo-cli --help
```

### From a local clone

```bash
cd scripts
uv run kippo-cli --help          # uses scripts/pyproject.toml automatically
```

## Authentication

All subcommands accept the same credentials/base-URL options, which fall back
to environment variables. If `--password` and `KIPPO_PASSWORD` are both unset
and stdin is a TTY, the script prompts via `getpass` — keeps secrets off `ps`.

| Option       | Env var          |
|--------------|------------------|
| `--base-url` | `KIPPO_BASE_URL` |
| `--username` | `KIPPO_USERNAME` |
| `--password` | `KIPPO_PASSWORD` |

### Store credentials once (`login`)

```bash
kippo-cli login --base-url https://kippo.example.com --username alice   # prompts for password
```

`login` checks the credentials, then stores the base URL, username and password
in the OS keyring (GNOME Keyring, macOS Keychain). Later commands need no options
or environment variables. Run it again after a password change.

Order: option, environment variable, keyring. The stored password is only sent to
the base URL it was stored for. On hosts without a keyring (CI, headless), use the
environment variables.

## Claude Code skill

[`skills/kippo/SKILL.md`](skills/kippo/SKILL.md) lets Claude Code look up projects
through `kippo-cli`. Set up once per person and computer; no clone needed:

```bash
# 1. CLI, from the latest release
gh release download --repo monkut/kippo --pattern "kippo_cli-*.whl" --dir kippo-cli-wheel
uv tool install kippo-cli-wheel/kippo_cli-*.whl

# 2. Your own kippo account (prompts for the password)
kippo-cli login --base-url <kippo base URL> --username <your username>

# 3. Skill
claude plugin marketplace add monkut/kippo
claude plugin install kippo@kippo
```

The account needs a kippo password; `login` does not support Google sign-in.
Results are limited to the projects that account can see.

Update the CLI as described in [Install](#install), and the skill with `claude plugin update kippo@kippo`.

## Tests

```bash
cd scripts
uv run python -m unittest discover tests
```

## Subcommands

### `project-search`

Case-insensitive name search on `GET /api/projects/summary/`. Prints a JSON list
with `id`, `name`, `customer_name`, `category` and closed state. `--active` limits
it to active, open projects.

```bash
kippo-cli project-search "meeting"
```

### `project-show`

Prints one project's full record as JSON.

```bash
kippo-cli project-show <project-id>
```

### `project-details`

Paginates `GET /api/projects/?is_active=true` and writes every
`ActiveKippoProject` to a file as JSON (default) or TOON.

```bash
# JSON, default filename (active_projects_<YYYYMMDD_HHMMSS>JST.json in cwd)
kippo-cli project-details \
    --base-url https://kippo.example.com \
    --username alice         # prompts for password

# TOON output, explicit destination, env-var credentials
KIPPO_BASE_URL=https://kippo.example.com \
KIPPO_USERNAME=alice \
KIPPO_PASSWORD=secret \
    kippo-cli project-details --format toon --output /tmp/projects.toon

# Same thing without installing
uvx --from git+https://github.com/monkut/kippo.git#subdirectory=scripts \
    kippo-cli project-details \
    --base-url https://kippo.example.com --username alice --format toon
```

TOON encoding uses [python-toon](https://github.com/xaviviro/python-toon) for a
more token-efficient representation when feeding the data to LLMs. The TOON
output keys each project by `"{name}({id})"` at the top level (rather than the
default `[N]:` array marker), making individual projects directly addressable;
`id` and `name` are not duplicated inside the body.
