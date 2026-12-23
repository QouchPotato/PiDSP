#!/usr/bin/env bash
set -euo pipefail

# PiDSP Turnkey One-Command Setup for Debian-based SBCs (arm64 / armhf / amd64)
# Works on Raspberry Pi 4/5/Zero 2 W, DietPi, Armbian, Orange Pi, Radxa, Debian Bookworm/Trixie.
# Usage:
#   sudo ./install.sh     (or)     sudo ./setup-pi.sh

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: Please run as root (sudo ./setup-pi.sh)" >&2
  exit 1
fi

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "ERROR: setup-pi.sh must be run on a Debian-based Linux SBC." >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/pidsp"
VENV_DIR="${APP_DIR}/venv"
DATA_DIR="/var/lib/pidsp"
CDSP_FALLBACK_VER="v4.1.3"

echo "================================================================"
echo "  PiDSP Turnkey Setup (Debian / DietPi / Armbian / Raspberry Pi)"
echo "================================================================"

echo ""
echo "[1/7] Installing system audio, networking, and Python packages..."
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
  python3-venv python3-full python3-pip \
  alsa-utils pipewire pipewire-alsa pipewire-pulse wireplumber \
  dnsmasq avahi-daemon curl tar git iproute2
# Best-effort native ARM64 studio DSP plugin suites (LV2/LADSPA equivalents to Windows VSTs)
for pkg in lsp-plugins-lv2 lsp-plugins-ladspa calf-plugins swh-plugins tap-plugins zam-plugins; do
  apt-get install -y "${pkg}" 2>/dev/null || echo "  (${pkg} optional, skipped)"
done

echo ""
echo "[2/7] Creating headless 'pidsp' audio user & directories..."
if ! id -u pidsp >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin --groups audio pidsp
else
  usermod -aG audio pidsp || true
fi
if getent group plugdev >/dev/null 2>&1; then
  usermod -aG plugdev pidsp || true
fi

mkdir -p \
  "${APP_DIR}" \
  "${DATA_DIR}/hrir" \
  "${DATA_DIR}/plugins/uploaded" \
  "${DATA_DIR}/plugins/bundles" \
  "${DATA_DIR}/samples" \
  "${DATA_DIR}/profiles" \
  "/etc/pidsp/chains" \
  "/etc/pidsp/env" \
  "/etc/pidsp/fx" \
  "/etc/pipewire/pipewire.conf.d" \
  "/etc/wireplumber/wireplumber.conf.d" \
  "/etc/dnsmasq.d" \
  "/etc/avahi/services" \
  "/etc/tmpfiles.d" \
  "/run/pidsp-audio"
chown -R pidsp:audio "${DATA_DIR}" /etc/pidsp /run/pidsp-audio
chmod 0775 /run/pidsp-audio

echo ""
echo "[3/7] Checking / installing CamillaDSP binary..."
if [[ ! -x /usr/local/bin/camilladsp ]]; then
  ARCH="$(uname -m)"
  case "${ARCH}" in
    aarch64|arm64) CDSP_ARCH="linux-aarch64" ;;
    armv7l|armhf)  CDSP_ARCH="linux-armv7" ;;
    x86_64)        CDSP_ARCH="linux-amd64" ;;
    *)             CDSP_ARCH="linux-aarch64" ;;
  esac
  TMP_CDSP="$(mktemp -d)"
  TAG="$(curl -fsSL https://api.github.com/repos/HEnquist/camilladsp/releases/latest 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin).get("tag_name",""))' 2>/dev/null || true)"
  if [[ -z "${TAG}" ]]; then
    TAG="${CDSP_FALLBACK_VER}"
  fi
  URL="https://github.com/HEnquist/camilladsp/releases/download/${TAG}/camilladsp-${CDSP_ARCH}.tar.gz"
  echo "  Downloading CamillaDSP ${TAG} (${CDSP_ARCH})..."
  if curl -fsSL "${URL}" -o "${TMP_CDSP}/camilladsp.tar.gz"; then
    tar -xzf "${TMP_CDSP}/camilladsp.tar.gz" -C "${TMP_CDSP}"
    install -m 0755 "${TMP_CDSP}/camilladsp" /usr/local/bin/camilladsp
  else
    echo "  WARNING: Could not download ${URL}." >&2
    echo "  Install CamillaDSP manually to /usr/local/bin/camilladsp later." >&2
  fi
  rm -rf "${TMP_CDSP}"
fi
if [[ -x /usr/local/bin/camilladsp ]]; then
  /usr/local/bin/camilladsp --version || true
