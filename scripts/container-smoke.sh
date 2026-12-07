#!/usr/bin/env bash
# Builds the image and runs it the way Alaska SDP will: read-only root filesystem, UID 10001, all
# capabilities dropped, tmpfs /tmp, secrets as mounted files. Mock mode, so no network is needed.
# Checks: probes, the bundle, security headers, docs off, a jobs entrypoint, and that `env` inside the
# container holds only secret PATHS. Cleans up every container it starts. Needs docker and curl.
set -euo pipefail

DOCKER="${DOCKER:-$HOME/.docker/bin/docker}"
command -v "$DOCKER" >/dev/null 2>&1 || DOCKER=docker
IMAGE="${SMOKE_IMAGE:-goal-coach:smoke}"
NAME="goal-coach-smoke-$$"
SECRETS="$(mktemp -d)"
FAILS=0

cleanup() { "$DOCKER" rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$SECRETS"; }
trap cleanup EXIT

ok() { echo "ok    $*"; }
fail() { echo "FAIL  $*"; FAILS=$((FAILS + 1)); }
check() { local what="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else fail "$what"; fi; }

if [ -z "${SKIP_BUILD:-}" ]; then
  echo "== build $IMAGE"
  "$DOCKER" build -q -t "$IMAGE" --build-arg "GIT_SHA=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)" . >/dev/null
fi

# Dummy secrets. Their VALUES must never show up in the container's environment, only their paths.
DB_VALUE="sqlite:////tmp/goal-coach.db"
KEY_VALUE="dummy-foundry-key-DO-NOT-LEAK-1111"
TOKEN_VALUE="dummy-smartsheet-token-DO-NOT-LEAK-2222"
printf '%s\n' "$DB_VALUE" > "$SECRETS/db-url"
printf '%s\n' "$KEY_VALUE" > "$SECRETS/foundry-key"
printf '%s\n' "$TOKEN_VALUE" > "$SECRETS/smartsheet-token"
chmod 755 "$SECRETS"; chmod 644 "$SECRETS"/*

HARDEN=(--read-only --user 10001 --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=64m)
SECRET_ENV=(-e GOAL_COACH_DB_URL_FILE=/run/secrets/db-url -e ANTHROPIC_FOUNDRY_API_KEY_FILE=/run/secrets/foundry-key -e SMARTSHEET_ACCESS_TOKEN_FILE=/run/secrets/smartsheet-token)
MOUNT=(-v "$SECRETS:/run/secrets:ro")

echo "== web on an unmigrated database must refuse to start (the schema comes from the migration Job, never from startup)"
if "$DOCKER" run --rm "${HARDEN[@]}" "${SECRET_ENV[@]}" "${MOUNT[@]}" "$IMAGE" sh -c 'python -m app.migrate check; test $? = 1 && python -c "
import asyncio, app.web as w
async def go():
    async with w.api.router.lifespan_context(w.api): pass
asyncio.run(go())"' >/dev/null 2>&1; then fail "web started on an unmigrated database"; else ok "refuses to start until \`python -m app.migrate\` has run"; fi

echo "== web: --read-only --user 10001 --cap-drop ALL, tmpfs /tmp (migrate first, as an initContainer would, on the same volume)"
"$DOCKER" run -d --name "$NAME" "${HARDEN[@]}" "${SECRET_ENV[@]}" "${MOUNT[@]}" -p 127.0.0.1::8000 "$IMAGE" \
  sh -c 'python -m app.migrate && exec python -m uvicorn app.web:api --host 0.0.0.0 --port 8000' >/dev/null
PORT="$("$DOCKER" port "$NAME" 8000/tcp | head -1 | sed 's/.*://')"
BASE="http://127.0.0.1:$PORT"

for _ in $(seq 1 60); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/readyz" || true)" = 200 ] && break
  [ "$("$DOCKER" inspect -f '{{.State.Running}}' "$NAME")" = true ] || { "$DOCKER" logs "$NAME" 2>&1 | tail -20; fail "web container exited"; exit 1; }
  sleep 0.5
done

code() { curl -s -o /dev/null -w '%{http_code}' "$BASE$1"; }
check "/healthz is 200" test "$(code /healthz)" = 200
check "/readyz is 200 (database reachable)" test "$(code /readyz)" = 200
check "/api/health is 200" test "$(code /api/health)" = 200
check "/ serves the bundle (index.html with #root)" bash -c "curl -s '$BASE/' | grep -q 'id=\"root\"'"
JS="$(curl -s "$BASE/" | grep -o '/assets/[^"]*\.js' | head -1)"
check "the JS bundle loads ($JS) as javascript" bash -c "curl -sI '$BASE$JS' | grep -qi 'content-type: .*javascript'"
check "the CSS bundle loads (no web font, no inline style)" bash -c "curl -s '$BASE/' | grep -o '/assets/[^\"]*\\.css' | head -1 | xargs -I{} curl -sI '$BASE{}' | grep -qi 'content-type: text/css'"
check "CSP names no third-party host" bash -c "! curl -sI '$BASE/' | grep -i '^content-security-policy' | grep -q 'https://'"
check "/api/docs is off in production" test "$(code /api/docs)" = 404
check "/api/openapi.json is off in production" test "$(code /api/openapi.json)" = 404
HEADERS="$(curl -sI "$BASE/")"
API_HEADERS="$(curl -sI "$BASE/api/health")"
for h in "content-security-policy: default-src 'none'" "frame-ancestors 'none'" "x-content-type-options: nosniff" "referrer-policy: no-referrer" "strict-transport-security: max-age="; do
  check "bundle response has: $h" bash -c "echo \"\$0\" | grep -qi \"\$1\"" "$HEADERS" "$h"
  check "API response has: $h" bash -c "echo \"\$0\" | grep -qi \"\$1\"" "$API_HEADERS" "$h"
done
check "runs as UID 10001" test "$("$DOCKER" exec "$NAME" id -u)" = 10001
check "root filesystem is read-only (cannot write /app)" bash -c "! $DOCKER exec $NAME sh -c 'touch /app/x' 2>/dev/null"
check "PYTHONDONTWRITEBYTECODE=1 and no .pyc under /app" bash -c "$DOCKER exec $NAME sh -c 'test \"\$PYTHONDONTWRITEBYTECODE\" = 1 && test -z \"\$(find /app -name \"*.pyc\" | head -1)\"'"

echo "== secrets: env inside the running container shows paths only"
ENV_OUT="$("$DOCKER" exec "$NAME" env | sort)"
PID1_OUT="$("$DOCKER" exec "$NAME" sh -c 'tr "\0" "\n" < /proc/1/environ' | sort)"
echo "$ENV_OUT" | grep -E '_FILE=|GOAL_COACH_ENV|SECRET|KEY|TOKEN|PASSWORD' || true
for v in "$DB_VALUE" "$KEY_VALUE" "$TOKEN_VALUE"; do
  check "no secret value in \`env\` ($(echo "$v" | cut -c1-16)...)" bash -c "! echo \"\$0\" | grep -qF -- \"\$1\"" "$ENV_OUT" "$v"
  check "no secret value in /proc/1/environ" bash -c "! echo \"\$0\" | grep -qF -- \"\$1\"" "$PID1_OUT" "$v"
done
check "env holds the _FILE paths" bash -c "echo \"\$0\" | grep -q '^ANTHROPIC_FOUNDRY_API_KEY_FILE=/run/secrets/foundry-key\$'" "$ENV_OUT"
check "no bare secret variable is set" bash -c "! echo \"\$0\" | grep -E '^(ANTHROPIC_FOUNDRY_API_KEY|SMARTSHEET_ACCESS_TOKEN|GOAL_COACH_DB_URL|GRAPH_CLIENT_SECRET|LANGFUSE_(PUBLIC|SECRET)_KEY)='" "$ENV_OUT"

echo "== web without a database setting must refuse to start (no baked-in default)"
if "$DOCKER" run --rm "${HARDEN[@]}" "$IMAGE" python -c "import app.web" >/dev/null 2>&1; then fail "started without GOAL_COACH_DB_URL_FILE"; else ok "refuses to start without GOAL_COACH_DB_URL_FILE"; fi

echo "== a bare secret or an Azure client secret in the environment must refuse to start (production)"
if "$DOCKER" run --rm "${HARDEN[@]}" -e GOAL_COACH_DB_URL=sqlite:////tmp/x.db "$IMAGE" python -c "import app.web" >/dev/null 2>&1; then fail "started with GOAL_COACH_DB_URL in the environment"; else ok "refuses GOAL_COACH_DB_URL in the environment"; fi
if "$DOCKER" run --rm "${HARDEN[@]}" "${SECRET_ENV[@]}" "${MOUNT[@]}" -e AZURE_CLIENT_SECRET=dummy "$IMAGE" python -c "import app.web" >/dev/null 2>&1; then fail "started with AZURE_CLIENT_SECRET"; else ok "refuses AZURE_CLIENT_SECRET"; fi

echo "== Azure SQL driver: ODBC Driver 18 and pyodbc are in the image, and Entra mode refuses a password"
check "pyodbc sees ODBC Driver 18 for SQL Server" "$DOCKER" run --rm "${HARDEN[@]}" "$IMAGE" python -c "import pyodbc, sys; sys.exit(0 if 'ODBC Driver 18 for SQL Server' in pyodbc.drivers() else 1)"
check "no apt source or key for Microsoft's repository is left in the image" "$DOCKER" run --rm "$IMAGE" sh -c '! ls /etc/apt/sources.list.d/mssql-release.list /usr/share/keyrings/microsoft-prod.gpg 2>/dev/null'
printf '%s\n' "mssql+pyodbc://app:s3cret@db.example:1433/goalcoach?driver=ODBC+Driver+18+for+SQL+Server" > "$SECRETS/bad-entra-url"
if "$DOCKER" run --rm "${HARDEN[@]}" -e GOAL_COACH_DB_AUTH=entra -e GOAL_COACH_DB_URL_FILE=/run/secrets/bad-entra-url "${MOUNT[@]}" "$IMAGE" python -c "import app.web" >/dev/null 2>&1; then fail "started in Entra mode with a password in the URL"; else ok "Entra mode refuses a URL with a password"; fi

echo "== jobs: same image, other command, mock mode"
job() { "$DOCKER" run --rm "${HARDEN[@]}" "${SECRET_ENV[@]}" "${MOUNT[@]}" "$IMAGE" sh -c "python -m app.migrate && $*"; }  # the Job's pod migrates first
check "python -m app.migrate exits 0 and is idempotent" job python -m app.migrate
check "python -m app.jobs.refresh_content --fake exits 0" job python -m app.jobs.refresh_content --fake
check "python -m app.connectors.refresh exits 0 (mock)" job python -m app.connectors.refresh
check "python -m app.housekeeping exits 0" job python -m app.housekeeping

echo "== cleanup"
cleanup; trap - EXIT
[ -z "$("$DOCKER" ps -aq --filter "name=$NAME")" ] && ok "containers removed"

if [ "$FAILS" -gt 0 ]; then echo "container smoke: $FAILS FAILED"; exit 1; fi
echo "container smoke: all passed"
