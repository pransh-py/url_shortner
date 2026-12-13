<div align="center">
  <h1>url-ly.in</h1>
  <p>Shorten a URL, give it an optional expiry and share it without signing in.</p>
  <p><a href="https://app.url-ly.in/">Shorten a link</a> · <a href="#architecture">Architecture</a> · <a href="#local-development">Run locally</a> · <a href="CONTRIBUTING.md">Contribute</a></p>
</div>

Paste a registration form into [url-ly.in](https://url-ly.in/), set the deadline in your local time and copy the short link. Anyone with the link can open it until the deadline. Leave the date empty for a link without a scheduled expiry. Public links have no owner controls, so check the destination and date before you share.

## Architecture

[![Caddy routes the browser to the FastAPI management and redirect services. PostgreSQL stores links, Redis handles counters and caching, and an SQS consumer records daily redirects.](src/url_shortener/web/architecture.svg)](src/url_shortener/web/architecture.excalidraw)

[Editable Excalidraw source](src/url_shortener/web/architecture.excalidraw) · [Mobile drawing](src/url_shortener/web/architecture-mobile.svg) · [Interactive guide](https://app.url-ly.in/#docs)

<details>
<summary>AWS deployment and backup architecture</summary>

[![GitHub Actions publishes to Amazon ECR and uses Systems Manager to deploy to EC2. The host sends backups to Amazon S3 and queues events in Amazon SQS.](src/url_shortener/web/aws.svg)](src/url_shortener/web/aws.excalidraw)

[Editable AWS drawing](src/url_shortener/web/aws.excalidraw) · [Phone layout](src/url_shortener/web/aws-mobile.svg)

</details>

### Follow a link

1. **Create.** [Caddy](infra/caddy/Caddyfile.production) sends requests for `app.url-ly.in` to the management API. The [public endpoint](src/url_shortener/api/public_links.py) checks the request origin and rate limits. It validates the destination and optional expiry, then saves the link in PostgreSQL. The browser supplies an idempotency key so a retry can recover the same result.
2. **Open.** The browser asks `s.url-ly.in` for the eight-character code. The [redirector](src/url_shortener/api/redirect.py) checks a separate rate counter. Its [resolver](src/url_shortener/redirector/resolver.py) looks for a fresh Redis entry and falls back to a restricted PostgreSQL view. A valid link returns HTTP `302`. The browser fetches the destination directly.
3. **Count.** A successful `GET` can enqueue an event for Amazon SQS. `HEAD` checks do not count. The [worker](src/url_shortener/worker/consumer.py) handles duplicate events, updates daily totals and acknowledges the message after commit. Recorded redirects can lag, include bots or miss dropped events.

### Why these choices?

| Decision | Benefit and trade-off |
| --- | --- |
| Separate FastAPI services | Redirect traffic can use independent processes and a read-only database role. Both services still depend on one host in production. |
| PostgreSQL and two [Redis instances](infra/compose/redis/) | PostgreSQL owns links and daily quotas. One Redis can evict cached destinations. The other protects minute counters from eviction. If counters become unavailable, public creation pauses and the redirector keeps serving links. |
| Bounded caching | Cache hits leave the original deadline alone. The copy lasts at most 60 seconds and never beyond link expiry. A failed invalidation can briefly leave an earlier result visible. |
| Background analytics | The browser can follow a redirect before the worker writes a count. Failed messages can move to a dead-letter queue. |
| Plain [HTML, CSS and JavaScript](src/url_shortener/web/) | FastAPI serves the form and documentation from the same image. Local development needs no Node build or third-party font requests. |

By default, public creation allows 10 attempts per IP per minute, 60 attempts site-wide per minute and 1,000 successful public creations per UTC day across all visitors. These limits are configurable. Avoid putting secrets in a destination URL.

## Local development

Use a Bash shell, Git, Docker with Compose v2, and **Python 3.14.8** available as `python3`. Run the commands from the checkout root. Local HTTP uses ElasticMQ in place of SQS and requires no AWS credentials or GitHub OAuth app.

```sh
git clone https://github.com/pransh-py/url_shortner.git
cd url_shortner
./scripts/bootstrap.sh
docker compose up -d --wait
.venv/bin/python -m url_shortener.ops.roles
.venv/bin/python -m url_shortener.migrate
./scripts/install-caddy.sh
URLSHORT_MANAGEMENT_PUBLIC_CREATION_ENABLED=true .venv/bin/python -m url_shortener.ops.local
```

Open [app.localhost:8000](http://app.localhost:8000/). Short links use `http://s.localhost:8000`. Both hostnames must resolve to loopback. The host tells Caddy which API should answer.

- [Bootstrap](scripts/bootstrap.sh) installs pinned dependencies and writes missing local profiles and secrets. It preserves existing files. [Compose](compose.yaml) starts PostgreSQL, Redis for caching, Redis for counters and ElasticMQ.
- [Roles](src/url_shortener/ops/roles.py) creates the database logins. [Migrations](src/url_shortener/migrate.py) apply the versioned SQL. Keep operator, management, redirect and worker credentials separate.
- [The launcher](src/url_shortener/ops/local.py) starts the APIs, worker and Caddy. The environment override enables public creation for this process. Owner features use a separate authentication configuration.
- Stop the launcher with Ctrl+C, then run `docker compose down`. Keep the named volume to preserve development links.

If the proxy is up but a request fails, check each service from a second terminal. Readiness endpoints are private to the services.

```sh
curl -fsS -H 'Host: app.localhost:8000' http://127.0.0.1:8101/readyz
curl -fsS -H 'Host: s.localhost:8000' http://127.0.0.1:8201/readyz
```

## Deployment

[Live application](https://app.url-ly.in/) · [Redirect check](https://s.url-ly.in/d60vd4ir) · [GitHub Actions runs](https://github.com/pransh-py/url_shortner/actions/workflows/ci.yml)

[CI](.github/workflows/ci.yml) checks the lockfile, lint, formatting, unit and integration tests, Compose configuration and the ARM64 application image. A pull request stops before publication.

A successful push to `main` in this repository uses short-lived AWS credentials from GitHub OIDC to publish the tested image to ECR. Systems Manager passes the verified image digest to the [EC2 deployment script](infra/ssm/deploy.py). The script checks compatibility and service health and can restore the previous image during a failed switch. GitHub then checks the public page and redirect over HTTPS. Those external checks report failures separately.

[Production Compose](compose.production.yaml) runs on one EC2 host in Mumbai. Caddy handles HTTPS for the application and short-link hosts. A scheduled host job sends PostgreSQL backups to a private S3 bucket. Shared storage and a single host limit availability. Changing infrastructure, credentials or the database schema needs its own deployment plan.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for verification commands, the source map and the pull request checklist. [Report an issue](https://github.com/pransh-py/url_shortner/issues) with a reproducible example that contains no private links.

Created by [@pransh-py](https://github.com/pransh-py).
