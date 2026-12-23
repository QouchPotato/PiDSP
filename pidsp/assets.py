"""Asset manager for drag-and-drop HRIRs, dev plugins, and SoundID reference samples."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import tarfile
import wave
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import HRIR_DIR, PLUGINS_DIR, SAMPLES_DIR

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB per uploaded file

HRIR_EXTENSIONS = {".wav", ".flac"}
SAMPLE_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}
PLUGIN_SINGLE_EXTENSIONS = {".so", ".yml", ".yaml", ".json", ".vst3", ".dll"}
PLUGIN_ARCHIVE_EXTENSIONS = {".zip", ".tgz"}

SYSTEM_PLUGIN_DIRS = [
    ("lv2", Path("/usr/lib/lv2")),
    ("lv2", Path("/usr/lib/aarch64-linux-gnu/lv2")),
    ("lv2", Path("/usr/local/lib/lv2")),
    ("ladspa", Path("/usr/lib/ladspa")),
    ("ladspa", Path("/usr/lib/aarch64-linux-gnu/ladspa")),
    ("ladspa", Path("/usr/local/lib/ladspa")),
]

PLUGIN_UPLOAD_DIR = PLUGINS_DIR / "uploaded"
PLUGIN_BUNDLES_DIR = PLUGINS_DIR / "bundles"
PLUGIN_REGISTRY_FILE = PLUGINS_DIR / "registry.json"


def _ensure_asset_dirs() -> None:
    HRIR_DIR.mkdir(parents=True, exist_ok=True)
    PLUGIN_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    PLUGIN_BUNDLES_DIR.mkdir(parents=True, exist_ok=True)
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)


def sanitize_filename(filename: str, fallback: str = "upload") -> str:
    """Strip directory parts and restrict to safe filesystem characters."""
    base = Path(str(filename or "").replace("\\", "/")).name
    base = base.strip().lstrip(".")
    if not base or ".." in base:
        return fallback
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("_")
    return cleaned[:120] if cleaned else fallback


def _slugify(value: str, fallback: str = "plugin") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
    return slug[:48] if slug else fallback


def _wav_metadata(path: Path) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "channels": None,
        "sample_rate": None,
        "frames": None,
        "duration_ms": None,
        "sampwidth_bits": None,
    }
    if path.suffix.lower() != ".wav":
        return meta
    try:
        with wave.open(str(path), "rb") as wf:
            ch = wf.getnchannels()
            sr = wf.getframerate()
            frames = wf.getnframes()
            sw = wf.getsampwidth()
            meta["channels"] = ch
            meta["sample_rate"] = sr
            meta["frames"] = frames
            meta["sampwidth_bits"] = sw * 8
            meta["duration_ms"] = round((frames / sr) * 1000.0, 1) if sr > 0 else None
    except Exception:
        pass
    return meta


def _check_size(data: bytes) -> None:
    if not data:
        raise ValueError("Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise ValueError(f"File exceeds maximum allowed size ({mb} MB).")


# ================= HRIR LIBRARY =================


def list_hrir_items() -> List[Dict[str, Any]]:
    _ensure_asset_dirs()
    items: List[Dict[str, Any]] = []
    for path in sorted(HRIR_DIR.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file() or path.suffix.lower() not in HRIR_EXTENSIONS:
            continue
        stat = path.stat()
        meta = _wav_metadata(path)
        items.append(
            {
                "filename": path.name,
                "path": str(path),
                "size_bytes": stat.st_size,
                "format": path.suffix.lower().lstrip("."),
                **meta,
            }
        )
    return items


def save_hrir_file(filename: str, data: bytes) -> Dict[str, Any]:
    _ensure_asset_dirs()
    _check_size(data)
    safe_name = sanitize_filename(filename, fallback="hrir.wav")
    suffix = Path(safe_name).suffix.lower()
    if suffix not in HRIR_EXTENSIONS:
        raise ValueError("Only .wav and .flac HRIR files are supported.")
    target = (HRIR_DIR / safe_name).resolve()
    if target.parent != HRIR_DIR.resolve():
        raise ValueError("Invalid target filename.")
    target.write_bytes(data)
    stat = target.stat()
    return {
        "filename": target.name,
        "path": str(target),
        "size_bytes": stat.st_size,
        "format": suffix.lstrip("."),
        **_wav_metadata(target),
    }


def delete_hrir_file(filename: str) -> str:
    _ensure_asset_dirs()
    safe_name = sanitize_filename(filename, fallback="")
    if not safe_name:
        raise ValueError("Invalid HRIR filename.")
    target = (HRIR_DIR / safe_name).resolve()
    if target.parent != HRIR_DIR.resolve() or not target.is_file():
        raise FileNotFoundError(f"HRIR '{safe_name}' not found.")
    target.unlink()
    return safe_name


# ================= PLUGIN LIBRARY =================


def _load_plugin_registry() -> List[Dict[str, Any]]:
    _ensure_asset_dirs()
    if not PLUGIN_REGISTRY_FILE.exists():
        return []
    try:
        raw = json.loads(PLUGIN_REGISTRY_FILE.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_plugin_registry(entries: List[Dict[str, Any]]) -> None:
    _ensure_asset_dirs()
    PLUGIN_REGISTRY_FILE.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def _safe_extract_zip(data: bytes, dest_dir: Path) -> List[str]:
    dest_root = dest_dir.resolve()
    extracted: List[str] = []
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        for info in zf.infolist():
            member_name = info.filename.replace("\\", "/")
            if not member_name or member_name.startswith("/"):
                raise ValueError(f"Unsafe archive entry: {info.filename}")
            target = (dest_root / member_name).resolve()
            if dest_root not in target.parents and target != dest_root:
                raise ValueError(f"Archive path traversal blocked: {info.filename}")
        for info in zf.infolist():
            member_name = info.filename.replace("\\", "/")
            target = (dest_root / member_name).resolve()
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.append(member_name)
    return extracted


def _safe_extract_tar(data: bytes, dest_dir: Path) -> List[str]:
    dest_root = dest_dir.resolve()
    extracted: List[str] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        members = tf.getmembers()
        for member in members:
            member_name = member.name.replace("\\", "/")
            if not member_name or member_name.startswith("/"):
                raise ValueError(f"Unsafe archive entry: {member.name}")
            if member.issym() or member.islnk():
                raise ValueError(f"Symlink entries are not allowed: {member.name}")
            target = (dest_root / member_name).resolve()
            if dest_root not in target.parents and target != dest_root:
                raise ValueError(f"Archive path traversal blocked: {member.name}")
        for member in members:
            member_name = member.name.replace("\\", "/")
            target = (dest_root / member_name).resolve()
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.append(member_name)
    return extracted


def _scan_system_plugins() -> List[Dict[str, Any]]:
    if os.name == "nt":
        return []
    found: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for ptype, root in SYSTEM_PLUGIN_DIRS:
        if not root.is_dir():
            continue
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if ptype == "lv2" and entry.is_dir() and entry.name.endswith(".lv2"):
                key = f"lv2:{entry.name}"
                if key in seen:
                    continue
                seen.add(key)
                found.append(
                    {
                        "id": f"sys_{_slugify(entry.name)}",
                        "name": entry.name[:-4],
                        "plugin_type": "lv2",
                        "uri_or_file": str(entry),
                        "source": "system",
                        "detail": "System LV2 bundle",
                        "size_bytes": None,
                    }
                )
            elif ptype == "ladspa" and entry.is_file() and entry.suffix.lower() == ".so":
                key = f"ladspa:{entry.name}"
                if key in seen:
                    continue
                seen.add(key)
                found.append(
                    {
                        "id": f"sys_{_slugify(entry.stem)}",
                        "name": entry.stem,
                        "plugin_type": "ladspa",
                        "uri_or_file": str(entry),
                        "source": "system",
                        "detail": "System LADSPA shared library",
                        "size_bytes": entry.stat().st_size,
                    }
                )
            if len(found) >= 120:
                return found
    return found


def list_plugin_library() -> Dict[str, Any]:
    uploaded = _load_plugin_registry()
    system = _scan_system_plugins()
    return {
        "uploaded": uploaded,
        "system": system,
        "plugins_dir": str(PLUGINS_DIR),
    }


def save_plugin_upload(
    filename: str,
    data: bytes,
    display_name: Optional[str] = None,
    plugin_type: Optional[str] = None,
    detail: Optional[str] = None,
) -> Dict[str, Any]:
    _ensure_asset_dirs()
    _check_size(data)
    safe_name = sanitize_filename(filename, fallback="plugin.so")
    lower = safe_name.lower()
    is_targz = lower.endswith(".tar.gz")
    ext = ".tar.gz" if is_targz else Path(safe_name).suffix.lower()

    if ext not in PLUGIN_SINGLE_EXTENSIONS and ext not in PLUGIN_ARCHIVE_EXTENSIONS and not is_targz:
        raise ValueError(
            "Unsupported plugin format. Upload .so, .zip, .tar.gz, .tgz, .vst3, .yml, .yaml, or .json."
        )

    from .plugins import inspect_plugin_binary, introspect_ladspa_file, invalidate_catalog_cache

    # Binary architecture / format check before saving single files
    bin_info: Dict[str, Any] = {"format": "unknown", "arch": "unknown", "compatible": True, "warning": ""}
    if not (is_targz or ext in PLUGIN_ARCHIVE_EXTENSIONS):
        bin_info = inspect_plugin_binary(data, safe_name)
        if bin_info["format"] == "windows_vst_dll":
            raise ValueError(bin_info["warning"])
        if bin_info["format"] == "native_so" and not bin_info["compatible"] and os.name != "nt":
            raise ValueError(bin_info["warning"])

    registry = _load_plugin_registry()
    existing_ids = {item.get("id", "") for item in registry}
    stem = safe_name[:-7] if is_targz else Path(safe_name).stem
    base_slug = _slugify(display_name or stem, fallback="plugin")
    plugin_id = base_slug
    n = 2
    while plugin_id in existing_ids:
        plugin_id = f"{base_slug}_{n}"
        n += 1

    inferred_type = plugin_type if plugin_type in {"ladspa", "lv2", "vst3", "camilla", "custom"} else None
    extracted_files: List[str] = []
    auto_label = ""

    if is_targz or ext in PLUGIN_ARCHIVE_EXTENSIONS:
        bundle_dir = (PLUGIN_BUNDLES_DIR / plugin_id).resolve()
        if PLUGIN_BUNDLES_DIR.resolve() not in bundle_dir.parents:
            raise ValueError("Invalid bundle destination.")
        bundle_dir.mkdir(parents=True, exist_ok=True)
        try:
            if ext == ".zip":
                extracted_files = _safe_extract_zip(data, bundle_dir)
            else:
                extracted_files = _safe_extract_tar(data, bundle_dir)
        except Exception as exc:
            shutil.rmtree(bundle_dir, ignore_errors=True)
            raise ValueError(f"Failed to extract plugin archive: {exc}") from exc

        if inferred_type is None:
            has_ttl = any(f.lower().endswith(".ttl") for f in extracted_files)
            has_vst3 = any(".vst3" in f.lower() for f in extracted_files)
            inferred_type = "lv2" if has_ttl else ("vst3" if has_vst3 else "custom")
        stored_path = str(bundle_dir)
        auto_detail = (
            "VST3 bundle stored — use LV2/LADSPA for live PipeWire FX"
            if inferred_type == "vst3"
            else f"Bundle ({len(extracted_files)} files)"
        )
    else:
        target = (PLUGIN_UPLOAD_DIR / safe_name).resolve()
        if target.parent != PLUGIN_UPLOAD_DIR.resolve():
            raise ValueError("Invalid plugin filename.")
        target.write_bytes(data)
        if inferred_type is None:
            if ext == ".vst3":
                inferred_type = "vst3"
            elif ext == ".so":
                inferred_type = "ladspa"
            elif ext in {".yml", ".yaml", ".json"}:
                inferred_type = "camilla"
            else:
                inferred_type = "custom"
        stored_path = str(target)
        auto_detail = bin_info["warning"] or f"Uploaded {ext.lstrip('.').upper()} plugin"
        if inferred_type == "ladspa" and os.name != "nt":
            found = introspect_ladspa_file(target)
            if found:
                auto_label = found[0].get("label", "")
                pcount = len(found[0].get("params", []))
                auto_detail = f"LADSPA · {found[0]['name']} · {pcount} adjustable control(s)"

    entry = {
        "id": plugin_id,
        "name": (display_name or stem).strip()[:64],
        "plugin_type": inferred_type,
        "filename": safe_name,
        "uri_or_file": stored_path,
        "label": auto_label,
        "source": "uploaded",
        "detail": (detail or auto_detail).strip()[:200],
        "size_bytes": len(data),
        "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    registry.append(entry)
    _save_plugin_registry(registry)
    invalidate_catalog_cache()
    return entry


def delete_uploaded_plugin(plugin_id: str) -> str:
    _ensure_asset_dirs()
    registry = _load_plugin_registry()
    match = next((item for item in registry if item.get("id") == plugin_id), None)
    if match is None:
        raise FileNotFoundError(f"Uploaded plugin '{plugin_id}' not found.")

    stored = match.get("uri_or_file", "")
    if stored:
        p = Path(stored).resolve()
        root = PLUGINS_DIR.resolve()
        if root in p.parents:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.is_file():
                p.unlink(missing_ok=True)

    updated = [item for item in registry if item.get("id") != plugin_id]
    _save_plugin_registry(updated)
    return plugin_id


# ================= REFERENCE SAMPLES =================


def list_samples() -> List[Dict[str, Any]]:
    _ensure_asset_dirs()
    items: List[Dict[str, Any]] = []
    for path in sorted(SAMPLES_DIR.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file() or path.suffix.lower() not in SAMPLE_EXTENSIONS:
            continue
        stat = path.stat()
        meta = _wav_metadata(path)
        items.append(
            {
                "filename": path.name,
                "url": f"/api/assets/samples/{path.name}",
                "size_bytes": stat.st_size,
                "format": path.suffix.lower().lstrip("."),
                **meta,
            }
        )
    return items


def save_sample(filename: str, data: bytes) -> Dict[str, Any]:
    _ensure_asset_dirs()
    _check_size(data)
    safe_name = sanitize_filename(filename, fallback="sample.wav")
    suffix = Path(safe_name).suffix.lower()
    if suffix not in SAMPLE_EXTENSIONS:
        raise ValueError("Unsupported audio format. Use .wav, .mp3, .flac, .ogg, or .m4a.")
    target = (SAMPLES_DIR / safe_name).resolve()
    if target.parent != SAMPLES_DIR.resolve():
        raise ValueError("Invalid sample filename.")
    target.write_bytes(data)
    stat = target.stat()
    return {
        "filename": target.name,
        "url": f"/api/assets/samples/{target.name}",
        "size_bytes": stat.st_size,
        "format": suffix.lstrip("."),
        **_wav_metadata(target),
    }


def get_sample_path(filename: str) -> Path:
    _ensure_asset_dirs()
    safe_name = sanitize_filename(filename, fallback="")
    if not safe_name:
        raise ValueError("Invalid sample filename.")
    target = (SAMPLES_DIR / safe_name).resolve()
    if target.parent != SAMPLES_DIR.resolve() or not target.is_file():
        raise FileNotFoundError(f"Sample '{safe_name}' not found.")
    return target


def delete_sample(filename: str) -> str:
    target = get_sample_path(filename)
    target.unlink()
    return target.name
