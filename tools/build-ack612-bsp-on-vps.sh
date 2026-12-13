#!/usr/bin/env bash
# Full ACK 6.12 BSP build ON a VPS (kernel compilation happens on this host).
#
# USER DECISION (2026-12-13): the project rule "kernel builds only on
# GitHub Actions" is explicitly excepted for this VPS (specs: >=32GB RAM,
# >=150GB disk). This script therefore runs the same sequence as CI
# (helpers in ci/bsp_ci.py) with a CI-like environment on this machine.
#
# Hard boundaries that still apply:
#   - no device DTB/DTBO generation or export, no vbmeta partitions
#     (the BSP patch sets dtb_files=[] and removes the dtbs goal;
#     only the kernel-internal empty_root.dtb may be produced by the build)
#   - no device access, flashing, or partition writes
#   - final stage packages ONE kernel-only boot.img (embedded AVB testkey,
#     same proven ci/package_boot.py as the baseline). It contains no
#     modules; the BSP .ko artifacts stay separate. Kernel-only boot.img
#     is recovery-capable with stock vendor_boot, NOT Android-boot proof.
#   - scheduler vendor modules stay deferred (helper policy)
#   - ACK/Kleaf sources stay at their pinned revisions, unpatched;
#     only the donor device tree copy in the workspace is patched
#
# Usage:
#   bash tools/build-ack612-bsp-on-vps.sh                 # mode=build
#   MODE=graph bash tools/build-ack612-bsp-on-vps.sh      # analysis only
#   WORKDIR=/opt/klee-ack612-kernel RUNNER_TEMP=/opt/klee-tmp \
#     bash tools/build-ack612-bsp-on-vps.sh
#   CLEAN_WORKSPACE=1 bash tools/build-ack612-bsp-on-vps.sh  # delete old workspace first
#
# Requirements: Linux x86_64, git, python3, rsync, network access to
# android.googlesource.com and github.com, >=110GB free disk.

set -euo pipefail

REPO_SLUG="KazeTheLight/klee-ack612-kernel"
REPO_URL="https://github.com/${REPO_SLUG}.git"
WORKDIR="${WORKDIR:-${HOME}/klee-ack612-kernel}"
RUNNER_TEMP="${RUNNER_TEMP:-${HOME}/klee-runner-tmp}"
case "${KERNEL_ROOT:-}" in
  "${RUNNER_TEMP}/ack612-bsp"|"${RUNNER_TEMP}/ack612-bsp/"*) ;;
  "")
    KERNEL_ROOT="${RUNNER_TEMP}/ack612-bsp" ;;
  *)
    echo "WARN: ignoring preset KERNEL_ROOT=${KERNEL_ROOT} (not an ack612-bsp workspace; likely leftover micode session)" >&2
    KERNEL_ROOT="${RUNNER_TEMP}/ack612-bsp" ;;
esac
MODE="${MODE:-build}"
BRANCH="${BRANCH:-main}"
MIN_FREE_GB="${MIN_FREE_GB:-110}"
MIN_MEM_GB="${MIN_MEM_GB:-20}"

fail() { echo "ERROR: $*" >&2; exit 2; }

case "${MODE}" in
  graph|build) ;;
  *) fail "MODE must be graph or build (got: ${MODE})" ;;
