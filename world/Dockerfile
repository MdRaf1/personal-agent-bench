# Bayline world image: all fictional sites + MCP doors + the grading CLI. Build from the repo root:
#   docker build -f world/Dockerfile -t bayline-world:dev .
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.6.6 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY bayline/ bayline/
COPY world/ world/
COPY seeds/ seeds/
RUN UV_PROJECT_ENVIRONMENT=/usr/local uv sync --frozen --no-dev && mkdir -p /var/lib/bayline /export
ENV BAYLINE_BASE_SEED=/app/seeds/base.yaml BAYLINE_SCENARIO=/scenario.yaml BAYLINE_DB=/var/lib/bayline/world.db
EXPOSE 80
CMD ["python", "-m", "world.app"]
