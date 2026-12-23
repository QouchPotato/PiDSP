"""Audio hardware discovery, virtual USB cable mapping, and endpoint budgeting."""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any, Dict, List, Tuple

from .config import PI_USB_MAX_IN_EP, PI_USB_MAX_OUT_EP, SUPPORTED_SAMPLE_RATES
from .models import AudioDevice, VirtualCable

_ALSA_CARD_RE = re.compile(
    r"card\s+(\d+):\s+([^\s]+)\s+\[([^\]]+)\],\s+device\s+(\d+):\s+([^\[]+)\[([^\]]+)\]"
)


def _simulated_hardware_devices() -> List[AudioDevice]:
    return [
        AudioDevice(
            id="hw:usb_mic_in",
            name="USB Audio Interface — Mic / Line In",
            kind="hardware",
            direction="input",
            alsa_id="hw:USBMicIn,0",
            channels=2,
            sample_rates=[44100, 48000, 96000],
            available=True,
            detail="Simulated dev input (USB audio interface)",
        ),
        AudioDevice(
            id="hw:usb_aux_in",
            name="USB Auxiliary Capture Input",
            kind="hardware",
            direction="input",
            alsa_id="hw:USBAuxIn,0",
            channels=2,
            sample_rates=[48000],
            available=True,
            detail="Simulated auxiliary capture device",
        ),
        AudioDevice(
            id="hw:usb_dac_out",
            name="USB Audio DAC — Main Output",
            kind="hardware",
            direction="output",
            alsa_id="hw:USBDAC,0",
            channels=2,
            sample_rates=[44100, 48000, 96000],
            available=True,
            detail="Simulated dev output (shared directly by PipeWire)",
        ),
        AudioDevice(
            id="hw:usb_monitor_out",
            name="USB Audio Interface — Monitor Out",
            kind="hardware",
            direction="output",
            alsa_id="hw:USBMonitor,0",
            channels=2,
            sample_rates=[44100, 48000, 96000],
            available=True,
            detail="Simulated dev output (monitor/headphone out)",
        ),
    ]


def _parse_alsa_list(cmd: List[str], direction: str) -> List[AudioDevice]:
    devices: List[AudioDevice] = []
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return devices

    if proc.returncode != 0 or not proc.stdout:
        return devices

    for line in proc.stdout.splitlines():
        match = _ALSA_CARD_RE.search(line)
        if not match:
            continue
        _card_num, card_id, card_name, dev_num, _dev_desc, dev_name = match.groups()
        # Skip Linux USB gadget virtual cards; those are managed via VirtualCable entries.
        combined = f"{card_id} {card_name} {dev_name}".lower()
        if "uac2gadget" in combined or "uac2_gadget" in combined or "pidsp_uac" in combined:
            continue

        suffix = "in" if direction == "input" else "out"
        dev_id = f"hw:{card_id}_{dev_num}_{suffix}"
        clean_name = f"{card_name.strip()} — {dev_name.strip()}"
        devices.append(
            AudioDevice(
                id=dev_id,
                name=clean_name,
                kind="hardware",
                direction="input" if direction == "input" else "output",
                alsa_id=f"hw:{card_id},{dev_num}",
                channels=2,
                sample_rates=list(SUPPORTED_SAMPLE_RATES),
                available=True,
                detail=f"ALSA card {card_id}, device {dev_num}",
            )
        )
    return devices


def discover_hardware_devices() -> Tuple[List[AudioDevice], bool]:
    """Return discovered physical audio devices and whether simulated fallback is active."""
    if os.name == "nt":
        return _simulated_hardware_devices(), True

    inputs = _parse_alsa_list(["arecord", "-l"], "input")
    outputs = _parse_alsa_list(["aplay", "-l"], "output")
    found = inputs + outputs

    if not found:
        return _simulated_hardware_devices(), True

    return found, False


