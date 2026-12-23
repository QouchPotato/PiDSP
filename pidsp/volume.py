"""Hardware DAC global output volume control (PipeWire wpctl) & max-volume reference cue."""

from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import threading
import wave
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .config import DATA_DIR

CUE_WAV_PATH = DATA_DIR / "vol_cue.wav"
_CUE_LOCK = threading.Lock()
_ACTIVE_CUE_PROC: Optional[subprocess.Popen] = None


def _pw_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/pidsp-audio"
    return env


def ensure_volume_cue_wav() -> Path:
    """Generate a clean 48 kHz 16-bit stereo 90 ms warm dual-harmonic ping (-3 dBFS peak)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if CUE_WAV_PATH.exists() and CUE_WAV_PATH.stat().st_size > 1000:
        return CUE_WAV_PATH

    sr = 48000
    duration_s = 0.09
    n_frames = int(sr * duration_s)
    fade_in = int(sr * 0.004)
    peak_amp = 10.0 ** (-3.0 / 20.0)  # -3 dBFS reference peak

    raw = bytearray(n_frames * 4)  # stereo 16-bit
    off = 0
    for i in range(n_frames):
        t = i / sr
        env = min(1.0, i / max(1, fade_in)) * math.exp(-t * 36.0)
        # D5 fundamental + gentle D6 harmonic for clear, non-harsh loudness judgment
        sig = 0.78 * math.sin(2.0 * math.pi * 587.33 * t) + 0.22 * math.sin(2.0 * math.pi * 1174.66 * t)
        val = max(-1.0, min(1.0, sig * env * peak_amp))
        ival = int(round(val * 32767.0))
        struct.pack_into("<hh", raw, off, ival, ival)
        off += 4

    with wave.open(str(CUE_WAV_PATH), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(raw))

    return CUE_WAV_PATH


def _find_hw_sink() -> Tuple[str, str]:
    """Return (node_id_or_default, node_name) for the preferred physical output Audio/Sink."""
    if os.name == "nt":
        return ("@DEFAULT_AUDIO_SINK@", "")
    try:
        proc = subprocess.run(
            ["pw-dump"],
            env=_pw_env(),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return ("@DEFAULT_AUDIO_SINK@", "")
        objs = json.loads(proc.stdout)
    except Exception:
        return ("@DEFAULT_AUDIO_SINK@", "")

    candidates = []
    for obj in objs:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
            continue
        pr = obj.get("info", {}).get("props", {}) or {}
        if pr.get("media.class") != "Audio/Sink":
            continue
        name = str(pr.get("node.name") or "").strip()
        desc = str(pr.get("node.description") or "").strip()
        drv = str(pr.get("alsa.driver_name") or "").strip().lower()
        low = f"{name} {desc}".lower()
        if not name or name.startswith("pidsp_fx_") or drv == "libcomposite":
            continue
        if any(skip in low for skip in ("hdmi", "vc4hdmi", "dummy", "auto_null", "uac2gadget", "uac1gadget", "1000480000.usb")):
            continue
        score = 0 if ("usb" in low or "dac" in low or "headphone" in low) else 1
        candidates.append((score, str(obj["id"]), name))

    if candidates:
        candidates.sort(key=lambda item: (item[0], item[2]))
        return (candidates[0][1], candidates[0][2])
    return ("@DEFAULT_AUDIO_SINK@", "")


def get_hw_volume() -> Dict[str, Any]:
    """Read current physical hardware sink volume (0..100%) and mute status via wpctl."""
    if os.name == "nt":
        return {"live": False, "volume": None, "muted": None}

    sink_id, sink_name = _find_hw_sink()
    try:
        proc = subprocess.run(
            ["wpctl", "get-volume", sink_id],
            env=_pw_env(),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0:
            return {"live": False, "volume": None, "muted": None, "sink": sink_name}
        txt = (proc.stdout or "").strip()
        # Format: "Volume: 0.40" or "Volume: 0.40 [MUTED]"
        muted = "[MUTED]" in txt.upper()
        vol_pct: Optional[float] = None
        for tok in txt.split():
            try:
                v = float(tok)
                vol_pct = round(max(0.0, min(100.0, v * 100.0)), 1)
                break
            except ValueError:
                continue
        return {"live": True, "volume": vol_pct, "muted": muted, "sink": sink_name}
    except Exception:
        return {"live": False, "volume": None, "muted": None, "sink": sink_name}


def set_hw_volume(volume_pct: float, muted: Optional[bool] = None) -> Dict[str, Any]:
    """Set physical hardware sink volume (clamped 0..100%, never >100%) and optional mute."""
    clamped = max(0.0, min(100.0, float(volume_pct)))
    if os.name == "nt":
        return {"live": False, "volume": round(clamped, 1), "muted": bool(muted) if muted is not None else False}

    sink_id, sink_name = _find_hw_sink()
    level = f"{clamped / 100.0:.2f}"
    try:
        r_vol = subprocess.run(
            ["wpctl", "set-volume", "--limit", "1.0", sink_id, level],
            env=_pw_env(),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if muted is not None:
            subprocess.run(
                ["wpctl", "set-mute", sink_id, "1" if muted else "0"],
                env=_pw_env(),
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        ok = r_vol.returncode == 0
        return {
            "live": ok,
            "volume": round(clamped, 1),
            "muted": bool(muted) if muted is not None else None,
            "sink": sink_name,
        }
    except Exception as exc:
        return {"live": False, "volume": round(clamped, 1), "error": str(exc), "sink": sink_name}


def play_volume_cue() -> Dict[str, Any]:
    """Play the short max-volume reference ping directly to the physical output DAC."""
    global _ACTIVE_CUE_PROC
    if os.name == "nt":
        return {"played_on_host": False}

    cue_path = ensure_volume_cue_wav()
    _sink_id, sink_name = _find_hw_sink()
    cmd = ["pw-play"]
    if sink_name:
        cmd.extend(["--target", sink_name])
    cmd.extend(["--volume", "1.0", str(cue_path)])

    with _CUE_LOCK:
        if _ACTIVE_CUE_PROC is not None and _ACTIVE_CUE_PROC.poll() is None:
            try:
                _ACTIVE_CUE_PROC.terminate()
            except Exception:
                pass
        try:
            _ACTIVE_CUE_PROC = subprocess.Popen(
                cmd,
                env=_pw_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"played_on_host": True, "sink": sink_name}
        except Exception as exc:
            return {"played_on_host": False, "reason": str(exc)}
