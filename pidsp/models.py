"""Pydantic v2 data models for PiDSP multi-chain routing state and API payloads."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

FilterType = Literal[
    "Peaking",
    "Lowshelf",
    "Highshelf",
    "Highpass",
    "Lowpass",
    "Bandpass",
    "Notch",
]
PluginType = Literal["ladspa", "lv2", "vst3", "camilla", "custom"]
CableDirection = Literal["from_host", "to_host"]
DeviceKind = Literal["virtual_usb", "hardware"]
DeviceDirection = Literal["input", "output"]
ChainRole = Literal["playback", "microphone", "aux"]
USBMode = Literal["pc", "ps5"]


class PEQBand(BaseModel):
    id: int
    type: FilterType = "Peaking"
    freq: float = Field(ge=20.0, le=20000.0)
    gain: float = Field(default=0.0, ge=-24.0, le=24.0)
    q: float = Field(default=1.0, ge=0.1, le=20.0)
    enabled: bool = True


class PluginSlot(BaseModel):
    id: str
    name: str
    plugin_type: PluginType = "ladspa"
    uri_or_file: str = ""
    label: str = ""
    enabled: bool = True
    detail: str = ""
    params: Dict[str, Any] = Field(default_factory=dict)


class PluginParamsUpdate(BaseModel):
    params: Dict[str, float]


class VirtualCable(BaseModel):
    id: str
    name: str = Field(min_length=1, max_length=64)
    direction: CableDirection
    channels: int = Field(default=2, ge=1, le=8)
    sample_rate: int = Field(default=48000, ge=8000, le=192000)
    uac_function: str = Field(default="uac2.0", min_length=1, max_length=32)
    channel_offset: int = Field(default=0, ge=0, le=16)
    enabled: bool = True


class AudioDevice(BaseModel):
    id: str
    name: str
    kind: DeviceKind
    direction: DeviceDirection
    alsa_id: str
    channels: int = Field(default=2, ge=1, le=16)
    sample_rates: List[int] = Field(default_factory=lambda: [48000])
    available: bool = True
    detail: str = ""


class DSPChain(BaseModel):
    id: str
    name: str = Field(min_length=1, max_length=64)
    color: str = "#4da3ff"
    role: ChainRole = "playback"
    enabled: bool = True
    bypass: bool = False
    input_device_id: str
    output_device_id: str
    input_channels: List[int] = Field(default_factory=lambda: [0, 1])
    output_channels: List[int] = Field(default_factory=lambda: [0, 1])
    sample_rate: int = Field(default=48000, ge=8000, le=192000)
    chunksize: int = Field(default=512, ge=64, le=4096)
    camilladsp_port: int = Field(default=1234, ge=1024, le=65535)
    preamp_db: float = Field(default=-4.0, ge=-24.0, le=12.0)
    volume: float = Field(default=65.0, ge=0.0, le=100.0)
    dynamic_loudness: bool = False
    clip_protection: bool = False
    clip_limit_db: float = Field(default=-0.5, ge=-12.0, le=0.0)
    upward_compressor: bool = False
    preset: str = "neutral"
    preference_id: str = "balanced"
    hrir_file: str = ""
    peq_bands: List[PEQBand] = Field(default_factory=list)
    plugins: List[PluginSlot] = Field(default_factory=list)


class AppState(BaseModel):
    schema_version: int = 2
    usb_mode: USBMode = "pc"
    global_bypass: bool = False
    global_safe_mode: bool = False
    global_volume: float = Field(default=40.0, ge=0.0, le=100.0)
    global_muted: bool = False
    active_chain_id: str = "desktop_out"
    virtual_cables: List[VirtualCable] = Field(default_factory=list)
    chains: List[DSPChain] = Field(default_factory=list)


class GlobalStateUpdate(BaseModel):
    global_bypass: Optional[bool] = None
    global_safe_mode: Optional[bool] = None
    global_volume: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    global_muted: Optional[bool] = None
    active_chain_id: Optional[str] = None


class GlobalVolumeUpdate(BaseModel):
    volume: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    muted: Optional[bool] = None
    play_cue: bool = True


class VirtualCableCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    direction: CableDirection
    channels: int = Field(default=2, ge=1, le=8)
    sample_rate: int = Field(default=48000, ge=8000, le=192000)
    uac_function: str = Field(default="uac2.0", min_length=1, max_length=32)
    channel_offset: int = Field(default=0, ge=0, le=16)
    enabled: bool = True


class VirtualCableUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    direction: Optional[CableDirection] = None
    channels: Optional[int] = Field(default=None, ge=1, le=8)
    sample_rate: Optional[int] = Field(default=None, ge=8000, le=192000)
    uac_function: Optional[str] = Field(default=None, min_length=1, max_length=32)
    channel_offset: Optional[int] = Field(default=None, ge=0, le=16)
    enabled: Optional[bool] = None


class DSPChainCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    color: Optional[str] = None
    role: ChainRole = "playback"
    enabled: bool = True
    bypass: bool = False
    input_device_id: Optional[str] = None
    output_device_id: Optional[str] = None
    input_channels: List[int] = Field(default_factory=lambda: [0, 1])
    output_channels: List[int] = Field(default_factory=lambda: [0, 1])
    sample_rate: int = Field(default=48000, ge=8000, le=192000)
    chunksize: int = Field(default=512, ge=64, le=4096)
    preamp_db: Optional[float] = Field(default=None, ge=-24.0, le=12.0)
    dynamic_loudness: bool = False
    clip_protection: bool = False
    clip_limit_db: float = Field(default=-0.5, ge=-12.0, le=0.0)
    upward_compressor: bool = False


class DSPChainUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    color: Optional[str] = None
    role: Optional[ChainRole] = None
    enabled: Optional[bool] = None
    bypass: Optional[bool] = None
    input_device_id: Optional[str] = None
    output_device_id: Optional[str] = None
    input_channels: Optional[List[int]] = None
    output_channels: Optional[List[int]] = None
    sample_rate: Optional[int] = Field(default=None, ge=8000, le=192000)
    chunksize: Optional[int] = Field(default=None, ge=64, le=4096)
    camilladsp_port: Optional[int] = Field(default=None, ge=1024, le=65535)
    preamp_db: Optional[float] = Field(default=None, ge=-24.0, le=12.0)
    volume: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    dynamic_loudness: Optional[bool] = None
    clip_protection: Optional[bool] = None
    clip_limit_db: Optional[float] = Field(default=None, ge=-12.0, le=0.0)
    upward_compressor: Optional[bool] = None
    preset: Optional[str] = None
    preference_id: Optional[str] = None
    hrir_file: Optional[str] = None
    peq_bands: Optional[List[PEQBand]] = None
    plugins: Optional[List[PluginSlot]] = None


class USBModeUpdate(BaseModel):
    mode: USBMode
