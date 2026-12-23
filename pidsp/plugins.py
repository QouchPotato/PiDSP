"""Live LV2/LADSPA plugin introspection, PipeWire filter-chain hosting & zero-drop param control.

Features:
- Pure-Python binary/ELF/PE inspection so uploaded plugins get clear architecture/format
  feedback (e.g. Windows x86/x64 .dll VSTs vs native ARM64/x86_64 LV2/LADSPA .so plugins).
- Full LADSPA parameter introspection via ctypes (ladspa_descriptor).
- Full LV2 parameter introspection via ctypes (liblilv-0.so.0).
- PipeWire filter-chain config generator supporting both stereo and mono-on-stereo plugins.
- Zero-drop live parameter updates via `pw-cli set-param <node_id> Props ...`.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import platform
import re
import struct
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import PLUGINS_DIR
from .models import DSPChain, PluginSlot

# Multi-arch plugin search paths
LADSPA_DIRS = [
    PLUGINS_DIR / "uploaded",
    Path("/usr/lib/ladspa"),
    Path("/usr/lib/aarch64-linux-gnu/ladspa"),
    Path("/usr/lib/arm-linux-gnueabihf/ladspa"),
    Path("/usr/lib/x86_64-linux-gnu/ladspa"),
    Path("/usr/local/lib/ladspa"),
]
LV2_DIRS = [
    PLUGINS_DIR / "bundles",
    Path("/usr/lib/lv2"),
    Path("/usr/lib/aarch64-linux-gnu/lv2"),
    Path("/usr/lib/arm-linux-gnueabihf/lv2"),
    Path("/usr/lib/x86_64-linux-gnu/lv2"),
    Path("/usr/local/lib/lv2"),
]

# LADSPA port descriptor bit flags
_LADSPA_PORT_INPUT = 0x1
_LADSPA_PORT_OUTPUT = 0x2
_LADSPA_PORT_CONTROL = 0x4
_LADSPA_PORT_AUDIO = 0x8

# LADSPA hint descriptor flags
_LADSPA_HINT_BOUNDED_BELOW = 0x1
_LADSPA_HINT_BOUNDED_ABOVE = 0x2
_LADSPA_HINT_TOGGLED = 0x4
_LADSPA_HINT_SAMPLE_RATE = 0x8
_LADSPA_HINT_LOGARITHMIC = 0x10
_LADSPA_HINT_INTEGER = 0x20
_LADSPA_HINT_DEFAULT_MASK = 0x3C0
_LADSPA_HINT_DEFAULT_MINIMUM = 0x40
_LADSPA_HINT_DEFAULT_LOW = 0x80
_LADSPA_HINT_DEFAULT_MIDDLE = 0xC0
_LADSPA_HINT_DEFAULT_HIGH = 0x100
_LADSPA_HINT_DEFAULT_MAXIMUM = 0x140
_LADSPA_HINT_DEFAULT_0 = 0x200
_LADSPA_HINT_DEFAULT_1 = 0x240
_LADSPA_HINT_DEFAULT_100 = 0x280
_LADSPA_HINT_DEFAULT_440 = 0x2C0

_ELF_MACHINE_MAP = {
    3: "x86",
    40: "armhf",
    62: "x86_64",
    183: "aarch64",
}

RECOMMENDED_FX_SPECS: List[Dict[str, str]] = [
    {
        "uri": "urn:zamaudio:ZamCompX2",
        "name": "ZamCompX2",
        "badge": "ReaComp-style",
        "desc": "Stereo compressor with attack/release/knee/ratio/threshold/makeup.",
    },
    {
        "uri": "http://lsp-plug.in/plugins/lv2/compressor_stereo",
        "name": "LSP Compressor Stereo",
        "badge": "Pro Comp",
        "desc": "Precision studio stereo compressor with lookahead and knee.",
    },
    {
        "uri": "http://lsp-plug.in/plugins/lv2/gott_compressor_stereo",
        "name": "LSP GOTT Compressor Stereo",
        "badge": "Multiband",
        "desc": "Upward/downward multiband compressor great for games & podcasts.",
    },
    {
        "uri": "urn:zamaudio:ZamGateX2",
        "name": "ZamGateX2",
        "badge": "Noise Gate",
        "desc": "Clean stereo noise gate for mic and stream cleanup.",
    },
    {
        "uri": "http://calf.sourceforge.net/plugins/Deesser",
        "name": "Calf Deesser",
        "badge": "Vocal FX",
        "desc": "Tames harsh sibilance on microphones and voice chat.",
    },
    {
        "uri": "urn:zamaudio:ZaMaximX2",
        "name": "ZaMaximX2",
        "badge": "Maximizer",
        "desc": "Transparent stereo peak limiter / loudness maximizer.",
    },
    {
        "uri": "urn:zamaudio:ZamDynamicEQ",
        "name": "ZamDynamicEQ",
        "badge": "Dynamic EQ",
        "desc": "Frequency-dependent dynamic EQ for taming harsh resonances.",
    },
    {
        "uri": "urn:zamaudio:ZamTube",
        "name": "ZamTube",
        "badge": "Warmth",
        "desc": "Analog tube saturation / harmonic warmth.",
    },
]

_CATALOG_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_CACHE_TTL_S = 30.0


def host_arch() -> str:
    m = platform.machine().lower()
    if m in ("aarch64", "arm64"):
        return "aarch64"
    if m in ("armv7l", "armv6l", "armhf"):
        return "armhf"
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("i386", "i686", "x86"):
        return "x86"
    return m or "unknown"


def _slugify(value: str, fallback: str = "fx") -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")[:40] or fallback


def inspect_plugin_binary(data: bytes, filename: str) -> Dict[str, Any]:
    """Inspect binary magic bytes & ELF architecture for uploaded plugin files."""
    lower = str(filename or "").lower()
    native = host_arch()

    if lower.endswith(".dll") or (len(data) >= 2 and data[:2] == b"MZ"):
        return {
            "format": "windows_vst_dll",
            "arch": "windows_pe",
            "compatible": False,
            "warning": (
                f"'{filename}' is a Windows VST DLL (PE format), which cannot run natively on "
                f"{native} Linux. Use a native {native} LV2 or LADSPA plugin instead — e.g. "
                "ZamCompX2 or LSP Compressor Stereo (already installed for ReaComp-style compression)."
            ),
        }

    if len(data) >= 20 and data[:4] == b"\x7fELF":
        endian = "<" if data[5] == 1 else ">"
        e_machine = struct.unpack(f"{endian}H", data[18:20])[0]
        elf_arch = _ELF_MACHINE_MAP.get(e_machine, f"elf_{e_machine}")
        compatible = os.name != "nt" and elf_arch == native
        fmt = "vst3" if ".vst3" in lower else "native_so"
        warning = ""
        if os.name != "nt" and not compatible:
            warning = (
                f"'{filename}' is compiled for {elf_arch}, but this host is {native}. "
                f"Please upload a native {native} LV2/LADSPA build."
            )
        return {
            "format": fmt,
            "arch": elf_arch,
            "compatible": compatible,
            "warning": warning,
        }

    if lower.endswith(".vst3"):
        return {
            "format": "vst3",
            "arch": "unknown",
            "compatible": False,
            "warning": (
                "VST3 bundles are stored for reference, but PiDSP's real-time PipeWire FX host "
                "currently runs native LV2 and LADSPA plugins with live adjustable knobs."
            ),
        }

    return {"format": "unknown", "arch": "unknown", "compatible": True, "warning": ""}


def _elf_arch_of_file(path: Path) -> Optional[str]:
    try:
        with open(path, "rb") as f:
            hdr = f.read(20)
        if len(hdr) >= 20 and hdr[:4] == b"\x7fELF":
            endian = "<" if hdr[5] == 1 else ">"
            e_machine = struct.unpack(f"{endian}H", hdr[18:20])[0]
            return _ELF_MACHINE_MAP.get(e_machine, f"elf_{e_machine}")
    except OSError:
        return None
    return None


def _is_native_so(path: Path) -> bool:
    if os.name == "nt":
        return False
    arch = _elf_arch_of_file(path)
    return arch == host_arch()


def _safe_float(val: Any, fallback: float = 0.0) -> float:
    try:
        f = float(val)
        return round(f, 4) if math.isfinite(f) else fallback
    except (TypeError, ValueError):
        return fallback


# ================= LADSPA INTROSPECTION (ctypes) =================


class _LADSPA_PortRangeHint(ctypes.Structure):
    _fields_ = [
        ("HintDescriptor", ctypes.c_int),
        ("LowerBound", ctypes.c_float),
        ("UpperBound", ctypes.c_float),
    ]


class _LADSPA_Descriptor(ctypes.Structure):
    _fields_ = [
        ("UniqueID", ctypes.c_ulong),
        ("Label", ctypes.c_char_p),
        ("Properties", ctypes.c_int),
        ("Name", ctypes.c_char_p),
        ("Maker", ctypes.c_char_p),
        ("Copyright", ctypes.c_char_p),
        ("PortCount", ctypes.c_ulong),
        ("PortDescriptors", ctypes.POINTER(ctypes.c_int)),
        ("PortNames", ctypes.POINTER(ctypes.c_char_p)),
        ("PortRangeHints", ctypes.POINTER(_LADSPA_PortRangeHint)),
    ]


def _ladspa_default(hint: int, lo: float, hi: float) -> float:
    dmask = hint & _LADSPA_HINT_DEFAULT_MASK
    if dmask == _LADSPA_HINT_DEFAULT_MINIMUM:
        return lo
    if dmask == _LADSPA_HINT_DEFAULT_MAXIMUM:
        return hi
    if dmask == _LADSPA_HINT_DEFAULT_0:
        return 0.0
    if dmask == _LADSPA_HINT_DEFAULT_1:
        return 1.0
    if dmask == _LADSPA_HINT_DEFAULT_100:
        return 100.0
    if dmask == _LADSPA_HINT_DEFAULT_440:
        return 440.0
    is_log = bool(hint & _LADSPA_HINT_LOGARITHMIC) and lo > 0 and hi > 0
    if dmask == _LADSPA_HINT_DEFAULT_LOW:
        return (lo ** 0.75) * (hi ** 0.25) if is_log else lo * 0.75 + hi * 0.25
    if dmask == _LADSPA_HINT_DEFAULT_MIDDLE:
        return math.sqrt(lo * hi) if is_log else (lo + hi) * 0.5
    if dmask == _LADSPA_HINT_DEFAULT_HIGH:
        return (lo ** 0.25) * (hi ** 0.75) if is_log else lo * 0.25 + hi * 0.75
    return 0.0 if (lo <= 0.0 <= hi) else (lo + hi) * 0.5


def introspect_ladspa_file(so_path: Path) -> List[Dict[str, Any]]:
    """Return list of plugin descriptors inside a native LADSPA .so library."""
    if not so_path.is_file() or not _is_native_so(so_path):
        return []
    try:
        lib = ctypes.CDLL(str(so_path))
        fn = getattr(lib, "ladspa_descriptor", None)
        if fn is None:
            return []
        fn.argtypes = [ctypes.c_ulong]
        fn.restype = ctypes.POINTER(_LADSPA_Descriptor)
    except OSError:
        return []

    results: List[Dict[str, Any]] = []
    idx = 0
    while idx < 128:
        ptr = fn(idx)
        if not ptr:
            break
        desc = ptr.contents
        label = (desc.Label or b"").decode("utf-8", errors="ignore").strip()
        name = (desc.Name or b"").decode("utf-8", errors="ignore").strip() or label
        maker = (desc.Maker or b"").decode("utf-8", errors="ignore").strip()
        aud_in: List[str] = []
        aud_out: List[str] = []
        params: List[Dict[str, Any]] = []

        for p_i in range(int(desc.PortCount)):
            pd = int(desc.PortDescriptors[p_i])
            pname = (desc.PortNames[p_i] or b"").decode("utf-8", errors="ignore").strip()
            h = desc.PortRangeHints[p_i]
            hdesc = int(h.HintDescriptor)
            if (pd & _LADSPA_PORT_AUDIO) and (pd & _LADSPA_PORT_INPUT):
                aud_in.append(pname or f"in_{p_i}")
            elif (pd & _LADSPA_PORT_AUDIO) and (pd & _LADSPA_PORT_OUTPUT):
                aud_out.append(pname or f"out_{p_i}")
            elif (pd & _LADSPA_PORT_CONTROL) and (pd & _LADSPA_PORT_INPUT):
                is_toggle = bool(hdesc & _LADSPA_HINT_TOGGLED)
                is_int = bool(hdesc & _LADSPA_HINT_INTEGER)
                is_log = bool(hdesc & _LADSPA_HINT_LOGARITHMIC)
                lo = _safe_float(h.LowerBound, 0.0) if (hdesc & _LADSPA_HINT_BOUNDED_BELOW) else 0.0
                hi = _safe_float(h.UpperBound, 1.0) if (hdesc & _LADSPA_HINT_BOUNDED_ABOVE) else max(1.0, lo + 1.0)
                if hdesc & _LADSPA_HINT_SAMPLE_RATE:
                    lo *= 48000.0
                    hi *= 48000.0
                if is_toggle:
                    lo, hi = 0.0, 1.0
                if hi <= lo:
                    hi = lo + 1.0
                dval = _safe_float(_ladspa_default(hdesc, lo, hi), lo)
                dval = max(lo, min(hi, dval))
                params.append(
                    {
                        "key": pname,
                        "label": pname,
                        "min": round(lo, 4),
                        "max": round(hi, 4),
                        "default": round(dval, 4),
                        "is_toggle": is_toggle,
                        "is_integer": is_int,
                        "is_log": is_log and lo > 0.0,
                    }
                )

        if aud_in and aud_out:
            results.append(
                {
                    "id": f"ladspa_{_slugify(so_path.stem)}_{_slugify(label)}",
                    "name": name,
                    "maker": maker,
                    "plugin_type": "ladspa",
                    "uri_or_file": str(so_path),
                    "label": label,
                    "audio_inputs": aud_in,
                    "audio_outputs": aud_out,
                    "in_count": len(aud_in),
                    "out_count": len(aud_out),
                    "params": params,
                    "hostable": True,
                }
            )
        idx += 1
    return results


# ================= LV2 INTROSPECTION (liblilv) =================


def _load_lilv() -> Optional[Any]:
    if os.name == "nt":
        return None
    for lib_name in ("liblilv-0.so.0", "liblilv-0.so"):
        try:
            lilv = ctypes.CDLL(lib_name)
            lilv.lilv_world_new.restype = ctypes.c_void_p
            lilv.lilv_world_free.argtypes = [ctypes.c_void_p]
            lilv.lilv_world_set_option.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
            lilv.lilv_world_load_all.argtypes = [ctypes.c_void_p]
            lilv.lilv_new_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            lilv.lilv_new_string.restype = ctypes.c_void_p
            lilv.lilv_new_uri.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            lilv.lilv_new_uri.restype = ctypes.c_void_p
            lilv.lilv_world_get_all_plugins.argtypes = [ctypes.c_void_p]
            lilv.lilv_world_get_all_plugins.restype = ctypes.c_void_p
            lilv.lilv_plugins_begin.argtypes = [ctypes.c_void_p]
            lilv.lilv_plugins_begin.restype = ctypes.c_void_p
            lilv.lilv_plugins_is_end.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lilv.lilv_plugins_is_end.restype = ctypes.c_bool
            lilv.lilv_plugins_next.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lilv.lilv_plugins_next.restype = ctypes.c_void_p
            lilv.lilv_plugins_get.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lilv.lilv_plugins_get.restype = ctypes.c_void_p
            lilv.lilv_plugin_get_uri.argtypes = [ctypes.c_void_p]
            lilv.lilv_plugin_get_uri.restype = ctypes.c_void_p
            lilv.lilv_plugin_get_name.argtypes = [ctypes.c_void_p]
            lilv.lilv_plugin_get_name.restype = ctypes.c_void_p
            lilv.lilv_node_as_uri.argtypes = [ctypes.c_void_p]
            lilv.lilv_node_as_uri.restype = ctypes.c_char_p
            lilv.lilv_node_as_string.argtypes = [ctypes.c_void_p]
            lilv.lilv_node_as_string.restype = ctypes.c_char_p
            lilv.lilv_node_as_float.argtypes = [ctypes.c_void_p]
            lilv.lilv_node_as_float.restype = ctypes.c_float
            lilv.lilv_plugin_get_num_ports.argtypes = [ctypes.c_void_p]
            lilv.lilv_plugin_get_num_ports.restype = ctypes.c_uint32
            lilv.lilv_plugin_get_port_by_index.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            lilv.lilv_plugin_get_port_by_index.restype = ctypes.c_void_p
            lilv.lilv_port_is_a.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            lilv.lilv_port_is_a.restype = ctypes.c_bool
            lilv.lilv_port_get_symbol.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lilv.lilv_port_get_symbol.restype = ctypes.c_void_p
            lilv.lilv_port_get_name.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lilv.lilv_port_get_name.restype = ctypes.c_void_p
            lilv.lilv_port_get_range.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            lilv.lilv_port_has_property.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            lilv.lilv_port_has_property.restype = ctypes.c_bool
            return lilv
        except OSError:
            continue
    return None


def _lv2_search_path() -> str:
    dirs: List[str] = []
    for d in LV2_DIRS:
        if d.is_dir():
            dirs.append(str(d))
            # Also include nested uploaded bundle directories containing *.lv2 subdirs
            if d == PLUGINS_DIR / "bundles":
                try:
                    for sub in d.iterdir():
                        if sub.is_dir() and any(c.name.endswith(".lv2") for c in sub.iterdir() if c.is_dir()):
                            dirs.append(str(sub))
                except OSError:
                    pass
    return ":".join(dirs)


def introspect_lv2_catalog() -> List[Dict[str, Any]]:
    """Discover all audio-processing LV2 plugins and their control parameters via liblilv."""
    lilv = _load_lilv()
    if lilv is None:
        return []

    lv2_path = _lv2_search_path()
    world = lilv.lilv_world_new()
    if not world:
        return []

    results: List[Dict[str, Any]] = []
    try:
        if lv2_path:
            opt_node = lilv.lilv_new_string(world, lv2_path.encode("utf-8"))
            lilv.lilv_world_set_option(world, b"http://drobilla.net/ns/lilv#lv2-path", opt_node)
        lilv.lilv_world_load_all(world)

        u_in = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/lv2core#InputPort")
        u_out = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/lv2core#OutputPort")
        u_ctrl = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/lv2core#ControlPort")
        u_aud = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/lv2core#AudioPort")
        u_tog = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/lv2core#toggled")
        u_int = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/lv2core#integer")
        u_log = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/port-props#logarithmic")
        u_not_on_gui = lilv.lilv_new_uri(world, b"http://lv2plug.in/ns/port-props#notOnGUI")

        plugins = lilv.lilv_world_get_all_plugins(world)
        it = lilv.lilv_plugins_begin(plugins)
        while not lilv.lilv_plugins_is_end(plugins, it):
            pl = lilv.lilv_plugins_get(plugins, it)
            it = lilv.lilv_plugins_next(plugins, it)

            uri_node = lilv.lilv_plugin_get_uri(pl)
            name_node = lilv.lilv_plugin_get_name(pl)
            uri = (lilv.lilv_node_as_uri(uri_node) or b"").decode("utf-8", errors="ignore").strip()
            name = (lilv.lilv_node_as_string(name_node) or b"").decode("utf-8", errors="ignore").strip() or uri
            if not uri:
                continue

            aud_in: List[str] = []
            aud_out: List[str] = []
            params: List[Dict[str, Any]] = []
            nports = int(lilv.lilv_plugin_get_num_ports(pl))

            for p_i in range(nports):
                pt = lilv.lilv_plugin_get_port_by_index(pl, p_i)
                sym_node = lilv.lilv_port_get_symbol(pl, pt)
                lbl_node = lilv.lilv_port_get_name(pl, pt)
                sym = (lilv.lilv_node_as_string(sym_node) or b"").decode("utf-8", errors="ignore").strip()
                lbl = (lilv.lilv_node_as_string(lbl_node) or b"").decode("utf-8", errors="ignore").strip() or sym

                if lilv.lilv_port_is_a(pl, pt, u_aud):
                    if lilv.lilv_port_is_a(pl, pt, u_in):
                        aud_in.append(sym)
                    elif lilv.lilv_port_is_a(pl, pt, u_out):
                        aud_out.append(sym)
                elif lilv.lilv_port_is_a(pl, pt, u_ctrl) and lilv.lilv_port_is_a(pl, pt, u_in):
                    if lilv.lilv_port_has_property(pl, pt, u_not_on_gui):
                        continue
                    d_n, mn_n, mx_n = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
                    lilv.lilv_port_get_range(pl, pt, ctypes.byref(d_n), ctypes.byref(mn_n), ctypes.byref(mx_n))
                    is_toggle = bool(lilv.lilv_port_has_property(pl, pt, u_tog))
                    is_int = bool(lilv.lilv_port_has_property(pl, pt, u_int))
                    is_log = bool(lilv.lilv_port_has_property(pl, pt, u_log))
                    lo = _safe_float(lilv.lilv_node_as_float(mn_n), 0.0) if mn_n.value else 0.0
                    hi = _safe_float(lilv.lilv_node_as_float(mx_n), 1.0) if mx_n.value else 1.0
                    dv = _safe_float(lilv.lilv_node_as_float(d_n), lo) if d_n.value else lo
                    if is_toggle:
                        lo, hi = 0.0, 1.0
                        dv = 1.0 if dv >= 0.5 else 0.0
                    if hi <= lo:
                        hi = lo + 1.0
                    dv = max(lo, min(hi, dv))
                    params.append(
                        {
                            "key": sym,
                            "label": lbl,
                            "min": round(lo, 4),
                            "max": round(hi, 4),
                            "default": round(dv, 4),
                            "is_toggle": is_toggle,
                            "is_integer": is_int,
                            "is_log": is_log and lo > 0.0,
                        }
                    )

            # Skip pure synths/analyzers without both audio input and audio output
            if not aud_in or not aud_out:
                continue

            results.append(
                {
                    "id": f"lv2_{_slugify(uri)}",
                    "name": name,
                    "plugin_type": "lv2",
                    "uri_or_file": uri,
                    "label": "",
                    "audio_inputs": aud_in,
                    "audio_outputs": aud_out,
                    "in_count": len(aud_in),
                    "out_count": len(aud_out),
                    "params": params,
                    "hostable": True,
                }
            )
    finally:
        lilv.lilv_world_free(world)

    results.sort(key=lambda item: item["name"].lower())
    return results


# ================= WINDOWS DEV PREVIEW STUB CATALOG =================


def _dev_preview_catalog() -> List[Dict[str, Any]]:
    return [
        {
            "id": "lv2_zamcompx2",
            "name": "ZamCompX2",
            "plugin_type": "lv2",
            "uri_or_file": "urn:zamaudio:ZamCompX2",
            "label": "",
            "audio_inputs": ["lv2_audio_in_1", "lv2_audio_in_2"],
            "audio_outputs": ["lv2_audio_out_1", "lv2_audio_out_2"],
            "in_count": 2,
            "out_count": 2,
            "hostable": True,
            "params": [
                {"key": "thr", "label": "Threshold", "min": -80.0, "max": 0.0, "default": -18.0, "is_toggle": False, "is_integer": False, "is_log": False},
                {"key": "rat", "label": "Ratio", "min": 1.0, "max": 20.0, "default": 4.0, "is_toggle": False, "is_integer": False, "is_log": False},
                {"key": "att", "label": "Attack", "min": 0.1, "max": 100.0, "default": 10.0, "is_toggle": False, "is_integer": False, "is_log": False},
                {"key": "rel", "label": "Release", "min": 1.0, "max": 500.0, "default": 80.0, "is_toggle": False, "is_integer": False, "is_log": False},
                {"key": "kn", "label": "Knee", "min": 0.0, "max": 8.0, "default": 0.0, "is_toggle": False, "is_integer": False, "is_log": False},
                {"key": "mak", "label": "Makeup", "min": 0.0, "max": 30.0, "default": 0.0, "is_toggle": False, "is_integer": False, "is_log": False},
            ],
        },
        {
            "id": "ladspa_rnnoise_preview",
            "name": "RNNoise Stereo (Preview)",
            "plugin_type": "ladspa",
            "uri_or_file": "librnnoise_ladspa.so",
            "label": "noise_suppressor_stereo",
            "audio_inputs": ["Input (L)", "Input (R)"],
            "audio_outputs": ["Output (L)", "Output (R)"],
            "in_count": 2,
            "out_count": 2,
            "hostable": True,
            "params": [
                {"key": "VAD Threshold (%)", "label": "VAD Threshold (%)", "min": 0.0, "max": 95.0, "default": 50.0, "is_toggle": False, "is_integer": False, "is_log": False},
                {"key": "VAD Grace Period (ms)", "label": "VAD Grace Period (ms)", "min": 0.0, "max": 1000.0, "default": 200.0, "is_toggle": False, "is_integer": False, "is_log": False},
            ],
        },
    ]


def invalidate_catalog_cache() -> None:
    _CATALOG_CACHE["ts"] = 0.0
    _CATALOG_CACHE["data"] = None


def get_plugin_catalog(force_refresh: bool = False) -> Dict[str, Any]:
    """Return cached catalog of all hostable native LV2/LADSPA plugins + recommended picks."""
    now = time.monotonic()
    if not force_refresh and _CATALOG_CACHE["data"] is not None and (now - _CATALOG_CACHE["ts"]) < _CACHE_TTL_S:
        return _CATALOG_CACHE["data"]

    if os.name == "nt":
        items = _dev_preview_catalog()
    else:
        items = introspect_lv2_catalog()
        seen_ladspa: set[str] = set()
        for d in LADSPA_DIRS:
            if not d.is_dir():
                continue
            try:
                so_files = sorted(d.glob("*.so"), key=lambda p: p.name.lower())
            except OSError:
                continue
            for so in so_files:
                if so.name in seen_ladspa:
                    continue
                seen_ladspa.add(so.name)
                # Skip gigantic multi-plugin suites already covered cleanly by LV2
                if so.name.startswith("lsp-plugins-"):
                    continue
                items.extend(introspect_ladspa_file(so))
        items.sort(key=lambda x: (0 if x["plugin_type"] == "lv2" else 1, x["name"].lower()))

    by_uri = {it["uri_or_file"]: it for it in items}
    recommended: List[Dict[str, Any]] = []
    for spec in RECOMMENDED_FX_SPECS:
        match = by_uri.get(spec["uri"])
        if match is not None:
            recommended.append(
                {
                    **spec,
                    "plugin_type": match["plugin_type"],
                    "uri_or_file": match["uri_or_file"],
                    "label": match.get("label", ""),
                    "param_count": len(match.get("params", [])),
                    "in_count": match["in_count"],
                    "out_count": match["out_count"],
                }
            )
    # Surface RNNoise automatically whenever installed natively
    for it in items:
        if "rnnoise" in it["name"].lower() or "rnnoise" in it["uri_or_file"].lower():
            recommended.insert(
                0,
                {
                    "uri": it["uri_or_file"],
                    "name": it["name"],
                    "badge": "AI Denoise",
                    "desc": "Real-time neural voice noise suppression.",
                    "plugin_type": it["plugin_type"],
                    "uri_or_file": it["uri_or_file"],
                    "label": it.get("label", ""),
                    "param_count": len(it.get("params", [])),
                    "in_count": it["in_count"],
                    "out_count": it["out_count"],
                },
            )
            break

    payload = {
        "host_arch": host_arch(),
        "total": len(items),
        "recommended": recommended,
        "catalog": [
            {
                "id": it["id"],
                "name": it["name"],
                "plugin_type": it["plugin_type"],
                "uri_or_file": it["uri_or_file"],
                "label": it.get("label", ""),
                "in_count": it["in_count"],
                "out_count": it["out_count"],
                "param_count": len(it.get("params", [])),
                "hostable": True,
            }
            for it in items
        ],
        "_full": items,
    }
    _CATALOG_CACHE["ts"] = now
    _CATALOG_CACHE["data"] = payload
    return payload


def describe_plugin_slot(slot: PluginSlot) -> Dict[str, Any]:
    """Resolve a PluginSlot to its full adjustable parameter schema (or non-hostable reason)."""
    if slot.plugin_type == "vst3":
        return {
            "hostable": False,
            "reason": "VST3 stored — PipeWire live FX hosts native LV2 & LADSPA plugins. Use an LV2/LADSPA version for adjustable real-time audio.",
            "params": [],
            "audio_inputs": [],
            "audio_outputs": [],
        }
    if slot.plugin_type not in ("lv2", "ladspa"):
        return {
            "hostable": False,
            "reason": f"'{slot.plugin_type}' slot is informational/YAML-only (not a live PipeWire LV2/LADSPA plugin).",
            "params": [],
            "audio_inputs": [],
            "audio_outputs": [],
        }

    cat = get_plugin_catalog()
    full_items: List[Dict[str, Any]] = cat.get("_full", [])
    ref = (slot.uri_or_file or "").strip()
    lbl = (slot.label or "").strip()

    match: Optional[Dict[str, Any]] = None
    if slot.plugin_type == "lv2":
        for it in full_items:
            if it["plugin_type"] == "lv2" and it["uri_or_file"] == ref:
                match = it
                break
        if match is None and ref:
            # Fuzzy fallback by name/slug
            low_name = slot.name.lower()
            for it in full_items:
                if it["plugin_type"] == "lv2" and it["name"].lower() == low_name:
                    match = it
                    break
    else:
        for it in full_items:
            if it["plugin_type"] != "ladspa":
                continue
            if (it["uri_or_file"] == ref or Path(it["uri_or_file"]).name == Path(ref).name) and (
                not lbl or it.get("label") == lbl
            ):
                match = it
                break
        if match is None and ref and os.name != "nt":
            p = Path(ref)
            if p.is_file():
                found = introspect_ladspa_file(p)
                if found:
                    match = next((x for x in found if not lbl or x["label"] == lbl), found[0])

    if match is None:
        return {
            "hostable": False,
            "reason": f"Plugin '{ref or slot.name}' not found on this host ({host_arch()}). Install the native LV2/LADSPA package or upload a {host_arch()} build.",
            "params": [],
            "audio_inputs": [],
            "audio_outputs": [],
        }

    saved = slot.params or {}
    params_out = []
    for p in match["params"]:
        key = p["key"]
        cur = saved[key] if key in saved else p["default"]
        try:
            cur_f = float(cur)
        except (TypeError, ValueError):
            cur_f = float(p["default"])
        cur_f = max(float(p["min"]), min(float(p["max"]), cur_f))
        params_out.append({**p, "value": round(cur_f, 4)})

    return {
        "hostable": True,
        "plugin_type": match["plugin_type"],
        "uri_or_file": match["uri_or_file"],
        "label": match.get("label", ""),
        "name": match["name"],
        "audio_inputs": match["audio_inputs"],
        "audio_outputs": match["audio_outputs"],
        "in_count": match["in_count"],
        "out_count": match["out_count"],
        "params": params_out,
    }


# ================= PIPEWIRE FILTER-CHAIN GENERATION & LIVE PARAM CONTROL =================


def get_chain_live_fx_slots(chain: DSPChain, global_bypass: bool = False) -> List[Tuple[int, PluginSlot, Dict[str, Any]]]:
    """Return ordered list of (slot_index, PluginSlot, schema) for enabled hostable FX."""
    if global_bypass or chain.bypass or not chain.enabled:
        return []
    out: List[Tuple[int, PluginSlot, Dict[str, Any]]] = []
    for idx, slot in enumerate(chain.plugins or []):
        if not slot.enabled:
            continue
        schema = describe_plugin_slot(slot)
        if schema.get("hostable"):
            out.append((idx, slot, schema))
    return out


def chain_has_live_fx(chain: DSPChain, global_bypass: bool = False) -> bool:
    return bool(get_chain_live_fx_slots(chain, global_bypass=global_bypass))


def _spa_quote(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def generate_filter_chain_conf(
    chain: DSPChain,
    target_node: str,
    out_channels: int = 2,
    global_bypass: bool = False,
) -> Optional[str]:
    """Generate a standalone PipeWire filter-chain .conf for one chain's live FX rack."""
    active_fx = get_chain_live_fx_slots(chain, global_bypass=global_bypass)
    if not active_fx:
        return None

    ch_count = 2 if out_channels >= 2 else 1
    nodes_lines: List[str] = []
    links_lines: List[str] = []

    prev_l: Optional[str] = None
    prev_r: Optional[str] = None
    first_in_l: Optional[str] = None
    first_in_r: Optional[str] = None

    for fx_pos, (_slot_idx, slot, schema) in enumerate(active_fx):
        ptype = schema["plugin_type"]
        plugin_ref = schema["uri_or_file"]
        label = schema.get("label", "")
        ain = schema["audio_inputs"]
        aout = schema["audio_outputs"]
        is_mono_plugin = len(ain) == 1 or len(aout) == 1

        ctrl_entries = []
        for p in schema.get("params", []):
            key = p["key"]
            val = slot.params.get(key, p["default"]) if slot.params else p["default"]
            ctrl_entries.append(f"{_spa_quote(key)} = {float(val):.4f}")
        ctrl_block = " ".join(ctrl_entries)

        def _emit_node(node_name: str) -> None:
            parts = [
                f"type = {ptype}",
                f"name = {_spa_quote(node_name)}",
                f"plugin = {_spa_quote(plugin_ref)}",
            ]
            if ptype == "ladspa" and label:
                parts.append(f"label = {_spa_quote(label)}")
            if ctrl_block:
                parts.append(f"control = {{ {ctrl_block} }}")
            nodes_lines.append("          { " + " ".join(parts) + " }")

        if ch_count == 2 and is_mono_plugin:
            n_l = f"fx_{fx_pos}_l"
            n_r = f"fx_{fx_pos}_r"
            _emit_node(n_l)
            _emit_node(n_r)
            in_l_port = f"{n_l}:{ain[0]}"
            in_r_port = f"{n_r}:{ain[0]}"
            out_l_port = f"{n_l}:{aout[0]}"
            out_r_port = f"{n_r}:{aout[0]}"
        elif ch_count == 2:
            n_st = f"fx_{fx_pos}"
            _emit_node(n_st)
            in_l_port = f"{n_st}:{ain[0]}"
            in_r_port = f"{n_st}:{ain[1] if len(ain) > 1 else ain[0]}"
            out_l_port = f"{n_st}:{aout[0]}"
            out_r_port = f"{n_st}:{aout[1] if len(aout) > 1 else aout[0]}"
        else:
            n_m = f"fx_{fx_pos}"
            _emit_node(n_m)
            in_l_port = f"{n_m}:{ain[0]}"
            in_r_port = in_l_port
            out_l_port = f"{n_m}:{aout[0]}"
            out_r_port = out_l_port

        if first_in_l is None:
            first_in_l = in_l_port
            first_in_r = in_r_port
        else:
            links_lines.append(f"          {{ output = {_spa_quote(prev_l)} input = {_spa_quote(in_l_port)} }}")
            if ch_count == 2 and prev_r and in_r_port:
                links_lines.append(f"          {{ output = {_spa_quote(prev_r)} input = {_spa_quote(in_r_port)} }}")

        prev_l = out_l_port
        prev_r = out_r_port

    if ch_count == 2:
        pos_str = "[ FL FR ]"
        inputs_str = f"[ {_spa_quote(first_in_l)} {_spa_quote(first_in_r)} ]"
        outputs_str = f"[ {_spa_quote(prev_l)} {_spa_quote(prev_r)} ]"
    else:
        pos_str = "[ MONO ]"
        inputs_str = f"[ {_spa_quote(first_in_l)} ]"
        outputs_str = f"[ {_spa_quote(prev_l)} ]"

    links_block = ""
    if links_lines:
        links_block = "\n        links = [\n" + "\n".join(links_lines) + "\n        ]"

    target_line = f"\n        target.object = {_spa_quote(target_node)}" if target_node and target_node != "-1" else ""
    sink_name = f"pidsp_fx_in_{chain.id}"
    out_name = f"pidsp_fx_out_{chain.id}"
    desc = f"PiDSP FX Rack ({chain.name})"

    return f"""# Generated by pidsp-sync-services.py — Live FX rack for chain '{chain.id}'
context.properties = {{
    log.level = 2
    default.clock.rate = {min(int(chain.sample_rate or 48000), 48000)}
}}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-filter-chain
    args = {{
      node.description = {_spa_quote(desc)}
      media.name       = {_spa_quote(desc)}
      filter.graph = {{
        nodes = [
{chr(10).join(nodes_lines)}
        ]{links_block}
        inputs  = {inputs_str}
        outputs = {outputs_str}
      }}
      audio.position = {pos_str}
      capture.props = {{
        node.name   = {_spa_quote(sink_name)}
        media.class = Audio/Sink
      }}
      playback.props = {{
        node.name    = {_spa_quote(out_name)}
        node.passive = true{target_line}
      }}
    }}
  }}
]
"""


