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