def virtual_cable_to_device(cable: VirtualCable) -> AudioDevice:
    if cable.direction == "from_host":
        return AudioDevice(
            id=f"virtual:{cable.id}",
            name=f"USB Cable: {cable.name} (Windows → Pi)",
            kind="virtual_usb",
            direction="input",
            alsa_id=f"pipewire:pidsp.{cable.id}",
            channels=cable.channels,
            sample_rates=[cable.sample_rate],
            available=cable.enabled,
            detail=f"{cable.uac_function} · ch {cable.channel_offset}–{cable.channel_offset + cable.channels - 1}",
        )
    return AudioDevice(
        id=f"virtual:{cable.id}",
        name=f"USB Cable: {cable.name} (Pi → Windows)",
        kind="virtual_usb",
        direction="output",
        alsa_id=f"pipewire:pidsp.{cable.id}",
        channels=cable.channels,
        sample_rates=[cable.sample_rate],
        available=cable.enabled,
        detail=f"{cable.uac_function} · ch {cable.channel_offset}–{cable.channel_offset + cable.channels - 1}",
    )


def build_device_catalog(virtual_cables: List[VirtualCable]) -> Dict[str, Any]:
    """Combine enabled virtual USB cables with discovered hardware audio devices."""
    hw_devices, simulated = discover_hardware_devices()
    virtual_devices = [virtual_cable_to_device(c) for c in virtual_cables if c.enabled]

    inputs = [d for d in virtual_devices if d.direction == "input"] + [
        d for d in hw_devices if d.direction == "input"
    ]
    outputs = [d for d in hw_devices if d.direction == "output"] + [
        d for d in virtual_devices if d.direction == "output"
    ]

    return {
        "inputs": [d.model_dump() for d in inputs],
        "outputs": [d.model_dump() for d in outputs],
        "simulated": simulated,
    }


def build_devices_index(virtual_cables: List[VirtualCable]) -> Dict[str, AudioDevice]:
    hw_devices, _ = discover_hardware_devices()
    index: Dict[str, AudioDevice] = {d.id: d for d in hw_devices}
    for cable in virtual_cables:
        dev = virtual_cable_to_device(cable)
        index[dev.id] = dev
    return index


def calculate_usb_endpoint_budget(
    virtual_cables: List[VirtualCable], usb_mode: str
) -> Dict[str, Any]:
    """Estimate Raspberry Pi dwc2 USB OTG endpoint usage for configured virtual cables."""
    grouped: Dict[str, Dict[str, bool]] = {}
    for cable in virtual_cables:
        if not cable.enabled:
            continue
        fn = cable.uac_function.strip() or "uac2.0"
        slot = grouped.setdefault(fn, {"from_host": False, "to_host": False})
        slot[cable.direction] = True

    in_ep = 0
    out_ep = 0
    # In PC mode (UAC2 + NCM Ethernet), NCM control/data uses 2 IN + 1 OUT endpoints.
    ncm_in = 2 if usb_mode == "pc" else 0
    ncm_out = 1 if usb_mode == "pc" else 0
    in_ep += ncm_in
    out_ep += ncm_out

    for slot in grouped.values():
        if slot["from_host"]:
            out_ep += 1  # Isochronous OUT stream (host -> Pi, adaptive sync = no feedback IN EP)
        if slot["to_host"]:
            in_ep += 1  # Isochronous IN stream (Pi -> host)

    over_budget = in_ep > PI_USB_MAX_IN_EP or out_ep > PI_USB_MAX_OUT_EP
    uac_count = len(grouped)

    if usb_mode == "ps5":
        hint = "PS5 mode uses UAC1; keep endpoints minimal (typically 1 playback + 1 mic)."
    elif over_budget:
        hint = (
            "Over dwc2 OTG endpoint budget. Pack multiple stereo virtual cables into one "
            "multi-channel function (e.g., set both to uac2.0 with channel offsets 0 and 2) "
            "and split them in PipeWire."
        )
    elif in_ep >= PI_USB_MAX_IN_EP - 1 or out_ep >= PI_USB_MAX_OUT_EP - 1:
        hint = (
            "Near Pi dwc2 endpoint limit. To add more cables, share a uac2.x function with "
            "non-overlapping channel offsets (up to 8ch per function)."
        )
    else:
        hint = (
            "Within Pi dwc2 endpoint budget. Tip: grouping stereo streams on one multi-channel "
            "uac2.x slot saves USB endpoints."
        )

    return {
        "usb_mode": usb_mode,
        "uac_functions": uac_count,
        "ncm_endpoints": {"in": ncm_in, "out": ncm_out},
        "in_endpoints": in_ep,
        "out_endpoints": out_ep,
        "max_in_endpoints": PI_USB_MAX_IN_EP,
        "max_out_endpoints": PI_USB_MAX_OUT_EP,
        "over_budget": over_budget,
        "hint": hint,
    }
