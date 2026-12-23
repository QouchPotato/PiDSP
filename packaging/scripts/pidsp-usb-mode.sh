#!/usr/bin/env bash
set -euo pipefail

# PiDSP ConfigFS USB Gadget mode switcher for Raspberry Pi 5 / 4 / Zero 2 W
# Exposes separate UAC2 audio endpoints + CDC-NCM USB Ethernet (WINNCM) over ONE cable.
# Uses c_sync=adaptive to save IN feedback endpoints on Pi 5 dwc2, and hashes the layout
# into strings/0x409/serialnumber so Windows never reuses stale cached UAC2 descriptors.
# Usage: pidsp-usb-mode.sh [pc|ps5|stop] [--no-sync]

MODE="${1:-pc}"
DO_SYNC="true"
for arg in "$@"; do
  if [[ "${arg}" == "--no-sync" ]]; then
    DO_SYNC="false"
  fi
done

GADGET="/sys/kernel/config/usb_gadget/pidsp"
STATE_FILE="${PIDSP_DATA_DIR:-/var/lib/pidsp}/webui_state.json"

require_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    echo "pidsp-usb-mode.sh must be run as root" >&2
    exit 1
  fi
}

cleanup_gadget() {
  if [[ ! -d "${GADGET}" ]]; then
    return 0
  fi
  if [[ -f "${GADGET}/UDC" ]]; then
    echo "" > "${GADGET}/UDC" 2>/dev/null || true
  fi
  rm -f "${GADGET}/os_desc/c.1" 2>/dev/null || true
  rm -f "${GADGET}/configs/c.1/"* 2>/dev/null || true
  rmdir "${GADGET}/configs/c.1/strings/0x409" 2>/dev/null || true
  rmdir "${GADGET}/configs/c.1" 2>/dev/null || true
  find "${GADGET}/functions" -mindepth 1 -maxdepth 1 -type d -exec rmdir {} + 2>/dev/null || true
  rmdir "${GADGET}/strings/0x409" 2>/dev/null || true
  rmdir "${GADGET}" 2>/dev/null || true
}

get_udc() {
  ls /sys/class/udc 2>/dev/null | head -n 1 || true
}

try_bind_udc() {
  local udc
  udc="$(get_udc)"
  if [[ -z "${udc}" ]]; then
    echo "WARNING: No USB UDC controller found in /sys/class/udc." >&2
    echo "Enable dtoverlay=dwc2,dr_mode=peripheral in /boot/firmware/config.txt and reboot." >&2
    return 2
  fi
  local err=""
  if err="$( (echo "${udc}" > "${GADGET}/UDC") 2>&1 )"; then
    echo "Bound PiDSP gadget to UDC: ${udc}"
    return 0
  fi
  echo "UDC bind failed on ${udc}: ${err}" >&2
  return 1
}

setup_base() {
  modprobe libcomposite 2>/dev/null || true
  if ! mountpoint -q /sys/kernel/config; then
    mount -t configfs none /sys/kernel/config
  fi
  mkdir -p "${GADGET}"
  cd "${GADGET}"

  # Linux Foundation composite gadget IDs
  echo 0x1d6b > idVendor
  echo 0x0104 > idProduct
  echo 0x0200 > bcdUSB
  echo 0x0100 > bcdDevice
  echo 0xEF > bDeviceClass
  echo 0x02 > bDeviceSubClass
  echo 0x01 > bDeviceProtocol

  mkdir -p strings/0x409
  echo "PIDSP-0001" > strings/0x409/serialnumber
  echo "PiDSP Audio" > strings/0x409/manufacturer
  if [[ "${MODE}" == "ps5" ]]; then
    echo "PiDSP Console Audio (UAC1)" > strings/0x409/product
  else
    echo "PiDSP Multi-IO Audio Bridge" > strings/0x409/product
  fi

  mkdir -p configs/c.1/strings/0x409
  echo "PiDSP Config (${MODE})" > configs/c.1/strings/0x409/configuration
  echo 250 > configs/c.1/MaxPower
}

