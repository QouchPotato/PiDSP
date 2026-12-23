"""Preloaded studio DSP plugin modules (CamillaDSP YAML presets) seeded on first run.

Windows VST2 DLLs (such as third-party ReaPlugs builds) cannot run natively on Linux ARM64.
These built-in CamillaDSP modules provide immediate zero-dependency equivalents alongside
Debian's native ARM64 LV2/LADSPA studio suites (LSP, Calf, SWH, TAP, Zam) installed by setup-pi.sh.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BUILTIN_PLUGIN_MODULES: List[Dict[str, Any]] = [
    {
        "id": "builtin_vocal_clarity",
        "name": "Vocal Clarity & Presence",
        "plugin_type": "camilla",
        "filename": "vocal_clarity.yml",
        "detail": "HPF 80 Hz + chest dip -1.5 dB + presence +2.5 dB (EQ/Comp companion)",
        "yaml": (
            "# PiDSP Built-in Module: Vocal Clarity & Presence\n"
            "filters:\n"
            "  vocal_hpf:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Highpass\n"
            "      freq: 80.0\n"
            "      q: 0.707\n"
            "  vocal_demud:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Peaking\n"
            "      freq: 260.0\n"
            "      q: 1.4\n"
            "      gain: -1.5\n"
            "  vocal_pres:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Peaking\n"
            "      freq: 3200.0\n"
            "      q: 1.2\n"
            "      gain: 2.5\n"
        ),
    },
    {
        "id": "builtin_broadcast_air",
        "name": "Broadcast High-Pass & Air",
        "plugin_type": "camilla",
        "filename": "broadcast_air.yml",
        "detail": "Sub rumble cut 95 Hz + top-end shelf +2.0 dB @ 8.5 kHz",
        "yaml": (
            "# PiDSP Built-in Module: Broadcast High-Pass & Air\n"
            "filters:\n"
            "  bcast_hpf:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Highpass\n"
            "      freq: 95.0\n"
            "      q: 0.707\n"
            "  bcast_air:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Highshelf\n"
            "      freq: 8500.0\n"
            "      q: 0.707\n"
            "      gain: 2.0\n"
        ),
    },
    {
        "id": "builtin_sibilance_tamer",
        "name": "Sibilance & Harshness Tamer",
        "plugin_type": "camilla",
        "filename": "sibilance_tamer.yml",
        "detail": "Narrow cuts at 4.2 kHz (-1.8 dB) and 6.8 kHz (-2.6 dB)",
        "yaml": (
            "# PiDSP Built-in Module: Sibilance & Harshness Tamer\n"
            "filters:\n"
            "  sib_4k:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Peaking\n"
            "      freq: 4200.0\n"
            "      q: 3.0\n"
            "      gain: -1.8\n"
            "  sib_7k:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Peaking\n"
            "      freq: 6800.0\n"
            "      q: 3.5\n"
            "      gain: -2.6\n"
        ),
    },
    {
        "id": "builtin_cinema_polish",
        "name": "Warm Cinema Low-End Polish",
        "plugin_type": "camilla",
        "filename": "cinema_polish.yml",
        "detail": "Sub-bass lift +2.2 dB @ 60 Hz + gentle upper-mid smoothing",
        "yaml": (
            "# PiDSP Built-in Module: Warm Cinema Low-End Polish\n"
            "filters:\n"
            "  cin_sub:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Lowshelf\n"
            "      freq: 60.0\n"
            "      q: 0.707\n"
            "      gain: 2.2\n"
            "  cin_smooth:\n"
            "    type: Biquad\n"
            "    parameters:\n"
            "      type: Peaking\n"
            "      freq: 3800.0\n"
            "      q: 1.8\n"
            "      gain: -1.2\n"
        ),
    },
]


def ensure_builtin_plugins(plugins_dir: Path) -> List[str]:
    """Seed built-in CamillaDSP plugin modules into plugins/uploaded & registry.json."""
    upload_dir = plugins_dir / "uploaded"
    registry_file = plugins_dir / "registry.json"
    upload_dir.mkdir(parents=True, exist_ok=True)

    registry: List[Dict[str, Any]] = []
    if registry_file.exists():
        try:
            loaded = json.loads(registry_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                registry = loaded
        except Exception:
            registry = []

    existing_ids = {item.get("id") for item in registry}
    added: List[str] = []

    for mod in BUILTIN_PLUGIN_MODULES:
        target = upload_dir / mod["filename"]
        data = mod["yaml"].encode("utf-8")
        if not target.exists():
            target.write_bytes(data)
        if mod["id"] not in existing_ids:
            registry.append(
                {
                    "id": mod["id"],
                    "name": mod["name"],
                    "plugin_type": mod["plugin_type"],
                    "filename": mod["filename"],
                    "uri_or_file": str(target),
                    "source": "uploaded",
                    "detail": mod["detail"],
                    "size_bytes": len(data),
                    "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
            )
            added.append(mod["id"])

    if added or not registry_file.exists():
        registry_file.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    return added
