# Shōgai feedback service: one image for both Cloud Run services (SHOGAI_FEEDBACK_ROLE=ingest|admin). FastAPI +
# Firestore. deploy-gcp.sh builds it with Cloud Build; see README.md.
#
# The same multi-stage uv build as relay/Dockerfile, without its BuildKit cache mounts: Cloud Build's docker step
# builds without BuildKit.

ARG PYTHON_VERSION=3.13
ARG UV_VERSION=0.11.16

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

# --------------------------------------------------- Python environment
FROM python:${PYTHON_VERSION}-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first: this layer is reused until pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY shogai_feedback ./shogai_feedback
RUN uv sync --locked --no-dev --no-editable --reinstall-package shogai-feedback

# -------------------------------------------------------------- runtime
FROM python:${PYTHON_VERSION}-slim AS runtime
RUN useradd --create-home --uid 1000 --user-group feedback
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SHOGAI_FEEDBACK_HOST=0.0.0.0 \
    PORT=8080
USER feedback
EXPOSE 8080
# Listens on $PORT (Cloud Run sets it). One process: the rate limit lives in memory, and the ingest service runs with
# --max-instances 1 so it holds.
CMD ["shogai-feedback"]
