#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
compose=(docker compose --project-name "wp-static-archive-e2e-$$-$RANDOM-$RANDOM" --file compose.yml)
cleanup() {
  local status=$?
  trap - EXIT
  "${compose[@]}" down --volumes --rmi local || {
    if (( status == 0 )); then status=1; fi
  }
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"${compose[@]}" up --build --abort-on-container-exit --exit-code-from site
