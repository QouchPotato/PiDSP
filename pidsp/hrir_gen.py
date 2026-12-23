"""Pure-Python physics-based binaural 7.1 theater HRIR generator (HeSuVi 14-channel WAV).

Synthesizes four binaural 7.1 impulse responses at 48,000 Hz, 24-bit PCM:
  - IMAX_Theater_7.1.wav  (22 x 26 x 15 m steep-rake hall, RT60 ~0.55 s)
  - Atmos_Theater_7.1.wav (16 x 20 x 9.5 m reference room + overhead height cues, RT60 ~0.42 s)
  - eSports_7.1.wav       (6.8 x 7.2 x 3.6 m dry control room, sharp 360° imaging, full-range flat)
  - Clean_Downmix_7.1.wav (uncolored zero-reverb 7.1 -> 2.0 downmix with ITD, head-shadow & all-pass phase)

Acoustic physics modeled per speaker & ear:
  1. Woodworth spherical-head ITD (a = 0.0875 m, c = 343 m/s) with fractional delay.
  2. Brown & Duda frequency-dependent head-shadow ILD (highshelf attenuation).
  3. Blauert pinna spectral cues (front concha/notch, side lateral notch, rear flange
     diffraction low-pass & shifted notch, overhead elevation peak/notch) to break
     front-back confusion.
  4. 3D 1st-order image-source early reflections off all 6 room surfaces.
  5. Decorrelated velvet-noise late cinema reverb tail with exponential RT60 decay.

Exact HeSuVi 14-channel track order:
  0: FL-L  1: FL-R  2: SL-L  3: SL-R  4: RL-L  5: RL-R  6: FC-L
  7: FR-R  8: FR-L  9: SR-R 10: SR-L 11: RR-R 12: RR-L 13: FC-R
"""

from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path
from typing import Dict, List, Tuple

SAMPLE_RATE = 48000
SPEED_OF_SOUND = 343.0
HEAD_RADIUS_M = 0.0875

# Exact HeSuVi 14-channel layout: (speaker_key, ear_index) where 0=Left, 1=Right
HESUVI_14CH_LAYOUT: List[Tuple[str, int]] = [
    ("FL", 0),  # 0
    ("FL", 1),  # 1
    ("SL", 0),  # 2
    ("SL", 1),  # 3
    ("RL", 0),  # 4
    ("RL", 1),  # 5
    ("FC", 0),  # 6
    ("FR", 1),  # 7
    ("FR", 0),  # 8
    ("SR", 1),  # 9
    ("SR", 0),  # 10
    ("RR", 1),  # 11
    ("RR", 0),  # 12
    ("FC", 1),  # 13
]

