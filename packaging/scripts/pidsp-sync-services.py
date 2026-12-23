#!/usr/bin/env python3
"""Generate per-chain CamillaDSP YAML/env files, /etc/asound.conf, and minimal 99-pidsp.conf.

Zero-loopback direct PipeWire routing:
- Multiple DSP chains targeting the same physical DAC share it directly via PipeWire.
- Virtual USB cables map /etc/asound.conf aliases directly to the exact UAC2Gadget
  PipeWire source/sink nodes resolved by cross-referencing pw-dump with /proc/asound/cards.
- Hardware mic chains are paused/stopped cleanly when no physical capture source is attached
  so they never hijack the UAC2Gadget Windows playback stream via capture_node "-1".
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

APP_ROOT = Path("/opt/pidsp")
if APP_ROOT.exists() and str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))
else:
    repo_root = Path(__file__).resolve().parent.parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

from pidsp.camilla import dump_yaml, generate_camilla_config
from pidsp.devices import build_devices_index
from pidsp.plugins import chain_has_live_fx, generate_filter_chain_conf
from pidsp.state import load_state
from pidsp.volume import set_hw_volume

CHAINS_DIR = Path("/etc/pidsp/chains")
ENV_DIR = Path("/etc/pidsp/env")
FX_DIR = Path("/etc/pidsp/fx")
PIPEWIRE_CONF = Path("/etc/pipewire/pipewire.conf.d/99-pidsp.conf")
ASOUND_CONF = Path("/etc/asound.conf")
CDSP_BIN = Path("/usr/local/bin/camilladsp")


def _sanitize_suffix(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _load_alsa_card_map() -> Tuple[Dict[str, str], Dict[str, str]]:
    """Parse /proc/asound/cards into (num_to_id, num_to_desc)."""
    num_to_id: Dict[str, str] = {}
    num_to_desc: Dict[str, str] = {}
    cards_file = Path("/proc/asound/cards")
    if not cards_file.exists():
        return num_to_id, num_to_desc

    text = cards_file.read_text(encoding="utf-8", errors="ignore")
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)\s+\[([^\s\]]+)\s*\]:\s*(.+)", line)
        if not m:
            continue
        cnum, cid, desc = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
        num_to_id[cnum] = cid
        num_to_desc[cnum] = desc
    return num_to_id, num_to_desc


def _has_physical_alsa_card(num_to_id: Dict[str, str], num_to_desc: Dict[str, str]) -> bool:
    for cnum, cid in num_to_id.items():
        low = f"{cid} {num_to_desc.get(cnum, '')}".lower()
        if any(skip in low for skip in ("vc4hdmi", "hdmi", "uac2gadget", "uac2_gadget", "uac1gadget")):
            continue
        return True
    return False


def _query_pipewire_nodes(
    num_to_id: Dict[str, str],
    num_to_desc: Dict[str, str],
) -> Dict[str, List[Dict[str, str]]]:
    """Inspect live PipeWire Audio/Sink and Audio/Source nodes via pw-dump."""
    result: Dict[str, List[Dict[str, str]]] = {
        "hw_sinks": [],
        "hw_sources": [],
        "gadget_sinks": [],
        "gadget_sources": [],
    }
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/pidsp-audio"
    try:
        proc = subprocess.run(
            ["pw-dump"],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return result

    if proc.returncode != 0 or not proc.stdout.strip():
        return result

    try:
        objects = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return result

    for obj in objects:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = obj.get("info", {}).get("props", {}) or {}
        name = str(props.get("node.name") or "").strip()
        mclass = str(props.get("media.class") or "").strip()
        if not name or name.startswith("pidsp.") or mclass not in ("Audio/Sink", "Audio/Source"):
            continue

        raw_card_num = props.get("alsa.card")
        if raw_card_num is None:
            raw_card_num = props.get("api.alsa.pcm.card")
        if raw_card_num is None:
            raw_card_num = props.get("api.alsa.card")
        card_num = str(raw_card_num).strip() if raw_card_num is not None else ""

        # Prefer /proc/asound/cards short ID FIRST — PipeWire's alsa.id is the PCM name ("USB Audio")
        card_id = str(
            num_to_id.get(card_num, "")
            or props.get("api.alsa.card.id")
            or props.get("alsa.card_id")
            or ""
        ).strip()

        dev_num = str(
            props.get("api.alsa.pcm.device")
            if props.get("api.alsa.pcm.device") is not None
            else (props.get("alsa.device") if props.get("alsa.device") is not None else "0")
        ).strip()

        desc = str(
            props.get("node.description")
            or props.get("node.nick")
            or num_to_desc.get(card_num, "")
            or name
        ).strip()

        driver_name = str(props.get("alsa.driver_name") or "").strip().lower()
        low_id = card_id.lower()
        low_all = f"{name} {desc} {card_id}".lower()
        if any(h in low_all for h in ("vc4hdmi", "hdmi", "dummy", "auto_null")):
            continue

        is_gadget = (
            driver_name == "libcomposite"
            or "uac2gadget" in low_id
            or "uac2_gadget" in low_id
            or "uac1gadget" in low_id
            or "1000480000.usb" in name.lower()
            or "uac2gadget" in name.lower()
        )

        entry = {
            "name": name,
            "desc": desc,
            "card_num": card_num or "999",
            "card_id": card_id,
            "device": dev_num or "0",
        }

        if mclass == "Audio/Sink":
            if is_gadget:
                result["gadget_sinks"].append(entry)
            else:
                result["hw_sinks"].append(entry)
        else:
            if is_gadget:
                result["gadget_sources"].append(entry)
            else:
                result["hw_sources"].append(entry)

    for key in result:
        result[key].sort(key=lambda e: (int(e["card_num"]) if e["card_num"].isdigit() else 999, e["name"]))

    return result


def _poll_pipewire_nodes(
    num_to_id: Dict[str, str],
    num_to_desc: Dict[str, str],
    wait_seconds: float = 6.0,
) -> Dict[str, List[Dict[str, str]]]:
    """Wait up to wait_seconds for WirePlumber to expose physical sinks/sources in pw-dump."""
    expect_hw = _has_physical_alsa_card(num_to_id, num_to_desc)
    deadline = time.monotonic() + wait_seconds
    nodes = _query_pipewire_nodes(num_to_id, num_to_desc)
    while expect_hw and not (nodes["hw_sinks"] or nodes["hw_sources"]) and time.monotonic() < deadline:
        time.sleep(0.5)
        nodes = _query_pipewire_nodes(num_to_id, num_to_desc)
    return nodes


def _pick_preferred_hw_node(nodes: List[Dict[str, str]]) -> Optional[str]:
    if not nodes:
        return None
    for node in nodes:
        low = f"{node['name']} {node['desc']}".lower()
        if "usb" in low or "dac" in low or "headphone" in low:
            return node["name"]
    return nodes[0]["name"]


def write_pipewire_conf(safe_mode: bool = False) -> bool:
    """Write minimal 99-pidsp.conf (no null sinks or loopback hops); persist quantum in Safe Mode."""
    PIPEWIRE_CONF.parent.mkdir(parents=True, exist_ok=True)
    if safe_mode:
        content = (
            "# Generated by pidsp-sync-services.py (Global Safe Mode ON)\n"
            "# Direct zero-loopback routing with locked 1024-sample quantum to avoid USB xruns.\n"
            "context.properties = {\n"
            "    default.clock.rate = 48000\n"
            "    default.clock.allowed-rates = [ 48000 ]\n"
            "    default.clock.quantum = 1024\n"
            "    default.clock.min-quantum = 1024\n"
            "    default.clock.max-quantum = 2048\n"
            "}\n"
        )
    else:
        content = (
            "# Generated by pidsp-sync-services.py\n"
            "# Direct zero-loopback routing: CamillaDSP connects to UAC2Gadget and physical\n"
            "# audio devices directly through PipeWire ALSA aliases in /etc/asound.conf.\n"
        )
    prev = PIPEWIRE_CONF.read_text(encoding="utf-8") if PIPEWIRE_CONF.exists() else ""
    if content == prev:
        return False
    PIPEWIRE_CONF.write_text(content, encoding="utf-8")
    return True


def _apply_safe_mode_runtime(safe_mode: bool) -> None:
    """Live-apply PipeWire quantum & CPU frequency governor without restarting PipeWire."""
    quantum = "1024" if safe_mode else "0"
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/pidsp-audio"
    try:
        subprocess.run(
            ["pw-metadata", "-n", "settings", "0", "clock.force-quantum", quantum],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        print(f"PipeWire clock.force-quantum -> {quantum}")
    except (FileNotFoundError, subprocess.SubprocessError, OSError) as exc:
        print(f"PipeWire metadata skipped: {exc}")

    governor = "performance" if safe_mode else "schedutil"
    gov_paths = sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_governor"))
    updated = 0
    for gp in gov_paths:
        try:
            gp.write_text(f"{governor}\n", encoding="utf-8")
            updated += 1
        except OSError:
            pass
    if gov_paths:
        print(f"CPU governor -> {governor} ({updated}/{len(gov_paths)} cores)")


def write_asound_conf(
    virtual_cables: list,
    pw_nodes: Dict[str, List[Dict[str, str]]],
    chain_configs: List[Dict],
    num_to_id: Dict[str, str],
    num_to_desc: Dict[str, str],
    fx_chain_ids: Optional[List[str]] = None,
) -> Dict[str, str]:
    default_out = _pick_preferred_hw_node(pw_nodes.get("hw_sinks", [])) or "-1"
    # Never fall back to "-1" for default_in when no physical mic exists (avoids hijacking UAC2Gadget!)
    default_in = _pick_preferred_hw_node(pw_nodes.get("hw_sources", []))

    lines = [
        "# Generated by pidsp-sync-services.py — direct zero-loopback PipeWire ALSA aliases",
        "pcm.!default {",
        "    type pipewire",
        '    playback_node "-1"',
        '    capture_node "-1"',
        "}",
        "",
        "ctl.!default {",
        "    type pipewire",
        "}",
        "",
        "pcm.pidsp_default_out {",
        "    type pipewire",
        f'    playback_node "{default_out}"',
        "}",
        "",
    ]

    if default_in:
        lines.extend(
            [
                "pcm.pidsp_default_in {",
                "    type pipewire",
                f'    capture_node "{default_in}"',
                "}",
                "",
            ]
        )

    defined_aliases = {"pidsp_default_out"}
    if default_in:
        defined_aliases.add("pidsp_default_in")

    # 1. Exact aliases for every discovered PipeWire hardware sink/source
    for node in pw_nodes.get("hw_sinks", []):
        if not node.get("card_id"):
            continue
        alias = f"pidsp_hw_{_sanitize_suffix(node['card_id'] + '_' + node['device'])}"
        if alias in defined_aliases:
            continue
        defined_aliases.add(alias)
        lines.extend(
            [
                f"pcm.{alias} {{",
                "    type pipewire",
                f'    playback_node "{node["name"]}"',
                "}",
                "",
            ]
        )

    for node in pw_nodes.get("hw_sources", []):
        if not node.get("card_id"):
            continue
        alias = f"pidsp_hw_{_sanitize_suffix(node['card_id'] + '_' + node['device'])}"
        if alias in defined_aliases:
            continue
        defined_aliases.add(alias)
        lines.extend(
            [
                f"pcm.{alias} {{",
                "    type pipewire",
                f'    capture_node "{node["name"]}"',
                "}",
                "",
            ]
        )

    # 2. Aliases for non-HDMI physical cards in /proc/asound/cards (if missed above)
    for cnum, cid in num_to_id.items():
        low = f"{cid} {num_to_desc.get(cnum, '')}".lower()
        if any(skip in low for skip in ("vc4hdmi", "hdmi", "uac2gadget", "uac2_gadget", "uac1gadget")):
            continue
        alias = f"pidsp_hw_{_sanitize_suffix(cid + '_0')}"
        if alias in defined_aliases:
            continue
        defined_aliases.add(alias)
        lines.extend(
            [
                f"pcm.{alias} {{",
                "    type pipewire",
                f'    playback_node "{default_out}"',
                "}",
                "",
            ]
        )

    # 3. Guarantee every pidsp_hw_* playback alias referenced by any chain exists (fallback to default_out)
    for cfg in chain_configs:
        devices = cfg.get("devices", {})
        pb_dev = str(devices.get("playback", {}).get("device") or "")
        if pb_dev.startswith("pidsp_hw_") and pb_dev not in defined_aliases:
            defined_aliases.add(pb_dev)
            lines.extend(
                [
                    f"pcm.{pb_dev} {{",
                    "    type pipewire",
                    f'    playback_node "{default_out}"',
                    "}",
                    "",
                ]
            )
        cap_dev = str(devices.get("capture", {}).get("device") or "")
        if default_in and cap_dev.startswith("pidsp_hw_") and cap_dev not in defined_aliases:
            defined_aliases.add(cap_dev)
            lines.extend(
                [
                    f"pcm.{cap_dev} {{",
                    "    type pipewire",
                    f'    capture_node "{default_in}"',
                    "}",
                    "",
                ]
            )

    # 4. Map virtual USB cables directly to UAC2Gadget PipeWire nodes (indexed separately per direction)
    from_host_fns = sorted(
        {
            (c.uac_function or "uac2.0").strip()
            for c in virtual_cables
            if c.enabled and c.direction == "from_host"
        }
    )
    to_host_fns = sorted(
        {
            (c.uac_function or "uac2.0").strip()
            for c in virtual_cables
            if c.enabled and c.direction != "from_host"
        }
    )

    gadget_sources = pw_nodes.get("gadget_sources", [])
    gadget_sinks = pw_nodes.get("gadget_sinks", [])

    for cable in virtual_cables:
        if not cable.enabled:
            continue
        alias = f"pidsp_{cable.id}"
        fn = (cable.uac_function or "uac2.0").strip()

        if cable.direction == "from_host":
            idx = from_host_fns.index(fn) if fn in from_host_fns else 0
            target = (
                gadget_sources[min(idx, len(gadget_sources) - 1)]["name"]
                if gadget_sources
                else "-1"
            )
            lines.extend(
                [
                    f"pcm.{alias} {{",
                    "    type pipewire",
                    f'    capture_node "{target}"',
                    "}",
                    "",
                ]
            )
        else:
            idx = to_host_fns.index(fn) if fn in to_host_fns else 0
            target = (
                gadget_sinks[min(idx, len(gadget_sinks) - 1)]["name"]
                if gadget_sinks
                else "-1"
            )
            lines.extend(
                [
                    f"pcm.{alias} {{",
                    "    type pipewire",
                    f'    playback_node "{target}"',
                    "}",
                    "",
                ]
            )

    # 5. Live PipeWire filter-chain FX rack playback aliases (only for chains with active hostable FX)
    for cid in (fx_chain_ids or []):
        alias = f"pidsp_fx_{cid}"
        if alias in defined_aliases:
            continue
        defined_aliases.add(alias)
        lines.extend(
            [
                f"pcm.{alias} {{",
                "    type pipewire",
                f'    playback_node "pidsp_fx_in_{cid}"',
                "}",
                "",
            ]
        )

    ASOUND_CONF.write_text("\n".join(lines), encoding="utf-8")

    # Build alias -> PipeWire target node map so FX racks route straight to each chain's real target
    alias_to_node: Dict[str, str] = {}
    cur_alias = ""
    for line in lines:
        m_a = re.match(r"^pcm\.([A-Za-z0-9_]+)\s*\{", line)
        if m_a:
            cur_alias = m_a.group(1)
            continue
        m_n = re.match(r'^\s*playback_node\s+"([^"]+)"', line)
        if m_n and cur_alias:
            alias_to_node[cur_alias] = m_n.group(1)
    return alias_to_node


def _validate_chain_yaml(path: Path) -> None:
    if not CDSP_BIN.exists():
        return
    try:
        proc = subprocess.run(
            [str(CDSP_BIN), "--check", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            print(f"  [check OK] {path.name}")
        else:
            msg = (proc.stderr or proc.stdout or "").strip().splitlines()
            print(f"  [check WARN] {path.name}: {msg[-1] if msg else 'invalid'}")
    except Exception as exc:
        print(f"  [check SKIP] {path.name}: {exc}")


def _wait_for_fx_node(chain_id: str, wait_seconds: float = 3.0) -> bool:
    target = f"pidsp_fx_in_{chain_id}"
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/pidsp-audio"
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        try:
            proc = subprocess.run(["pw-dump"], env=env, capture_output=True, text=True, timeout=3, check=False)
            if proc.returncode == 0 and target in proc.stdout:
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def _stop_stale_chain_units(active_ids: set[str]) -> None:
    for old_env in ENV_DIR.glob("*"):
        cid = old_env.name
        if cid not in active_ids:
            unit = f"pidsp-camilladsp@{cid}.service"
            subprocess.run(["systemctl", "disable", "--now", unit], check=False)
            old_env.unlink(missing_ok=True)
            fx_unit = f"pidsp-fx@{cid}.service"
            subprocess.run(["systemctl", "disable", "--now", fx_unit], check=False)
            (FX_DIR / f"{cid}.conf").unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--restart", action="store_true", help="Restart PipeWire & per-chain systemd units")
    args = parser.parse_args()

    state = load_state()
    devices_by_id = build_devices_index(state.virtual_cables)
    CHAINS_DIR.mkdir(parents=True, exist_ok=True)
    ENV_DIR.mkdir(parents=True, exist_ok=True)
    FX_DIR.mkdir(parents=True, exist_ok=True)

    safe_mode = bool(getattr(state, "global_safe_mode", False))
    pw_changed = write_pipewire_conf(safe_mode=safe_mode)
    print(f"Wrote {PIPEWIRE_CONF} (changed={pw_changed}, safe_mode={safe_mode})")

    _apply_safe_mode_runtime(safe_mode)

    num_to_id, num_to_desc = _load_alsa_card_map()
    pw_nodes = _poll_pipewire_nodes(num_to_id, num_to_desc, wait_seconds=6.0)
    print(f"ALSA cards: {num_to_id}")
    print(f"PipeWire hw_sinks: {[n['name'] + ' (' + n['card_id'] + ')' for n in pw_nodes['hw_sinks']]}")
    print(f"PipeWire hw_sources: {[n['name'] + ' (' + n['card_id'] + ')' for n in pw_nodes['hw_sources']]}")
    print(f"PipeWire gadget_sources (Win->Pi): {[n['name'] + ' (' + n['card_id'] + ')' for n in pw_nodes['gadget_sources']]}")
    print(f"PipeWire gadget_sinks (Pi->Win): {[n['name'] + ' (' + n['card_id'] + ')' for n in pw_nodes['gadget_sinks']]}")

    # Restore saved ear-safe hardware output volume & mute state
    vol_res = set_hw_volume(
        float(getattr(state, "global_volume", 40.0)),
        bool(getattr(state, "global_muted", False)),
    )
    print(f"Hardware output volume restored: {vol_res.get('volume')}% (muted={vol_res.get('muted')}, live={vol_res.get('live')})")

    chain_configs_direct: List[Dict] = []
    fx_chain_ids: List[str] = []
    for chain in state.chains:
        cfg_direct = generate_camilla_config(
            chain,
            devices_by_id,
            global_bypass=state.global_bypass,
            global_safe_mode=safe_mode,
            use_fx_sink=False,
        )
        chain_configs_direct.append(cfg_direct)
        if chain_has_live_fx(chain, global_bypass=state.global_bypass):
            fx_chain_ids.append(chain.id)

    alias_to_node = write_asound_conf(
        state.virtual_cables,
        pw_nodes,
        chain_configs_direct,
        num_to_id,
        num_to_desc,
        fx_chain_ids=fx_chain_ids,
    )
    print(f"Wrote {ASOUND_CONF} (live FX chains: {fx_chain_ids})")

    has_hw_mic = bool(pw_nodes.get("hw_sources"))
    active_ids = set()
    for chain, cfg_direct in zip(state.chains, chain_configs_direct):
        active_ids.add(chain.id)
        use_fx = chain.id in fx_chain_ids
        fx_conf_path = FX_DIR / f"{chain.id}.conf"
        fx_unit = f"pidsp-fx@{chain.id}.service"

        cap_dev = str(cfg_direct.get("devices", {}).get("capture", {}).get("device") or "")
        is_hw_mic_chain = cap_dev == "pidsp_default_in" or cap_dev.startswith("pidsp_hw_")

        if use_fx:
            pb_alias = str(cfg_direct.get("devices", {}).get("playback", {}).get("device") or "")
            real_target = alias_to_node.get(pb_alias, "-1")
            out_ch = max(1, len(chain.output_channels or [0, 1]))
            fx_conf = generate_filter_chain_conf(
                chain,
                target_node=real_target,
                out_channels=out_ch,
                global_bypass=state.global_bypass,
            )
            if fx_conf:
                fx_conf_path.write_text(fx_conf, encoding="utf-8")
                print(f"  [fx] Wrote {fx_conf_path} -> {real_target}")
                cfg = generate_camilla_config(
                    chain,
                    devices_by_id,
                    global_bypass=state.global_bypass,
                    global_safe_mode=safe_mode,
                    use_fx_sink=True,
                )
            else:
                use_fx = False
                cfg = cfg_direct
        else:
            cfg = cfg_direct
            fx_conf_path.unlink(missing_ok=True)

        out_path = CHAINS_DIR / f"{chain.id}.yml"
        out_path.write_text(dump_yaml(cfg), encoding="utf-8")

        env_path = ENV_DIR / chain.id
        env_path.write_text(
            f"CDSP_PORT={chain.camilladsp_port}\nCDSP_CONFIG={out_path}\n",
            encoding="utf-8",
        )
        print(f"Wrote {out_path} and {env_path} (port :{chain.camilladsp_port})")
        _validate_chain_yaml(out_path)

        if args.restart:
            unit = f"pidsp-camilladsp@{chain.id}.service"
            if is_hw_mic_chain and not has_hw_mic:
                print(f"  [skip] {chain.id}: no physical capture input connected (prevents hijacking Windows playback)")
                subprocess.run(["systemctl", "disable", "--now", fx_unit], check=False)
                subprocess.run(["systemctl", "disable", "--now", unit], check=False)
                continue
            if use_fx:
                subprocess.run(["systemctl", "enable", fx_unit], check=False)
                subprocess.run(["systemctl", "restart", fx_unit], check=False)
                _wait_for_fx_node(chain.id, wait_seconds=3.0)
            else:
                subprocess.run(["systemctl", "disable", "--now", fx_unit], check=False)
            subprocess.run(["systemctl", "enable", unit], check=False)
            subprocess.run(["systemctl", "restart", unit], check=False)

    if args.restart:
        _stop_stale_chain_units(active_ids)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
