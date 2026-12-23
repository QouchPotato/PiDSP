#!/usr/bin/env bash
set -euo pipefail

# Build a clean PiDSP .deb easy-install package bundling code, HRIRs, and dev plugins.
# Usage: ./packaging/build-deb.sh [arm64|all] [--include-system-assets]

ARCH="${1:-arm64}"
INCLUDE_SYSTEM_ASSETS="false"
for arg in "$@"; do
  if [[ "${arg}" == "--include-system-assets" ]]; then
    INCLUDE_SYSTEM_ASSETS="true"
  fi
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(python3 -c "import sys; sys.path.insert(0, '${REPO_ROOT}'); from pidsp import APP_VERSION; print(APP_VERSION)")"

STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p \
  "${STAGE}/DEBIAN" \
  "${STAGE}/opt/pidsp/pidsp" \
  "${STAGE}/opt/pidsp/static" \
  "${STAGE}/usr/local/bin" \
  "${STAGE}/etc/systemd/system" \
  "${STAGE}/etc/dnsmasq.d" \
  "${STAGE}/etc/avahi/services" \
  "${STAGE}/etc/wireplumber/wireplumber.conf.d" \
  "${STAGE}/etc/tmpfiles.d" \
  "${STAGE}/etc/modules-load.d" \
  "${STAGE}/usr/share/pidsp/bundled/hrir" \
  "${STAGE}/usr/share/pidsp/bundled/plugins"

# Copy application code
cp "${REPO_ROOT}/pidsp_server.py" "${STAGE}/opt/pidsp/pidsp_server.py"
cp "${REPO_ROOT}/requirements.txt" "${STAGE}/opt/pidsp/requirements.txt"
cp -r "${REPO_ROOT}/pidsp/." "${STAGE}/opt/pidsp/pidsp/"
find "${STAGE}/opt/pidsp/pidsp" -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
cp -r "${REPO_ROOT}/static/." "${STAGE}/opt/pidsp/static/"

# Copy scripts & systemd units
install -m 0755 "${REPO_ROOT}/packaging/scripts/pidsp-usb-mode.sh" "${STAGE}/usr/local/bin/pidsp-usb-mode.sh"
install -m 0755 "${REPO_ROOT}/packaging/scripts/pidsp-sync-services.py" "${STAGE}/usr/local/bin/pidsp-sync-services.py"
install -m 0755 "${REPO_ROOT}/packaging/scripts/pidsp-doctor.sh" "${STAGE}/usr/local/bin/pidsp-doctor.sh"
install -m 0644 "${REPO_ROOT}/packaging/systemd/pidsp-web.service" "${STAGE}/etc/systemd/system/pidsp-web.service"
install -m 0644 "${REPO_ROOT}/packaging/systemd/pidsp-usb-gadget.service" "${STAGE}/etc/systemd/system/pidsp-usb-gadget.service"
install -m 0644 "${REPO_ROOT}/packaging/systemd/pidsp-pipewire.service" "${STAGE}/etc/systemd/system/pidsp-pipewire.service"
install -m 0644 "${REPO_ROOT}/packaging/systemd/pidsp-wireplumber.service" "${STAGE}/etc/systemd/system/pidsp-wireplumber.service"
install -m 0644 "${REPO_ROOT}/packaging/systemd/pidsp-fx@.service" "${STAGE}/etc/systemd/system/pidsp-fx@.service"
install -m 0644 "${REPO_ROOT}/packaging/systemd/pidsp-camilladsp@.service" "${STAGE}/etc/systemd/system/pidsp-camilladsp@.service"

# Copy offline USB networking & headless WirePlumber configs
install -m 0644 "${REPO_ROOT}/packaging/configs/dnsmasq-pidsp-usb0.conf" "${STAGE}/etc/dnsmasq.d/pidsp-usb0.conf"
install -m 0644 "${REPO_ROOT}/packaging/configs/avahi-pidsp-http.service" "${STAGE}/etc/avahi/services/pidsp-http.service"
install -m 0644 "${REPO_ROOT}/packaging/configs/wireplumber-99-pidsp-headless.conf" "${STAGE}/etc/wireplumber/wireplumber.conf.d/99-pidsp-headless.conf"
install -m 0644 "${REPO_ROOT}/packaging/configs/tmpfiles-pidsp.conf" "${STAGE}/etc/tmpfiles.d/pidsp.conf"
printf 'libcomposite\n' > "${STAGE}/etc/modules-load.d/pidsp.conf"

# Pre-generate built-in physics-based IMAX, Atmos & eSports 7.1 HRIRs and DSP modules into bundle
python3 -c "import sys; sys.path.insert(0, '${REPO_ROOT}'); from pathlib import Path; from pidsp.hrir_gen import ensure_builtin_hrirs; from pidsp.builtin_plugins import ensure_builtin_plugins; ensure_builtin_hrirs(Path('${STAGE}/usr/share/pidsp/bundled/hrir')); ensure_builtin_plugins(Path('${STAGE}/usr/share/pidsp/bundled/plugins'))" || true

# Bundle dropped-in dev HRIRs and plugins from ./data (and optionally /var/lib/pidsp)
if [[ -d "${REPO_ROOT}/data/hrir" ]]; then
  cp -a "${REPO_ROOT}/data/hrir/." "${STAGE}/usr/share/pidsp/bundled/hrir/" 2>/dev/null || true
fi
if [[ -d "${REPO_ROOT}/data/plugins" ]]; then
  cp -a "${REPO_ROOT}/data/plugins/." "${STAGE}/usr/share/pidsp/bundled/plugins/" 2>/dev/null || true
fi
if [[ "${INCLUDE_SYSTEM_ASSETS}" == "true" ]]; then
  [[ -d /var/lib/pidsp/hrir ]] && cp -an /var/lib/pidsp/hrir/. "${STAGE}/usr/share/pidsp/bundled/hrir/" 2>/dev/null || true
  [[ -d /var/lib/pidsp/plugins ]] && cp -an /var/lib/pidsp/plugins/. "${STAGE}/usr/share/pidsp/bundled/plugins/" 2>/dev/null || true
fi

# Generate Debian metadata
sed -e "s/__VERSION__/${VERSION}/g" -e "s/__ARCH__/${ARCH}/g" \
  "${REPO_ROOT}/packaging/debian/control.template" > "${STAGE}/DEBIAN/control"
install -m 0755 "${REPO_ROOT}/packaging/debian/postinst" "${STAGE}/DEBIAN/postinst"
install -m 0755 "${REPO_ROOT}/packaging/debian/prerm" "${STAGE}/DEBIAN/prerm"

# Normalize permissions
find "${STAGE}/usr/share/pidsp/bundled" -type f -exec chmod 0644 {} +

OUT_DIR="${REPO_ROOT}/dist"
mkdir -p "${OUT_DIR}"
OUT_DEB="${OUT_DIR}/pidsp_${VERSION}_${ARCH}.deb"

dpkg-deb --build --root-owner-group "${STAGE}" "${OUT_DEB}"
echo "Built package: ${OUT_DEB}"
echo "Install with:  sudo apt install ${OUT_DEB}"