THEATER_SPECS: Dict[str, Dict] = {
    "IMAX_Theater_7.1.wav": {
        "name": "IMAX Theater 7.1",
        "profile": "theater",
        "seed": 4100,
        "room": (22.0, 26.0, 15.0),  # W (x), L (y), H (z) in meters
        "listener": (11.0, 14.5, 5.5),
        "duration_s": 0.40,
        "rt60_s": 0.55,
        "wall_absorption": 0.42,
        "reverb_level": 0.19,
        "early_level": 0.42,
        "has_height_cues": False,
        "speakers": {
            # (azimuth_deg: 0=front, -90=left, +90=right, ±180=rear; elevation_deg; dist_m)
            "FL": (-32.0, 0.0, 11.8),
            "FC": (0.0, 0.0, 10.6),
            "FR": (32.0, 0.0, 11.8),
            "SL": (-95.0, 12.0, 8.6),
            "SR": (95.0, 12.0, 8.6),
            "RL": (-138.0, 14.0, 9.8),
            "RR": (138.0, 14.0, 9.8),
        },
        "eq_polish": [
            ("Lowshelf", 85.0, 0.707, 1.8),   # IMAX sub weight
            ("Peaking", 2400.0, 1.2, 0.8),    # Screen dialogue clarity
        ],
    },
    "Atmos_Theater_7.1.wav": {
        "name": "Atmos Reference Theater 7.1",
        "profile": "theater",
        "seed": 8200,
        "room": (16.0, 20.0, 9.5),
        "listener": (8.0, 11.5, 2.2),
        "duration_s": 0.36,
        "rt60_s": 0.42,
        "wall_absorption": 0.48,
        "reverb_level": 0.16,
        "early_level": 0.38,
        "has_height_cues": True,
        "speakers": {
            "FL": (-28.0, 0.0, 9.2),
            "FC": (0.0, 0.0, 8.5),
            "FR": (28.0, 0.0, 9.2),
            "SL": (-90.0, 15.0, 6.8),
            "SR": (90.0, 15.0, 6.8),
            "RL": (-135.0, 15.0, 7.6),
            "RR": (135.0, 15.0, 7.6),
        },
        "eq_polish": [
            ("Lowshelf", 75.0, 0.707, 1.0),
            ("Highshelf", 9000.0, 0.707, 0.6),
        ],
    },
    "eSports_7.1.wav": {
        "name": "eSports Tactical 7.1 (Full-Range)",
        "profile": "esports",
        "seed": 12300,
        "room": (6.8, 7.2, 3.6),
        "listener": (3.4, 3.6, 1.4),
        "duration_s": 0.15,
        "rt60_s": 0.11,
        "wall_absorption": 0.84,
        "reverb_level": 0.035,
        "early_level": 0.14,
        "has_height_cues": False,
        "speakers": {
            "FL": (-30.0, 0.0, 2.2),
            "FC": (0.0, 0.0, 2.2),
            "FR": (30.0, 0.0, 2.2),
            "SL": (-90.0, 2.0, 2.2),
            "SR": (90.0, 2.0, 2.2),
            "RL": (-135.0, 3.0, 2.2),
            "RR": (135.0, 3.0, 2.2),
        },
        "eq_polish": [],
    },
    "Clean_Downmix_7.1.wav": {
        "name": "Clean Downmix 7.1 (Timing & Phase)",
        "profile": "downmix",
        "seed": 16400,
        "room": (4.0, 4.0, 3.0),
        "listener": (2.0, 2.0, 1.5),
        "duration_s": 512.0 / 48000.0,
        "rt60_s": 0.0,
        "wall_absorption": 1.0,
        "reverb_level": 0.0,
        "early_level": 0.0,
        "has_height_cues": False,
        "speakers": {
            "FL": (-30.0, 0.0, 2.0),
            "FC": (0.0, 0.0, 2.0),
            "FR": (30.0, 0.0, 2.0),
            "SL": (-90.0, 0.0, 2.0),
            "SR": (90.0, 0.0, 2.0),
            "RL": (-135.0, 0.0, 2.0),
            "RR": (135.0, 0.0, 2.0),
        },
        "eq_polish": [],
    },
}


