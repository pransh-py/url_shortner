# Contributing to url-ly.in

Start with the [local setup](README.md#local-development). Use local URLs and disposable examples. You can work on the public shortener without production access.

## Choose where to work

| If you’re changing… | Start here |
| --- | --- |
| The form, expiry picker or docs | [HTML](src/url_shortener/web/index.html), [styles](src/url_shortener/web/app.css), [link actions](src/url_shortener/web/app.js), [navigation](src/url_shortener/web/site.js) |
| The architecture drawing | [Excalidraw source](src/url_shortener/web/architecture.excalidraw), [desktop](src/url_shortener/web/architecture.svg) and [phone](src/url_shortener/web/architecture-mobile.svg) exports. The [AWS source](src/url_shortener/web/aws.excalidraw) has its own [desktop](src/url_shortener/web/aws.svg) and [phone](src/url_shortener/web/aws-mobile.svg) exports |
| Which files the browser can load | [Asset allowlist](src/url_shortener/api/web.py) and [route tests](tests/unit/test_dashboard_surface.py) |
| Validation, codes or expiry | [Domain rules](src/url_shortener/domain/) and the [public route](src/url_shortener/api/public_links.py) |
| Cache freshness and redirects | [Resolver](src/url_shortener/redirector/resolver.py) and [storage](src/url_shortener/storage/) |
| Counts, duplicates or retries | [Worker](src/url_shortener/worker/) and [SQL migrations](src/url_shortener/migrations/) |
| Deployment | [Compose](compose.production.yaml), [Caddy](infra/caddy/) and [GitHub Actions](.github/workflows/ci.yml) |

## Make a change

1. Check [existing issues](https://github.com/pransh-py/url_shortner/issues). For a large change, describe the user problem and proposed behavior first.
2. Fork the repository, clone your fork and branch from an up-to-date `main`.
3. Reproduce the behavior locally. Add a focused regression test when changing application behavior. Keep unrelated refactors separate.
4. Run the checks below. Open a pull request against `pransh-py/url_shortner:main`.

## Verify

```sh
./scripts/check.sh
.venv/bin/python -m pytest -m integration tests/integration --tb=short
```

The first command checks the dependency lock, lint, formatting, imports and unit tests. The second needs Docker and creates disposable services. Avoid pointing tests at existing databases, queues or the live site.

For a UI change, check desktop and phone widths, keyboard navigation, the empty form, an invalid destination, a past expiry, a valid link and the copy action. Include screenshots for visible changes. For an API change, describe success and failure behavior and include a minimal example using a synthetic destination.

For database changes, add a new migration and explain how the previous application version behaves against the new schema. Flag any manual rollout steps. Preserve backwards compatibility for the normal deployment workflow.

## Open the pull request

Include the problem, what changed, how to reproduce the result and which checks passed. Call out any checks you could not run. Pull requests run CI. Only a push to the upstream `main` branch can run its production publish and deploy jobs.

Keep secrets, local environment files, cookies, IP addresses, private URLs and raw service logs out of commits, screenshots and issues. Report sensitive findings privately to the maintainer through a private contact method listed on [@pransh-py’s profile](https://github.com/pransh-py). Please keep sensitive details out of public discussions.
