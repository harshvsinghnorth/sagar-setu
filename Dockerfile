# One small server for the page and the answers (docs/deploy.md).

FROM node:24-slim AS page
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
# The system's certificates: INCOIS and NDMA are checked against them (truststore).
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-default-groups --no-install-project
COPY src ./src
COPY data ./data
RUN uv sync --frozen --no-default-groups
COPY --from=page /web/dist ./web/dist
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PAGE_DIR=/app/web/dist OPEN_TO_ALL=1 PORT=10000
# Work done here is not done by a tenth of a processor after every wake-up.
RUN python -c "from marine.api import static_geo_body; from marine.geo import boundaries, land; \
    static_geo_body(); boundaries.load_eez(); boundaries.load_india_union(); land.load_land()"
RUN useradd --create-home app && chown -R app /app/data/cache
USER app
CMD ["sh", "-c", "exec uvicorn marine.api:app --host 0.0.0.0 --port ${PORT}"]