def _biquad_coeffs(ftype: str, freq: float, q: float, gain_db: float, fs: int = SAMPLE_RATE) -> Tuple[float, float, float, float, float]:
    w0 = 2.0 * math.pi * max(20.0, min(freq, fs * 0.48)) / fs
    cosw = math.cos(w0)
    sinw = math.sin(w0)
    alpha = sinw / (2.0 * max(0.1, q))
    amp = 10.0 ** (gain_db / 40.0)
    sq_a = math.sqrt(amp)

    if ftype == "Peaking":
        b0 = 1.0 + alpha * amp
        b1 = -2.0 * cosw
        b2 = 1.0 - alpha * amp
        a0 = 1.0 + alpha / amp
        a1 = -2.0 * cosw
        a2 = 1.0 - alpha / amp
    elif ftype == "Lowshelf":
        t = 2.0 * sq_a * alpha
        b0 = amp * ((amp + 1.0) - (amp - 1.0) * cosw + t)
        b1 = 2.0 * amp * ((amp - 1.0) - (amp + 1.0) * cosw)
        b2 = amp * ((amp + 1.0) - (amp - 1.0) * cosw - t)
        a0 = (amp + 1.0) + (amp - 1.0) * cosw + t
        a1 = -2.0 * ((amp - 1.0) + (amp + 1.0) * cosw)
        a2 = (amp + 1.0) + (amp - 1.0) * cosw - t
    elif ftype == "Highshelf":
        t = 2.0 * sq_a * alpha
        b0 = amp * ((amp + 1.0) + (amp - 1.0) * cosw + t)
        b1 = -2.0 * amp * ((amp - 1.0) + (amp + 1.0) * cosw)
        b2 = amp * ((amp + 1.0) + (amp - 1.0) * cosw - t)
        a0 = (amp + 1.0) - (amp - 1.0) * cosw + t
        a1 = 2.0 * ((amp - 1.0) - (amp + 1.0) * cosw)
        a2 = (amp + 1.0) - (amp - 1.0) * cosw - t
    elif ftype == "Lowpass":
        b0 = (1.0 - cosw) * 0.5
        b1 = 1.0 - cosw
        b2 = (1.0 - cosw) * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cosw
        a2 = 1.0 - alpha
    elif ftype == "Allpass":
        # Exact RBJ 2nd-order all-pass: 0.00 dB flat magnitude at all frequencies
        b0 = 1.0 - alpha
        b1 = -2.0 * cosw
        b2 = 1.0 + alpha
        a0 = 1.0 + alpha
        a1 = -2.0 * cosw
        a2 = 1.0 - alpha
    else:
        return (1.0, 0.0, 0.0, 0.0, 0.0)

    inv_a0 = 1.0 / a0
    return (b0 * inv_a0, b1 * inv_a0, b2 * inv_a0, a1 * inv_a0, a2 * inv_a0)


def _apply_biquad_inplace(buf: List[float], coeffs: Tuple[float, float, float, float, float]) -> None:
    b0, b1, b2, a1, a2 = coeffs
    x1 = x2 = y1 = y2 = 0.0
    for i, x0 in enumerate(buf):
        y0 = b0 * x0 + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2 = x1
        x1 = x0
        y2 = y1
        y1 = y0
        buf[i] = y0


def _woodworth_itd_samples(az_deg: float, elev_deg: float, ear: int) -> float:
    """Spherical-head ITD relative to head center; positive = delayed."""
    az = math.radians(az_deg)
    el = math.radians(elev_deg)
    # Lateral incidence angle: sin(theta) = sin(az) * cos(el)
    sin_lat = max(-1.0, min(1.0, math.sin(az) * math.cos(el)))
    # Positive az means right side (+): right ear (ear=1) leads, left ear (ear=0) lags
    theta = math.asin(abs(sin_lat))
    itd_s = (HEAD_RADIUS_M / SPEED_OF_SOUND) * (theta + math.sin(theta))
    itd_samp = itd_s * SAMPLE_RATE
    is_ipsilateral = (sin_lat >= 0.0 and ear == 1) or (sin_lat < 0.0 and ear == 0)
    return 0.0 if is_ipsilateral else itd_samp


def _head_shadow_gain_db(az_deg: float, elev_deg: float, ear: int, profile: str = "theater") -> Tuple[float, float]:
    """Brown & Duda contralateral head-shadow broadband + highshelf attenuation (dB)."""
    az = math.radians(az_deg)
    el = math.radians(elev_deg)
    sin_lat = max(-1.0, min(1.0, math.sin(az) * math.cos(el)))
    is_ipsilateral = (sin_lat >= 0.0 and ear == 1) or (sin_lat < 0.0 and ear == 0)
    mag = abs(sin_lat)
    if profile == "downmix":
        if is_ipsilateral:
            return (0.0, 0.0)
        return (-4.5 * mag, -5.0 * mag)
    if profile == "esports":
        if is_ipsilateral:
            return (1.0 * mag, 1.4 * mag)
        return (-3.2 * mag, -10.5 * mag)
    if is_ipsilateral:
        return (1.2 * mag, 2.0 * mag)  # Subtle ipsilateral pinna gain
    return (-2.8 * mag, -9.5 * mag)  # Strong contralateral high-freq shadow


