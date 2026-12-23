"""FastAPI routes for PiDSP multi-chain DSP routing, virtual cables, and WebUI."""

from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import APP_VERSION
from .assets import (
    delete_hrir_file,
    delete_sample,
    delete_uploaded_plugin,
    get_sample_path,
    list_hrir_items,
    list_plugin_library,
    list_samples,
    save_hrir_file,
    save_plugin_upload,
    save_sample,
)
from .camilla import (
    dump_yaml,
    generate_camilla_config,
    get_chain_telemetry,
    sync_chain_to_camilladsp,
)
from .config import (
    DATA_DIR,
    PREFERENCE_PROFILES,
    PRESETS,
    STATIC_DIR,
    SUPPORTED_CHUNKSIZES,
    SUPPORTED_SAMPLE_RATES,
    SYNC_SERVICES_SCRIPT,
    USB_MODE_SCRIPT,
)
from .devices import (
    build_device_catalog,
    build_devices_index,
    calculate_usb_endpoint_budget,
)
from .models import (
    DSPChain,
    DSPChainCreate,
    DSPChainUpdate,
    GlobalStateUpdate,
    GlobalVolumeUpdate,
    PluginParamsUpdate,
    USBModeUpdate,
    VirtualCable,
    VirtualCableCreate,
    VirtualCableUpdate,
)
from .volume import get_hw_volume, play_volume_cue, set_hw_volume
from .plugins import (
    apply_live_plugin_params,
    chain_has_live_fx,
    describe_plugin_slot,
    get_plugin_catalog,
    host_arch,
)
from .state import (
    default_mic_plugins,
    default_peq_bands,
    ensure_dirs,
    load_state,
    next_camilladsp_port,
    pick_chain_color,
    save_state,
    unique_id,
)

app = FastAPI(title="PiDSP Multi-Chain Audio Control", version=APP_VERSION)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _list_hrirs() -> List[str]:
    return [item["filename"] for item in list_hrir_items()]


def _find_chain(chains: List[DSPChain], chain_id: str) -> DSPChain:
    for chain in chains:
        if chain.id == chain_id:
            return chain
    raise HTTPException(status_code=404, detail=f"Chain '{chain_id}' not found")


def _find_cable(cables: List[VirtualCable], cable_id: str) -> VirtualCable:
    for cable in cables:
        if cable.id == cable_id:
            return cable
    raise HTTPException(status_code=404, detail=f"Virtual cable '{cable_id}' not found")


def _bootstrap_payload() -> Dict[str, Any]:
    state = load_state()
    devices = build_device_catalog(state.virtual_cables)
    devices_by_id = build_devices_index(state.virtual_cables)
    usb_budget = calculate_usb_endpoint_budget(state.virtual_cables, state.usb_mode)
    camilla_status = {
        chain.id: {
            "connected": False,
            "port": chain.camilladsp_port,
            "bypass": state.global_bypass or chain.bypass or not chain.enabled,
        }
        for chain in state.chains
    }
    return {
        "version": APP_VERSION,
        "state": state.model_dump(),
        "devices": devices,
        "hrirs": _list_hrirs(),
        "hrir_items": list_hrir_items(),
        "plugin_library": list_plugin_library(),
        "samples": list_samples(),
        "preferences": PREFERENCE_PROFILES,
        "presets": PRESETS,
        "sample_rates": SUPPORTED_SAMPLE_RATES,
        "chunksizes": SUPPORTED_CHUNKSIZES,
        "usb_budget": usb_budget,
        "hw_volume": get_hw_volume(),
        "platform": {
            "os_name": os.name,
            "simulated_devices": devices["simulated"],
            "data_dir": str(DATA_DIR),
            "host_arch": host_arch(),
        },
        "camilla_status": camilla_status,
        "device_count": len(devices_by_id),
    }


@app.get("/")
def index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=500, detail="static/index.html missing")
    return FileResponse(str(index_path))


@app.get("/api/bootstrap")
def get_bootstrap() -> Dict[str, Any]:
    return _bootstrap_payload()


@app.get("/api/state")
def get_state() -> Dict[str, Any]:
    return load_state().model_dump()