fi

echo ""
echo "[4/7] Installing PiDSP app & Python virtual environment (${VENV_DIR})..."
if [[ "$(realpath "${REPO_ROOT}")" != "$(realpath "${APP_DIR}")" ]]; then
  rm -rf "${APP_DIR}/pidsp" "${APP_DIR}/static" "${APP_DIR}/packaging"
  cp "${REPO_ROOT}/pidsp_server.py" "${APP_DIR}/pidsp_server.py"
  cp "${REPO_ROOT}/requirements.txt" "${APP_DIR}/requirements.txt"
  cp -r "${REPO_ROOT}/pidsp" "${APP_DIR}/pidsp"
  cp -r "${REPO_ROOT}/static" "${APP_DIR}/static"
  cp -r "${REPO_ROOT}/packaging" "${APP_DIR}/packaging"
  if [[ -d "${REPO_ROOT}/data/hrir" ]]; then
    cp -an "${REPO_ROOT}/data/hrir/." "${DATA_DIR}/hrir/" 2>/dev/null || true
  fi
  if [[ -d "${REPO_ROOT}/data/plugins" ]]; then
    cp -an "${REPO_ROOT}/data/plugins/." "${DATA_DIR}/plugins/" 2>/dev/null || true
  fi
fi

if [[ ! -d "${VENV_DIR}" ]]; then
  python3 -m venv --system-site-packages "${VENV_DIR}"
fi
"${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
"${VENV_DIR}/bin/pip" install -r "${APP_DIR}/requirements.txt"

echo ""
echo "[5/7] Configuring USB Gadget OTG (libcomposite / dwc2 on Raspberry Pi)..."
BOOT_CFG=""
if [[ -f /boot/firmware/config.txt ]]; then
  BOOT_CFG="/boot/firmware/config.txt"
elif [[ -f /boot/config.txt ]]; then
  BOOT_CFG="/boot/config.txt"
fi
REBOOT_NEEDED="false"
if [[ -n "${BOOT_CFG}" ]]; then
  cp -n "${BOOT_CFG}" "${BOOT_CFG}.pidsp.bak" || true
  # Comment out conflicting otg_mode=1 if present on Raspberry Pi
  if grep -q '^otg_mode=1' "${BOOT_CFG}"; then
    sed -i 's/^otg_mode=1/# otg_mode=1  # disabled by PiDSP for peripheral mode/' "${BOOT_CFG}"
    REBOOT_NEEDED="true"
  fi
  if ! grep -q '^dtoverlay=dwc2' "${BOOT_CFG}"; then
    if ! grep -q '^\[all\]' "${BOOT_CFG}"; then
      printf '\n[all]\n' >> "${BOOT_CFG}"
    fi
    printf 'dtoverlay=dwc2,dr_mode=peripheral\n' >> "${BOOT_CFG}"
    REBOOT_NEEDED="true"
  fi
  cat >/etc/modules-load.d/pidsp.conf <<'EOF'
dwc2
libcomposite
EOF
  modprobe dwc2 2>/dev/null || true
else
  cat >/etc/modules-load.d/pidsp.conf <<'EOF'
libcomposite
EOF
  if [[ -z "$(ls /sys/class/udc 2>/dev/null || true)" ]]; then
    echo "  NOTE: Non-Pi Debian SBC detected and /sys/class/udc is empty."
    echo "  Enable USB OTG/peripheral mode in your board's device-tree overlay"
    echo "  (e.g. armbian-config / /boot/armbianEnv.txt) so a UDC appears under /sys/class/udc."
  fi
fi
modprobe libcomposite 2>/dev/null || true

echo ""
echo "[6/7] Installing offline USB Ethernet, headless WirePlumber, scripts & systemd units..."
install -m 0644 "${APP_DIR}/packaging/configs/dnsmasq-pidsp-usb0.conf" /etc/dnsmasq.d/pidsp-usb0.conf
install -m 0644 "${APP_DIR}/packaging/configs/avahi-pidsp-http.service" /etc/avahi/services/pidsp-http.service
install -m 0644 "${APP_DIR}/packaging/configs/wireplumber-99-pidsp-headless.conf" /etc/wireplumber/wireplumber.conf.d/99-pidsp-headless.conf
install -m 0644 "${APP_DIR}/packaging/configs/tmpfiles-pidsp.conf" /etc/tmpfiles.d/pidsp.conf

