# PiDSP — Multi-Chain USB Audio DSP Bridge

PiDSP turns any **Debian-based SBC** (Raspberry Pi 4 / 5 / Zero 2 W, DietPi, Armbian, Orange Pi, Radxa, Debian Bookworm/Trixie on `arm64`, `armhf`, or `amd64`) into a single-cable composite USB audio DSP bridge. Connect **one USB data cable** to your Windows PC to expose multiple virtual playback and recording endpoints routed through independent **CamillaDSP** chains to your USB DACs and audio interfaces — plus an offline WebUI over the same cable.

## Features (v26.52)
- **5 Virtual USB Audio Endpoints Over One Cable** (`UAC2 + CDC-NCM` for PC, `UAC1` for PS5):
  - `PiDSP Desktop` (2ch playback)
  - `PiDSP Discord` (2ch playback)
  - `Surround Sound` (8ch **7.1 Surround**, standard USB mask `0x063F`)
  - `PiDSP Discord Mic` (2ch processed microphone)
  - `PiDSP Raw Mic` (2ch bypassed microphone)
- **Multi-Chain Routing Tabs & Live SVG Patchbay**: Create, duplicate, edit, or bypass independent DSP chains per route, manage virtual USB cables, and track the USB gadget endpoint budget. Zero-loopback direct PipeWire routing — multiple chains targeting the same DAC mix automatically in 32-bit float.
- **Interactive Visual PEQ Graph**: Exact RBJ/CamillaDSP biquad response curves for all 7 filter types (`Peaking`, `Lowshelf`, `Highshelf`, `Highpass`, `Lowpass`, `Bandpass`, `Notch`), draggable nodes, scroll-to-Q, double-click add/reset, headroom/clipping indicator, Auto Preamp, and AutoEQ / EqualizerAPO Import & Export.
- **Physics-Based 7.1 HeSuVi HRIRs (4 Built-In — also [downloadable standalone](#download-standalone-71-hesuvi-hrirs))**:
  - `IMAX_Theater_7.1.wav` — steep-rake cinema hall (`RT60 ~0.55 s`)
  - `Atmos_Theater_7.1.wav` — reference theater with overhead height cues (`RT60 ~0.42 s`)
  - `eSports_7.1.wav` — dry control room (`RT60 ~0.11 s`) with sharp 360° directionality and **full-range flat** tonal balance (no bass cut)
  - `Clean_Downmix_7.1.wav` — uncolored zero-reverb 7.1 → 2.0 timing & flat all-pass phase downmix (`512` frames / `10.7 ms`, ultra-low CPU)
- **Live Adjustable Native FX Rack**: Hosts native **LV2 & LADSPA** plugins in real time via PipeWire `filter-chain` (`pidsp-fx@<chain>.service`) with auto-discovered knobs, zero-drop live slider/toggle control (`pw-cli set-param`), a **Quick-Add Studio FX** bar (`ZamCompX2`, `LSP Compressor Stereo`, `LSP GOTT Compressor Stereo`, `ZamGateX2`, `Calf Deesser`, `ZaMaximX2`, `ZamDynamicEQ`, `ZamTube`), searchable library, and automatic Windows `.dll`/wrong-arch detection.
- **Global Hardware Output Volume Slider & Reference Cue**: Top-bar master DAC ceiling (`0–100%` via `wpctl`) with mute, high-SPL warning colors for sensitive IEMs, and a gentle `90 ms` `-3 dBFS` reference ping played directly to the output DAC while adjusting (restored automatically on reboot).
- **8-Channel Live Level Meters & Latency Monitor**: Dynamic per-channel meters (`FL, FR, FC, LFE, RL, RR, SL, SR` on 7.1 chains) with peak hold, DSP load, buffer/chunk latency, rate-adjust readout, and selectable chunksize.
- **Dynamics Toggles**:
  - **Clip Protection** — bass-safe 3-stage protection (22 Hz subsonic guard, 12 ms slow-attack linked compressor, warm soft-clip limiter) that prevents clipping without flattening bass boom.
  - **Upward Compressor** — zero-latency parallel upward compression with a `-64 dB` wet-path noise gate so quiet game details get lifted without boosting silence or squashing loud transients.
- **Global Safe Mode**: One-click top-bar toggle for rock-solid single-cable USB 2.0 stability (`1024`-sample drift-synced `AsyncPoly` buffers, `48 kHz` cap, PipeWire `1024` quantum, `performance` CPU governor, reduced USB telemetry polling, and optional 16-bit USB mode on rebind).
- **SoundID Preference Finder**: Drop any audio file (`.wav`, `.mp3`, `.flac`, `.ogg`, `.m4a`) or use the built-in reference loop, drag a waveform loop window, run 5 blind A/B/C EQ rounds, and commit the editable bands straight into the active chain's PEQ.
- **Drag-and-Drop HRIR & Plugin Manager**: Upload `.wav`/`.flac` HRIRs, `.so` LADSPA plugins, `.zip`/`.tar.gz` LV2 bundles, or `.yml`/`.json` CamillaDSP modules directly from the WebUI. Automatically installs native ARM64/Debian studio plugin suites (`lsp-plugins`, `calf-plugins`, `swh-plugins`, `tap-plugins`, `zam-plugins`) when available.
- **Zero-Dependency Native CamillaDSP Client**: Built-in pure-Python RFC 6455 WebSocket client (`_CamillaWS`) tested with **CamillaDSP 4.1.3**.

> **Versioning:** Releases use tire-date **`YY.WW`** format (2-digit year + ISO week of the year, e.g. `26.52` for 2026 Week 52). This keeps builds chronologically sortable for both humans and `apt`/`dpkg`.

---

## Quick Install (Any Debian-Based SBC)

### Option 1: One-Line Installer (Recommended)
```bash
curl -fsSL https://raw.githubusercontent.com/QouchPotato/PiDSP/main/install.sh | sudo bash
```

### Option 2: Git Clone
```bash
git clone https://github.com/QouchPotato/PiDSP.git
cd PiDSP
chmod +x install.sh setup-pi.sh
sudo ./install.sh
```

### Option 3: Prebuilt `.deb` Package (ARM64)
Download `pidsp_26.52_arm64.deb` from the [GitHub Releases](https://github.com/QouchPotato/PiDSP/releases) page, then run:
```bash
sudo apt install ./pidsp_26.52_arm64.deb
```

### Build Your Own `.deb` (`arm64` / `armhf` / `amd64`)
```bash
chmod +x packaging/build-deb.sh packaging/scripts/* packaging/debian/postinst packaging/debian/prerm
./packaging/build-deb.sh arm64
# Optional: also bundle HRIRs & plugins already in /var/lib/pidsp
./packaging/build-deb.sh arm64 --include-system-assets
```

All installers use a PEP 668 compliant virtual environment at `/opt/pidsp/venv`, so they work cleanly on Debian Bookworm, Debian Trixie, DietPi, Raspberry Pi OS, and Armbian.

---

## Enabling USB OTG Peripheral Mode

Your SBC's USB-C / OTG port must expose a USB Device Controller under `/sys/class/udc`.

- **Raspberry Pi 4 / 5 / Zero 2 W**: `setup-pi.sh` automatically configures `dtoverlay=dwc2,dr_mode=peripheral` in `/boot/firmware/config.txt` (or `/boot/config.txt`) and comments out conflicting `otg_mode=1`. Reboot once after setup.
- **Orange Pi / Radxa / Armbian / Other Debian SBCs**: Enable the USB OTG / peripheral device-tree overlay for your board (e.g. via `armbian-config` or `/boot/armbianEnv.txt`), ensure `libcomposite` is loaded, reboot, and confirm an entry appears in `/sys/class/udc`.

---

## Windows Setup (Single USB Cable)

1. Plug a **data-capable USB cable** from the SBC's USB OTG/USB-C port into your Windows PC.
2. Windows 10/11 binds `usbaudio2.sys` and `UsbNcm.sys` automatically — **no driver install required**.
3. Open the offline WebUI directly over the USB cable:
   - `http://10.55.0.1/`
   - `http://pidsp.usb/`
   - `http://pidsp.local/`
4. To configure 7.1 virtual surround: open **Windows Sound Control Panel (`mmsys.cpl`) → `Surround Sound` → Configure → 7.1 Surround**.

> **About ASIO:** ASIO is a Windows-only user-space API, so ASIO drivers do not run on Debian/Linux. For Windows DAWs that require ASIO, install **FlexASIO** (open-source) wrapping WASAPI Exclusive on the PiDSP endpoints.

---

## Download Standalone 7.1 HeSuVi HRIRs

All four 14-channel **48 kHz / 24-bit** HeSuVi 7.1 HRIR `.wav` files work in PiDSP, HeSuVi, EqualizerAPO, CamillaDSP, and PipeWire `filter-chain`:

| HRIR File | Profile | Length | Direct Download |
| --- | --- | --- | --- |
| `IMAX_Theater_7.1.wav` | Steep-rake cinema hall (`RT60 ~0.55 s`) | 400 ms | [Download WAV](https://raw.githubusercontent.com/QouchPotato/PiDSP/main/hrir/IMAX_Theater_7.1.wav) |
| `Atmos_Theater_7.1.wav` | Reference theater + overhead cues (`RT60 ~0.42 s`) | 360 ms | [Download WAV](https://raw.githubusercontent.com/QouchPotato/PiDSP/main/hrir/Atmos_Theater_7.1.wav) |
| `eSports_7.1.wav` | Dry 360° imaging, full-range flat (`RT60 ~0.11 s`) | 150 ms | [Download WAV](https://raw.githubusercontent.com/QouchPotato/PiDSP/main/hrir/eSports_7.1.wav) |
| `Clean_Downmix_7.1.wav` | Zero-reverb timing & all-pass phase downmix | 10.7 ms | [Download WAV](https://raw.githubusercontent.com/QouchPotato/PiDSP/main/hrir/Clean_Downmix_7.1.wav) |

- Browse folder: [`hrir/`](https://github.com/QouchPotato/PiDSP/tree/main/hrir)
- Download all 4 as a single ZIP: [`PiDSP_HRIRs_7.1_v26.52.zip`](https://github.com/QouchPotato/PiDSP/releases/download/v26.52/PiDSP_HRIRs_7.1_v26.52.zip)

---

## Diagnostics

Run anytime on the SBC:
```bash
sudo pidsp-doctor.sh
```
This checks the USB OTG overlay & `/sys/class/udc`, `usb0` network/DHCP/mDNS, CamillaDSP binary, ALSA playback/capture devices, active ConfigFS UAC2 masks, systemd services, PipeWire/WirePlumber graph, `/etc/asound.conf` aliases, and live CamillaDSP WebSocket connections.

---

## Local Development Preview (Windows / macOS / Linux)
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python pidsp_server.py
```
Runs in simulated-device dev preview on `http://127.0.0.1:8080/` (or port `80` when run as root; override with `PIDSP_PORT`).

## Credits & Acknowledgements
- **[CamillaDSP](https://github.com/HEnquist/camilladsp)** by **Henrik Enquist (`HEnquist`)** — the core real-time audio DSP engine powering PiDSP's parametric EQ, 7.1 HRIR convolution, bass-safe clip protection, upward compressor, and drift-synced resampling.

## License
MIT — see [LICENSE](LICENSE).