@app.patch("/api/global")
def update_global(payload: GlobalStateUpdate) -> Dict[str, Any]:
    state = load_state()
    bypass_changed = False
    safe_mode_changed = False

    if payload.global_bypass is not None and payload.global_bypass != state.global_bypass:
        state.global_bypass = payload.global_bypass
        bypass_changed = True

    if payload.global_safe_mode is not None and payload.global_safe_mode != state.global_safe_mode:
        state.global_safe_mode = payload.global_safe_mode
        safe_mode_changed = True

    if payload.global_volume is not None:
        state.global_volume = round(max(0.0, min(100.0, float(payload.global_volume))), 1)
    if payload.global_muted is not None:
        state.global_muted = bool(payload.global_muted)
    if payload.global_volume is not None or payload.global_muted is not None:
        set_hw_volume(state.global_volume, state.global_muted)

    if payload.active_chain_id is not None:
        if any(c.id == payload.active_chain_id for c in state.chains):
            state.active_chain_id = payload.active_chain_id

    save_state(state)

    sync_results: Dict[str, Any] = {}
    resynced = False
    if safe_mode_changed and SYNC_SERVICES_SCRIPT.exists():
        py_bin = "/opt/pidsp/venv/bin/python" if os.path.exists("/opt/pidsp/venv/bin/python") else "python3"
        try:
            subprocess.run(
                ["sudo", py_bin, str(SYNC_SERVICES_SCRIPT), "--restart"],
                capture_output=True,
                text=True,
                timeout=25,
                check=False,
            )
            resynced = True
        except Exception:
            pass

    if bypass_changed or (safe_mode_changed and not resynced):
        devices_by_id = build_devices_index(state.virtual_cables)
        for chain in state.chains:
            sync_results[chain.id] = sync_chain_to_camilladsp(
                chain,
                devices_by_id,
                global_bypass=state.global_bypass,
                global_safe_mode=state.global_safe_mode,
            )

    return {"state": state.model_dump(), "camilladsp": sync_results, "resynced": resynced}


@app.post("/api/global/volume")
def update_global_volume(payload: GlobalVolumeUpdate) -> Dict[str, Any]:
    state = load_state()
    if payload.volume is not None:
        state.global_volume = round(max(0.0, min(100.0, float(payload.volume))), 1)
    if payload.muted is not None:
        state.global_muted = bool(payload.muted)
    save_state(state)

    hw_res = set_hw_volume(state.global_volume, state.global_muted)
    cue_res: Dict[str, Any] = {"played_on_host": False}
    if payload.play_cue and not state.global_muted and state.global_volume > 0.0:
        cue_res = play_volume_cue()

    return {
        "volume": state.global_volume,
        "muted": state.global_muted,
        "live": bool(hw_res.get("live", False)),
        "played_on_host": bool(cue_res.get("played_on_host", False)),
        "state": state.model_dump(),
    }


@app.post("/api/usb-mode")
def set_usb_mode(payload: USBModeUpdate) -> Dict[str, Any]:
    state = load_state()
    state.usb_mode = payload.mode
    save_state(state)
    usb_budget = calculate_usb_endpoint_budget(state.virtual_cables, state.usb_mode)

    if USB_MODE_SCRIPT.exists():
        try:
            subprocess.run(
                ["sudo", str(USB_MODE_SCRIPT), payload.mode],
                check=True,
                timeout=15,
            )
            return {
                "usb_mode": payload.mode,
                "script_ran": True,
                "usb_budget": usb_budget,
                "state": state.model_dump(),
            }
        except subprocess.CalledProcessError as exc:
            raise HTTPException(
                status_code=500, detail=f"USB mode script failed: {exc}"
            )

    return {
        "usb_mode": payload.mode,
        "script_ran": False,
        "note": "pidsp-usb-mode.sh not found (dev mode)",
        "usb_budget": usb_budget,
        "state": state.model_dump(),
    }


@app.get("/api/devices")
def get_devices() -> Dict[str, Any]:
    state = load_state()
    devices = build_device_catalog(state.virtual_cables)
    usb_budget = calculate_usb_endpoint_budget(state.virtual_cables, state.usb_mode)
    return {"devices": devices, "usb_budget": usb_budget}


@app.post("/api/cables")
def create_cable(payload: VirtualCableCreate) -> Dict[str, Any]:
    state = load_state()
    existing_ids = {c.id for c in state.virtual_cables}
    cable_id = unique_id(payload.name, existing_ids, fallback="uac_cable")

    cable = VirtualCable(
        id=cable_id,
        name=payload.name.strip(),
        direction=payload.direction,
        channels=payload.channels,
        sample_rate=payload.sample_rate,
        uac_function=payload.uac_function.strip(),
        channel_offset=payload.channel_offset,
        enabled=payload.enabled,
    )
    state.virtual_cables.append(cable)
    save_state(state)

    return {
        "cable": cable.model_dump(),
        "state": state.model_dump(),
        "devices": build_device_catalog(state.virtual_cables),
        "usb_budget": calculate_usb_endpoint_budget(state.virtual_cables, state.usb_mode),
    }


