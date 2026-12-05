FROM ghcr.io/astral-sh/uv:0.13.1@sha256:4a1f3666816dafadd20ceb71eac9a7d56d7ef30279f7d64048519ab901ada336 AS uv
FROM python:3.14.8-slim-bookworm@sha256:44e000a07b48bef1517a2b14adc93c17af728ca98858b5e24c6e1b18de1b2ef2 AS builder
COPY --from=uv /uv /bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY .python-version pyproject.toml uv.lock ./
COPY src ./src
RUN python -c "import pathlib,platform; assert platform.python_version() == pathlib.Path('.python-version').read_text().strip()" \
    && uv --no-config sync --frozen --no-dev --no-editable --compile-bytecode --default-index https://pypi.org/simple \
    && .venv/bin/python -c "from importlib.resources import files; p=files('url_shortener'); assert (p/'web/index.html').is_file(); assert (p/'migrations/0004_analytics.sql').is_file()"

FROM python:3.14.8-slim-bookworm@sha256:44e000a07b48bef1517a2b14adc93c17af728ca98858b5e24c6e1b18de1b2ef2
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["python", "-m", "url_shortener.serve", "management"]
