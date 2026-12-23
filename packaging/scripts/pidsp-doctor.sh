#!/usr/bin/env bash
set -euo pipefail

echo "========================================="
echo "  PiDSP Diagnostics (pidsp-doctor.sh)"
echo "========================================="

BOOT_CFG="/boot/firmware/config.txt"
[[ ! -f "${BOOT_CFG}" && -f /boot/config.txt ]] && BOOT_CFG="/boot/config.txt"

echo ""
echo "[1] Boot USB OTG overlay:"
if [[ -f "${BOOT_CFG}" ]]; then
  if grep -q '^dtoverlay=dwc2' "${BOOT_CFG}"; then
    grep '^dtoverlay=dwc2' "${BOOT_CFG}"
  else
    echo "  MISSING in ${BOOT_CFG}: add dtoverlay=dwc2,dr_mode=peripheral and reboot"
  fi
else
  echo "  Non-Pi Debian SBC (check /sys/class/udc below for active USB gadget controller)"
fi

echo ""
echo "[2] Kernel USB UDC controllers (/sys/class/udc):"
ls -la /sys/class/udc 2>/dev/null || echo "  NONE"

echo ""
echo "[3] USB Network (usb0) & Offline DHCP/DNS:"
ip -4 addr show usb0 2>/dev/null || echo "  usb0 not present (plug Pi USB-C data port into Windows PC)"
echo "  dnsmasq: $(systemctl is-active dnsmasq 2>/dev/null || true)"
echo "  avahi-daemon: $(systemctl is-active avahi-daemon 2>/dev/null || true)"

echo ""
echo "[4] CamillaDSP binary:"
if [[ -x /usr/local/bin/camilladsp ]]; then
  /usr/local/bin/camilladsp --version || true
else
  echo "  MISSING /usr/local/bin/camilladsp"
fi

echo ""
echo "[5] ALSA Playback devices (aplay -l):"
aplay -l 2>/dev/null || echo "  No playback devices"

echo ""
echo "[6] ALSA Capture devices (arecord -l):"
arecord -l 2>/dev/null || echo "  No capture devices"

if [[ -d /sys/kernel/config/usb_gadget/pidsp/functions ]]; then
  echo ""
  echo "[6b] Active ConfigFS UAC2 masks:"
  for fn in /sys/kernel/config/usb_gadget/pidsp/functions/uac*; do
    [[ -d "${fn}" ]] || continue
    echo "  $(basename "${fn}"): p_chmask=$(cat "${fn}/p_chmask" 2>/dev/null || echo ?) c_chmask=$(cat "${fn}/c_chmask" 2>/dev/null || echo ?) p_srate=$(cat "${fn}/p_srate" 2>/dev/null || echo ?) c_srate=$(cat "${fn}/c_srate" 2>/dev/null || echo ?) p_ssize=$(cat "${fn}/p_ssize" 2>/dev/null || echo ?) c_ssize=$(cat "${fn}/c_ssize" 2>/dev/null || echo ?)"
  done
  journalctl -u pidsp-usb-gadget.service -n 10 --no-pager 2>/dev/null | sed 's/^/  /' || true
fi

if ! arecord -l 2>/dev/null | grep -qi 'uac2'; then
  echo ""
  echo "[6c] /proc/asound PCM nodes:"
  ls /proc/asound/card*/pcm* 2>/dev/null || echo "  (none)"
fi

echo ""
echo "[7] Systemd Services:"
for svc in pidsp-usb-gadget.service pidsp-pipewire.service pidsp-wireplumber.service pidsp-web.service; do
  printf "  %-32s %s\n" "${svc}" "$(systemctl is-active "${svc}" 2>/dev/null || true)"
done
systemctl list-units --type=service --all 'pidsp-camilladsp@*' --no-pager --no-legend 2>/dev/null || true

if ! systemctl is-active --quiet pidsp-usb-gadget.service; then
  echo ""
  echo "[8] pidsp-usb-gadget.service logs (last 20 lines):"
  journalctl -u pidsp-usb-gadget.service -n 20 --no-pager 2>/dev/null || true
fi

if [[ -f /etc/pidsp/chains/desktop_out.yml ]] && ! systemctl is-active --quiet pidsp-camilladsp@desktop_out.service; then
  echo ""
  echo "[9] CamillaDSP desktop_out check & logs:"
  if [[ -x /usr/local/bin/camilladsp ]]; then
    /usr/local/bin/camilladsp --check /etc/pidsp/chains/desktop_out.yml 2>&1 || true
  fi
  journalctl -u pidsp-camilladsp@desktop_out.service -n 15 --no-pager 2>/dev/null || true
fi

if command -v wpctl >/dev/null 2>&1; then
  echo ""
  echo "[10] PipeWire / WirePlumber status:"
  XDG_RUNTIME_DIR=/run/pidsp-audio wpctl status 2>/dev/null | head -n 40 || echo "  (wpctl unavailable)"
fi

if [[ -f /etc/asound.conf ]]; then
  echo ""
  echo "[11] Defined PiDSP ALSA aliases (/etc/asound.conf):"
  grep -E '^(pcm\.pidsp_|    (playback|capture)_node)' /etc/asound.conf || echo "  (none)"
fi

echo ""
echo "[12] Live CamillaDSP WebSocket Probe:"
PY_BIN="/opt/pidsp/venv/bin/python"
if [[ ! -x "${PY_BIN}" ]]; then
  PY_BIN="$(command -v python3 || true)"
fi
if [[ -n "${PY_BIN}" ]]; then
  "${PY_BIN}" - <<'PYEOF' || echo "  (python probe failed)"
import sys
from pathlib import Path
if Path("/opt/pidsp").exists():
    sys.path.insert(0, "/opt/pidsp")
from pidsp.camilla import _CamillaWS
from pidsp.state import load_state
st = load_state()
for ch in st.chains:
    try:
        with _CamillaWS("127.0.0.1", ch.camilladsp_port, timeout=0.6) as ws:
            _, ver = ws.command("GetVersion")
            _, state = ws.command("GetState")
            print(f"  {ch.id} (:{ch.camilladsp_port}): CONNECTED v{ver} [{state}]")
    except Exception as exc:
        print(f"  {ch.id} (:{ch.camilladsp_port}): OFFLINE ({exc})")
PYEOF
else
  echo "  (python3 unavailable)"
fi

echo ""
echo "Offline WebUI URLs (over USB cable):"
echo "  http://10.55.0.1/"
echo "  http://pidsp.usb/"
echo "  http://pidsp.local/"
echo "========================================="