@app.patch("/api/cables/{cable_id}")
def update_cable(cable_id: str, payload: VirtualCableUpdate) -> Dict[str, Any]:
    state = load_state()
    cable = _find_cable(state.virtual_cables, cable_id)
    updates = payload.model_dump(exclude_none=True)
    for key, val in updates.items():
        if isinstance(val, str):
            val = val.strip()
        setattr(cable, key, val)

    save_state(state)
    return {
        "cable": cable.model_dump(),
        "state": state.model_dump(),
        "devices": build_device_catalog(state.virtual_cables),
        "usb_budget": calculate_usb_endpoint_budget(state.virtual_cables, state.usb_mode),
    }


@app.delete("/api/cables/{cable_id}")
def delete_cable(cable_id: str) -> Dict[str, Any]:
    state = load_state()
    _find_cable(state.virtual_cables, cable_id)
    virtual_dev_id = f"virtual:{cable_id}"
    in_use = [
        c.name
        for c in state.chains
        if c.input_device_id == virtual_dev_id or c.output_device_id == virtual_dev_id
    ]
    if in_use:
        raise HTTPException(
            status_code=409,
            detail=f"Virtual cable is currently routed by: {', '.join(in_use)}. Re-route those chains first.",
        )

    state.virtual_cables = [c for c in state.virtual_cables if c.id != cable_id]
    save_state(state)
    return {
        "deleted": cable_id,
        "state": state.model_dump(),
        "devices": build_device_catalog(state.virtual_cables),
        "usb_budget": calculate_usb_endpoint_budget(state.virtual_cables, state.usb_mode),
    }


@app.post("/api/chains")
def create_chain(payload: DSPChainCreate) -> Dict[str, Any]:
    state = load_state()
    devices = build_device_catalog(state.virtual_cables)
    default_in = (
        payload.input_device_id
        or (devices["inputs"][0]["id"] if devices["inputs"] else "hw:usb_mic_in")
    )
    default_out = (
        payload.output_device_id
        or (devices["outputs"][0]["id"] if devices["outputs"] else "hw:usb_dac_out")
    )

    existing_ids = {c.id for c in state.chains}
    chain_id = unique_id(payload.name, existing_ids, fallback="chain")
    port = next_camilladsp_port(state.chains)
    color = payload.color or pick_chain_color(len(state.chains))
    preamp = payload.preamp_db if payload.preamp_db is not None else (0.0 if payload.role == "microphone" else -4.0)

    chain = DSPChain(
        id=chain_id,
        name=payload.name.strip(),
        color=color,
        role=payload.role,
        enabled=payload.enabled,
        bypass=payload.bypass,
        input_device_id=default_in,
        output_device_id=default_out,
        input_channels=payload.input_channels or [0, 1],
        output_channels=payload.output_channels or [0, 1],
        sample_rate=payload.sample_rate,
        chunksize=payload.chunksize,
        camilladsp_port=port,
        preamp_db=preamp,
        volume=100.0 if payload.role == "microphone" else 65.0,
        dynamic_loudness=payload.dynamic_loudness,
        clip_protection=payload.clip_protection,
        clip_limit_db=payload.clip_limit_db,
        upward_compressor=payload.upward_compressor,
        preset="neutral",
        preference_id="balanced",
        hrir_file="",
        peq_bands=default_peq_bands(),
        plugins=default_mic_plugins() if payload.role == "microphone" and not payload.bypass else [],
    )

    state.chains.append(chain)
    state.active_chain_id = chain.id
    save_state(state)

    devices_by_id = build_devices_index(state.virtual_cables)
    cdsp = sync_chain_to_camilladsp(
        chain,
        devices_by_id,
        global_bypass=state.global_bypass,
        global_safe_mode=state.global_safe_mode,
    )

    return {
        "chain": chain.model_dump(),
        "state": state.model_dump(),
        "camilladsp": cdsp,
    }


