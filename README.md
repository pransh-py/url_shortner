# url-ly.in

Shorten a URL without signing in. Choose when it expires in your local time, or leave the date blank.

**[Shorten a URL](https://app.url-ly.in/)** · [Sample redirect to example.com](https://s.url-ly.in/d60vd4ir) · [Run locally](#local-development) · [Contribute](CONTRIBUTING.md)

## Architecture

Caddy routes two hostnames to separate FastAPI services. `app.url-ly.in` serves the website and creates links. `s.url-ly.in` handles redirects.

![Application flow from the browser through Caddy, FastAPI, Redis and PostgreSQL to the SQS analytics worker](src/url_shortener/web/architecture.svg)

[Explore both diagrams](https://app.url-ly.in/#architecture) · [Application diagram (.excalidraw)](src/url_shortener/web/architecture.excalidraw)

### How a link works

1. **Create.** The [management API](src/url_shortener/api/public_links.py) validates the URL and expiry, then stores the destination under an eight-character code in PostgreSQL.
2. **Redirect.** The [redirect service](src/url_shortener/redirector/resolver.py) checks Redis first and reads PostgreSQL on a cache miss. An active link returns `302` with the destination. An expired link returns `410`.
3. **Count.** The [worker](src/url_shortener/worker/consumer.py) reads redirect events from Amazon SQS, filters duplicates and updates daily totals. Only successful `GET` requests generate events. A `HEAD` check leaves the count unchanged.

<details>
<summary>Design decisions and limits</summary>

| Decision | Why it matters |
| --- | --- |
| Separate database roles | The redirect service can look up destinations through a restricted view, but cannot change links. |
| Safe retries | If a response is lost, the browser can [retry the same request](src/url_shortener/api/creation.py) with its original idempotency key while the saved result is available. |
| Two Redis instances | The cache can evict old destinations to free memory. Rate counters live separately so eviction cannot reset a visitor’s allowance. |
| A 60-second cache limit | Reading a link never extends the cache deadline. A link that expires sooner stops working at its own deadline. |
| Asynchronous analytics | A busy worker can fall behind without delaying redirects. Counts are approximate because bots can visit links and events can be dropped. |

Public creation defaults to **10 attempts per IP per minute**, **60 attempts across the site per minute** and **1,000 successful links per UTC day** across all visitors.

[Read the design notes](https://app.url-ly.in/#decisions) · [Browse the stack](https://app.url-ly.in/#stack)

</details>

## Local development

Use macOS or Linux (ARM64 or x86-64) with Git, Bash, Docker Compose v2 and **Python 3.14.8** as `python3`.

ElasticMQ stands in for SQS locally. You can run the public shortener without AWS credentials or a GitHub OAuth app.

### 1. Set up the project

```bash
git clone https://github.com/pransh-py/url_shortner.git
cd url_shortner
./scripts/bootstrap.sh
./scripts/install-caddy.sh
```

Bootstrap installs the pinned dependencies and creates missing local settings and secrets. It preserves existing files.

### 2. Start the data services

```bash
docker compose up -d --wait
.venv/bin/python -m url_shortener.ops.roles
.venv/bin/python -m url_shortener.migrate
```

Compose starts PostgreSQL, both Redis instances and ElasticMQ. The next two commands create the database roles and apply the schema.

### 3. Launch the app

```bash
URLSHORT_MANAGEMENT_PUBLIC_CREATION_ENABLED=true .venv/bin/python -m url_shortener.ops.local
```

Open [app.localhost:8000](http://app.localhost:8000/), shorten `https://example.com/` and open the result. The link should take you through `s.localhost:8000` to Example Domain.

<details>
<summary>Troubleshoot local routing</summary>

Both `app.localhost` and `s.localhost` must resolve to your machine. Caddy uses the hostname to pick a service. In a second terminal, check the management API and both redirect processes directly.

```bash
curl -fsS -H 'Host: app.localhost:8000' http://127.0.0.1:8101/readyz
curl -fsS -H 'Host: s.localhost:8000' http://127.0.0.1:8201/readyz
curl -fsS -H 'Host: s.localhost:8000' http://127.0.0.1:8202/readyz
```

</details>

To stop the app, press `Ctrl+C` and run `docker compose down`. The PostgreSQL volume keeps your local links.

## Deployment

A push to `main` starts the [release workflow](.github/workflows/ci.yml). After the checks pass, GitHub Actions publishes the tested Docker image and deploys it to EC2 in Mumbai.

[Docker Compose](compose.production.yaml) runs the services on one host. Caddy handles HTTPS and a scheduled job backs up PostgreSQL to a private S3 bucket. A host outage affects both creation and redirects.

<details>
<summary>AWS architecture and release workflow</summary>

![GitHub Actions publishes to ECR and deploys to EC2 through Systems Manager. SQS handles events and S3 stores backups.](src/url_shortener/web/aws.svg)

[AWS diagram (.excalidraw)](src/url_shortener/web/aws.excalidraw) · [View workflow runs](https://github.com/pransh-py/url_shortner/actions/workflows/ci.yml)

1. **Verify.** GitHub Actions runs lint, unit and integration tests, validates Compose and builds the ARM64 image. Pull requests stop here.
2. **Publish.** GitHub uses OIDC to obtain temporary AWS credentials and pushes the tested image to Amazon ECR.
3. **Deploy.** If the commit is still the tip of `main`, AWS Systems Manager passes the image digest to the [EC2 deployment script](infra/ssm/deploy.py). It checks service health and can restore the previous image if the update fails.
4. **Check the public site.** GitHub checks the homepage and a sample redirect over HTTPS. A failure at this stage is reported separately from the server’s rollback checks.

</details>

## Contributing

The [contribution guide](CONTRIBUTING.md) maps features to source files and lists the checks to run before opening a pull request. For a bug, [open an issue](https://github.com/pransh-py/url_shortner/issues) with steps to reproduce it using a public example URL.

Built by [@pransh-py](https://github.com/pransh-py).
