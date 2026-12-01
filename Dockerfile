# agentic-sdlc images (architecture §12.3): one per worker stack, one for the control plane.
#   docker build --target worker-java -t agentic-sdlc-worker-java:dev .
#   docker build --target control-plane -t agentic-sdlc-control-plane:dev .   (after `cd web && npx ng build`)
# Each image installs only its packages from the uv workspace (non-editable). No Docker inside, no secrets in any
# layer: secrets are mounted as files under /run/secrets/ at run time.

FROM ghcr.io/astral-sh/uv:0.12 AS uv

# Python, uv and the workspace manifests (the lock file resolves every package's dependencies).
FROM python:3.12-slim-bookworm AS python
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp/home
WORKDIR /opt/app
COPY pyproject.toml uv.lock ./
COPY packages/contract/pyproject.toml packages/contract/
COPY packages/control-plane/pyproject.toml packages/control-plane/
COPY packages/worker-core/pyproject.toml packages/worker-core/
COPY packages/worker-java/pyproject.toml packages/worker-java/

# Java worker: contract + worker-core + worker-java (with its prompts), the common prompts and the Temurin JDK 21
# (gate commands use the repository's own Gradle/Maven wrapper).
FROM python AS worker-java
RUN uv sync --frozen --no-dev --no-install-workspace --package sdlc-worker-java
COPY packages/contract packages/contract
COPY packages/worker-core packages/worker-core
COPY packages/worker-java packages/worker-java
RUN uv sync --frozen --no-dev --no-editable --package sdlc-worker-java
COPY --from=eclipse-temurin:21-jdk /opt/java/openjdk /opt/java/openjdk
COPY prompts/common /opt/sdlc/prompts/common
ENV JAVA_HOME=/opt/java/openjdk \
    SDLC_JAVA_HOME=/opt/java/openjdk \
    SDLC_PROMPTS_DIR=/opt/sdlc/prompts
WORKDIR /work
USER 1000:1000
CMD ["sdlc-worker"]

# Control plane: contract + control-plane and the built UI. No JDK, no worker code.
FROM python AS control-plane
RUN uv sync --frozen --no-dev --no-install-workspace --package sdlc-control-plane
COPY packages/contract packages/contract
COPY packages/control-plane packages/control-plane
RUN uv sync --frozen --no-dev --no-editable --package sdlc-control-plane
COPY alembic.ini ./
COPY web/dist/web/browser /opt/app/web/dist/web/browser
ENV SDLC_WEB_DIR=/opt/app/web/dist/web/browser
EXPOSE 8100
USER 1000:1000
CMD ["sdlc-control-plane", "--host", "127.0.0.1", "--port", "8100"]