attach_ncm() {
  # Best-effort Microsoft OS 1.0 descriptor so Windows 10/11 binds UsbNcm.sys automatically
  if [[ -d "${GADGET}/os_desc" ]]; then
    (echo 1 > "${GADGET}/os_desc/use") 2>/dev/null || true
    (echo 0xcd > "${GADGET}/os_desc/b_vendor_code") 2>/dev/null || true
    (echo "MSFT100" > "${GADGET}/os_desc/qw_sign") 2>/dev/null || true
  fi

  mkdir -p "${GADGET}/functions/ncm.usb0"
  if [[ -d "${GADGET}/functions/ncm.usb0/os_desc/interface.ncm" ]]; then
    (echo "WINNCM" > "${GADGET}/functions/ncm.usb0/os_desc/interface.ncm/compatible_id") 2>/dev/null || true
  fi
  ln -sf "${GADGET}/functions/ncm.usb0" "${GADGET}/configs/c.1/ncm.usb0"
  if [[ -d "${GADGET}/os_desc" ]] && [[ ! -e "${GADGET}/os_desc/c.1" ]]; then
    ln -sf "${GADGET}/configs/c.1" "${GADGET}/os_desc/c.1" 2>/dev/null || true
  fi
}

build_uac2_tier() {
  local tier="$1"
  python3 - "${STATE_FILE}" "${GADGET}" "${tier}" <<'PYEOF'
import hashlib
import json
import os
import sys
from pathlib import Path

state_path = Path(sys.argv[1])
gadget = Path(sys.argv[2])
tier = sys.argv[3]

cables = []
safe_mode = False
if state_path.exists():
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        cables = [c for c in data.get("virtual_cables", []) if c.get("enabled", True)]
        safe_mode = bool(data.get("global_safe_mode", False))
    except Exception:
        cables = []
        safe_mode = False

if not cables:
    cables = [
        {"name": "PiDSP Desktop", "direction": "from_host", "channels": 2, "sample_rate": 48000, "uac_function": "uac2.0", "channel_offset": 0},
        {"name": "PiDSP Discord", "direction": "from_host", "channels": 2, "sample_rate": 48000, "uac_function": "uac2.1", "channel_offset": 0},
        {"name": "Surround Sound", "direction": "from_host", "channels": 8, "sample_rate": 48000, "uac_function": "uac2.2", "channel_offset": 0},
        {"name": "PiDSP Discord Mic", "direction": "to_host", "channels": 2, "sample_rate": 48000, "uac_function": "uac2.3", "channel_offset": 0},
        {"name": "PiDSP Raw Mic", "direction": "to_host", "channels": 2, "sample_rate": 48000, "uac_function": "uac2.4", "channel_offset": 0},
    ]

play_cables = [c for c in cables if c.get("direction") == "from_host"]
mic_cables = [c for c in cables if c.get("direction") == "to_host"]

grouped = {}
if tier == "1":
    # Tier 1: 1 simplex UAC2 function per cable (avoids Windows duplex Code 10 0xC0440026!)
    # Uses c_sync=adaptive so 3 playback + 2 mic + NCM fit inside Pi 5 dwc2 (4 IN + 4 OUT).
    # In Global Safe Mode, drop from 24-bit (ssize=3) to 16-bit (ssize=2) for -33% USB 2.0 bandwidth.
    ssize = 2 if safe_mode else 3
    next_idx = 0
    for c in play_cables + mic_cables:
        fn = f"uac2.{next_idx}"
        next_idx += 1
        ch = min(max(int(c.get("channels", 2)), 1), 8)
        raw_rate = int(c.get("sample_rate", 48000))
        rate = min(raw_rate, 48000) if safe_mode else raw_rate
        nm = str(c.get("name") or f"PiDSP {fn}").strip()
        if c.get("direction") == "from_host":
            grouped[fn] = {"c_ch": ch, "p_ch": 0, "rate": rate, "c_names": [nm], "p_names": []}
        else:
            grouped[fn] = {"c_ch": 0, "p_ch": ch, "rate": rate, "c_names": [], "p_names": [nm]}
elif tier == "1b":
    # Tier 1b: up to 3 playback-only endpoints (Desktop 2ch, Discord 2ch, Surround Sound 8ch), 16-bit
    ssize = 2
    for idx, c in enumerate(play_cables[:3]):
        grouped[f"uac2.{idx}"] = {
            "c_ch": min(int(c.get("channels", 2)), 8),
            "p_ch": 0,
            "rate": int(c.get("sample_rate", 48000)),
            "c_names": [str(c.get("name") or f"PiDSP Out {idx + 1}").strip()],
            "p_names": [],
        }
elif tier == "2":
    # Tier 2: pack all enabled cables into 1 multi-channel uac2.0 (up to 8ch play / 4ch cap, 16-bit)
    ssize = 2
    c_total = sum(int(c.get("channels", 2)) for c in play_cables)
    p_total = sum(int(c.get("channels", 2)) for c in mic_cables)
    c_names = [str(c.get("name") or "").strip() for c in play_cables if str(c.get("name") or "").strip()]
    p_names = [str(c.get("name") or "").strip() for c in mic_cables if str(c.get("name") or "").strip()]
    grouped["uac2.0"] = {
        "c_ch": min(max(c_total, 2), 8),
        "p_ch": min(max(p_total, 2), 4),
        "rate": 48000,
        "c_names": c_names,
        "p_names": p_names,
    }
else:
    # Tier 3: guaranteed-safe stereo uac2.0 (16-bit, 48 kHz)
    ssize = 2
    grouped["uac2.0"] = {
        "p_ch": 2,
        "c_ch": 2,
        "rate": 48000,
        "c_names": ["PiDSP Playback"],
        "p_names": ["PiDSP Mic"],
    }

def uac2_chmask(ch: int) -> int:
    if ch <= 0:
        return 0
    if ch == 8:
        return 0x063F  # 1599: FL|FR|FC|LFE|BL|BR|SL|SR (standard 7.1 Surround)
    if ch == 6:
        return 0x003F  # 63: FL|FR|FC|LFE|BL|BR (standard 5.1 Surround)
    if ch == 4:
        return 0x0033  # 51: FL|FR|BL|BR (Quad)
    return (1 << min(ch, 8)) - 1

def safe_write(path: Path, text: str, optional: bool = False) -> None:
    if path.exists():
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            if not optional:
                print(f"WARNING: Failed writing {path}: {exc}", file=sys.stderr)

# Compute layout-hash serialnumber so Windows drops stale cached USB audio descriptors
sig = json.dumps({"tier": tier, "ssize": ssize, "grouped": grouped, "simplex": True, "chmask_std": True, "safe_mode": safe_mode}, sort_keys=True)
serial_hash = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:8].upper()
serial_path = gadget / "strings" / "0x409" / "serialnumber"
safe_write(serial_path, f"PIDSP-{serial_hash}\n", optional=True)
print(f"[Tier {tier}] Serial: PIDSP-{serial_hash}")

