#!/usr/bin/env bash
# Auto-fix loop for the ACK 6.12 BSP build on ServerHive.
#
# Each round: apply the idempotent donor fixes, resume the cached build, count
# error lines, publish the log, and continue only while the error count drops.
# It never cleans the workspace, re-runs repo sync/patch, touches DTB/DTBO,
# vbmeta, images, partitions, or any device.
#
# Usage (run inside tmux so a dropped SSH session does not kill it):
#   tmux new -s k612auto
#   MAX_ROUNDS=10 bash tools/auto-loop-ack612.sh
#   Ctrl-b d to detach, tmux attach -t k612auto to return.

set -uo pipefail

REPO_SLUG="KazeTheLight/klee-ack612-kernel"
WORKDIR="${WORKDIR:-${HOME}/klee-ack612-kernel}"
RUNNER_TEMP="${RUNNER_TEMP:-${HOME}/klee-runner-tmp}"
KERNEL_ROOT="${KERNEL_ROOT:-${RUNNER_TEMP}/ack612-bsp}"
MAX_ROUNDS="${MAX_ROUNDS:-10}"
DOCROOT="${DOCROOT:-/var/www/html/kazethelight}"
BASE_URL="${BASE_URL:-https://ferrari.serverhive.in/kazethelight}"

cd "${WORKDIR}" || exit 2
export GITHUB_ACTIONS=true GITHUB_REPOSITORY="${REPO_SLUG}" \
  RUNNER_TEMP KERNEL_ROOT GITHUB_SHA="$(git rev-parse HEAD)" \
  GITHUB_RUN_ID=vps-manual GITHUB_RUN_ATTEMPT=1 BSP_MODE=build

count_errors() {
  tr '\r' '\n' < "${WORKDIR}/ci-evidence-bsp/build-command.log" 2>/dev/null \
    | grep -c 'error:' || true
}

publish() {
  local stamp out
  stamp="$(date +%Y%m%d-%H%M%S)"
  out="${HOME}/klee612-log-${stamp}.tar.gz"
  tar -czf "${out}" -C "${WORKDIR}" ci-evidence-bsp 2>/dev/null || return 0
  mkdir -p "${DOCROOT}" 2>/dev/null || return 0
  cp "${out}" "${DOCROOT}/" 2>/dev/null && \
    echo "LOG: ${BASE_URL}/$(basename "${out}")"
  tr '\r' '\n' < "${WORKDIR}/ci-evidence-bsp/build-command.log" \
    > "${DOCROOT}/klee612-build.log.txt" 2>/dev/null || true
}

prev=-1
for round in $(seq 1 "${MAX_ROUNDS}"); do
  echo "================ ROUND ${round}/${MAX_ROUNDS} ================"
  python3 tools/fix_ack612_donor.py --root "${KERNEL_ROOT}" \
    > "${WORKDIR}/ci-evidence-bsp/auto-fix-round.log" 2>&1 || \
    echo "WARN: donor fix script failed; see auto-fix-round.log"

  python3 ci/bsp_ci.py build
  rc=$?
  n="$(count_errors)"
  echo "ROUND ${round}: EXIT=${rc} ERRORS=${n}"
  publish

  if [ "${rc}" -eq 0 ]; then
    echo "BUILD SUCCESS"
    python3 ci/bsp_ci.py collect
    python3 ci/bsp_ci.py diagnostics
    python3 ci/bsp_ci.py result
    echo "DONE: EXIT=0, collect complete"
    exit 0
  fi

  if [ "${prev}" -ge 0 ] && [ "${n}" -ge "${prev}" ]; then
    echo "NO PROGRESS (${prev} -> ${n}). Stopping to avoid a futile loop."
    echo "--- top error kinds for diagnosis ---"
    tr '\r' '\n' < "${WORKDIR}/ci-evidence-bsp/build-command.log" \
      | grep 'error:' \
      | sed -E 's#.*(kernel_device_modules-6\.6/[^ :]+|include/[a-zA-Z0-9_/.-]+):[0-9]+:[0-9]+: *(fatal error:|error:) *#\1 :: #' \
      | sort | uniq -c | sort -rn | head -25
    exit 1
  fi
  prev="${n}"
done

echo "REACHED MAX_ROUNDS=${MAX_ROUNDS} without EXIT=0"
exit 1
