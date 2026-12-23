#!/usr/bin/env bash
set -euo pipefail

# PiDSP Universal Installer for Debian-based SBCs (arm64 / armhf / amd64)
# Supports Raspberry Pi OS, DietPi, Armbian, Debian Bookworm & Trixie.
#
# One-line install:
#   curl -fsSL https://raw.githubusercontent.com/QouchPotato/PiDSP/main/install.sh | sudo bash
#
# Local repo install:
#   sudo ./install.sh

REPO_URL="${PIDSP_REPO_URL:-https://github.com/QouchPotato/PiDSP.git}"
REPO_BRANCH="${PIDSP_REPO_BRANCH:-main}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: Please run as root (e.g. sudo ./install.sh or curl ... | sudo bash)" >&2
  exit 1
fi

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "ERROR: install.sh must be run on a Linux Debian-based SBC." >&2
  exit 1
fi

SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" ]] && [[ -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [[ -n "${SCRIPT_DIR}" ]] && [[ -f "${SCRIPT_DIR}/setup-pi.sh" ]] && [[ -d "${SCRIPT_DIR}/pidsp" ]]; then
  chmod +x "${SCRIPT_DIR}/setup-pi.sh"
  exec "${SCRIPT_DIR}/setup-pi.sh" "$@"
fi

if ! command -v git >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y git ca-certificates
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

echo "Cloning PiDSP (${REPO_BRANCH}) from ${REPO_URL}..."
git clone --depth 1 --branch "${REPO_BRANCH}" "${REPO_URL}" "${TMP_DIR}/PiDSP"
chmod +x "${TMP_DIR}/PiDSP/setup-pi.sh"
exec "${TMP_DIR}/PiDSP/setup-pi.sh" "$@"