for fn, info in sorted(grouped.items()):
    fdir = gadget / "functions" / fn
    fdir.mkdir(parents=True, exist_ok=True)
    p_mask = uac2_chmask(info["p_ch"])
    c_mask = uac2_chmask(info["c_ch"])
    safe_write(fdir / "p_chmask", f"{p_mask}\n")
    safe_write(fdir / "c_chmask", f"{c_mask}\n")
    safe_write(fdir / "p_srate", f"{info['rate']}\n")
    safe_write(fdir / "c_srate", f"{info['rate']}\n")
    safe_write(fdir / "p_ssize", f"{ssize}\n")
    safe_write(fdir / "c_ssize", f"{ssize}\n")
    # Save IN feedback endpoints so 3 playback endpoints + 2 mics + NCM fit Pi 5 dwc2
    safe_write(fdir / "c_sync", "adaptive\n", optional=True)
    # Disable UAC2 hardware feature-unit volume/mute descriptors to avoid Windows Code 10 (0xC0440026)
    safe_write(fdir / "c_volume_present", "0\n", optional=True)
    safe_write(fdir / "c_mute_present", "0\n", optional=True)
    safe_write(fdir / "p_volume_present", "0\n", optional=True)
    safe_write(fdir / "p_mute_present", "0\n", optional=True)
    # Label playback function cleanly (do NOT merge mic name into playback label)
    play_label = (info["c_names"][0] if info["c_names"] else (info["p_names"][0] if info["p_names"] else f"PiDSP {fn}"))[:60]
    mic_label = (info["p_names"][0] if info["p_names"] else f"PiDSP Mic {fn}")[:60]
    safe_write(fdir / "function_name", f"{play_label}\n", optional=True)
    safe_write(fdir / "c_it_name", f"{play_label}\n", optional=True)
    safe_write(fdir / "c_ot_name", f"{play_label}\n", optional=True)
    safe_write(fdir / "p_it_name", f"{mic_label}\n", optional=True)
    safe_write(fdir / "p_ot_name", f"{mic_label}\n", optional=True)
    link = gadget / "configs" / "c.1" / fn
    if not link.exists():
        os.symlink(str(fdir), str(link))
    print(f"[Tier {tier}] Configured {fn}: c_chmask={c_mask} ({play_label}), p_chmask={p_mask} ({mic_label}), rate={info['rate']} Hz, ssize={ssize}, c_sync=adaptive")
