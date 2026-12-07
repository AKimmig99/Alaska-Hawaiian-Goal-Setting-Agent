#!/usr/bin/env bash
# The production-mode app for the CSP sweep: the built bundle (dist/) and the API from one uvicorn, with
# GOAL_COACH_ENV=production (docs off, HSTS on, database from a file), mock connectors, a throwaway database.
set -euo pipefail
cd "$(dirname "$0")/.."
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
printf 'sqlite:///%s/csp.db\n' "$WORK" > "$WORK/db-url"
export GOAL_COACH_ENV=production GOAL_COACH_DB_URL_FILE="$WORK/db-url" GOAL_COACH_DIST="$PWD/dist" \
  GOAL_COACH_SCRIPTED_DELAY=0
PYTHONPATH=backend "${PYTHON:-python3}" -m app.migrate >/dev/null  # production never creates the schema at startup: the Job does
exec "${PYTHON:-python3}" -m uvicorn app.web:api --app-dir backend --host "${CSP_HOST:-127.0.0.1}" --port "${CSP_PORT:-8765}"
