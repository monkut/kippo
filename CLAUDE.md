# CLAUDE.md

## Project Overview

Kippo is a multi-tenant project tracker: Django 5.2, REST API (DRF), Django admin, Slack commands and GitHub
integration. The React UI is a separate repository, [monkut/kippo-ui](https://github.com/monkut/kippo-ui); its release
build is served under `/ui/`. Deployed on AWS Lambda with Zappa. Setup, environment variables, UI installation and
packaging are in [README.md](README.md); billing rules are in [docs/contract-billing.md](docs/contract-billing.md).

## How to Verify

The tests need PostgreSQL 17 and an S3 endpoint. `docker compose up -d db localstack` starts both.

```bash
export KIPPO_TESTING=True S3_SERVICE_ENDPOINT=http://127.0.0.1:4566 \
  AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=ap-northeast-1
uv run poe test
uv run poe check                                             # ruff
(cd kippo && uv run python manage.py makemigrations --check) # no model change without a migration
```

- Without `KIPPO_TESTING`, six `octocat` test modules fail to import.
- Without `S3_SERVICE_ENDPOINT`, the S3 tests call real AWS.
- `scripts/` (kippo-cli) is a separate project with its own tests:
  `cd scripts && uv run --no-project --with-editable . python -m unittest discover tests`.

## Database

- PostgreSQL only. `projects.0001_initial` and `octocat.0001_initial` create array columns, so a new database cannot be
  built on SQLite.
- A migration that rewrites rows must be safe to run again: a backend without transactional DDL can stop halfway.
  `projects.0048` is an example.

## Conventions

- Data belongs to an organization. API viewsets use `commons.viewsets.OrganizationFilterMixin`; admin classes use the
  organization mixins in `commons/admin.py`. A query without that scope shows one organization's data to another.
- Models with an author extend `commons.models.UserCreatedBaseModel`.
- Scheduled jobs are the functions in `<app>/handlers/functions.py`, called by Lambda events. Several post to Slack.
- `zappa.asynchronous.task` functions run in the same process outside Lambda.
- Slack and GitHub tokens are stored in the database per organization. A copy of a real database can therefore post to
  Slack: clear the tokens first.
