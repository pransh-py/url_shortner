# URL shortener

A FastAPI URL shortener backed by PostgreSQL, built in small, verified stages. Separate Redis instances serve the link cache and short-lived rate limits; daily creation quotas are stored in PostgreSQL.

The [Compose configuration](compose.yaml) is for local development. It is not a production deployment.
