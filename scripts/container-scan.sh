#!/usr/bin/env bash
# Trivy from its official image, pinned. Fails on any FIXABLE HIGH or CRITICAL finding (OS and Python
# packages); findings with no fix yet are listed but don't fail (Alaska's Aqua gives 7 days' grace).
# The image is exported to a tarball, so the scanner never touches the Docker socket.
set -euo pipefail
DOCKER="${DOCKER:-$HOME/.docker/bin/docker}"
command -v "$DOCKER" >/dev/null 2>&1 || DOCKER=docker
IMAGE="${SMOKE_IMAGE:-goal-coach:smoke}"
TRIVY="aquasec/trivy:0.75.0"
OUT="${1:-docs/port/trivy.txt}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$(dirname "$OUT")"
[ -n "${SKIP_BUILD:-}" ] || "$DOCKER" build -q -t "$IMAGE" . >/dev/null
"$DOCKER" save "$IMAGE" -o "$WORK/image.tar"
run() { "$DOCKER" run --rm -v "$WORK:/scan:ro" -v goal-coach-trivy-cache:/root/.cache "$TRIVY" image --input /scan/image.tar "$@"; }
{
  echo "# $TRIVY on $IMAGE ($("$DOCKER" image inspect -f '{{.Id}}' "$IMAGE"))"
  echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "## vulnerabilities, HIGH and CRITICAL, fixed or not (no-fix findings are in the base OS and have no patched version yet)"
  run --scanners vuln --severity HIGH,CRITICAL --quiet --format table --table-mode summary 2>&1 || true
  echo "## secret scan (informational: the vulnerability gate below is what fails the run)"
  run --scanners secret --quiet 2>&1 || true
  echo "## gate: fixable HIGH and CRITICAL vulnerabilities (--ignore-unfixed), exit 1 on any"
} > "$OUT" 2>&1
if run --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 --quiet >> "$OUT" 2>&1; then
  echo "RESULT: no fixable HIGH or CRITICAL vulnerabilities" | tee -a "$OUT"
else
  echo "RESULT: FIXABLE HIGH/CRITICAL VULNERABILITIES (see $OUT)" | tee -a "$OUT"; exit 1
fi
