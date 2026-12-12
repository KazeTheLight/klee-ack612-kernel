#!/usr/bin/env bash
# Clone/update the ACK 6.12 kernel repo on a VPS, run helper tests, then
# dispatch and watch the BSP workflow on GitHub Actions.
#
# Kernel compilation itself happens on GitHub Actions in this script.
# For a full build ON the VPS itself (explicit user exception, 2026-12-13),
# use tools/build-ack612-bsp-on-vps.sh instead.
# This script never builds a kernel locally, never generates DTB/DTBO or
# vbmeta artifacts, and never touches a device.
#
# Usage:
#   bash tools/run-ack612-bsp-from-vps.sh           # mode=build (default)
#   MODE=graph bash tools/run-ack612-bsp-from-vps.sh
#   WORKDIR=/opt/klee-ack612-kernel bash tools/run-ack612-bsp-from-vps.sh
#
# Requirements on the VPS: git, python3, gh (authenticated for the repo).

set -euo pipefail

REPO_SLUG="KazeTheLight/klee-ack612-kernel"
REPO_URL="https://github.com/${REPO_SLUG}.git"
WORKDIR="${WORKDIR:-${HOME}/klee-ack612-kernel}"
MODE="${MODE:-build}"
BRANCH="${BRANCH:-main}"

case "${MODE}" in
  graph|build) ;;
  *) echo "ERROR: MODE must be graph or build (got: ${MODE})" >&2; exit 2 ;;
esac

for tool in git python3 gh; do
  command -v "${tool}" >/dev/null 2>&1 || {
    echo "ERROR: required tool not found on PATH: ${tool}" >&2
    exit 2
  }
done

gh auth status >/dev/null 2>&1 || {
  echo "ERROR: gh is not authenticated. Run: gh auth login" >&2
  exit 2
}

# --- Clone or fast-forward-update the checkout ------------------------------
if [ -d "${WORKDIR}/.git" ]; then
  echo "==> Updating existing checkout in ${WORKDIR}"
  cd "${WORKDIR}"
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "ERROR: checkout has tracked modifications; refusing to overwrite." >&2
    exit 2
  fi
  git fetch origin "${BRANCH}"
  git checkout "${BRANCH}"
  git merge --ff-only "origin/${BRANCH}"
else
  echo "==> Cloning ${REPO_URL} into ${WORKDIR}"
  git clone --branch "${BRANCH}" "${REPO_URL}" "${WORKDIR}"
  cd "${WORKDIR}"
fi

echo "==> HEAD: $(git rev-parse --short HEAD) ($(git log -1 --format=%s))"

# --- Helper tests only (these do NOT build a kernel) -------------------------
echo "==> Running helper tests (compile checks + unit tests + manifest validation)"
python3 -B -m py_compile ci/bsp_ci.py ci/test_bsp_ci.py
python3 -B -m unittest discover -s ci -p 'test_*.py'
python3 -B ci/bsp_ci.py validate

# --- Dispatch the workflow on GitHub Actions --------------------------------
base_id="$(gh run list --repo "${REPO_SLUG}" --workflow bsp-modules.yml \
  --branch "${BRANCH}" --limit 1 --json databaseId --jq '.[0].databaseId // 0')"

echo "==> Dispatching bsp-modules.yml mode=${MODE} on ${BRANCH} (compilation runs on GitHub Actions)"
gh workflow run bsp-modules.yml --repo "${REPO_SLUG}" --ref "${BRANCH}" -f "mode=${MODE}"

run_id=""
for _ in $(seq 1 30); do
  candidate="$(gh run list --repo "${REPO_SLUG}" --workflow bsp-modules.yml \
    --branch "${BRANCH}" --limit 1 --json databaseId --jq '.[0].databaseId // 0')"
  if [ "${candidate}" != "${base_id}" ] && [ "${candidate}" != "0" ]; then
    run_id="${candidate}"
    break
  fi
  sleep 2
done

if [ -z "${run_id}" ]; then
  echo "ERROR: could not determine the dispatched run id." >&2
  echo "List runs with: gh run list --repo ${REPO_SLUG} --workflow bsp-modules.yml" >&2
  exit 2
fi

echo "==> Run ${run_id}: https://github.com/${REPO_SLUG}/actions/runs/${run_id}"
echo "==> Watching (kernel compilation happens on the GitHub runner)"
set +e
gh run watch "${run_id}" --repo "${REPO_SLUG}" --exit-status --interval 30
watch_rc=$?
set -e

# --- Download this run's artifacts (diagnostics, and modules if build passed)
out_dir="./run-${run_id}"
echo "==> Downloading artifacts of run ${run_id} into ${out_dir}"
gh run download "${run_id}" --repo "${REPO_SLUG}" --dir "${out_dir}" || \
  echo "WARN: no downloadable artifacts for run ${run_id} (see the run page)" >&2

conclusion="$(gh run view "${run_id}" --repo "${REPO_SLUG}" --json conclusion --jq '.conclusion')"
echo "==> Run ${run_id} conclusion: ${conclusion} (watch rc=${watch_rc})"
echo "    Diagnostics are in ${out_dir}/ack612-bsp-diagnostics-${run_id}-1/"

exit "${watch_rc}"