def _add_frac_impulse(buf: List[float], delay_samp: float, amp: float) -> None:
    """Add a fractional-sample impulse with 4-point band-limited-ish linear/cubic blend."""
    idx = int(math.floor(delay_samp))
    frac = delay_samp - idx
    n = len(buf)
    if 0 <= idx < n:
        buf[idx] += amp * (1.0 - frac)
    if 0 <= idx + 1 < n:
        buf[idx + 1] += amp * frac


def _pinna_filters(az_deg: float, elev_deg: float, ear: int, has_height: bool, profile: str = "theater") -> List[Tuple[str, float, float, float]]:
    """Blauert pinna spectral cues tuned for clear front vs. side vs. rear localization."""
    abs_az = abs(az_deg)
    if profile == "downmix":
        filters: List[Tuple[str, float, float, float]] = []
        # Flat-magnitude all-pass phase cues for surround separation without coloring tone
        if abs_az > 115.0:
            filters.append(("Allpass", 1400.0, 0.707, 0.0))
        elif abs_az > 45.0:
            filters.append(("Allpass", 2600.0, 0.707, 0.0))
        # Smooth contralateral head-shadow shelf (broadband gain applied directly in _render_channel)
        _broad_db, shelf_db = _head_shadow_gain_db(az_deg, elev_deg, ear, profile="downmix")
        if abs(shelf_db) > 0.1:
            filters.append(("Highshelf", 2200.0, 0.707, shelf_db))
        return filters
    if profile == "esports":
        if abs_az <= 45.0:
            filters = [
                ("Peaking", 3200.0, 1.6, 2.2),
                ("Peaking", 8200.0, 4.0, -6.5),
                ("Highshelf", 11000.0, 0.8, 1.2),
            ]
        elif abs_az <= 115.0:
            filters = [
                ("Peaking", 2800.0, 1.6, 1.2),
                ("Peaking", 9400.0, 3.8, -6.0),
            ]
        else:
            filters = [
                ("Peaking", 1400.0, 1.8, -2.5),
                ("Peaking", 5400.0, 3.6, -7.5),
                ("Highshelf", 6200.0, 0.8, -3.5),
                ("Peaking", 10800.0, 2.8, 2.0),
            ]
    elif abs_az <= 45.0:
        # Front: open concha boost + classic front pinna notch ~8 kHz + bright air
        filters = [
            ("Peaking", 3200.0, 1.5, 3.5),
            ("Peaking", 8000.0, 3.2, -8.0),
            ("Highshelf", 10500.0, 0.8, 1.6),
        ]
    elif abs_az <= 115.0:
        # Side: lateral pinna notch ~9.2 kHz
        filters = [
            ("Peaking", 2800.0, 1.3, 1.8),
            ("Peaking", 9200.0, 3.0, -7.0),
        ]
    else:
        # Rear: pinna flange diffraction low-pass, mid dip, shifted notch ~5.6 kHz
        filters = [
            ("Peaking", 1500.0, 1.6, -3.5),
            ("Peaking", 5600.0, 2.8, -8.0),
            ("Highshelf", 4800.0, 0.707, -5.5),
            ("Peaking", 10500.0, 2.4, 2.0),
        ]

    # Elevation cues (overhead sensation for Atmos theater surrounds & height layer)
    if has_height and elev_deg >= 12.0:
        filters.append(("Peaking", 7800.0, 2.8, 3.0))
        filters.append(("Peaking", 10200.0, 3.2, -6.0))

    # Apply contralateral head-shadow shelf
    broad_db, shelf_db = _head_shadow_gain_db(az_deg, elev_deg, ear, profile=profile)
    if abs(shelf_db) > 0.1:
        filters.append(("Highshelf", 1900.0, 0.707, shelf_db))
    if abs(broad_db) > 0.1:
        filters.append(("Peaking", 650.0, 0.7, broad_db))

    return filters


def _speaker_xyz(listener: Tuple[float, float, float], az_deg: float, elev_deg: float, dist_m: float) -> Tuple[float, float, float]:
    az = math.radians(az_deg)
    el = math.radians(elev_deg)
    # +x right, -y front (toward screen at y=0), +z up
    sx = listener[0] + dist_m * math.sin(az) * math.cos(el)
    sy = listener[1] - dist_m * math.cos(az) * math.cos(el)
    sz = listener[2] + dist_m * math.sin(el)
    return (sx, sy, sz)


