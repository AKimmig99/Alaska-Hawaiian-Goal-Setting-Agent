# Goal Coach: ONE image for all workloads (LLD-04). Only the command differs:
#   goals-web      (Deployment)  python -m uvicorn app.web:api --host 0.0.0.0 --port 8000   (the default CMD)
#   goals-refresh  (CronJob)     python -m app.jobs.refresh_content
#   goals-nudge    (CronJob)     not built yet
#   goals-migrate  (Job)         python -m app.migrate  (before the workloads; the only identity with DDL rights)
# The image holds no credential of any kind. What a workload may do comes from its Kubernetes service account
# and the Azure workload identity behind it (deploy/scratch/README.md), never from anything baked in here.
#
# Alaska SDP rules: non-root UID above 10000, read-only root filesystem (writable paths are emptyDir
# mounts: /tmp), no .pyc written, no database file baked in. See README, "Running in a container".
#
# Build for AKS from an Apple Silicon laptop with `az acr build` (builds linux/amd64 in Azure), not a local
# `docker build`, which would produce an arm64 image the cluster's nodes can't run.
#
# PROVISIONAL: Alaska's approved base-image list isn't known. Both bases are official slim images pinned
# by digest (the tag is only a label); bump the digests together with a Trivy re-run (docs/port/trivy.txt).

# --- 1. Node builds the static bundle; nothing from this stage reaches the final image but dist/ ---------
FROM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS web
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
COPY index.html tsconfig*.json vite.config.ts ./
COPY public ./public
COPY src ./src
COPY tests ./tests
RUN npm run build

# --- 2. Python dependencies into a venv (wheels only: the slim base has no compiler) -------------------
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS deps
COPY backend/requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --only-binary=:all: -r /tmp/requirements.txt

# --- 3. Final image: Python only ----------------------------------------------------------------------
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ARG GIT_SHA=unknown
# Microsoft ODBC Driver 18 and unixODBC, pinned (docker/install-msodbc.sh): the driver that logs in to Azure SQL with an Entra token.
ARG MSODBC_VERSION=18.7.2.1-1
ARG UNIXODBC_VERSION=2.3.12-2+deb13u1
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    GIT_SHA=${GIT_SHA} \
    GOAL_COACH_ENV=production \
    GOAL_COACH_DIST=/app/dist \
    CONNECTORS_SNAPSHOT_DIR=/tmp/connectors
# Root only for these layers. Security fixes the pinned base lacks are applied with apt. pip is removed:
# nothing installs at runtime, and pip's vendored copies of urllib3, msgpack and others are not shipped.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip \
 && rm -f /usr/local/bin/pip /usr/local/bin/pip3* \
 && groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin app
COPY docker/install-msodbc.sh /tmp/install-msodbc.sh
RUN sh /tmp/install-msodbc.sh && rm -f /tmp/install-msodbc.sh
COPY --from=deps /opt/venv /opt/venv
RUN /opt/venv/bin/python -m pip uninstall -y pip
COPY backend/app /app/backend/app
COPY fixtures /app/fixtures
COPY --from=web /src/dist /app/dist
WORKDIR /app/backend
# Everything under /app is owned by root and read-only to the app user.
USER 10001:10001
EXPOSE 8000
# No default database and no HEALTHCHECK instruction: the database comes from GOAL_COACH_DB_URL_FILE and
# Kubernetes probes /healthz (liveness) and /readyz (readiness).
CMD ["python", "-m", "uvicorn", "app.web:api", "--host", "0.0.0.0", "--port", "8000"]
