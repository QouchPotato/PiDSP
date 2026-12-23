"""Cross-platform paths, constants, and preset metadata for PiDSP."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Any

REPO_ROOT = Path(__file__).resolve().parent.parent


def _resolve_data_dir() -> Path:
    env_dir = os.environ.get("PIDSP_DATA_DIR")
    if env_dir:
        return Path(env_dir)

    if os.name == "nt":
        return REPO_ROOT / "data"

    system_dir = Path("/var/lib/pidsp")
    try:
        system_dir.mkdir(parents=True, exist_ok=True)
        probe = system_dir / ".write_probe"
        probe.touch()
        probe.unlink(missing_ok=True)
        return system_dir
    except OSError:
        return REPO_ROOT / "data"


DATA_DIR = _resolve_data_dir()
STATE_FILE = DATA_DIR / "webui_state.json"
HRIR_DIR = DATA_DIR / "hrir"
PLUGINS_DIR = DATA_DIR / "plugins"
SAMPLES_DIR = DATA_DIR / "samples"
PROFILES_DIR = DATA_DIR / "profiles"
MIC_PROFILE_FILE = PROFILES_DIR / "mic_broadcast_default.json"
STATIC_DIR = REPO_ROOT / "static"

USB_MODE_SCRIPT = Path(
    os.environ.get("PIDSP_USB_MODE_SCRIPT", "/usr/local/bin/pidsp-usb-mode.sh")
)
SYNC_SERVICES_SCRIPT = Path(
    os.environ.get("PIDSP_SYNC_SCRIPT", "/usr/local/bin/pidsp-sync-services.py")
)
CDSP_HOST = os.environ.get("CDSP_HOST", "127.0.0.1")
CDSP_BASE_PORT = int(os.environ.get("CDSP_PORT", "1234"))

# Practical Raspberry Pi dwc2 OTG controller endpoint budget guidance.
# Exact hardware limits vary by Pi model and gadget composition (e.g., NCM).
PI_USB_MAX_IN_EP = 8
PI_USB_MAX_OUT_EP = 8

SUPPORTED_SAMPLE_RATES = [44100, 48000, 96000]
SUPPORTED_CHUNKSIZES = [128, 256, 512, 1024]

PEQ_FILTER_TYPES = (
    "Peaking",
    "Lowshelf",
    "Highshelf",
    "Highpass",
    "Lowpass",
    "Bandpass",
    "Notch",
)

GAINLESS_FILTER_TYPES = {"Highpass", "Lowpass", "Bandpass", "Notch"}

PRESETS: Dict[str, Dict[str, Any]] = {
    "neutral": {
        "id": "neutral",
        "title": "Neutral Reference",
        "desc": "Clean baseline with dynamic loudness & your EQ.",
        "filters": [],
    },
    "late_night_loudness": {
        "id": "late_night_loudness",
        "title": "Late-Night Cozy",
        "desc": "Extra sub-bass lift for quiet nighttime sessions.",
        "filters": [
            {"key": "ui_ln_sub", "type": "Peaking", "freq": 65.0, "q": 1.1, "gain": 2.0},
        ],
    },
    "scout_fps": {
        "id": "scout_fps",
        "title": "Scout FPS Mode",
        "desc": "Trims boominess and highlights footsteps & cues.",
        "filters": [
            {"key": "ui_scout_sub", "type": "Lowshelf", "freq": 110.0, "q": 0.8, "gain": -3.5},
            {"key": "ui_scout_steps", "type": "Peaking", "freq": 2800.0, "q": 1.6, "gain": 3.5},
            {"key": "ui_scout_air", "type": "Peaking", "freq": 6200.0, "q": 2.0, "gain": 2.0},
        ],
    },
    "warm_crossfeed": {
        "id": "warm_crossfeed",
        "title": "Warm Crossfeed",
        "desc": "Reduces headphone fatigue with gentler highs & warmth.",
        "filters": [
            {"key": "ui_cf_warm", "type": "Peaking", "freq": 180.0, "q": 1.0, "gain": 1.5},
            {"key": "ui_cf_tame", "type": "Peaking", "freq": 4500.0, "q": 2.2, "gain": -1.8},
        ],
    },
}

PREFERENCE_PROFILES: Dict[str, Dict[str, Any]] = {
    "balanced": {
        "label": "Balanced Studio",
        "desc": "Even tonal balance across sub-bass, midrange, and treble.",
        "tilts": {"sub": 0.0, "warmth": 0.0, "presence": 0.0, "air": 0.0},
    },
    "warm_body": {
        "label": "Warm & Full-Bodied",
        "desc": "Extra low-end weight and chest warmth without harshness.",
        "tilts": {"sub": 2.5, "warmth": 2.0, "presence": -0.5, "air": -0.5},
    },
    "vocal_detail": {
        "label": "Crisp Vocals & Cues",
        "desc": "Lifts dialogue, instruments, and directional cues.",
        "tilts": {"sub": -1.0, "warmth": 0.0, "presence": 2.5, "air": 1.5},
    },
    "airy_open": {
        "label": "Airy & Spacious",
        "desc": "Opens up top-end shimmer and spatial detail.",
        "tilts": {"sub": 0.5, "warmth": -0.5, "presence": 1.0, "air": 3.0},
    },
}

CHAIN_COLORS = [
    "#4da3ff",
    "#a78bfa",
    "#22c55e",
    "#f59e0b",
    "#f472b6",
    "#38bdf8",
    "#fb7185",
    "#34d399",
]