def _direction_angles(listener: Tuple[float, float, float], src: Tuple[float, float, float]) -> Tuple[float, float, float]:
    dx = src[0] - listener[0]
    dy = listener[1] - src[1]  # positive = front
    dz = src[2] - listener[2]
    dist = max(0.2, math.sqrt(dx * dx + dy * dy + dz * dz))
    horiz = math.sqrt(dx * dx + dy * dy)
    az_deg = math.degrees(math.atan2(dx, dy))
    elev_deg = math.degrees(math.atan2(dz, max(1e-4, horiz)))
    return (az_deg, elev_deg, dist)


def _render_channel(spec: Dict, spk_key: str, ear: int, seed: int) -> List[float]:
    n_samples = int(spec["duration_s"] * SAMPLE_RATE)
    direct_buf = [0.0] * n_samples
    refl_buf = [0.0] * n_samples
    tail_buf = [0.0] * n_samples

    room_w, room_l, room_h = spec["room"]
    listener = spec["listener"]
    az_deg, elev_deg, dist_m = spec["speakers"][spk_key]
    sx, sy, sz = _speaker_xyz(listener, az_deg, elev_deg, dist_m)
    sx = max(0.4, min(room_w - 0.4, sx))
    sy = max(0.4, min(room_l - 0.4, sy))
    sz = max(0.6, min(room_h - 0.4, sz))

    profile = spec.get("profile", "theater")
    # 1. Direct path (aligned relative to pre-delay so all channels share crisp onset)
    base_delay = 48.0 if profile == "downmix" else 86.0  # 1.0 ms (downmix) / 1.8 ms (rooms) @ 48 kHz
    direct_itd = _woodworth_itd_samples(az_deg, elev_deg, ear)
    direct_amp = 0.72
    if profile == "downmix":
        broad_db, _shelf_db = _head_shadow_gain_db(az_deg, elev_deg, ear, profile="downmix")
        direct_amp *= 10.0 ** (broad_db / 20.0)
    _add_frac_impulse(direct_buf, base_delay + direct_itd, direct_amp)

    # Apply speaker-angle Blauert pinna + head-shadow spectral cues (or flat all-pass phase for downmix)
    for ftype, freq, q, gain in _pinna_filters(
        az_deg, elev_deg, ear, spec["has_height_cues"], profile=profile
    ):
        _apply_biquad_inplace(direct_buf, _biquad_coeffs(ftype, freq, q, gain))

    # 2. 1st-order 3D image-source early reflections across all 6 walls (skipped when early_level <= 0)
    if spec.get("early_level", 0.0) > 0.0:
        images = [
            (-sx, sy, sz, "left_wall"),
            (2.0 * room_w - sx, sy, sz, "right_wall"),
            (sx, -sy, sz, "front_wall"),
            (sx, 2.0 * room_l - sy, sz, "back_wall"),
            (sx, sy, -sz, "floor"),
            (sx, sy, 2.0 * room_h - sz, "ceiling"),
        ]
        wall_refl_gain = math.sqrt(1.0 - spec["wall_absorption"]) * spec["early_level"]
        for ix, iy, iz, wname in images:
            r_az, r_el, r_dist = _direction_angles(listener, (ix, iy, iz))
            extra_dist = max(0.4, r_dist - dist_m)
            delay_samp = base_delay + (extra_dist / SPEED_OF_SOUND) * SAMPLE_RATE + _woodworth_itd_samples(r_az, r_el, ear)
            # Ceiling reflection boosted slightly in Atmos theater for overhead height envelopment
            boost = 1.35 if (spec["has_height_cues"] and wname == "ceiling") else 1.0
            amp = (dist_m / r_dist) * wall_refl_gain * boost
            _add_frac_impulse(refl_buf, delay_samp, amp)

        # Wall absorption low-pass on early reflections
        _apply_biquad_inplace(refl_buf, _biquad_coeffs("Lowpass", 5200.0, 0.707, 0.0))

    # 3. Decorrelated velvet-noise late reverb tail (skipped when reverb_level <= 0)
    if spec.get("reverb_level", 0.0) > 0.0 and spec.get("rt60_s", 0.0) > 0.0:
        rng = random.Random(seed)
        tail_start = int(0.018 * SAMPLE_RATE)  # 18 ms onset
        density = 1800.0  # impulses/sec
        step = max(1, int(SAMPLE_RATE / density))
        decay_k = math.log(1000.0) / max(0.1, spec["rt60_s"])
        rev_scale = spec["reverb_level"] * 0.42
        for pos in range(tail_start, n_samples - 64, step):
            t_s = (pos - tail_start) / SAMPLE_RATE
            idx = pos + rng.randint(0, step - 1)
            if idx >= n_samples:
                break
            env = math.exp(-decay_k * t_s)
            sign = 1.0 if rng.random() >= 0.5 else -1.0
            fade_in = min(1.0, t_s / 0.025)
            tail_buf[idx] += sign * env * fade_in * rev_scale

        # Air absorption filter on late reverb tail
        _apply_biquad_inplace(tail_buf, _biquad_coeffs("Lowpass", 3600.0, 0.65, 0.0))

    # Sum components + eq polish + gentle end fade-out
    out = [direct_buf[i] + refl_buf[i] + tail_buf[i] for i in range(n_samples)]
    for ftype, freq, q, gain in spec.get("eq_polish", []):
        _apply_biquad_inplace(out, _biquad_coeffs(ftype, freq, q, gain))

    fade_len = min(48 if profile == "downmix" else 512, n_samples // 10)
    for k in range(fade_len):
        w = 0.5 * (1.0 + math.cos(math.pi * k / fade_len))
        out[n_samples - fade_len + k] *= w

    return out


def _write_wav_24bit(path: Path, channels_data: List[List[float]]) -> None:
    n_ch = len(channels_data)
    n_frames = len(channels_data[0])
    # Peak-normalize across all 14 channels together to preserve inter-channel balance
    peak = max((max(abs(v) for v in ch) for ch in channels_data), default=1.0)
    norm = (0.85 / peak) if peak > 1e-6 else 1.0

    path.parent.mkdir(parents=True, exist_ok=True)
    raw = bytearray(n_frames * n_ch * 3)
    offset = 0
    for i in range(n_frames):
        for ch_idx in range(n_ch):
            s = max(-1.0, min(1.0, channels_data[ch_idx][i] * norm))
            ival = int(round(s * 8388607.0))
            if ival < 0:
                ival += 16777216
            raw[offset] = ival & 0xFF
            raw[offset + 1] = (ival >> 8) & 0xFF
            raw[offset + 2] = (ival >> 16) & 0xFF
            offset += 3

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(n_ch)
        wf.setsampwidth(3)  # 24-bit PCM
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(raw))


def generate_theater_hrir(filename: str, dest_dir: Path) -> Path:
    spec = THEATER_SPECS[filename]
    channels: List[List[float]] = []
    base_seed = int(spec.get("seed", 4100))
    for idx, (spk_key, ear) in enumerate(HESUVI_14CH_LAYOUT):
        channels.append(_render_channel(spec, spk_key, ear, base_seed + idx * 97))
    out_path = dest_dir / filename
    _write_wav_24bit(out_path, channels)
    return out_path


def ensure_builtin_hrirs(hrir_dir: Path) -> List[str]:
    """Generate physics-based IMAX & Atmos 7.1 HeSuVi HRIR WAVs if missing."""
    hrir_dir.mkdir(parents=True, exist_ok=True)
    created: List[str] = []
    for filename in THEATER_SPECS:
        target = hrir_dir / filename
        if not target.exists():
            generate_theater_hrir(filename, hrir_dir)
            created.append(filename)
    return created


if __name__ == "__main__":
    import sys

    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/hrir")
    for fname in THEATER_SPECS:
        p = generate_theater_hrir(fname, out)
        print(f"Generated {p} ({p.stat().st_size} bytes)")
