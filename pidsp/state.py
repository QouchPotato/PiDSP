"""State persistence, starter multi-chain configuration, and legacy v1 migration."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Set

from .builtin_plugins import ensure_builtin_plugins
from .config import (
    CDSP_BASE_PORT,
    CHAIN_COLORS,
    DATA_DIR,
    HRIR_DIR,
    MIC_PROFILE_FILE,
    PLUGINS_DIR,
    PROFILES_DIR,
    SAMPLES_DIR,
    STATE_FILE,
)
from .hrir_gen import ensure_builtin_hrirs
from .models import AppState, DSPChain, PEQBand, PluginSlot, VirtualCable


def default_peq_bands() -> List[PEQBand]:
    return [
        PEQBand(id=1, type="Peaking", freq=65.0, gain=0.0, q=1.0, enabled=True),
        PEQBand(id=2, type="Peaking", freq=180.0, gain=0.0, q=1.0, enabled=True),
        PEQBand(id=3, type="Peaking", freq=800.0, gain=0.0, q=1.2, enabled=True),
        PEQBand(id=4, type="Peaking", freq=2800.0, gain=0.0, q=1.4, enabled=True),
        PEQBand(id=5, type="Peaking", freq=7500.0, gain=0.0, q=1.5, enabled=True),
    ]


def default_mic_plugins() -> List[PluginSlot]:
    return [
        PluginSlot(
            id="rnnoise",
            name="RNNoise",
            plugin_type="ladspa",
            uri_or_file="librnnoise_ladspa.so",
            enabled=True,
            detail="AI noise suppression",
        ),
        PluginSlot(
            id="lsp_gate",
            name="LSP Gate",
            plugin_type="lv2",
            uri_or_file="http://lsp-plug.in/plugins/lv2/gate_mono",
            enabled=True,
            detail="-42 dB threshold",
        ),
        PluginSlot(
            id="lsp_deesser",
            name="LSP De-esser",
            plugin_type="lv2",
            uri_or_file="http://lsp-plug.in/plugins/lv2/deesser_mono",
            enabled=True,
            detail="6.4 kHz sibilance tame",
        ),
        PluginSlot(
            id="lsp_compressor",
            name="LSP Compressor Mono",
            plugin_type="lv2",
            uri_or_file="http://lsp-plug.in/plugins/lv2/compressor_mono",
            enabled=True,
            detail="3.5:1 vocal leveling",
        ),
        PluginSlot(
            id="lsp_limiter",
            name="LSP Limiter",
            plugin_type="lv2",
            uri_or_file="http://lsp-plug.in/plugins/lv2/limiter_mono",
            enabled=True,
            detail="-1.5 dB peak ceiling",
        ),
    ]


def create_default_state() -> AppState:
    cables = [
        VirtualCable(
            id="uac_desktop",
            name="PiDSP Desktop",
            direction="from_host",
            channels=2,
            sample_rate=48000,
            uac_function="uac2.0",
            channel_offset=0,
            enabled=True,
        ),
        VirtualCable(
            id="uac_discord",
            name="PiDSP Discord",
            direction="from_host",
            channels=2,
            sample_rate=48000,
            uac_function="uac2.1",
            channel_offset=0,
            enabled=True,
        ),
        VirtualCable(
            id="uac_surround",
            name="Surround Sound",
            direction="from_host",
            channels=8,
            sample_rate=48000,
            uac_function="uac2.2",
            channel_offset=0,
            enabled=True,
        ),
        VirtualCable(
            id="uac_mic_proc",
            name="PiDSP Discord Mic",
            direction="to_host",
            channels=2,
            sample_rate=48000,
            uac_function="uac2.3",
            channel_offset=0,
            enabled=True,
        ),
        VirtualCable(
            id="uac_mic_raw",
            name="PiDSP Raw Mic",
            direction="to_host",
            channels=2,
            sample_rate=48000,
            uac_function="uac2.4",
            channel_offset=0,
            enabled=True,
        ),
    ]

    chains = [
        DSPChain(
            id="desktop_out",
            name="Desktop Out",
            color="#4da3ff",
            role="playback",
            enabled=True,
            bypass=False,
            input_device_id="virtual:uac_desktop",
            output_device_id="hw:usb_dac_out",
            input_channels=[0, 1],
            output_channels=[0, 1],
            sample_rate=48000,
            chunksize=512,
            camilladsp_port=CDSP_BASE_PORT,
            preamp_db=-4.0,
            volume=65.0,
            dynamic_loudness=True,
            preset="neutral",
            preference_id="balanced",
            hrir_file="",
            peq_bands=default_peq_bands(),
            plugins=[],
        ),
        DSPChain(
            id="discord_out",
            name="Discord Out",
            color="#a78bfa",
            role="playback",
            enabled=True,
            bypass=False,
            input_device_id="virtual:uac_discord",
            output_device_id="hw:usb_dac_out",
            input_channels=[0, 1],
            output_channels=[0, 1],
            sample_rate=48000,
            chunksize=512,
            camilladsp_port=CDSP_BASE_PORT + 1,
            preamp_db=-2.0,
            volume=75.0,
            dynamic_loudness=False,
            preset="neutral",
            preference_id="vocal_detail",
            hrir_file="",
            peq_bands=default_peq_bands(),
            plugins=[],
        ),
        DSPChain(
            id="surround_out",
            name="Surround Sound",
            color="#38bdf8",
            role="playback",
            enabled=True,
            bypass=False,
            input_device_id="virtual:uac_surround",
            output_device_id="hw:usb_dac_out",
            input_channels=[0, 1, 2, 3, 4, 5, 6, 7],
            output_channels=[0, 1],
            sample_rate=48000,
            chunksize=512,
            camilladsp_port=CDSP_BASE_PORT + 4,
            preamp_db=-3.0,
            volume=75.0,
            dynamic_loudness=False,
            clip_protection=True,
            clip_limit_db=-0.5,
            preset="neutral",
            preference_id="balanced",
            hrir_file="IMAX_Theater_7.1.wav",
            peq_bands=default_peq_bands(),
            plugins=[],
        ),
        DSPChain(
            id="discord_mic",
            name="Discord Mic",
            color="#22c55e",
            role="microphone",
            enabled=True,
            bypass=False,
            input_device_id="hw:usb_mic_in",
            output_device_id="virtual:uac_mic_proc",
            input_channels=[0, 1],
            output_channels=[0, 1],
            sample_rate=48000,
            chunksize=512,
            camilladsp_port=CDSP_BASE_PORT + 2,
            preamp_db=0.0,
            volume=100.0,
            dynamic_loudness=False,
            preset="neutral",
            preference_id="balanced",
            hrir_file="",
            peq_bands=default_peq_bands(),
            plugins=default_mic_plugins(),
        ),
        DSPChain(
            id="raw_mic",
            name="Raw Mic (Bypass)",
            color="#f59e0b",
            role="microphone",
            enabled=True,
            bypass=True,
            input_device_id="hw:usb_mic_in",
            output_device_id="virtual:uac_mic_raw",
            input_channels=[0, 1],
            output_channels=[0, 1],
            sample_rate=48000,
            chunksize=512,
            camilladsp_port=CDSP_BASE_PORT + 3,
            preamp_db=0.0,
            volume=100.0,
            dynamic_loudness=False,
            preset="neutral",
            preference_id="balanced",
            hrir_file="",
            peq_bands=default_peq_bands(),
            plugins=[],
        ),
    ]

    return AppState(
        schema_version=2,
        usb_mode="pc",
        global_bypass=False,
        global_safe_mode=False,
        global_volume=40.0,
        global_muted=False,
        active_chain_id="desktop_out",
        virtual_cables=cables,
        chains=chains,
    )


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HRIR_DIR.mkdir(parents=True, exist_ok=True)
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    (PLUGINS_DIR / "uploaded").mkdir(parents=True, exist_ok=True)
    (PLUGINS_DIR / "bundles").mkdir(parents=True, exist_ok=True)
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        ensure_builtin_hrirs(HRIR_DIR)
    except Exception:
        pass
    try:
        ensure_builtin_plugins(PLUGINS_DIR)
    except Exception:
        pass
    if not MIC_PROFILE_FILE.exists():
        MIC_PROFILE_FILE.write_text(
            json.dumps(
                {
                    "device_name": "USB Audio Interface",
                    "sample_rate": 48000,
                    "sidetone": {"enabled": True, "target": "Main DAC / Headphones"},
                    "chain": [
                        {
                            "order": idx + 1,
                            "plugin": slot.name,
                            "enabled": slot.enabled,
                            "detail": slot.detail,
                        }
                        for idx, slot in enumerate(default_mic_plugins())
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )


def _migrate_v1_state(legacy: Dict[str, Any]) -> AppState:
    state = create_default_state()
    state.usb_mode = "ps5" if legacy.get("usb_mode") == "ps5" else "pc"
    state.global_bypass = bool(legacy.get("bypass", False))

    desktop = next((c for c in state.chains if c.id == "desktop_out"), None)
    if desktop is not None:
        desktop.preset = str(legacy.get("preset", desktop.preset))
        desktop.volume = float(legacy.get("volume", desktop.volume))
        desktop.dynamic_loudness = bool(
            legacy.get("dynamic_loudness", desktop.dynamic_loudness)
        )
        desktop.preference_id = str(legacy.get("preference_id", desktop.preference_id))
        desktop.hrir_file = str(legacy.get("hrir_file", desktop.hrir_file))
        desktop.preamp_db = float(legacy.get("preamp_db", desktop.preamp_db))
        raw_bands = legacy.get("peq_bands")
        if isinstance(raw_bands, list) and raw_bands:
            try:
                desktop.peq_bands = [PEQBand.model_validate(b) for b in raw_bands]
            except Exception:
                desktop.peq_bands = default_peq_bands()

    mic = next((c for c in state.chains if c.id == "discord_mic"), None)
    if mic is not None and "mic_enabled" in legacy:
        mic.bypass = not bool(legacy.get("mic_enabled", True))

    return state


def _normalize_legacy_device_ids(state: AppState) -> bool:
    """Remap deprecated bus/hardcoded device IDs to generic hardware IDs."""
    changed = False
    for chain in state.chains:
        oid = (chain.output_device_id or "").lower()
        iid = (chain.input_device_id or "").lower()
        if oid.startswith("bus:") or "pro2" in oid:
            chain.output_device_id = "hw:usb_dac_out"
            changed = True
        elif "204" in oid and oid.endswith("_out"):
            chain.output_device_id = "hw:usb_monitor_out"
            changed = True
        if "204" in iid and iid.endswith("_in"):
            chain.input_device_id = "hw:usb_mic_in"
            changed = True
    return changed


def load_state() -> AppState:
    ensure_dirs()
    if STATE_FILE.exists():
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("schema_version") == 2 and raw.get("chains"):
                    state = AppState.model_validate(raw)
                    dirty = _normalize_legacy_device_ids(state)
                    if not any(c.id == state.active_chain_id for c in state.chains):
                        state.active_chain_id = state.chains[0].id
                        dirty = True
                    if dirty:
                        save_state(state)
                    return state
                migrated = _migrate_v1_state(raw)
                save_state(migrated)
                return migrated
        except Exception:
            pass

    state = create_default_state()
    save_state(state)
    return state


def save_state(state: AppState) -> None:
    ensure_dirs()
    STATE_FILE.write_text(
        json.dumps(state.model_dump(), indent=2),
        encoding="utf-8",
    )


def unique_id(label: str, existing: Set[str], fallback: str = "item") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or fallback
    slug = slug[:32]
    if slug not in existing:
        return slug
    n = 2
    while f"{slug}_{n}" in existing:
        n += 1
    return f"{slug}_{n}"


def next_camilladsp_port(chains: List[DSPChain]) -> int:
    used = {c.camilladsp_port for c in chains}
    port = CDSP_BASE_PORT
    while port in used:
        port += 1
    return port


def pick_chain_color(index: int) -> str:
    return CHAIN_COLORS[index % len(CHAIN_COLORS)]
