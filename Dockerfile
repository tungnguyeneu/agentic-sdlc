# agentic-sdlc images (architecture §12.3; M8 design decision 7).
#   docker build --target worker-java -t agentic-sdlc-worker-java:dev .
#   docker build --target control-plane -t agentic-sdlc-control-plane:dev .   (after `cd web && npx ng build`)
# No Docker inside, no secrets in any layer: secrets are mounted as files under /run/secrets/ at run time.

FROM ghcr.io/astral-sh/uv:0.12 AS uv

# Shared base: Python, git, ripgrep (the agent's glob/grep tools), the locked dependencies and the app code.
FROM python:3.12-slim-bookworm AS base
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /opt/app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY app ./app
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/opt/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp/home
WORKDIR /work
USER 1000:1000
CMD ["python", "-m", "app.worker.container"]

# Java worker: the base plus the Temurin JDK 21 (gate commands; the repository's own Gradle/Maven wrapper).
FROM base AS worker-java
COPY --from=eclipse-temurin:21-jdk /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk \
    SDLC_JAVA_HOME=/opt/java/openjdk

# Control plane (optional: the dev flow runs it on the host). Serves the built UI.
FROM base AS control-plane
COPY web/dist/web/browser /opt/app/web/dist/web/browser
EXPOSE 8100
CMD ["uvicorn", "app.api.main:app", "--host", "127.0.0.1", "--port", "8100"]