esac
[ "$(uname -s)" = "Linux" ] || fail "this script builds on Linux only"
[ "$(uname -m)" = "x86_64" ] || fail "pinned prebuilts require Linux x86_64 (got: $(uname -m))"
case "${KERNEL_ROOT}" in
  "${RUNNER_TEMP}"/*) ;;
  *) fail "KERNEL_ROOT must be under RUNNER_TEMP" ;;
esac
[ "${KERNEL_ROOT}" != "${RUNNER_TEMP}" ] || fail "KERNEL_ROOT must not equal RUNNER_TEMP"

# --- Resource preflight -------------------------------------------------------
mkdir -p "${RUNNER_TEMP}"
free_gb="$(df -BG "${RUNNER_TEMP}" | awk 'NR==2 {gsub(/G/,"",$4); print $4}')"
mem_gb=0
if [ -r /proc/meminfo ]; then
  mem_kb="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)"
  mem_gb=$(( mem_kb / 1024 / 1024 ))
fi
echo "==> Host: $(uname -m), RAM ${mem_gb}GB, free disk at ${RUNNER_TEMP}: ${free_gb}GB"
[ "${free_gb}" -ge "${MIN_FREE_GB}" ] || \
  fail "need >=${MIN_FREE_GB}GB free disk for sync+Bazel outputs (have ${free_gb}GB)"
[ "${mem_gb}" -ge "${MIN_MEM_GB}" ] || \
  echo "WARN: RAM ${mem_gb}GB < ${MIN_MEM_GB}GB recommended; build may OOM or be very slow" >&2

# --- Host prerequisites -------------------------------------------------------
missing=""
for tool in git python3 rsync; do
  command -v "${tool}" >/dev/null 2>&1 || missing="${missing} ${tool}"
done
if [ -n "${missing}" ] || [ "${INSTALL_DEPS:-1}" = "1" ]; then
  if command -v apt-get >/dev/null 2>&1; then
    echo "==> Installing host prerequisites via apt-get (missing:${missing:- none})"
    sudo_env=""
    [ "$(id -u)" -ne 0 ] && sudo_env="sudo"
    DEBIAN_FRONTEND=noninteractive ${sudo_env} apt-get update
    DEBIAN_FRONTEND=noninteractive ${sudo_env} apt-get install -y --no-install-recommends \
      ca-certificates git gnupg python3 rsync curl wget unzip zip \
      build-essential bc flex bison libssl-dev libelf-dev cpio kmod \
      device-tree-compiler lz4 xz-utils zstd openssl
  else
    [ -z "${missing}" ] || fail "missing tools:${missing} and apt-get is unavailable"
    echo "==> apt-get unavailable; assuming CI-like host tools are present"
  fi
fi

# --- Clone or fast-forward-update the checkout ------------------------------
if [ -d "${WORKDIR}/.git" ]; then
  echo "==> Updating existing checkout in ${WORKDIR}"
  cd "${WORKDIR}"
  [ -z "$(git status --porcelain --untracked-files=no)" ] || \
    fail "checkout has tracked modifications; refusing to overwrite"
  git fetch origin "${BRANCH}"
  git checkout "${BRANCH}"
  git merge --ff-only "origin/${BRANCH}"
else
  echo "==> Cloning ${REPO_URL} into ${WORKDIR}"
  git clone --branch "${BRANCH}" "${REPO_URL}" "${WORKDIR}"
  cd "${WORKDIR}"
fi
echo "==> HEAD: $(git rev-parse --short HEAD) ($(git log -1 --format=%s))"

if [ -e "${KERNEL_ROOT}" ]; then
  if [ "${CLEAN_WORKSPACE:-0}" = "1" ]; then
    echo "==> CLEAN_WORKSPACE=1: removing old workspace ${KERNEL_ROOT}"
    rm -rf "${KERNEL_ROOT}"
  else
    fail "workspace ${KERNEL_ROOT} already exists (previous build?). Re-run with CLEAN_WORKSPACE=1 to delete it, or resume manually (see end of script)."
  fi
fi
[ ! -e "modules-artifact" ] || fail "./modules-artifact already exists; move it aside first"

# --- Helper tests only (fail fast on helper bugs, before the long sync) -----
echo "==> Running helper tests (compile checks + unit tests + manifest validation)"
python3 -B -m py_compile ci/bsp_ci.py ci/test_bsp_ci.py
python3 -B -m unittest discover -s ci -p 'test_*.py'
python3 -B ci/bsp_ci.py validate

# --- CI-like environment so ci/bsp_ci.py accepts this host -------------------
# User-approved exception to the GitHub-Actions-only rule (see header).
export GITHUB_ACTIONS=true
export GITHUB_REPOSITORY="${REPO_SLUG}"
export RUNNER_TEMP
export KERNEL_ROOT
export GITHUB_SHA="$(git rev-parse HEAD)"
export GITHUB_RUN_ID="vps-manual"
export GITHUB_RUN_ATTEMPT="1"
export BSP_MODE="${MODE}"

echo "==> Workspace: ${KERNEL_ROOT}"
echo "==> Mode: ${MODE} (kernel compilation runs on THIS VPS host)"
echo "==> Steps: policy -> bootstrap -> sync -> patch -> preflight -> ${MODE} -> collect -> diagnostics"

python3 ci/bsp_ci.py policy
python3 ci/bsp_ci.py bootstrap
python3 ci/bsp_ci.py sync
python3 ci/bsp_ci.py patch
# Idempotent 6.6 -> 6.12 donor source compatibility fixes (never re-run patch()
# on an already-patched workspace; this script is safe to re-run any time).
python3 tools/fix_ack612_donor.py --root "${KERNEL_ROOT}"
python3 ci/bsp_ci.py preflight

build_rc=0
if [ "${MODE}" = "graph" ]; then
  set +e
  python3 ci/bsp_ci.py graph
  build_rc=$?
  set -e
else
  set +e
  python3 ci/bsp_ci.py build
  build_rc=$?
  set -e
fi

pack_rc=0
if [ "${MODE}" = "build" ] && [ "${build_rc}" -eq 0 ]; then
  python3 ci/bsp_ci.py collect

  # --- Final stage: package kernel-only boot.img from the BSP kernel -------
  # Same proven packager as the ACK baseline (ci/package_boot.py): header
  # v4, two GKI certificates, embedded footer vbmeta with the public AOSP
  # testkey, 64 MiB partition. No standalone vbmeta partition, no DTB/DTBO.
  if [ "${PACKAGE_BOOT:-1}" != "0" ]; then
    echo "==> Packaging kernel-only boot.img from the BSP-built kernel"
    bsp_kernel_dir="${KERNEL_ROOT}/bazel-bin/kernel_device_modules-6.6/mgk_64_k66_kernel_aarch64.user"
    if [ ! -s "${bsp_kernel_dir}/Image.lz4" ] || [ ! -s "${bsp_kernel_dir}/Image" ]; then
      found_lz4="$(find "${KERNEL_ROOT}/bazel-bin/kernel_device_modules-6.6" \
        -path '*kernel_aarch64.user/Image.lz4' -size +0 2>/dev/null | head -n 1)"
      [ -n "${found_lz4}" ] && bsp_kernel_dir="$(dirname "${found_lz4}")"
    fi
    if [ ! -s "${bsp_kernel_dir}/Image.lz4" ] || [ ! -s "${bsp_kernel_dir}/Image" ]; then
      echo "ERROR: BSP kernel Image/Image.lz4 not found under ${KERNEL_ROOT}/bazel-bin" >&2
      pack_rc=2
    elif [ -e "boot-artifacts/boot.img" ]; then
      echo "ERROR: boot-artifacts/boot.img already exists; refusing to overwrite (move it aside)" >&2
      pack_rc=2
    else
      BSP_KERNEL_DIR="${bsp_kernel_dir}" python3 -B - <<'PY'
import hashlib, json, os, shutil
from datetime import datetime, timezone
from pathlib import Path
src = Path(os.environ["BSP_KERNEL_DIR"])
dst = Path("artifacts")
dst.mkdir(parents=True, exist_ok=True)
records = []
for name in ("Image.lz4", "Image"):
    target = dst / name
    shutil.copyfile(src / name, target)
    digest = hashlib.sha256()
    with target.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    records.append({"path": name, "bytes": target.stat().st_size,
                    "sha256": digest.hexdigest()})
manifest = {
    "at": datetime.now(timezone.utc).isoformat(),
    "target": "//kernel_device_modules-6.6:mgk_64_k66_kernel_aarch64.user",
    "ci_revision": os.environ.get("GITHUB_SHA", "vps-manual"),
    "files": records,
    "distribution_target_run": False,
    "flashable": False,
    "single_boot_img": "packaged-by-separate-step-from-Image.lz4",
    "note": "Staged by tools/build-ack612-bsp-on-vps.sh from BSP kernel outputs in bazel-bin.",
}
(dst / "artifact-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
(dst / "SHA256SUMS").write_text(
    "".join(f"{item['sha256']}  {item['path']}\n" for item in records), encoding="utf-8")
print(f"Staged Image/Image.lz4 from {src} into artifacts/")
PY
      set +e
      python3 ci/package_boot.py
      pack_rc=$?
      set -e
      if [ "${pack_rc}" -eq 0 ]; then
        echo "==> boot.img ready: $(pwd)/boot-artifacts/boot.img"
        ls -l boot-artifacts/boot.img
        sha256sum boot-artifacts/boot.img
        echo "    NOTE: kernel-only boot.img (no modules packed). Recovery-capable"
        echo "    with stock vendor_boot; Android boot still needs the separate"
        echo "    module-packaging milestone. BSP .ko files are in ./modules-artifact/."
      fi
    fi
  fi
fi

python3 ci/bsp_ci.py diagnostics

set +e
python3 ci/bsp_ci.py result
result_rc=$?
set -e
final_rc="${result_rc}"
if [ "${pack_rc}" -ne 0 ]; then
  final_rc="${pack_rc}"
fi

# --- Always publish the diagnostics log after a run -------------------------
# Non-fatal: a mirror/docroot problem must never change the build result.
# ServerHive Apache docroot is public at
#   https://ferrari.serverhive.in/kazethelight/<file>
upload_logs() {
  local docroot="/var/www/html/kazethelight"
  local stamp out text
  stamp="$(date +%Y%m%d-%H%M%S)"
  out="${HOME}/klee612-log-${stamp}.tar.gz"
  [ -d "${WORKDIR}/ci-evidence-bsp" ] || return 0
  tar -czf "${out}" -C "${WORKDIR}" ci-evidence-bsp 2>/dev/null || return 0
  if mkdir -p "${docroot}" 2>/dev/null && cp "${out}" "${docroot}/" 2>/dev/null; then
    echo "==> LOG MIRROR: https://ferrari.serverhive.in/kazethelight/$(basename "${out}")"
    sha256sum "${out}" || true
  fi
  if [ -f "${WORKDIR}/ci-evidence-bsp/build-command.log" ]; then
    text="/tmp/klee612-build-${stamp}.log.txt"
    tr '\r' '\n' < "${WORKDIR}/ci-evidence-bsp/build-command.log" > "${text}" 2>/dev/null || return 0
    if cp "${text}" "${docroot}/klee612-build.log.txt" 2>/dev/null; then
      echo "==> LOG TEXT: https://ferrari.serverhive.in/kazethelight/klee612-build.log.txt"
    fi
  fi
}
upload_logs || echo "WARN: automatic log upload skipped (docroot not writable?)" >&2

# --- Optional: upload boot.img (and optionally modules) to a mirror link ----
# Off by default because mirror links are public. Enable with UPLOAD_MIRROR=1
# (choose host with MIRROR=0x0st|tmpfiles|transfer, see tools/upload-to-mirror.sh).
if [ "${UPLOAD_MIRROR:-0}" = "1" ] && [ "${MODE}" = "build" ] && [ "${final_rc}" -eq 0 ] \
   && [ -f "boot-artifacts/boot.img" ]; then
  echo "==> Uploading artifacts to mirror (${MIRROR:-0x0st}) ..."
  set +e
  bash tools/upload-to-mirror.sh boot-artifacts/boot.img
  upload_rc=$?
  if [ "${UPLOAD_MODULES:-0}" = "1" ] && [ -d "modules-artifact" ]; then
    tar -czf modules-artifact.tar.gz modules-artifact ci-evidence-bsp/modules-manifest.json
    bash tools/upload-to-mirror.sh modules-artifact.tar.gz
    upload_rc=$?
  fi
  set -e
  if [ "${upload_rc}" -ne 0 ]; then
    echo "WARN: mirror upload failed (build result unchanged). Retry manually:" >&2
    echo "      bash tools/upload-to-mirror.sh boot-artifacts/boot.img" >&2
  fi
fi

echo "==> Evidence: ${WORKDIR}/ci-evidence-bsp/ (milestones.json, ${MODE}-command.log, patch-report.json)"
if [ "${MODE}" = "build" ] && [ "${final_rc}" -eq 0 ]; then
  echo "==> Built modules artifact: ${WORKDIR}/modules-artifact/"
  echo "    .ko count: $(find "${WORKDIR}/modules-artifact" -name '*.ko' | wc -l)"
  echo "    Manifest:  ${WORKDIR}/ci-evidence-bsp/modules-manifest.json"
  if [ "${PACKAGE_BOOT:-1}" != "0" ] && [ -f "${WORKDIR}/boot-artifacts/boot.img" ]; then
    echo "==> boot.img (kernel-only): ${WORKDIR}/boot-artifacts/boot.img"
  fi
else
  echo "==> Resume after fixing errors (workspace kept):"
  echo "    cd ${WORKDIR} && export GITHUB_ACTIONS=true GITHUB_REPOSITORY=${REPO_SLUG} \\"
  echo "      RUNNER_TEMP=${RUNNER_TEMP} KERNEL_ROOT=${KERNEL_ROOT} \\"
  echo "      GITHUB_SHA=\$(git rev-parse HEAD) GITHUB_RUN_ID=vps-manual GITHUB_RUN_ATTEMPT=1 BSP_MODE=${MODE}"
  echo "    python3 tools/fix_ack612_donor.py --root \${KERNEL_ROOT}"
  echo "    python3 ci/bsp_ci.py build"
  echo "    (do NOT re-run patch(): its anchors are already consumed on this workspace)"
fi

exit "${final_rc}"