# Also place WirePlumber config under pidsp user home-less lookup dir just in case
mkdir -p /etc/wireplumber/main.lua.d /etc/profile.d
cat >/etc/profile.d/pidsp-plugins.sh <<'EOF'
export LADSPA_PATH="/var/lib/pidsp/plugins/uploaded:/usr/lib/ladspa:/usr/lib/aarch64-linux-gnu/ladspa:/usr/lib/arm-linux-gnueabihf/ladspa:/usr/lib/x86_64-linux-gnu/ladspa${LADSPA_PATH:+:$LADSPA_PATH}"
export LV2_PATH="/var/lib/pidsp/plugins/bundles:/usr/lib/lv2:/usr/lib/aarch64-linux-gnu/lv2:/usr/lib/arm-linux-gnueabihf/lv2:/usr/lib/x86_64-linux-gnu/lv2${LV2_PATH:+:$LV2_PATH}"
EOF
chmod 0644 /etc/profile.d/pidsp-plugins.sh

install -m 0755 "${APP_DIR}/packaging/scripts/pidsp-usb-mode.sh" /usr/local/bin/pidsp-usb-mode.sh
install -m 0755 "${APP_DIR}/packaging/scripts/pidsp-sync-services.py" /usr/local/bin/pidsp-sync-services.py
install -m 0755 "${APP_DIR}/packaging/scripts/pidsp-doctor.sh" /usr/local/bin/pidsp-doctor.sh

install -m 0644 "${APP_DIR}/packaging/systemd/pidsp-usb-gadget.service" /etc/systemd/system/pidsp-usb-gadget.service
install -m 0644 "${APP_DIR}/packaging/systemd/pidsp-pipewire.service" /etc/systemd/system/pidsp-pipewire.service
install -m 0644 "${APP_DIR}/packaging/systemd/pidsp-wireplumber.service" /etc/systemd/system/pidsp-wireplumber.service
install -m 0644 "${APP_DIR}/packaging/systemd/pidsp-fx@.service" /etc/systemd/system/pidsp-fx@.service
install -m 0644 "${APP_DIR}/packaging/systemd/pidsp-camilladsp@.service" /etc/systemd/system/pidsp-camilladsp@.service
install -m 0644 "${APP_DIR}/packaging/systemd/pidsp-web.service" /etc/systemd/system/pidsp-web.service

systemd-tmpfiles --create /etc/tmpfiles.d/pidsp.conf || true

echo ""
echo "[7/7] Generating built-in theater HRIRs, DSP modules, configs & enabling services..."
"${VENV_DIR}/bin/python" -c "import sys; sys.path.insert(0, '/opt/pidsp'); from pidsp.state import ensure_dirs; ensure_dirs()" || true
chown -R pidsp:audio "${DATA_DIR}" || true
systemctl daemon-reload
systemctl enable avahi-daemon dnsmasq pidsp-usb-gadget.service pidsp-pipewire.service pidsp-wireplumber.service pidsp-web.service
systemctl restart avahi-daemon || true
systemctl restart dnsmasq || true

# Bind USB gadget FIRST so UAC2Gadget ALSA/PipeWire nodes exist
systemctl restart pidsp-usb-gadget.service || true
# Start headless PipeWire & WirePlumber so pw-dump discovers real node names
systemctl restart pidsp-pipewire.service || true
systemctl restart pidsp-wireplumber.service || true
sleep 2
# Sync configs using live PipeWire nodes and start CamillaDSP chain instances
"${VENV_DIR}/bin/python" /usr/local/bin/pidsp-sync-services.py --restart || true
systemctl restart pidsp-web.service || true

if [[ -z "$(ls /sys/class/udc 2>/dev/null || true)" ]]; then
  REBOOT_NEEDED="true"
fi

echo ""
echo "================================================================"
echo "  PiDSP Setup Complete!"
echo "================================================================"
echo "  Offline WebUI over USB cable (Windows):"
echo "    http://10.55.0.1/"
echo "    http://pidsp.usb/"
echo "    http://pidsp.local/"
echo ""
echo "  Diagnostics command anytime:"
echo "    sudo pidsp-doctor.sh"
echo ""
if [[ "${REBOOT_NEEDED}" == "true" ]]; then
  echo "  *** REBOOT REQUIRED ***"
  echo "  USB OTG gadget overlay (dtoverlay=dwc2) was enabled."
  echo "  Run:  sudo reboot"
  echo "  Then plug a DATA-CAPABLE USB-C cable from the Pi's USB-C port"
  echo "  into your Windows PC (use a powered hub/Y-cable if power warns)."
else
  echo "  All services are active. Plug into Windows via USB-C data cable!"
fi
echo "================================================================"
