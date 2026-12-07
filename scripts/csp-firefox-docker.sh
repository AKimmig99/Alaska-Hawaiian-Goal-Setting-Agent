#!/usr/bin/env bash
# The CSP + axe sweep in Firefox, inside Microsoft's official Playwright image. For macOS hosts where Playwright's
# own Firefox build won't launch. Serves the production-mode build on the host (as `npm run test:csp` does), runs
# only the firefox project in the container against it. The image tag must match @playwright/test.
set -euo pipefail
cd "$(dirname "$0")/.."
DOCKER="${DOCKER:-$(command -v docker || echo "$HOME/.docker/bin/docker")}"
PW="$(node -p "require('@playwright/test/package.json').version")"
PORT="${CSP_PORT:-8765}"
npm run build
CSP_HOST=0.0.0.0 CSP_PORT="$PORT" bash e2e/serve.sh &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true' EXIT
until curl -sf "http://127.0.0.1:$PORT/readyz" >/dev/null; do sleep 1; done
"$DOCKER" run --rm --ipc=host --add-host=host.docker.internal:host-gateway \
  -v "$PWD:/work" -w /work \
  -e CSP_BASE_URL="http://host.docker.internal:$PORT" -e PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
  "mcr.microsoft.com/playwright:v$PW-noble" \
  npx playwright test --project=firefox