@app.patch("/api/chains/{chain_id}")
def update_chain(chain_id: str, payload: DSPChainUpdate) -> Dict[str, Any]:
    state = load_state()
    chain = _find_chain(state.chains, chain_id)
    updates = payload.model_dump(exclude_none=True)

    if "preset" in updates and updates["preset"] not in PRESETS:
        raise HTTPException(status_code=400, detail="Invalid preset")
    if "preference_id" in updates and updates["preference_id"] not in PREFERENCE_PROFILES:
        raise HTTPException(status_code=400, detail="Invalid preference profile")

    updated_data = chain.model_dump()
    updated_data.update(updates)
    updated_chain = DSPChain.model_validate(updated_data)

    for idx, existing in enumerate(state.chains):
        if existing.id == chain_id:
            state.chains[idx] = updated_chain
            break

    save_state(state)

    # Re-sync /etc/asound.conf, live FX racks & restart chain instance when routing/plugin fields change
    routing_fields = {
        "input_device_id",
        "output_device_id",
        "sample_rate",
        "chunksize",
        "input_channels",
        "output_channels",
        "plugins",
    }
    fx_bypass_changed = (
        "bypass" in updates or "enabled" in updates
    ) and (chain_has_live_fx(chain, state.global_bypass) or chain_has_live_fx(updated_chain, state.global_bypass))
    resynced = False
    if (routing_fields.intersection(updates.keys()) or fx_bypass_changed) and SYNC_SERVICES_SCRIPT.exists():
        py_bin = "/opt/pidsp/venv/bin/python" if os.path.exists("/opt/pidsp/venv/bin/python") else "python3"
        try:
            subprocess.run(
                ["sudo", py_bin, str(SYNC_SERVICES_SCRIPT), "--restart"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            resynced = True
        except Exception:
            pass

    devices_by_id = build_devices_index(state.virtual_cables)
    use_fx = chain_has_live_fx(updated_chain, state.global_bypass)
    cdsp = sync_chain_to_camilladsp(
        updated_chain,
        devices_by_id,
        global_bypass=state.global_bypass,
        global_safe_mode=state.global_safe_mode,
        use_fx_sink=use_fx,
    )
    if resynced:
        cdsp["resynced"] = True

    return {
        "chain": updated_chain.model_dump(),
        "state": state.model_dump(),
        "camilladsp": cdsp,
    }


@app.post("/api/chains/{chain_id}/duplicate")
def duplicate_chain(chain_id: str) -> Dict[str, Any]:
    state = load_state()
    source = _find_chain(state.chains, chain_id)
    existing_ids = {c.id for c in state.chains}
    new_name = f"{source.name} (Copy)"[:64]
    new_id = unique_id(new_name, existing_ids, fallback="chain")
    new_port = next_camilladsp_port(state.chains)

    clone_data = source.model_dump()
    clone_data.update(
        {
            "id": new_id,
            "name": new_name,
            "camilladsp_port": new_port,
            "color": pick_chain_color(len(state.chains)),
        }
    )
    clone = DSPChain.model_validate(clone_data)
    state.chains.append(clone)
    state.active_chain_id = clone.id
    save_state(state)

    devices_by_id = build_devices_index(state.virtual_cables)
    cdsp = sync_chain_to_camilladsp(
        clone,
        devices_by_id,
        global_bypass=state.global_bypass,
        global_safe_mode=state.global_safe_mode,
    )

    return {
        "chain": clone.model_dump(),
        "state": state.model_dump(),
        "camilladsp": cdsp,
    }


@app.delete("/api/chains/{chain_id}")
def delete_chain(chain_id: str) -> Dict[str, Any]:
    state = load_state()
    _find_chain(state.chains, chain_id)
    if len(state.chains) <= 1:
        raise HTTPException(
            status_code=400, detail="At least one DSP chain must remain."
        )

    state.chains = [c for c in state.chains if c.id != chain_id]
    if state.active_chain_id == chain_id:
        state.active_chain_id = state.chains[0].id
    save_state(state)
    return {"deleted": chain_id, "state": state.model_dump()}


@app.get("/api/chains/{chain_id}/camilla-config")
def get_chain_camilla_config(chain_id: str) -> Dict[str, Any]:
    state = load_state()
    chain = _find_chain(state.chains, chain_id)
    devices_by_id = build_devices_index(state.virtual_cables)
    cfg = generate_camilla_config(
        chain,
        devices_by_id,
        global_bypass=state.global_bypass,
        global_safe_mode=state.global_safe_mode,
    )
    return {
        "chain_id": chain.id,
        "port": chain.camilladsp_port,
        "config": cfg,
        "yaml": dump_yaml(cfg),
    }


@app.post("/api/chains/{chain_id}/sync")
def sync_chain(chain_id: str) -> Dict[str, Any]:
    state = load_state()
    chain = _find_chain(state.chains, chain_id)
    devices_by_id = build_devices_index(state.virtual_cables)
    cdsp = sync_chain_to_camilladsp(
        chain,
        devices_by_id,
        global_bypass=state.global_bypass,
        global_safe_mode=state.global_safe_mode,
    )
    return {"chain_id": chain.id, "camilladsp": cdsp}


@app.get("/api/chains/{chain_id}/telemetry")
def api_chain_telemetry(chain_id: str) -> Dict[str, Any]:
    state = load_state()
    chain = _find_chain(state.chains, chain_id)
    return get_chain_telemetry(
        chain,
        global_bypass=state.global_bypass,
        global_safe_mode=state.global_safe_mode,
    )


@app.get("/api/telemetry")
def api_all_telemetry() -> Dict[str, Any]:
    state = load_state()
    return {
        "chains": {
            chain.id: get_chain_telemetry(
                chain,
                global_bypass=state.global_bypass,
                global_safe_mode=state.global_safe_mode,
            )
            for chain in state.chains
        }
    }


# ================= LIVE ADJUSTABLE FX PLUGINS (LV2 / LADSPA) =================


@app.get("/api/plugins/catalog")
def api_plugins_catalog(refresh: bool = False) -> Dict[str, Any]:
    cat = get_plugin_catalog(force_refresh=refresh)
    return {
        "host_arch": cat["host_arch"],
        "total": cat["total"],
        "recommended": cat["recommended"],
        "catalog": cat["catalog"],
    }


@app.get("/api/chains/{chain_id}/plugins/{slot_id}/schema")
def api_plugin_slot_schema(chain_id: str, slot_id: str) -> Dict[str, Any]:
    state = load_state()
    chain = _find_chain(state.chains, chain_id)
    slot = next((p for p in chain.plugins if p.id == slot_id), None)
    if slot is None:
        raise HTTPException(status_code=404, detail=f"Plugin slot '{slot_id}' not found")
    return {
        "chain_id": chain.id,
        "slot": slot.model_dump(),
        "schema": describe_plugin_slot(slot),
    }


@app.post("/api/chains/{chain_id}/plugins/{slot_id}/params")
def api_update_plugin_params(chain_id: str, slot_id: str, payload: PluginParamsUpdate) -> Dict[str, Any]:
    state = load_state()
    chain = _find_chain(state.chains, chain_id)
    slot = next((p for p in chain.plugins if p.id == slot_id), None)
    if slot is None:
        raise HTTPException(status_code=404, detail=f"Plugin slot '{slot_id}' not found")

    if not isinstance(slot.params, dict):
        slot.params = {}
    for k, v in payload.params.items():
        slot.params[k] = round(float(v), 4)
    save_state(state)

    live_res = apply_live_plugin_params(
        chain,
        slot_id=slot_id,
        params_update=payload.params,
        global_bypass=state.global_bypass,
    )
    return {
        "chain_id": chain.id,
        "slot_id": slot_id,
        "params": slot.params,
        **live_res,
    }


# ================= STEP 4: DEV ASSET MANAGER (HRIR, PLUGINS, SAMPLES) =================


@app.get("/api/assets/hrirs")
def api_list_hrirs() -> Dict[str, Any]:
    items = list_hrir_items()
    return {"hrir_items": items, "hrirs": [i["filename"] for i in items]}


@app.post("/api/assets/hrirs")
async def api_upload_hrir(file: UploadFile = File(...)) -> Dict[str, Any]:
    data = await file.read()
    try:
        item = save_hrir_file(file.filename or "hrir.wav", data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    items = list_hrir_items()
    return {"uploaded": item, "hrir_items": items, "hrirs": [i["filename"] for i in items]}


@app.delete("/api/assets/hrirs/{filename}")
def api_delete_hrir(filename: str) -> Dict[str, Any]:
    state = load_state()
    in_use = [c.name for c in state.chains if c.hrir_file == filename]
    if in_use:
        raise HTTPException(
            status_code=409,
            detail=f"HRIR '{filename}' is currently selected on: {', '.join(in_use)}. Unassign it first.",
        )
    try:
        removed = delete_hrir_file(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    items = list_hrir_items()
    return {"deleted": removed, "hrir_items": items, "hrirs": [i["filename"] for i in items]}


@app.get("/api/assets/plugins")
def api_list_plugins() -> Dict[str, Any]:
    return {"plugin_library": list_plugin_library()}


@app.post("/api/assets/plugins")
async def api_upload_plugin(
    file: UploadFile = File(...),
    display_name: Optional[str] = Form(default=None),
    plugin_type: Optional[str] = Form(default=None),
    detail: Optional[str] = Form(default=None),
) -> Dict[str, Any]:
    data = await file.read()
    try:
        entry = save_plugin_upload(
            filename=file.filename or "plugin.so",
            data=data,
            display_name=display_name,
            plugin_type=plugin_type,
            detail=detail,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"uploaded": entry, "plugin_library": list_plugin_library()}


@app.delete("/api/assets/plugins/{plugin_id}")
def api_delete_plugin(plugin_id: str) -> Dict[str, Any]:
    try:
        removed = delete_uploaded_plugin(plugin_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"deleted": removed, "plugin_library": list_plugin_library()}


@app.get("/api/assets/samples")
def api_list_samples() -> Dict[str, Any]:
    return {"samples": list_samples()}


@app.post("/api/assets/samples")
async def api_upload_sample(file: UploadFile = File(...)) -> Dict[str, Any]:
    data = await file.read()
    try:
        item = save_sample(file.filename or "sample.wav", data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"uploaded": item, "samples": list_samples()}


@app.get("/api/assets/samples/{filename}")
def api_get_sample(filename: str) -> FileResponse:
    try:
        path = get_sample_path(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return FileResponse(str(path))


@app.delete("/api/assets/samples/{filename}")
def api_delete_sample(filename: str) -> Dict[str, Any]:
    try:
        removed = delete_sample(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"deleted": removed, "samples": list_samples()}


# ================= STEP 5: SYSTEM / .DEB DEPLOY PREVIEW =================


def _build_deploy_preview() -> Dict[str, Any]:
    state = load_state()
    devices_by_id = build_devices_index(state.virtual_cables)
    usb_budget = calculate_usb_endpoint_budget(state.virtual_cables, state.usb_mode)

    grouped: Dict[str, Dict[str, Any]] = {}
    for cable in state.virtual_cables:
        if not cable.enabled:
            continue
        fn = cable.uac_function.strip() or "uac2.0"
        slot = grouped.setdefault(
            fn, {"playback_ch": 0, "capture_ch": 0, "rate": cable.sample_rate, "cables": []}
        )
        end_ch = cable.channel_offset + cable.channels
        if cable.direction == "from_host":
            # Windows playback -> Pi capture (f_uac2 c_chmask)
            slot["capture_ch"] = max(slot["capture_ch"], end_ch)
        else:
            # Pi playback -> Windows mic (f_uac2 p_chmask)
            slot["playback_ch"] = max(slot["playback_ch"], end_ch)
        slot["rate"] = max(slot["rate"], cable.sample_rate)
        slot["cables"].append(cable.name)

    gadget_lines = [
        f"# Mode: {state.usb_mode.upper()} | UAC functions: {len(grouped)}",
        "GADGET=/sys/kernel/config/usb_gadget/pidsp",
    ]
    if state.usb_mode == "pc":
        gadget_lines.append("# NCM USB Ethernet (management UI over same USB cable): 10.55.0.1/24")
        gadget_lines.append("mkdir -p $GADGET/functions/ncm.usb0")
    def _chmask(ch: int) -> int:
        if ch <= 0:
            return 0
        if ch == 8:
            return 0x063F  # 1599: FL|FR|FC|LFE|BL|BR|SL|SR (standard 7.1 Surround)
        if ch == 6:
            return 0x003F  # 63: FL|FR|FC|LFE|BL|BR (standard 5.1 Surround)
        if ch == 4:
            return 0x0033  # 51: FL|FR|BL|BR (Quad)
        return (1 << min(ch, 8)) - 1

    ssize_preview = 2 if state.global_safe_mode else 3
    for fn, info in sorted(grouped.items()):
        p_mask = _chmask(info["playback_ch"])
        c_mask = _chmask(info["capture_ch"])
        eff_rate = min(info["rate"], 48000) if state.global_safe_mode else info["rate"]
        gadget_lines.extend(
            [
                f"# {fn}: {', '.join(info['cables'])}",
                f"mkdir -p $GADGET/functions/{fn}",
                f"echo {p_mask} > $GADGET/functions/{fn}/p_chmask",
                f"echo {c_mask} > $GADGET/functions/{fn}/c_chmask",
                f"echo {eff_rate} > $GADGET/functions/{fn}/p_srate",
                f"echo {eff_rate} > $GADGET/functions/{fn}/c_srate",
                f"echo {ssize_preview} > $GADGET/functions/{fn}/p_ssize",
                f"echo {ssize_preview} > $GADGET/functions/{fn}/c_ssize",
            ]
        )

    pw_lines = [
        "# /etc/pipewire/pipewire.conf.d/99-pidsp.conf",
        "# Zero-loopback direct PipeWire routing: /etc/asound.conf aliases map",
        "# CamillaDSP directly to UAC2Gadget and physical audio PipeWire nodes.",
        "# Multiple chains targeting the same DAC mix automatically in 32-bit float.",
    ]

    chain_units = []
    for chain in state.chains:
        cfg = generate_camilla_config(
            chain,
            devices_by_id,
            global_bypass=state.global_bypass,
            global_safe_mode=state.global_safe_mode,
        )
        chain_units.append(
            {
                "id": chain.id,
                "name": chain.name,
                "unit": f"pidsp-camilladsp@{chain.id}.service",
                "config_path": f"/etc/pidsp/chains/{chain.id}.yml",
                "port": chain.camilladsp_port,
                "bypass": state.global_bypass or chain.bypass or not chain.enabled,
                "yaml": dump_yaml(cfg),
            }
        )

    hrir_items = list_hrir_items()
    plugins = list_plugin_library()
    return {
        "version": APP_VERSION,
        "usb_mode": state.usb_mode,
        "global_safe_mode": state.global_safe_mode,
        "usb_budget": usb_budget,
        "gadget_script_preview": "\n".join(gadget_lines),
        "pipewire_preview": "\n".join(pw_lines),
        "chains": chain_units,
        "bundled_assets": {
            "hrir_count": len(hrir_items),
            "uploaded_plugin_count": len(plugins["uploaded"]),
            "system_plugin_count": len(plugins["system"]),
        },
        "build_command": "./packaging/build-deb.sh arm64",
        "install_command": f"sudo apt install ./dist/pidsp_{APP_VERSION}_arm64.deb",
    }


@app.get("/api/system/deploy-preview")
def api_deploy_preview() -> Dict[str, Any]:
    return _build_deploy_preview()


@app.post("/api/system/apply-routing")
def api_apply_routing(payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Regenerate PipeWire / asound.conf / CamillaDSP configs and restart live services."""
    body = payload or {}
    apply_usb = bool(body.get("apply_usb", False))
    state = load_state()
    outputs: List[str] = []
    ran_any = False

    if apply_usb and USB_MODE_SCRIPT.exists():
        try:
            proc = subprocess.run(
                ["sudo", str(USB_MODE_SCRIPT), state.usb_mode, "--no-sync"],
                capture_output=True,
                text=True,
                timeout=20,
                check=True,
            )
            outputs.append((proc.stdout or "").strip() or f"Rebound USB gadget ({state.usb_mode})")
            ran_any = True
        except subprocess.CalledProcessError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"USB gadget rebind failed: {(exc.stderr or exc.stdout or str(exc)).strip()}",
            )

    if SYNC_SERVICES_SCRIPT.exists():
        py_bin = "/opt/pidsp/venv/bin/python" if os.path.exists("/opt/pidsp/venv/bin/python") else "python3"
        try:
            proc = subprocess.run(
                ["sudo", py_bin, str(SYNC_SERVICES_SCRIPT), "--restart"],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            outputs.append((proc.stdout or "").strip() or "Synced PipeWire and CamillaDSP services.")
            ran_any = True
        except subprocess.CalledProcessError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Service sync failed: {(exc.stderr or exc.stdout or str(exc)).strip()}",
            )

    if not ran_any:
        return {
            "applied": False,
            "note": "Background Pi scripts not installed yet (run sudo ./setup-pi.sh on the Pi).",
            "output": "",
        }

    return {
        "applied": True,
        "apply_usb": apply_usb,
        "output": "\n".join(o for o in outputs if o),
    }