def _find_fx_node_id(chain_id: str) -> Optional[int]:
    target_name = f"pidsp_fx_in_{chain_id}"
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/pidsp-audio"
    try:
        proc = subprocess.run(["pw-dump"], env=env, capture_output=True, text=True, timeout=4, check=False)
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        objs = json.loads(proc.stdout)
        for obj in objs:
            if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
                continue
            pr = obj.get("info", {}).get("props", {}) or {}
            if pr.get("node.name") == target_name:
                return int(obj["id"])
    except Exception:
        return None
    return None


def apply_live_plugin_params(
    chain: DSPChain,
    slot_id: str,
    params_update: Dict[str, float],
    global_bypass: bool = False,
) -> Dict[str, Any]:
    """Push parameter changes live to a running PipeWire filter-chain node (zero audio drop)."""
    if os.name == "nt":
        return {"live_updated": False, "reason": "dev preview"}

    active_fx = get_chain_live_fx_slots(chain, global_bypass=global_bypass)
    fx_pos = -1
    schema: Optional[Dict[str, Any]] = None
    for pos, (_idx, slot, sc) in enumerate(active_fx):
        if slot.id == slot_id:
            fx_pos = pos
            schema = sc
            break
    if fx_pos < 0 or schema is None:
        return {"live_updated": False, "reason": "slot not active in live FX rack"}

    node_id = _find_fx_node_id(chain.id)
    if node_id is None:
        return {"live_updated": False, "reason": "FX node offline (save/sync starting)"}

    out_ch = max(1, len(chain.output_channels or [0, 1]))
    ain = schema["audio_inputs"]
    aout = schema["audio_outputs"]
    is_mono_plugin = len(ain) == 1 or len(aout) == 1
    node_names = [f"fx_{fx_pos}_l", f"fx_{fx_pos}_r"] if (out_ch >= 2 and is_mono_plugin) else [f"fx_{fx_pos}"]

    spa_pairs: List[str] = []
    applied: Dict[str, float] = {}
    for k, v in params_update.items():
        fv = _safe_float(v, 0.0)
        applied[k] = fv
        for nn in node_names:
            spa_pairs.append(f'{_spa_quote(f"{nn}:{k}")} {fv:.4f}')

    if not spa_pairs:
        return {"live_updated": False, "reason": "no params"}

    spa_arg = "{ params = [ " + " ".join(spa_pairs) + " ] }"
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/pidsp-audio"
    try:
        proc = subprocess.run(
            ["pw-cli", "set-param", str(node_id), "Props", spa_arg],
            env=env,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            return {"live_updated": True, "node_id": node_id, "applied": applied}
        return {"live_updated": False, "node_id": node_id, "reason": (proc.stderr or proc.stdout).strip()}
    except Exception as exc:
        return {"live_updated": False, "reason": str(exc)}
