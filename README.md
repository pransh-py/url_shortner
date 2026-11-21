# URL shortener

A FastAPI URL shortener backed by PostgreSQL, built in small, verified stages. Separate Redis instances serve the link cache and short-lived rate limits; daily creation quotas are stored in PostgreSQL.

The [Compose configuration](compose.yaml) is for local development. It is not a production deployment.

## Source guide

- [api/](src/url_shortener/api/) contains HTTP routes and request handling.
- [domain/](src/url_shortener/domain/) contains link creation, resolution and lifecycle rules.
- [storage/](src/url_shortener/storage/) contains PostgreSQL and Redis access.
- [redirector/](src/url_shortener/redirector/) resolves public short codes.
- [identity/](src/url_shortener/identity/) contains the GitHub provider and token helpers.
- [migrations/](src/url_shortener/migrations/) contains SQL migrations; [web/](src/url_shortener/web/) holds static interface assets.
- [tests/](tests/) holds verification code. Integration tests need local Compose PostgreSQL and its admin secret.
- [infra/compose/](infra/compose/) holds local service configuration; [scripts/](scripts/) holds setup and check commands.

## Local setup pointers

Python 3.14.8 is pinned in [.python-version](.python-version). Run [./scripts/bootstrap.sh](scripts/bootstrap.sh) to install project-local uv and dependencies, create missing local secrets, and copy [.env.example](.env.example) to `.env` when absent. Existing configuration and secret files are preserved.

Start the local data services with `docker compose up -d --wait`. Bootstrap does not apply database migrations.

[./scripts/check.sh](scripts/check.sh) checks the lockfile, lint, formatting, compilation and imports, then runs tests. Integration tests are excluded by default.
