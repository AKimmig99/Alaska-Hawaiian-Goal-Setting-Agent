#!/usr/bin/env bash
# Runs the database-engine tests against Azure SQL Edge (SQL Server for ARM and x86) in throwaway containers.
#
#   npm run test:api:mssql [-- pytest args]
#
# Two containers on a private network: Azure SQL Edge, and the test runner (scripts/mssql-test.Dockerfile: the same Python, the same
# Microsoft ODBC Driver 18 and pyodbc as the app image, with the repo mounted read-only). It runs every test written for both engines (the
# `db` fixture: the audit suite, the shared session store, snapshots, migrations, sign-in, kill switch) with the mssql parameter on, and
# always removes both containers and the network, whatever the result. Edge speaks SQL authentication only (Entra login is proved in scratch:
# deploy/scratch/ENTRA-SQL-RUNBOOK.md); the driver, dialect hook, encryption (Encrypt=yes) and every statement are the production ones.
set -euo pipefail

IMAGE="${GOAL_COACH_MSSQL_IMAGE:-mcr.microsoft.com/azure-sql-edge:1.0.7}"
RUNNER="goal-coach-mssql-tests:local"
SUFFIX="$$"
NAME="goal-coach-mssql-test-$SUFFIX"
NET="goal-coach-mssql-net-$SUFFIX"
PASSWORD='Str0ng!Passw0rd#1'  # throwaway: a container on a private network for this run only
DOCKER="${DOCKER:-$(command -v docker || echo "$HOME/.docker/bin/docker")}"

"$DOCKER" info >/dev/null 2>&1 || { echo "test-mssql: the Docker daemon isn't running (open -a Docker)" >&2; exit 2; }

cleanup() { "$DOCKER" rm -f "$NAME" >/dev/null 2>&1 || true; "$DOCKER" network rm "$NET" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "test-mssql: building the test runner (cached after the first run)"
"$DOCKER" build -q -t "$RUNNER" -f scripts/mssql-test.Dockerfile . >/dev/null
"$DOCKER" network create "$NET" >/dev/null
"$DOCKER" run -d --name "$NAME" --network "$NET" -e ACCEPT_EULA=1 -e MSSQL_SA_PASSWORD="$PASSWORD" "$IMAGE" >/dev/null

URL="mssql+pyodbc://sa:Str0ng%21Passw0rd%231@${NAME}:1433/master?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes&TrustServerCertificate=yes"
RUN=("$DOCKER" run --rm --network "$NET" --user "$(id -u):$(id -g)" -v "$PWD:/work:ro" -w /work -e GOAL_COACH_TEST_MSSQL_URL="$URL" -e PYTHONPATH=/work/backend)

echo "test-mssql: $IMAGE, waiting for it to accept logins..."
for _ in $(seq 1 60); do
  if "${RUN[@]}" "$RUNNER" python -c "import os, sqlalchemy as sa; sa.create_engine(os.environ['GOAL_COACH_TEST_MSSQL_URL']).connect().execute(sa.text('select 1'))" >/dev/null 2>&1; then
    READY=1; break
  fi
  sleep 2
done
[ "${READY:-0}" = 1 ] || { echo "test-mssql: the database didn't come up in 2 minutes" >&2; "$DOCKER" logs "$NAME" 2>&1 | tail -5 >&2; exit 2; }

# -p no:cacheprovider: the repo is mounted read-only. TMPDIR: a writable place for the tests' temporary files.
"${RUN[@]}" -e TMPDIR=/tmp "$RUNNER" python -m pytest backend -m mssql -p no:cacheprovider "$@"