PYEOF
}

bring_up_usb0() {
  for _ in 1 2 3 4 5; do
    if ip link show usb0 >/dev/null 2>&1; then
      break
    fi
    sleep 0.4
  done
  if ip link show usb0 >/dev/null 2>&1; then
    ip addr replace 10.55.0.1/24 dev usb0 || true
    ip link set usb0 up || true
    echo "usb0 is UP at 10.55.0.1/24"
    if command -v systemctl >/dev/null 2>&1 && systemctl is-enabled dnsmasq >/dev/null 2>&1; then
      systemctl restart dnsmasq || true
    fi
  else
    echo "NOTE: usb0 interface not visible yet (it appears once the host connects)." >&2
  fi
}

setup_pc() {
  local bound="false"
  local tier
  for tier in 1 1b 2 3; do
    echo "Attempting PiDSP PC USB gadget Tier ${tier}..."
    cleanup_gadget
    setup_base
    attach_ncm
    build_uac2_tier "${tier}"
    local rc=0
    try_bind_udc || rc=$?
    if [[ "${rc}" -eq 0 ]]; then
      echo "SUCCESS: Bound PiDSP PC gadget using Tier ${tier}."
      bound="true"
      break
    elif [[ "${rc}" -eq 2 ]]; then
      exit 0
    fi
    echo "Tier ${tier} rejected by dwc2 UDC; trying fallback tier..." >&2
  done

  if [[ "${bound}" != "true" ]]; then
    echo "ERROR: All USB gadget tiers failed to bind to UDC." >&2
    cleanup_gadget
    exit 1
  fi

  bring_up_usb0

  if [[ "${DO_SYNC}" == "true" ]] && [[ -x /usr/local/bin/pidsp-sync-services.py ]]; then
    /opt/pidsp/venv/bin/python /usr/local/bin/pidsp-sync-services.py --restart || true
  fi
}

setup_ps5() {
  cleanup_gadget
  setup_base

  # PS5-compatible UAC1 stereo playback + mic (16-bit, 48 kHz)
  local fdir="${GADGET}/functions/uac1.0"
  mkdir -p "${fdir}"
  echo 3 > "${fdir}/p_chmask"
  echo 3 > "${fdir}/c_chmask"
  echo 48000 > "${fdir}/p_srate"
  echo 48000 > "${fdir}/c_srate"
  echo 2 > "${fdir}/p_ssize"
  echo 2 > "${fdir}/c_ssize"
  ln -sf "${fdir}" "${GADGET}/configs/c.1/uac1.0"

  try_bind_udc || exit $?

  if [[ "${DO_SYNC}" == "true" ]] && [[ -x /usr/local/bin/pidsp-sync-services.py ]]; then
    /opt/pidsp/venv/bin/python /usr/local/bin/pidsp-sync-services.py --restart || true
  fi
}

require_root
case "${MODE}" in
  pc)
    setup_pc
    ;;
  ps5)
    setup_ps5
    ;;
  stop)
    cleanup_gadget
    echo "Stopped PiDSP USB gadget."
    ;;
  *)
    echo "Usage: $0 [pc|ps5|stop] [--no-sync]" >&2
    exit 1
    ;;
esac
