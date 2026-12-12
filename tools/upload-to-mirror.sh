#!/usr/bin/env bash
# Upload file(s) to an anonymous mirror host and print direct download link(s).
#
# Usage:
#   bash tools/upload-to-mirror.sh boot-artifacts/boot.img
#   MIRROR=tmpfiles bash tools/upload-to-mirror.sh boot-artifacts/boot.img
#   MIRROR=transfer bash tools/upload-to-mirror.sh boot-artifacts/boot.img modules.tar.gz
#
# Mirrors (no account/key needed; links are public and expire per service):
#   0x0st     https://0x0.st      (default, up to 512 MiB per file)
#   tmpfiles  https://tmpfiles.org (short-lived landing page + /dl/ link)
#   transfer  https://transfer.sh (PUT upload, returns download URL)
#
# Only upload artifacts you are OK with being public. This script never
# uploads keys, tokens, or device data; give it image/artifact files only.

set -euo pipefail

MIRROR="${MIRROR:-0x0st}"
fail() { echo "ERROR: $*" >&2; exit 2; }

[ "$#" -ge 1 ] || fail "usage: bash tools/upload-to-mirror.sh FILE [FILE...]"
command -v curl >/dev/null 2>&1 || fail "curl not found on PATH"

case "${MIRROR}" in
  0x0st|tmpfiles|transfer) ;;
  *) fail "MIRROR must be 0x0st, tmpfiles, or transfer (got: ${MIRROR})" ;;
esac

rc=0
for file in "$@"; do
  [ -f "${file}" ] || { echo "ERROR: not a file: ${file}" >&2; rc=2; continue; }
  size_mb=$(( $(stat -c %s "${file}") / 1024 / 1024 ))
  echo "==> Uploading ${file} (${size_mb} MiB) to ${MIRROR} ..." >&2

  case "${MIRROR}" in
    0x0st)
      if [ "${size_mb}" -gt 512 ]; then
        echo "WARN: ${file} is ${size_mb} MiB; 0x0.st limit is 512 MiB" >&2
      fi
      url="$(curl -fsSL -F "file=@${file}" https://0x0.st)" || url=""
      ;;
    tmpfiles)
      json="$(curl -fsSL -F "file=@${file}" https://tmpfiles.org/api/v1/upload)" || json=""
      url=""
      if [ -n "${json}" ]; then
        url="$(printf '%s' "${json}" | python3 -c \
          'import json,sys; print(json.load(sys.stdin).get("data", {}).get("url", ""))' 2>/dev/null || true)"
      fi
      ;;
    transfer)
      url="$(curl -fsSL --upload-file "${file}" \
        "https://transfer.sh/$(basename "${file}")")" || url=""
      ;;
  esac

  if [ -n "${url}" ]; then
    echo "${file} -> ${url}"
    if [ "${MIRROR}" = "tmpfiles" ]; then
      case "${url}" in
        https://tmpfiles.org/*)
          echo "${file} direct -> https://tmpfiles.org/dl/${url#https://tmpfiles.org/}" ;;
      esac
    fi
  else
    echo "ERROR: upload failed for ${file} via ${MIRROR}" >&2
    rc=1
  fi
done

echo "NOTE: links are public and expire according to the mirror's retention policy." >&2
exit "${rc}"
