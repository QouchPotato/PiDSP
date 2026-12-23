"""CamillaDSP filter generation, 7.1 HeSuVi HRIR matrix, YAML export, and native WebSocket client.

Uses a zero-dependency pure-Python RFC 6455 WebSocket JSON client so live PEQ updates,
bypass toggles, HRIR switching, level meters, and latency telemetry work natively with
CamillaDSP 4.1.3 (and 2.x/3.x) without pycamilladsp version mismatches.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import CDSP_HOST, GAINLESS_FILTER_TYPES, HRIR_DIR, PREFERENCE_PROFILES, PRESETS
from .models import AudioDevice, DSPChain

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None

_CHAINS_ETC_DIR = Path("/etc/pidsp/chains")
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class _CamillaWS:
    """Minimal pure-stdlib RFC 6455 WebSocket JSON client for CamillaDSP."""

    def __init__(self, host: str, port: int, timeout: float = 1.2) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None

    def __enter__(self) -> "_CamillaWS":
        self.connect()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET / HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise ConnectionError("WebSocket handshake closed unexpectedly")
            buf += chunk
            if len(buf) > 16384:
                sock.close()
                raise ConnectionError("WebSocket handshake header too large")

        header_bytes = buf.split(b"\r\n\r\n", 1)[0]
        header_text = header_bytes.decode("latin-1", errors="ignore")
        if " 101 " not in header_text.splitlines()[0]:
            sock.close()
            raise ConnectionError(f"WebSocket upgrade rejected: {header_text.splitlines()[0]}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept.lower() not in header_text.lower():
            sock.close()
            raise ConnectionError("Invalid Sec-WebSocket-Accept header")

        self._sock = sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._send_frame(0x8, b"")
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        out = bytearray()
        while len(out) < n:
            chunk = self._sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("WebSocket connection closed")
            out.extend(chunk)
        return bytes(out)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        assert self._sock is not None
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_text(self) -> str:
        fragments: List[bytes] = []
        while True:
            b0, b1 = self._recv_exact(2)
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            is_masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if is_masked else b""
            data = self._recv_exact(length) if length > 0 else b""
            if is_masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))

            if opcode == 0x8:
                raise ConnectionError("Server closed WebSocket")
            if opcode == 0x9:  # Ping -> Pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:  # Pong
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def command(self, cmd: Any) -> Tuple[bool, Any]:
        payload = json.dumps(cmd).encode("utf-8")
        self._send_frame(0x1, payload)
        resp = json.loads(self._recv_text())
        if not isinstance(resp, dict) or not resp:
            return False, resp
        _key, body = next(iter(resp.items()))
        if isinstance(body, dict):
            ok = str(body.get("result", "")).lower() == "ok"
            if "value" in body:
                return ok, body["value"]
            return ok, body
        return True, body


def loudness_boost_db(volume_pct: float, enabled: bool) -> Tuple[float, float]:
    """ISO 226-inspired low/high shelf compensation at quiet listening levels."""
    if not enabled:
        return (0.0, 0.0)
    vol = max(0.0, min(100.0, volume_pct))
    if vol >= 80.0:
        return (0.0, 0.0)
    factor = ((80.0 - vol) / 80.0) ** 1.35
    return (round(10.0 * factor, 2), round(4.5 * factor, 2))


def build_chain_filters(chain: DSPChain, global_bypass: bool = False) -> Dict[str, Any]:
    """Build CamillaDSP filter definitions for one DSP chain (empty dict on bypass)."""
    if global_bypass or chain.bypass or not chain.enabled:
        return {}

    filters: Dict[str, Any] = {}

    # Preamp safety headroom
    preamp = float(chain.preamp_db)
    if abs(preamp) > 0.01:
        filters["ui_preamp"] = {
            "type": "Gain",
            "parameters": {"gain": preamp, "scale": "dB", "mute": False},
        }

    # Dynamic loudness shelves
    bass_dyn, treble_dyn = loudness_boost_db(chain.volume, chain.dynamic_loudness)
    if abs(bass_dyn) > 0.01:
        filters["ui_dyn_low"] = {
            "type": "Biquad",
            "parameters": {"type": "Lowshelf", "freq": 95.0, "q": 0.707, "gain": bass_dyn},
        }
    if abs(treble_dyn) > 0.01:
        filters["ui_dyn_high"] = {
            "type": "Biquad",
            "parameters": {"type": "Highshelf", "freq": 9500.0, "q": 0.707, "gain": treble_dyn},
        }

    # Quick sound preset biquads
    preset_meta = PRESETS.get(chain.preset, PRESETS["neutral"])
    for fspec in preset_meta.get("filters", []):
        filters[fspec["key"]] = {
            "type": "Biquad",
            "parameters": {
                "type": fspec["type"],
                "freq": float(fspec["freq"]),
                "q": float(fspec["q"]),
                "gain": float(fspec["gain"]),
            },
        }

    # SoundID-style preference tilt
    pref = PREFERENCE_PROFILES.get(chain.preference_id, PREFERENCE_PROFILES["balanced"])
    tilts = pref["tilts"]
    tilt_map = [
        ("ui_pref_sub", 60.0, "Lowshelf", float(tilts["sub"])),
        ("ui_pref_warm", 220.0, "Peaking", float(tilts["warmth"])),
        ("ui_pref_pres", 2600.0, "Peaking", float(tilts["presence"])),
        ("ui_pref_air", 10000.0, "Highshelf", float(tilts["air"])),
    ]
    for fname, freq, btype, gain in tilt_map:
        if abs(gain) > 0.01:
            filters[fname] = {
                "type": "Biquad",
                "parameters": {"type": btype, "freq": freq, "q": 0.9, "gain": gain},
            }

    # User PEQ bands
    for band in chain.peq_bands:
        if not band.enabled:
            continue
        if band.type in GAINLESS_FILTER_TYPES:
            filters[f"ui_peq_{band.id}"] = {
                "type": "Biquad",
                "parameters": {
                    "type": band.type,
                    "freq": float(band.freq),
                    "q": float(band.q),
                },
            }
            continue
        gain = float(band.gain)
        if abs(gain) < 0.01:
            continue
        filters[f"ui_peq_{band.id}"] = {
            "type": "Biquad",
            "parameters": {
                "type": band.type,
                "freq": float(band.freq),
                "q": float(band.q),
                "gain": gain,
            },
        }

    return filters


def _sanitize_pcm_suffix(alsa_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", alsa_name.lower()).strip("_")


def _device_block(
    device: AudioDevice | None,
    fallback_channels: int,
    fallback_name: str,
) -> Dict[str, Any]:
    alsa_name = device.alsa_id if device is not None else fallback_name
    channels = max(1, device.channels if device is not None else fallback_channels)

    if alsa_name.startswith("pipewire:pidsp."):
        pcm_alias = "pidsp_" + alsa_name.split("pipewire:pidsp.", 1)[1]
    elif alsa_name in ("hw:USBDAC,0", "hw:USBMonitor,0") or fallback_name in ("hw:usb_dac_out", "hw:usb_monitor_out"):
        pcm_alias = "pidsp_default_out"
    elif alsa_name in ("hw:USBMicIn,0", "hw:USBAuxIn,0") or fallback_name in ("hw:usb_mic_in", "hw:usb_aux_in"):
        pcm_alias = "pidsp_default_in"
    elif alsa_name.startswith("hw:"):
        pcm_alias = f"pidsp_hw_{_sanitize_pcm_suffix(alsa_name[3:])}"
    else:
        pcm_alias = alsa_name

    return {
        "type": "Alsa",
        "channels": channels,
        "device": pcm_alias,
    }


def _wav_channel_count(path: Path) -> int:
    if not path.exists() or path.suffix.lower() != ".wav":
        return 0
    try:
        with wave.open(str(path), "rb") as wf:
            return int(wf.getnchannels())
    except Exception:
        return 0


def generate_camilla_config(
    chain: DSPChain,
    devices_by_id: Dict[str, AudioDevice],
    global_bypass: bool = False,
    global_safe_mode: bool = False,
    use_fx_sink: bool = False,
) -> Dict[str, Any]:
    """Generate a full CamillaDSP 4.x config dict with true 7.1 HeSuVi HRIR matrix support."""
    in_dev = devices_by_id.get(chain.input_device_id)
    out_dev = devices_by_id.get(chain.output_device_id)

    in_ch_count = max(
        [len(chain.input_channels), (max(chain.input_channels) + 1 if chain.input_channels else 2)]
    )
    out_ch_count = max(
        [len(chain.output_channels), (max(chain.output_channels) + 1 if chain.output_channels else 2)]
    )
    if in_dev is not None:
        in_ch_count = max(in_ch_count, in_dev.channels)
    if out_dev is not None:
        out_ch_count = max(out_ch_count, out_dev.channels)

    in_channels = chain.input_channels or [0, 1]
    out_channels = chain.output_channels or [0, 1]

    is_bypassed = global_bypass or chain.bypass or not chain.enabled
    hrir_path = (HRIR_DIR / chain.hrir_file) if (not is_bypassed and chain.hrir_file) else None
    hrir_channels = _wav_channel_count(hrir_path) if hrir_path is not None else 0

    mixers: Dict[str, Any] = {}
    filters: Dict[str, Any] = {}
    processors: Dict[str, Any] = {}
    pipeline: List[Dict[str, Any]] = []

    if hrir_path is not None and hrir_channels == 14:
        # Exact HeSuVi 14-channel order:
        # 0:FL-L, 1:FL-R, 2:SL-L, 3:SL-R, 4:RL-L, 5:RL-R, 6:FC-L,
        # 7:FR-R, 8:FR-L, 9:SR-R, 10:SR-L, 11:RR-R, 12:RR-L, 13:FC-R
        if in_ch_count >= 6:
            # 7.1 (or 5.1) Surround -> 14ch HeSuVi -> 2ch Binaural
            fl, fr, fc, lfe, rl, rr, sl, sr = 0, 1, 2, 3, 4, 5, 6 if in_ch_count >= 8 else 4, 7 if in_ch_count >= 8 else 5
            lfe_gain = -2.0 if (chain.clip_protection and not is_bypassed) else -3.0
            fanout_map = [
                {"dest": 0, "sources": [{"channel": fl, "gain": 0.0, "inverted": False}]},
                {"dest": 1, "sources": [{"channel": fl, "gain": 0.0, "inverted": False}]},
                {"dest": 2, "sources": [{"channel": sl, "gain": 0.0, "inverted": False}]},
                {"dest": 3, "sources": [{"channel": sl, "gain": 0.0, "inverted": False}]},
                {"dest": 4, "sources": [{"channel": rl, "gain": 0.0, "inverted": False}]},
                {"dest": 5, "sources": [{"channel": rl, "gain": 0.0, "inverted": False}]},
                {"dest": 6, "sources": [{"channel": fc, "gain": 0.0, "inverted": False}, {"channel": lfe, "gain": lfe_gain, "inverted": False}]},
                {"dest": 7, "sources": [{"channel": fr, "gain": 0.0, "inverted": False}]},
                {"dest": 8, "sources": [{"channel": fr, "gain": 0.0, "inverted": False}]},
                {"dest": 9, "sources": [{"channel": sr, "gain": 0.0, "inverted": False}]},
                {"dest": 10, "sources": [{"channel": sr, "gain": 0.0, "inverted": False}]},
                {"dest": 11, "sources": [{"channel": rr, "gain": 0.0, "inverted": False}]},
                {"dest": 12, "sources": [{"channel": rr, "gain": 0.0, "inverted": False}]},
                {"dest": 13, "sources": [{"channel": fc, "gain": 0.0, "inverted": False}, {"channel": lfe, "gain": lfe_gain, "inverted": False}]},
            ]
            mixers["hrir_fanout"] = {"channels": {"in": in_ch_count, "out": 14}, "mapping": fanout_map}
            pipeline.append({"type": "Mixer", "name": "hrir_fanout"})
            for ch in range(14):
                fname = f"ui_hrir_{ch}"
                filters[fname] = {
                    "type": "Conv",
                    "parameters": {"type": "Wav", "filename": str(hrir_path), "channel": ch},
                }
                pipeline.append({"type": "Filter", "channels": [ch], "names": [fname]})
            mixers["hrir_binaural_sum"] = {
                "channels": {"in": 14, "out": out_ch_count},
                "mapping": [
                    {"dest": 0, "sources": [{"channel": c, "gain": -8.0, "inverted": False} for c in (0, 2, 4, 6, 8, 10, 12)]},
                    {"dest": 1, "sources": [{"channel": c, "gain": -8.0, "inverted": False} for c in (1, 3, 5, 7, 9, 11, 13)]},
                ],
            }
            pipeline.append({"type": "Mixer", "name": "hrir_binaural_sum"})
        else:
            # Stereo input -> front virtual speakers (FL=tracks 0/1, FR=tracks 8/7) -> 2ch Binaural
            mixers["hrir_fanout"] = {
                "channels": {"in": in_ch_count, "out": 4},
                "mapping": [
                    {"dest": 0, "sources": [{"channel": 0, "gain": 0.0, "inverted": False}]},
                    {"dest": 1, "sources": [{"channel": 0, "gain": 0.0, "inverted": False}]},
                    {"dest": 2, "sources": [{"channel": 1 if in_ch_count > 1 else 0, "gain": 0.0, "inverted": False}]},
                    {"dest": 3, "sources": [{"channel": 1 if in_ch_count > 1 else 0, "gain": 0.0, "inverted": False}]},
                ],
            }
            pipeline.append({"type": "Mixer", "name": "hrir_fanout"})
            for pipe_ch, hrir_ch in ((0, 0), (1, 1), (2, 8), (3, 7)):
                fname = f"ui_hrir_{pipe_ch}"
                filters[fname] = {
                    "type": "Conv",
                    "parameters": {"type": "Wav", "filename": str(hrir_path), "channel": hrir_ch},
                }
                pipeline.append({"type": "Filter", "channels": [pipe_ch], "names": [fname]})
            mixers["hrir_binaural_sum"] = {
                "channels": {"in": 4, "out": out_ch_count},
                "mapping": [
                    {"dest": 0, "sources": [{"channel": 0, "gain": -3.0, "inverted": False}, {"channel": 2, "gain": -3.0, "inverted": False}]},
                    {"dest": 1, "sources": [{"channel": 1, "gain": -3.0, "inverted": False}, {"channel": 3, "gain": -3.0, "inverted": False}]},
                ],
            }
            pipeline.append({"type": "Mixer", "name": "hrir_binaural_sum"})
        post_channels = [0, 1] if out_ch_count >= 2 else [0]
    else:
        # Standard direct routing mixer
        mapping: List[Dict[str, Any]] = []
        for idx, dest_ch in enumerate(out_channels):
            src_ch = in_channels[idx] if idx < len(in_channels) else in_channels[-1]
            mapping.append(
                {
                    "dest": dest_ch,
                    "sources": [{"channel": src_ch, "gain": 0.0, "inverted": False}],
                }
            )
        mixers["chain_router"] = {
            "channels": {"in": in_ch_count, "out": out_ch_count},
            "mapping": mapping,
        }
        pipeline.append({"type": "Mixer", "name": "chain_router"})

        if hrir_path is not None:
            for ch in out_channels:
                conv_name = f"ui_hrir_{ch}"
                filters[conv_name] = {
                    "type": "Conv",
                    "parameters": {
                        "type": "Wav",
                        "filename": str(hrir_path),
                        "channel": ch % max(1, hrir_channels or 2),
                    },
                }
                pipeline.append({"type": "Filter", "channels": [ch], "names": [conv_name]})
        post_channels = out_channels

    # Per-channel EQ, loudness, presets, preference tilt, and preamp filters
    ui_filters = build_chain_filters(chain, global_bypass=global_bypass)
    for base_name, fdef in ui_filters.items():
        for ch in post_channels:
            fname = f"{base_name}_{ch}"
            filters[fname] = fdef
            pipeline.append({"type": "Filter", "channels": [ch], "names": [fname]})

    # Parallel zero-latency upward compressor (lifts quiet game audio without squashing loud peaks)
    if not is_bypassed and chain.upward_compressor:
        n = out_ch_count
        wet_chs = [n + i for i in range(n)]
        split_map: List[Dict[str, Any]] = []
        sum_map: List[Dict[str, Any]] = []
        for i in range(n):
            split_map.append({"dest": i, "sources": [{"channel": i, "gain": 0.0, "inverted": False}]})
            split_map.append({"dest": n + i, "sources": [{"channel": i, "gain": 0.0, "inverted": False}]})
            sum_map.append(
                {
                    "dest": i,
                    "sources": [
                        {"channel": i, "gain": 0.0, "inverted": False},
                        {"channel": n + i, "gain": -6.0, "inverted": False},
                    ],
                }
            )
        mixers["ui_upcomp_split"] = {"channels": {"in": n, "out": n * 2}, "mapping": split_map}
        mixers["ui_upcomp_sum"] = {"channels": {"in": n * 2, "out": n}, "mapping": sum_map}
        processors["ui_upcomp_gate"] = {
            "type": "NoiseGate",
            "parameters": {
                "channels": n * 2,
                "monitor_channels": wet_chs,
                "process_channels": wet_chs,
                "attack": 0.005,
                "release": 0.15,
                "threshold": -64.0,
                "attenuation": 24.0,
            },
        }
        processors["ui_upcomp_wet"] = {
            "type": "Compressor",
            "parameters": {
                "channels": n * 2,
                "monitor_channels": wet_chs,
                "process_channels": wet_chs,
                "attack": 0.010,
                "release": 0.18,
                "threshold": -36.0,
                "factor": 5.0,
                "makeup_gain": 14.0,
                "clip_limit": -1.0,
                "soft_clip": True,
            },
        }
        pipeline.append({"type": "Mixer", "name": "ui_upcomp_split"})
        pipeline.append({"type": "Processor", "name": "ui_upcomp_gate"})
        pipeline.append({"type": "Processor", "name": "ui_upcomp_wet"})
        pipeline.append({"type": "Mixer", "name": "ui_upcomp_sum"})

    # Bass-preserving clip protection: subsonic guard + slow-attack linked compressor + soft-clip limiter
    if not is_bypassed and chain.clip_protection:
        clip_limit = max(-12.0, min(0.0, float(chain.clip_limit_db)))
        comp_thresh = max(-18.0, round(clip_limit - 4.5, 2))
        for ch in post_channels:
            sub_name = f"ui_clip_subsonic_{ch}"
            filters[sub_name] = {
                "type": "Biquad",
                "parameters": {"type": "Highpass", "freq": 22.0, "q": 0.707},
            }
            pipeline.append({"type": "Filter", "channels": [ch], "names": [sub_name]})

        processors["ui_clip_comp"] = {
            "type": "Compressor",
            "parameters": {
                "channels": out_ch_count,
                "monitor_channels": list(post_channels),
                "process_channels": list(post_channels),
                "attack": 0.012,
                "release": 0.09,
                "threshold": comp_thresh,
                "factor": 2.5,
                "makeup_gain": 1.0,
                "clip_limit": clip_limit,
                "soft_clip": True,
            },
        }
        pipeline.append({"type": "Processor", "name": "ui_clip_comp"})

        for ch in post_channels:
            lim_name = f"ui_clip_limiter_{ch}"
            filters[lim_name] = {
                "type": "Limiter",
                "parameters": {"soft_clip": True, "clip_limit": clip_limit},
            }
            pipeline.append({"type": "Filter", "channels": [ch], "names": [lim_name]})

    effective_sr = (
        min(int(chain.sample_rate or 48000), 48000)
        if global_safe_mode
        else int(chain.sample_rate or 48000)
    )
    effective_chunksize = (
        max(int(chain.chunksize or 512), 1024)
        if global_safe_mode
        else int(chain.chunksize or 512)
    )
    playback_block = (
        {"type": "Alsa", "channels": out_ch_count, "device": f"pidsp_fx_{chain.id}"}
        if (use_fx_sink and not is_bypassed)
        else _device_block(out_dev, out_ch_count, chain.output_device_id)
    )
    devices_block: Dict[str, Any] = {
        "samplerate": effective_sr,
        "chunksize": effective_chunksize,
        "enable_rate_adjust": bool(global_safe_mode),
        "capture": _device_block(in_dev, in_ch_count, chain.input_device_id),
        "playback": playback_block,
    }
    if global_safe_mode:
        devices_block["queuelimit"] = 4
        devices_block["target_level"] = effective_chunksize * 2
        devices_block["adjust_period"] = 3
        devices_block["resampler"] = {
            "type": "AsyncPoly",
            "interpolation": "Cubic",
        }

    cfg: Dict[str, Any] = {
        "title": f"PiDSP — {chain.name}",
        "devices": devices_block,
        "mixers": mixers,
        "filters": filters,
    }
    if processors:
        cfg["processors"] = processors
    cfg["pipeline"] = pipeline
    return cfg


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    s = str(value)
    if s == "" or any(ch in s for ch in ":{}[],&*#?|-<>=!%@`\"\n\r") or s.strip() != s:
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


def _fallback_yaml(data: Any, indent: int = 0) -> List[str]:
    pad = "  " * indent
    lines: List[str] = []
    if isinstance(data, dict):
        if not data:
            return [f"{pad}{{}}"]
        for k, v in data.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{k}:")
                lines.extend(_fallback_yaml(v, indent + 1))
            elif isinstance(v, dict):
                lines.append(f"{pad}{k}: {{}}")
            elif isinstance(v, list):
                lines.append(f"{pad}{k}: []")
            else:
                lines.append(f"{pad}{k}: {_yaml_scalar(v)}")
    elif isinstance(data, list):
        if not data:
            return [f"{pad}[]"]
        for item in data:
            if isinstance(item, dict) and item:
                sub = _fallback_yaml(item, indent + 1)
                first = sub[0].lstrip()
                lines.append(f"{pad}- {first}")
                lines.extend(sub[1:])
            elif isinstance(item, list) and item:
                lines.append(f"{pad}-")
                lines.extend(_fallback_yaml(item, indent + 1))
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
    else:
        lines.append(f"{pad}{_yaml_scalar(data)}")
    return lines


def dump_yaml(data: Any) -> str:
    """Serialize a dict to YAML using PyYAML when installed, or a clean built-in fallback."""
    if yaml is not None:
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    return "\n".join(_fallback_yaml(data)) + "\n"


def _persist_chain_yaml(chain_id: str, cfg: Dict[str, Any]) -> None:
    try:
        if _CHAINS_ETC_DIR.is_dir():
            (_CHAINS_ETC_DIR / f"{chain_id}.yml").write_text(dump_yaml(cfg), encoding="utf-8")
    except OSError:
        pass


def sync_chain_to_camilladsp(
    chain: DSPChain,
    devices_by_id: Dict[str, AudioDevice],
    global_bypass: bool = False,
    global_safe_mode: bool = False,
    use_fx_sink: bool = False,
) -> Dict[str, Any]:
    """Push full updated chain config (PEQ, bypass, HRIR matrix) via native WebSocket."""
    is_bypassed = global_bypass or chain.bypass or not chain.enabled
    ui_filters = build_chain_filters(chain, global_bypass=global_bypass)
    full_cfg = generate_camilla_config(
        chain,
        devices_by_id,
        global_bypass=global_bypass,
        global_safe_mode=global_safe_mode,
        use_fx_sink=use_fx_sink,
    )
    _persist_chain_yaml(chain.id, full_cfg)

    try:
        with _CamillaWS(CDSP_HOST, chain.camilladsp_port, timeout=1.2) as ws:
            ok_ver, ver = ws.command("GetVersion")
            ok_set, res = ws.command({"SetConfigJson": json.dumps(full_cfg)})
            if not ok_set:
                return {
                    "connected": False,
                    "port": chain.camilladsp_port,
                    "active_filters": len(ui_filters),
                    "bypass": is_bypassed,
                    "reason": f"SetConfigJson rejected: {res}",
                }
            return {
                "connected": True,
                "version": str(ver) if ok_ver else "",
                "port": chain.camilladsp_port,
                "active_filters": len(ui_filters),
                "bypass": is_bypassed,
            }
    except Exception as exc:
        return {
            "connected": False,
            "port": chain.camilladsp_port,
            "active_filters": len(ui_filters),
            "bypass": is_bypassed,
            "reason": str(exc),
        }


def _safe_float_list(value: Any, fallback_len: int = 2) -> List[float]:
    if isinstance(value, (list, tuple)) and value:
        out: List[float] = []
        for item in value:
            try:
                v = float(item)
                out.append(round(max(-120.0, min(24.0, v)), 1))
            except (TypeError, ValueError):
                out.append(-100.0)
        return out
    return [-100.0] * fallback_len


def _channel_labels(count: int) -> List[str]:
    if count == 1:
        return ["M"]
    if count == 2:
        return ["L", "R"]
    if count == 6:
        return ["FL", "FR", "FC", "LFE", "RL", "RR"]
    if count == 8:
        return ["FL", "FR", "FC", "LFE", "RL", "RR", "SL", "SR"]
    return [f"CH{i + 1}" for i in range(max(1, count))]


def get_chain_telemetry(
    chain: DSPChain,
    global_bypass: bool = False,
    global_safe_mode: bool = False,
) -> Dict[str, Any]:
    """Poll live audio levels, clipping, DSP load, and latency via native WebSocket."""
    raw_sr = max(8000, int(chain.sample_rate or 48000))
    raw_cs = max(64, int(chain.chunksize or 512))
    sr = min(raw_sr, 48000) if global_safe_mode else raw_sr
    cs = max(raw_cs, 1024) if global_safe_mode else raw_cs
    chunk_ms = round((cs / sr) * 1000.0, 2)
    is_bypassed = global_bypass or chain.bypass or not chain.enabled
    in_ch = max(
        [len(chain.input_channels), (max(chain.input_channels) + 1 if chain.input_channels else 2)]
    )
    out_ch = max(
        [len(chain.output_channels), (max(chain.output_channels) + 1 if chain.output_channels else 2)]
    )

    offline_payload: Dict[str, Any] = {
        "connected": False,
        "port": chain.camilladsp_port,
        "state": "OFFLINE",
        "bypass": is_bypassed,
        "safe_mode": bool(global_safe_mode),
        "sample_rate": sr,
        "chunksize": cs,
        "capture_peak_db": [-100.0] * in_ch,
        "capture_rms_db": [-100.0] * in_ch,
        "playback_peak_db": [-100.0] * out_ch,
        "playback_rms_db": [-100.0] * out_ch,
        "input_labels": _channel_labels(in_ch),
        "output_labels": _channel_labels(out_ch),
        "clip_protection": bool(chain.clip_protection),
        "clip_limit_db": float(chain.clip_limit_db),
        "upward_compressor": bool(chain.upward_compressor),
        "clipped_samples": 0,
        "buffer_level": 0,
        "processing_load": 0.0,
        "rate_adjust": 1.0,
        "chunk_latency_ms": chunk_ms,
        "buffer_latency_ms": 0.0,
        "total_latency_ms": round(chunk_ms * 2.0, 2),
        "ws_rtt_ms": 0.0,
    }

    t0 = time.perf_counter()
    try:
        with _CamillaWS(CDSP_HOST, chain.camilladsp_port, timeout=0.45) as ws:
            ok_st, st = ws.command("GetState")
            state_str = str(st).upper() if ok_st and st is not None else "RUNNING"

            _, cap_peak = ws.command("GetCaptureSignalPeak")
            _, cap_rms = ws.command("GetCaptureSignalRms")
            _, pb_peak = ws.command("GetPlaybackSignalPeak")
            _, pb_rms = ws.command("GetPlaybackSignalRms")
            ok_buf, buf_lvl = ws.command("GetBufferLevel")
            ok_load, load = ws.command("GetProcessingLoad")
            ok_clip, clipped = ws.command("GetClippedSamples")
            ok_rate, rate_adj = ws.command("GetRateAdjust")

            cap_peaks = _safe_float_list(cap_peak, fallback_len=in_ch)
            cap_rmss = _safe_float_list(cap_rms, fallback_len=len(cap_peaks))
            pb_peaks = _safe_float_list(pb_peak, fallback_len=out_ch)
            pb_rmss = _safe_float_list(pb_rms, fallback_len=len(pb_peaks))

            ws_rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            buf_samples = max(0, int(buf_lvl or 0)) if ok_buf else 0
            buf_ms = round((buf_samples / sr) * 1000.0, 2) if buf_samples > 0 else 0.0
            total_ms = round(chunk_ms + (buf_ms if buf_ms > 0 else chunk_ms), 2)

            return {
                "connected": True,
                "port": chain.camilladsp_port,
                "state": state_str,
                "bypass": is_bypassed,
                "safe_mode": bool(global_safe_mode),
                "sample_rate": sr,
                "chunksize": cs,
                "capture_peak_db": cap_peaks,
                "capture_rms_db": cap_rmss,
                "playback_peak_db": pb_peaks,
                "playback_rms_db": pb_rmss,
                "input_labels": _channel_labels(len(cap_peaks)),
                "output_labels": _channel_labels(len(pb_peaks)),
                "clip_protection": bool(chain.clip_protection),
                "clip_limit_db": float(chain.clip_limit_db),
                "upward_compressor": bool(chain.upward_compressor),
                "clipped_samples": int(clipped or 0) if ok_clip else 0,
                "buffer_level": buf_samples,
                "processing_load": round(float(load or 0.0), 1) if ok_load else 0.0,
                "rate_adjust": round(float(rate_adj or 1.0), 5) if ok_rate else 1.0,
                "chunk_latency_ms": chunk_ms,
                "buffer_latency_ms": buf_ms,
                "total_latency_ms": total_ms,
                "ws_rtt_ms": ws_rtt_ms,
            }
    except Exception:
        return offline_payload
