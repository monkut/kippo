# kippo README

*kippo* is intended to be a light-weight project tracker.

## Installation

1. Install python 3.13.X

2. clone project from github
    https://github.com/monkut/kippo.git

3. Create the virtualenv and install the requirements:

    > Note:
    > This will use the 'pipenv' created and added in the virtual environment

    ```
    $ pipenv install
    ```

## Command line and Claude Code skill (kippo-cli)

`kippo-cli` looks up kippo projects from a terminal or Claude Code. Each
[release](https://github.com/monkut/kippo/releases/latest) has it attached as a wheel.
Install, login and skill setup: [scripts/README.md](scripts/README.md#install).

## How contracts are billed

[docs/contract-billing.md](docs/contract-billing.md) describes how a contract (契約) becomes billing entries (請求エントリ) and what
happens when it changes.

## API access for programs

A program signs in to the REST API with the username and password of its own kippo account and
gets a token. Kippo issues no API keys. People use their own account through
[kippo-cli](scripts/README.md#authentication).

### Create the account

Needs a superuser, in the kippo admin. Keep this order:

1. **Accounts → Users → Add user**: enter a username that names the program and a long
   random password. Leave password-based authentication enabled.
2. On the page that opens, select **API read-only** and save. The API then refuses every change with a
   `403`, and the account cannot get admin access. Leave it cleared only for a program that has to write.
3. **Accounts → 組織メンバー → Add**: select the user and the organization whose projects the
   program needs. Leave メールアドレス empty and 組織管理者 cleared. Clear 開発者 and 割当対象, so the account
   is not treated as a developer, offered for assignments or sent weekly effort reminders.
4. Only for an account that has to write: open the user again and clear **Staff status**. When the
   organization has a staff email domain, each save of the membership turns it on, which gives admin access.
5. Store the username and password in the program's secret store.

The account sees the data of its organizations only. To revoke access, clear **Active** on the user;
tokens already issued stop working too (within 60 minutes when `API_TOKEN_PERMISSIONS` is on). For an account that can write, also delete its 組織メンバー entries:
saving one can turn **Active** and **Staff status** back on.

### Use the API

```bash
# KIPPO_BASE_URL includes the stage prefix, e.g. https://kippo.example.com/prod
ACCESS=$(jq -n '{username: env.KIPPO_USERNAME, password: env.KIPPO_PASSWORD}' \
  | curl -s "$KIPPO_BASE_URL/api/token/" -H "Content-Type: application/json" -d @- | jq -r .access)

# Active projects, then the GitHub repositories of one project
curl -s "$KIPPO_BASE_URL/api/projects/summary/?is_active=true" -H "Authorization: Bearer $ACCESS"
curl -s "$KIPPO_BASE_URL/api/projects/<project-id>/github-repositories/" -H "Authorization: Bearer $ACCESS"
```

- The access token is valid for 60 minutes. On a `401`, sign in again, or send the `refresh` token to
  `/api/token/refresh/`. A refresh token works once and expires after 30 days; keep the new one from the response.
- Lists are paged: follow `next` until it is `null`.
- All endpoints: `/api/docs/`.

## Local Development

Prerequisites:

- [docker](https://store.docker.com/search?type=edition&offering=community)
- [pgcli](https://www.pgcli.com/) (for local db creation)
- [python 3.13](https://www.python.org/downloads/release/python-3133/)
- [pipenv](https://docs.pipenv.org/)

1. Install development requirements:

    ```
    pipenv install --dev

    # enter environment
    pipenv shell
    ```
    
2. Setup `pre-commit` hooks (_black_, _isort_):

    ```bash
    # assumes pre-commit is installed on system via: `pip install pre-commit`
    pre-commit install
    ```
    
    
3. Configure environment variables:

    > `kippo/kippo/settings.py` reads all deployment-specific values from the environment.
    > For local development, only `DEBUG` and the postgres connection vars need to be set;
    > everything else falls back to sensible defaults defined in `settings.py`.

    ```bash
    export DEBUG=True
    export DB_NAME=kippo
    export DB_USER=postgres
    export DB_PASSWORD=mysecretpassword
    export DB_HOST=127.0.0.1
    export DB_PORT=5432
    ```

    Optional variables that affect serving:

    - `URL_PREFIX` — prefix prepended to `STATIC_URL`, `LOGIN_REDIRECT_URL`, etc. Required when the
      app is mounted under a stage path such as `/prod/` (e.g. on AWS API Gateway).
    - `HOST_URL` — public origin without `URL_PREFIX`, e.g. `https://example.com`. Required on a deployment: links in
      Slack messages are built from it. `manage.py check` warns (`commons.W001`) when it is unset or a loopback address.
    - `STATIC_URL` is **derived** as `f"{URL_PREFIX}/static/"` — do not set it directly.
    - `ALLOWED_HOSTS` — comma-separated list; defaults to `*`.
    - `API_TOKEN_PERMISSIONS` — `True`: access tokens carry the user's permissions, so API requests skip the
      user lookup, and permission changes apply when the token ends (60 minutes at most). Defaults to `False`.

    Required on Lambda, where the app does not start without it:

    - `SECRET_KEY` — long random value that signs API tokens and sessions. Set it in `environment_variables` of the
      stage in `zappa_settings.json`, next to `DB_PASSWORD`. Changing it signs everyone out.

5. Setup database:

    ```
    # From the repository root run the following
    docker run --name postgres -e POSTGRES_PASSWORD=mysecretpassword -e POSTGRES_USER=postgres -p 5432:5432 -d postgres
    
    # create the database in the container
    pgcli -h localhost -p 5432 -U postgres -W
    
    # Create the database (make sure it matches the name defined in your kippo.settings.local configuration)
    > CREATE DATABASE kippo;
    > \q
    
    # Make migrations and migrate (create tables in the database)
    cd kippo
    python manage.py makemigrations
    python manage.py migrate
    
    # Load initial fixtures
    python manage.py loaddata `default_columnset`
    python manage.py loaddata default_labelset
    
    # Create management users
    python manage.py loaddata required_bot_users
    
    # load countries to database
    # - loads countries from accounts/fixtures/countries.csv
    python manage.py loadcountries
   
    # create bucket
    `python manage.py `create_required_buckets``
    ```
   
### Test Fixtures

The following fixtures are prepared for local testing and development of the admin:

```bash
python manage.py loaddata testdata`
```

creates the following:

Organizations:
- org1
- org2

User:
- admin (org1, org2)
- org1-user1 (org1)
- org2-user1 (org2)
- dualorg-user3 (org1, org2)
- unassigned-org1 (auto-created for org)
- unassigned-org2 (auto-created for org)

Required Bot Users:
- cli-manager
- github-manager

Where user passwords are set to: 5up3r-53cr3t-p@$$w0rd


## Deploying the kippo-ui SPA

The Django backend serves the [monkut/kippo-ui](https://github.com/monkut/kippo-ui)
React SPA under `/ui/`. The SPA bundle is **not** vendored in this repo — it is downloaded
from the latest `monkut/kippo-ui` GitHub release at deploy time by the `update_ui`
management command.

### One-step deploy (recommended)

```bash
uv run poe update-ui
```

This poe task is a sequence that runs:

```bash
uv run python manage.py update_ui
uv run python manage.py collectstatic --noinput
```

`update_ui` downloads `kippo-ui-build-prod.tar.gz` from the latest release of
`monkut/kippo-ui` and extracts the `client/` directory into `static/ui/`
(at the repo root). `collectstatic` then copies it into `STATIC_ROOT`
(`kippo/staticfiles/`) where whitenoise can serve it.

> **`collectstatic` is mandatory after `update_ui`.** Without it, `/ui/*` returns
> 404 from Django even though the API still works — the `update_ui` step alone
> writes to the source directory only, not to `STATIC_ROOT`.

### Stage-matched UI bundles (`--base-prefix` / `KIPPO_UI_BASE_PREFIX`)

The kippo-ui Vite bundle hard-codes its asset `base` URL at build time. To serve
the SPA from a non-prod API Gateway stage (e.g. the `dev` or `stg` stage where
assets live under `/dev/static/ui/...` or `/stg/static/ui/...`), select the
stage-matched tarball with `--base-prefix`:

```bash
# Dev stage (Zappa dev stage, URL_PREFIX=dev)
uv run python manage.py update_ui --base-prefix=/dev
uv run python manage.py collectstatic --noinput

# Staging stage (Zappa stg stage, URL_PREFIX=stg)
uv run python manage.py update_ui --base-prefix=/stg
uv run python manage.py collectstatic --noinput

# Or via env var (no poe-task changes needed)
KIPPO_UI_BASE_PREFIX=/dev uv run poe update-ui
```

Resolution order, highest precedence first:

1. `--tarball-name <name>` — explicit override (existing escape hatch from #256)
2. `--base-prefix <prefix>` — mapped via the `TARBALL_BY_PREFIX` table
3. `KIPPO_UI_BASE_PREFIX` env var — same mapping as `--base-prefix`
4. Default `--base-prefix=/prod` → `kippo-ui-build-prod.tar.gz` (no production regression)

Known prefixes and their tarballs:

| `--base-prefix`     | Release asset                  |
| ---                 | ---                            |
| (unset, defaults to `/prod`) | `kippo-ui-build-prod.tar.gz` |
| `/prod`             | `kippo-ui-build-prod.tar.gz`   |
| `/stg`              | `kippo-ui-build-stg.tar.gz`    |
| `/dev`              | `kippo-ui-build-dev.tar.gz`    |

An unknown `--base-prefix` (e.g. `/staging`) fails fast with a `CommandError`
that lists the known prefixes — use `--tarball-name=<name>` to override
explicitly when needed.

> **Note**: the `/dev` and `/stg` paths require the matching `monkut/kippo-ui`
> CI change that publishes per-stage tarballs alongside the existing prod
> tarball to be merged and a release cut. Until then, `--base-prefix=/dev` or
> `--base-prefix=/stg` will fail at the asset-lookup step with "tarball not
> found in release".

### GitHub API rate limits

`update_ui` calls the unauthenticated GitHub API. If you hit a 403 rate-limit,
set a personal access token (any token with `public_repo` scope) and rerun:

```bash
export GITHUB_TOKEN=<your-pat>
uv run poe update-ui
```

The retry path in `update_ui.py` currently handles only 5xx and 429 — 403s are
not retried automatically.

### How the UI is mounted

The Django URL conf (`kippo/kippo/urls.py`) catches every path under `/ui/` with a
`SPAView` that returns the SPA's `index.html` so React Router can take over
client-side. SPA assets (JS/CSS) are served from `/static/ui/assets/` by whitenoise.

If `SPAView` raises `Http404("UI not installed. Run 'uv run poe update-ui' to install.")`,
either `update_ui` was never run or `collectstatic` was skipped after running it.

## Static files configuration

kippo uses [whitenoise](https://whitenoise.evans.io/) middleware to serve static
files in production. Relevant settings (in `kippo/kippo/settings.py`):

| Setting | Value | Notes |
| --- | --- | --- |
| `STATIC_URL` | `f"{URL_PREFIX}/static/"` | Derived from `URL_PREFIX` env var |
| `STATIC_ROOT` | `<repo>/kippo/staticfiles/` | Target of `collectstatic` |
| `STATICFILES_DIRS` | `[("ui", "<repo>/static/ui/")]` if present | Populated by `update_ui` |
| `WHITENOISE_STATIC_PREFIX` | `/static/` | See whitenoise issue #164 |
| `STORAGES["staticfiles"]` | `commons.storage.KippoStaticFilesStorage` | See note below |
| `WHITENOISE_IMMUTABLE_FILE_TEST` | Django + Vite hash patterns | Long-lived `immutable` caching for hashed assets |

> **`KippoStaticFilesStorage`** wraps whitenoise's `CompressedManifestStaticFilesStorage`
> (Django 5.1+ `STORAGES` API). Django-owned assets are content-hashed and
> pre-compressed as usual. The `static/ui/` bundle is excluded from hashing —
> Vite already hashes those filenames and the SPA's `index.html` hard-codes them —
> but is still pre-compressed. `WHITENOISE_IMMUTABLE_FILE_TEST` recognises both hash
> styles so all of them are served with `Cache-Control: max-age=315360000, public, immutable`.

## Scheduled jobs (zappa)

The `events` of a stage in `zappa_settings.json` (gitignored) start the jobs. The expressions are in UTC.

| Function | Expression | Sent |
| --- | --- | --- |
| `accounts.handlers.functions.post_personalholidays` | `cron(1 * ? * * *)` | workdays 9:00 of each organization |
| `projects.handlers.functions.run_project_cost_reports` | `cron(1 * ? * * *)` | workdays 9:00 of the project's organization |
| `projects.handlers.functions.run_weeklyprojectstatus` | `cron(1 * ? * * *)` | Monday 9:00 of each organization |
| `feedback.handlers.functions.run_weeklyfeedbacksummary` | `cron(5 * ? * * *)` | Monday 9:00 of each organization |
| `projects.handlers.functions.run_weeklyeffort_close_reminder` | `cron(0 4 ? * * *)` | daily 13:00 JST for all: weekly effort closes at a JST time |
| `octocat.event_handlers.webhooks.process_webhooks` | `cron(0 * ? * MON-FRI *)` | |
| `tasks.handlers.clean.delete` | `cron(20 0 ? * SUN *)` | |

The first four run every hour and handle only the organizations where it is 9 o'clock in their `timezone_name`. With an
expression that runs once a day at 9:00 JST, organizations in other timezones get no report. A run by hand
(`zappa invoke`) includes every organization.

When a job fails for one organization, it logs the error with the organization and goes on with the next.

## Deployment package size (zappa)

The prod Lambda runs with `slim_handler: true`, so every cold start downloads the
deployment tarball from S3 and extracts it before Django can import. Cold-start
time therefore scales with package size (measured 2026-09: 8–11 s per container
with a 103 MB / 266 MB-extracted package). Keep the package small.

`zappa_settings.json` is gitignored, so the recommended `exclude` list is
documented here. Apply it to every stage:

```json
"exclude": [
    "test_*.py", "__pycache__",
    "*.map", "*.sketch", "*.sketch.gz",
    "pyright", "pyright-*",
    "ruff", "ruff-*",
    "poethepoet", "poethepoet-*",
    "freezegun", "freezegun-*",
    "openapi_python_client", "openapi_python_client-*",
    "xmlrunner", "unittest_xml_reporting-*"
]
```

- `*.map` — source maps under `staticfiles/` (DevTools only).
- `*.sketch`, `*.sketch.gz` — design-tool source files; only exported PNGs are served.
  `collectstatic` never removes stale copies from `staticfiles/`, so run it with
  `--clear` once after deleting a static source file.
- The rest are dev-group dependencies that zappa otherwise copies from the venv.
  Deploying from a venv created with `uv sync --no-dev` makes those entries
  redundant but harmless.

Check the result with `uv run zappa package prod` (writes a local tarball; delete
it afterwards) — `tar -tzvf <tarball> | sort -k3 -n | tail` shows the largest files.

## Optional Features

### ProjectId Mapping file output

Optionally, the environment variable, `PROJECTID_MAPPING_JSON_S3URI` may be defined to periodically write the *Active* 
ProjectIds to Project names in the following json format:

```json
{
    "last_updated": "2020-10-01T01:10:00+9:00",
    "{KippoProject.id (uuid)}":  "{KippoProject.name}"
}
```

> NOTE: appropriate permissions need to be applied to the related kippo execution role

To enable this feature the envar must be defined and related Cloudwatch event set to fire the following handler periodically (daily expected):

`projects.handlers.functions.handle_write_projectid_mapping_event` 