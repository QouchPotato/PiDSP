(() => {
  "use strict";

  const GAINLESS_TYPES = new Set(["Highpass", "Lowpass", "Bandpass", "Notch"]);
  const PEQ_TYPES = [
    "Peaking",
    "Lowshelf",
    "Highshelf",
    "Highpass",
    "Lowpass",
    "Bandpass",
    "Notch",
  ];
  const ROLE_ICONS = {
    playback: "🔊",
    microphone: "🎙",
    aux: "⚙",
  };

  let APP = {
    version: "26.52",
    state: null,
    devices: { inputs: [], outputs: [], simulated: true },
    hrirs: [],
    hrir_items: [],
    plugin_library: { uploaded: [], system: [], plugins_dir: "" },
    samples: [],
    preferences: {},
    presets: {},
    sample_rates: [44100, 48000, 96000],
    chunksizes: [128, 256, 512, 1024],
    usb_budget: null,
    platform: { os_name: "", simulated_devices: true, data_dir: "" },
  };

  let activeView = "routing"; // "routing" | "chain"
  let activeSubtab = "eq";
  let selectedBandIdx = 0;
  let lastYaml = "";
  let toastTimer = null;
  let peqGraph = null;
  let soundId = null;
  let telemetryTimer = null;
  let telemetryIntervalMs = 0;
  let telemetryInFlight = false;
  let peakHold = {};
  let lastMeterSig = "";
  let fxCatalog = { recommended: [], catalog: [], total: 0, host_arch: "" };
  let fxExpandedSlots = new Set();
  let fxSchemaCache = {};
  let fxParamTimers = {};
  let fxSearchQuery = "";
  let volLastCueTs = 0;
  let volCommitTimer = null;
  let cueAudioCtx = null;
  let lastHeadroom = { peakDb: 0, netPeakDb: 0, clipping: false, suggestedPreamp: -0.5 };

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined) return "—";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.className = "toast" + (isError ? " error" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3600);
  }

  function setStatus(text) {
    $("statusBar").textContent = text;
  }

  function getActiveChain() {
    if (!APP.state || !APP.state.chains.length) return null;
    return (
      APP.state.chains.find((c) => c.id === APP.state.active_chain_id) ||
      APP.state.chains[0]
    );
  }

  function parseChannelsInput(str, fallback = [0, 1]) {
    const parts = String(str || "")
      .split(",")
      .map((s) => parseInt(s.trim(), 10))
      .filter((n) => Number.isInteger(n) && n >= 0 && n <= 15);
    return parts.length ? parts : fallback;
  }

  function calcLoudness(vol, enabled) {
    if (!enabled || vol >= 80) return [0, 0];
    const f = Math.pow((80 - vol) / 80, 1.35);
    return [+(10 * f).toFixed(1), +(4.5 * f).toFixed(1)];
  }

  function buildExtraFiltersForChain(chain) {
    if (!chain) return [];
    const extras = [];
    const [bDb, tDb] = calcLoudness(chain.volume, chain.dynamic_loudness);
    if (Math.abs(bDb) > 0.01) {
      extras.push({ type: "Lowshelf", freq: 95, q: 0.707, gain: bDb, enabled: true });
    }
    if (Math.abs(tDb) > 0.01) {
      extras.push({ type: "Highshelf", freq: 9500, q: 0.707, gain: tDb, enabled: true });
    }
    const presetMeta = APP.presets?.[chain.preset];
    if (presetMeta?.filters) {
      for (const f of presetMeta.filters) {
        extras.push({ type: f.type, freq: f.freq, q: f.q, gain: f.gain, enabled: true });
      }
    }
    const pref = APP.preferences?.[chain.preference_id];
    if (pref?.tilts) {
      const map = [
        ["Lowshelf", 60, pref.tilts.sub],
        ["Peaking", 220, pref.tilts.warmth],
        ["Peaking", 2600, pref.tilts.presence],
        ["Highshelf", 10000, pref.tilts.air],
      ];
      for (const [type, freq, gain] of map) {
        if (Math.abs(Number(gain) || 0) > 0.01) {
          extras.push({ type, freq, q: 0.9, gain: Number(gain), enabled: true });
        }
      }
    }
    return extras;
  }

  async function api(url, options = {}) {
    const isForm = options.body instanceof FormData;
    const opts = {
      ...(isForm ? {} : { headers: { "Content-Type": "application/json" } }),
      ...options,
    };
    const res = await fetch(url, opts);
    let data = {};
    try {
      data = await res.json();
    } catch (_err) {
      data = {};
    }
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  function buildGroupedDeviceOptions(direction, selectedId) {
    const list =
      direction === "input" ? APP.devices.inputs || [] : APP.devices.outputs || [];
    const virtuals = list.filter((d) => d.kind === "virtual_usb");
    const hwAndBus = list.filter((d) => d.kind !== "virtual_usb");

    const groups = [];
    if (direction === "input") {
      if (virtuals.length) {
        groups.push({
          label: "Virtual USB Cables (Windows → Pi)",
          items: virtuals,
        });
      }
      if (hwAndBus.length) {
        groups.push({ label: "Pi Hardware Inputs", items: hwAndBus });
      }
    } else {
      if (hwAndBus.length) {
        groups.push({
          label: "Pi Hardware Outputs",
          items: hwAndBus,
        });
      }
      if (virtuals.length) {
        groups.push({
          label: "Virtual USB Cables (Pi → Windows)",
          items: virtuals,
        });
      }
    }

    let html = "";
    let foundSelected = false;
    for (const g of groups) {
      html += `<optgroup label="${escapeHtml(g.label)}">`;
      for (const dev of g.items) {
        const sel = dev.id === selectedId ? "selected" : "";
        if (sel) foundSelected = true;
        html += `<option value="${escapeHtml(dev.id)}" ${sel}>${escapeHtml(dev.name)}</option>`;
      }
      html += "</optgroup>";
    }

    if (selectedId && !foundSelected) {
      html =
        `<option value="${escapeHtml(selectedId)}" selected>${escapeHtml(selectedId)} (disabled/unlisted)</option>` +
        html;
    }
    return html;
  }

  function openModal(id) {
    $(id).classList.remove("hidden");
  }

  function closeModal(id) {
    $(id).classList.add("hidden");
  }

  /* ================= INSPECTOR HELPERS ================= */

  function freqToSlider(f) {
    const clamped = Math.max(20, Math.min(20000, Number(f) || 1000));
    const t = (Math.log10(clamped) - Math.log10(20)) / (Math.log10(20000) - Math.log10(20));
    return Math.round(t * 1000);
  }

  function sliderToFreq(v) {
    const t = Math.max(0, Math.min(1000, Number(v) || 0)) / 1000;
    return Math.round(Math.pow(10, Math.log10(20) + t * (Math.log10(20000) - Math.log10(20))));
  }

  function qToSlider(q) {
    const clamped = Math.max(0.1, Math.min(20, Number(q) || 1));
    const t = (Math.log10(clamped) - Math.log10(0.1)) / (Math.log10(20) - Math.log10(0.1));
    return Math.round(t * 1000);
  }

  function sliderToQ(v) {
    const t = Math.max(0, Math.min(1000, Number(v) || 0)) / 1000;
    return +Math.pow(10, Math.log10(0.1) + t * (Math.log10(20) - Math.log10(0.1))).toFixed(2);
  }

  function renderPeqInspector(chain, bandsOverride = null) {
    const insp = $("peqInspector");
    const bands = bandsOverride || chain?.peq_bands || [];
    if (!bands.length || selectedBandIdx < 0 || selectedBandIdx >= bands.length) {
      insp.style.opacity = "0.5";
      $("inspBandTitle").textContent = "No band selected";
      return;
    }
    insp.style.opacity = "1";
    const band = bands[selectedBandIdx];
    const color = window.PiDSPPEQ ? window.PiDSPPEQ.bandColor(selectedBandIdx) : "#4da3ff";
    const gainDisabled = GAINLESS_TYPES.has(band.type);

    $("inspColorDot").style.background = color;
    $("inspBandTitle").textContent = `Band ${selectedBandIdx + 1}`;
    $("inspEnabledCheck").checked = !!band.enabled;
    $("inspFreqNum").value = Math.round(band.freq);
    $("inspFreqSlider").value = freqToSlider(band.freq);
    $("inspGainNum").value = Number(band.gain).toFixed(1);
    $("inspGainSlider").value = band.gain;
    $("inspGainNum").disabled = gainDisabled;
    $("inspGainSlider").disabled = gainDisabled;
    $("inspQNum").value = Number(band.q).toFixed(2);
    $("inspQSlider").value = qToSlider(band.q);

    $("inspTypePills").querySelectorAll(".type-pill").forEach((pill) => {
      pill.classList.toggle("active", pill.dataset.ftype === band.type);
    });
  }

  function updateHeadroomBadge(info) {
    lastHeadroom = info;
    const badge = $("peqHeadroomBadge");
    if (!badge) return;
    const netText = `${info.netPeakDb >= 0 ? "+" : ""}${info.netPeakDb.toFixed(1)} dB`;
    if (info.clipping) {
      badge.textContent = `CLIPPING Risk (${netText})`;
      badge.className = "badge mono danger";
    } else if (info.netPeakDb > -1.0) {
      badge.textContent = `Peak ${netText}`;
      badge.className = "badge mono warn";
    } else {
      badge.textContent = `Headroom ${netText}`;
      badge.className = "badge mono ok";
    }
  }

  /* ================= RENDERING ================= */

  function renderHeader() {
    $("appVersionPill").textContent = `v${APP.version}`;
    const env = $("envPill");
    if (APP.platform?.simulated_devices) {
      env.textContent = "Dev Preview";
      env.className = "env-pill dev";
    } else {
      env.textContent = "Pi Live";
      env.className = "env-pill live";
    }

    const s = APP.state;
    const volSlider = $("globalVolSlider");
    const volLabel = $("globalVolLabel");
    const muteBtn = $("globalMuteBtn");
    if (volSlider && volLabel && muteBtn) {
      const volVal = Number.isFinite(Number(s.global_volume))
        ? Math.round(Number(s.global_volume))
        : 40;
      const muted = !!s.global_muted;
      volSlider.value = String(volVal);
      volLabel.textContent = muted ? "MUTE" : `${volVal}%`;
      volLabel.className = "mono vol-readout" + (
        muted ? "" : (volVal > 85 ? " vol-high" : (volVal > 70 ? " vol-warn" : ""))
      );
      muteBtn.textContent = muted ? "🔇" : "🔊";
      muteBtn.classList.toggle("muted", muted);
    }

    const sBtn = $("globalSafeModeBtn");
    if (sBtn) {
      sBtn.textContent = `Safe Mode: ${s.global_safe_mode ? "ON" : "OFF"}`;
      sBtn.className = s.global_safe_mode ? "btn btn-safe-active" : "btn";
    }
    const gBtn = $("globalBypassBtn");
    gBtn.textContent = `Global Bypass: ${s.global_bypass ? "ON" : "OFF"}`;
    gBtn.className = s.global_bypass ? "btn btn-warn-active" : "btn";

    $("usbPcBtn").classList.toggle("active", s.usb_mode === "pc");
    $("usbPs5Btn").classList.toggle("active", s.usb_mode === "ps5");
    startTelemetryPolling();
  }

  function renderChainTabs() {
    const s = APP.state;
    $("overviewTabBtn").classList.toggle("active", activeView === "routing");

    const container = $("dynamicChainTabs");
    container.innerHTML = s.chains
      .map((chain) => {
        const isActive =
          activeView === "chain" && s.active_chain_id === chain.id;
        const bypassed = s.global_bypass || chain.bypass || !chain.enabled;
        const icon = ROLE_ICONS[chain.role] || "●";
        return `
          <button
            type="button"
            class="chain-tab ${isActive ? "active" : ""}"
            style="--tab-accent:${escapeHtml(chain.color)};"
            data-chain-tab="${escapeHtml(chain.id)}"
          >
            <span class="color-dot" style="background:${escapeHtml(chain.color)};"></span>
            <span>${escapeHtml(chain.name)}</span>
            <span class="tab-role">${icon} ${escapeHtml(chain.role)}</span>
            ${bypassed ? '<span class="bypass-pill">BYPASS</span>' : ""}
          </button>
        `;
      })
      .join("");

    container.querySelectorAll("[data-chain-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectChainTab(btn.dataset.chainTab);
      });
    });
  }

  function renderRoutingView() {
    const s = APP.state;
    const b = APP.usb_budget;
    if (b) {
      const inPct = Math.min(100, (b.in_endpoints / b.max_in_endpoints) * 100);
      const outPct = Math.min(100, (b.out_endpoints / b.max_out_endpoints) * 100);
      $("budgetInLabel").textContent = `${b.in_endpoints} / ${b.max_in_endpoints}`;
      $("budgetOutLabel").textContent = `${b.out_endpoints} / ${b.max_out_endpoints}`;

      const inFill = $("budgetInFill");
      const outFill = $("budgetOutFill");
      inFill.style.width = `${inPct}%`;
      outFill.style.width = `${outPct}%`;
      inFill.className =
        "meter-fill" +
        (b.in_endpoints > b.max_in_endpoints
          ? " danger"
          : b.in_endpoints >= b.max_in_endpoints - 1
            ? " warn"
            : "");
      outFill.className =
        "meter-fill" +
        (b.out_endpoints > b.max_out_endpoints
          ? " danger"
          : b.out_endpoints >= b.max_out_endpoints - 1
            ? " warn"
            : "");

      const badge = $("budgetBadge");
      if (b.over_budget) {
        badge.textContent = "Over Budget";
        badge.className = "badge danger";
      } else if (
        b.in_endpoints >= b.max_in_endpoints - 1 ||
        b.out_endpoints >= b.max_out_endpoints - 1
      ) {
        badge.textContent = "Near Limit";
        badge.className = "badge warn";
      } else {
        badge.textContent = "OK";
        badge.className = "badge ok";
      }
      $("budgetHint").textContent = b.hint || "";
    }

    const leftNodes = [];
    const rightNodes = [];
    const seenLeft = new Set();
    const seenRight = new Set();

    for (const dev of APP.devices.inputs || []) {
      if (!seenLeft.has(dev.id)) {
        seenLeft.add(dev.id);
        leftNodes.push(dev);
      }
    }
    for (const dev of APP.devices.outputs || []) {
      if (!seenRight.has(dev.id)) {
        seenRight.add(dev.id);
        rightNodes.push(dev);
      }
    }
    for (const chain of s.chains) {
      if (!seenLeft.has(chain.input_device_id)) {
        seenLeft.add(chain.input_device_id);
        leftNodes.push({
          id: chain.input_device_id,
          name: chain.input_device_id,
          kind: chain.input_device_id.startsWith("virtual:")
            ? "virtual_usb"
            : "hardware",
          detail: "Unavailable / disabled",
        });
      }
      if (!seenRight.has(chain.output_device_id)) {
        seenRight.add(chain.output_device_id);
        rightNodes.push({
          id: chain.output_device_id,
          name: chain.output_device_id,
          kind: chain.output_device_id.startsWith("virtual:")
            ? "virtual_usb"
            : "hardware",
          detail: "Unavailable / disabled",
        });
      }
    }

    $("patchLeftCol").innerHTML = leftNodes
      .map(
        (d) => `
      <div class="patch-node" data-dev-left="${escapeHtml(d.id)}">
        <div class="patch-node-top">
          <div class="patch-node-title">
            <span class="dir-badge ${d.kind === "virtual_usb" ? "from_host" : "to_host"}">${d.kind === "virtual_usb" ? "USB IN" : "HW IN"}</span>
            <span>${escapeHtml(d.name.replace(/^USB Cable:\s*/, ""))}</span>
          </div>
        </div>
        <div class="patch-node-sub">${escapeHtml(d.detail || d.alsa_id || d.id)}</div>
        <span class="patch-port-dot right"></span>
      </div>
    `
      )
      .join("");

    $("patchCenterCol").innerHTML = s.chains
      .map((c) => {
        const bypassed = s.global_bypass || c.bypass || !c.enabled;
        return `
      <div
        class="patch-node chain-node ${bypassed ? "bypassed" : ""}"
        style="--node-color:${escapeHtml(c.color)};"
        data-chain-card="${escapeHtml(c.id)}"
      >
        <span class="patch-port-dot left" style="border-color:${escapeHtml(c.color)};"></span>
        <div class="patch-node-top">
          <div class="patch-node-title">
            <span class="color-dot" style="background:${escapeHtml(c.color)};"></span>
            <span>${escapeHtml(c.name)}</span>
          </div>
          <button
            type="button"
            class="btn btn-xs ${bypassed ? "btn-warn-active" : ""}"
            data-quick-bypass="${escapeHtml(c.id)}"
          >${bypassed ? "BYPASS" : "DSP ON"}</button>
        </div>
        <div class="patch-node-sub">
          ${escapeHtml(c.role)} · :${escapeHtml(c.camilladsp_port)} · ${(c.sample_rate / 1000).toFixed(1).replace(/\.0$/, "")} kHz · ${c.peq_bands.filter((b) => b.enabled).length} PEQ
        </div>
        <span class="patch-port-dot right" style="border-color:${escapeHtml(c.color)};"></span>
      </div>
    `;
      })
      .join("");

    $("patchRightCol").innerHTML = rightNodes
      .map(
        (d) => `
      <div class="patch-node" data-dev-right="${escapeHtml(d.id)}">
        <span class="patch-port-dot left"></span>
        <div class="patch-node-top">
          <div class="patch-node-title">
            <span class="dir-badge ${d.kind === "virtual_usb" ? "to_host" : "from_host"}">${d.kind === "virtual_usb" ? "USB OUT" : "HW OUT"}</span>
            <span>${escapeHtml(d.name.replace(/^USB Cable:\s*/, ""))}</span>
          </div>
        </div>
        <div class="patch-node-sub">${escapeHtml(d.detail || d.alsa_id || d.id)}</div>
      </div>
    `
      )
      .join("");

    $("patchCenterCol")
      .querySelectorAll("[data-chain-card]")
      .forEach((node) => {
        node.addEventListener("click", (e) => {
          if (e.target.closest("[data-quick-bypass]")) return;
          selectChainTab(node.dataset.chainCard);
        });
      });

    $("patchCenterCol")
      .querySelectorAll("[data-quick-bypass]")
      .forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const cid = btn.dataset.quickBypass;
          const chain = s.chains.find((c) => c.id === cid);
          if (chain) patchChain(cid, { bypass: !chain.bypass });
        });
      });

    const tbody = $("cablesTableBody");
    if (!s.virtual_cables.length) {
      tbody.innerHTML =
        '<tr><td colspan="7" class="muted">No virtual cables defined yet. Click "+ Add Virtual Cable" to expose one over USB.</td></tr>';
    } else {
      tbody.innerHTML = s.virtual_cables
        .map((cable) => {
          const vId = `virtual:${cable.id}`;
          const usedBy = s.chains
            .filter(
              (c) => c.input_device_id === vId || c.output_device_id === vId
            )
            .map((c) => c.name);
          const dirText =
            cable.direction === "from_host" ? "Win → Pi" : "Pi → Win";
          return `
        <tr>
          <td><input type="checkbox" data-cable-toggle="${escapeHtml(cable.id)}" ${cable.enabled ? "checked" : ""} /></td>
          <td><strong>${escapeHtml(cable.name)}</strong><div class="muted small mono">${escapeHtml(cable.id)}</div></td>
          <td><span class="dir-badge ${escapeHtml(cable.direction)}">${dirText}</span></td>
          <td class="mono">${escapeHtml(cable.uac_function)} <span class="muted">(+${cable.channel_offset})</span></td>
          <td class="mono">${cable.channels}ch · ${(cable.sample_rate / 1000).toFixed(1).replace(/\.0$/, "")} kHz</td>
          <td class="small ${usedBy.length ? "" : "muted"}">${usedBy.length ? escapeHtml(usedBy.join(", ")) : "Unassigned"}</td>
          <td class="align-right">
            <div class="btn-row" style="justify-content:flex-end;">
              <button type="button" class="btn btn-xs" data-cable-edit="${escapeHtml(cable.id)}">Edit</button>
              <button type="button" class="btn btn-xs btn-danger" data-cable-del="${escapeHtml(cable.id)}">Del</button>
            </div>
          </td>
        </tr>
      `;
        })
        .join("");

      tbody.querySelectorAll("[data-cable-toggle]").forEach((cb) => {
        cb.addEventListener("change", () =>
          patchCable(cb.dataset.cableToggle, { enabled: cb.checked })
        );
      });
      tbody.querySelectorAll("[data-cable-edit]").forEach((btn) => {
        btn.addEventListener("click", () =>
          openCableModal(btn.dataset.cableEdit)
        );
      });
      tbody.querySelectorAll("[data-cable-del]").forEach((btn) => {
        btn.addEventListener("click", () => deleteCable(btn.dataset.cableDel));
      });
    }

    requestAnimationFrame(drawPatchbayWires);
  }

  function drawPatchbayWires() {
    const svg = $("patchbaySvg");
    const wrap = $("patchbayWrap");
    if (!svg || !wrap || activeView !== "routing") return;

    const wrapRect = wrap.getBoundingClientRect();
    if (wrapRect.width === 0 || wrapRect.height === 0) return;

    svg.setAttribute("viewBox", `0 0 ${wrapRect.width} ${wrapRect.height}`);
    svg.setAttribute("width", String(wrapRect.width));
    svg.setAttribute("height", String(wrapRect.height));

    const paths = [];
    const s = APP.state;
    const cssEscape = (str) =>
      typeof CSS !== "undefined" && CSS.escape
        ? CSS.escape(str)
        : str.replace(/"/g, '\\"');

    const drawCurve = (x1, y1, x2, y2, color, bypassed) => {
      const dx = Math.max(36, Math.abs(x2 - x1) * 0.5);
      const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      const stroke = bypassed ? "#f59e0b" : color;
      const dash = bypassed ? 'stroke-dasharray="6 5"' : "";
      const opacity = bypassed ? "0.78" : "0.9";
      paths.push(
        `<path d="${d}" fill="none" stroke="${escapeHtml(stroke)}" stroke-width="2.5" ${dash} stroke-opacity="${opacity}" stroke-linecap="round" />`
      );
    };

    for (const chain of s.chains) {
      const bypassed = s.global_bypass || chain.bypass || !chain.enabled;
      const chainEl = wrap.querySelector(
        `[data-chain-card="${cssEscape(chain.id)}"]`
      );
      if (!chainEl) continue;
      const cRect = chainEl.getBoundingClientRect();
      const cLeftX = cRect.left - wrapRect.left;
      const cRightX = cRect.right - wrapRect.left;
      const cMidY = cRect.top - wrapRect.top + cRect.height / 2;

      const inEl = wrap.querySelector(
        `[data-dev-left="${cssEscape(chain.input_device_id)}"]`
      );
      if (inEl) {
        const iRect = inEl.getBoundingClientRect();
        drawCurve(
          iRect.right - wrapRect.left,
          iRect.top - wrapRect.top + iRect.height / 2,
          cLeftX,
          cMidY,
          chain.color,
          bypassed
        );
      }

      const outEl = wrap.querySelector(
        `[data-dev-right="${cssEscape(chain.output_device_id)}"]`
      );
      if (outEl) {
        const oRect = outEl.getBoundingClientRect();
        drawCurve(
          cRightX,
          cMidY,
          oRect.left - wrapRect.left,
          oRect.top - wrapRect.top + oRect.height / 2,
          chain.color,
          bypassed
        );
      }
    }

    svg.innerHTML = paths.join("");
  }

  function renderAssetsTables(chain) {
    // Saved SoundID samples
    const samplesBar = $("sidSamplesBar");
    if (samplesBar) {
      samplesBar.innerHTML = (APP.samples || [])
        .map(
          (smp) => `
        <span class="sample-chip">
          <button type="button" data-sample-load="${escapeHtml(smp.url)}" data-sample-name="${escapeHtml(smp.filename)}">▶ ${escapeHtml(smp.filename)}</button>
          <button type="button" data-sample-del="${escapeHtml(smp.filename)}" title="Delete">×</button>
        </span>
      `
        )
        .join("");

      samplesBar.querySelectorAll("[data-sample-load]").forEach((btn) => {
        btn.addEventListener("click", () => {
          soundId?.loadFromUrl(btn.dataset.sampleLoad, btn.dataset.sampleName);
        });
      });
      samplesBar.querySelectorAll("[data-sample-del]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const data = await api(
              `/api/assets/samples/${encodeURIComponent(btn.dataset.sampleDel)}`,
              { method: "DELETE" }
            );
            APP.samples = data.samples || [];
            renderAssetsTables(getActiveChain());
            showToast("Sample removed from Pi");
          } catch (err) {
            showToast(err.message, true);
          }
        });
      });
    }

    // HRIR library table
    const hrirBody = $("hrirLibraryBody");
    const hrirItems = APP.hrir_items || [];
    if (!hrirItems.length) {
      hrirBody.innerHTML =
        '<tr><td colspan="7" class="muted">No HRIR files uploaded yet. Drop a HeSuVi .wav file above to test it immediately.</td></tr>';
    } else {
      hrirBody.innerHTML = hrirItems
        .map((item) => {
          const active = chain && chain.hrir_file === item.filename;
          return `
        <tr class="${active ? "peq-row-selected" : ""}">
          <td><strong>${escapeHtml(item.filename)}</strong> ${active ? '<span class="badge ok">Active</span>' : ""}</td>
          <td class="mono">${escapeHtml((item.format || "wav").toUpperCase())}</td>
          <td class="mono">${item.channels ?? "—"}</td>
          <td class="mono">${item.sample_rate ? item.sample_rate + " Hz" : "—"}</td>
          <td class="mono">${item.duration_ms != null ? item.duration_ms + " ms" : "—"}</td>
          <td class="mono">${formatBytes(item.size_bytes)}</td>
          <td class="align-right">
            <div class="btn-row" style="justify-content:flex-end;">
              <button type="button" class="btn btn-xs ${active ? "btn-primary" : ""}" data-hrir-use="${escapeHtml(item.filename)}">${active ? "Using" : "Use"}</button>
              <button type="button" class="btn btn-xs btn-danger" data-hrir-del="${escapeHtml(item.filename)}">Del</button>
            </div>
          </td>
        </tr>
      `;
        })
        .join("");

      hrirBody.querySelectorAll("[data-hrir-use]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const c = getActiveChain();
          if (c) patchChain(c.id, { hrir_file: btn.dataset.hrirUse });
        });
      });
      hrirBody.querySelectorAll("[data-hrir-del]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const data = await api(
              `/api/assets/hrirs/${encodeURIComponent(btn.dataset.hrirDel)}`,
              { method: "DELETE" }
            );
            APP.hrir_items = data.hrir_items || [];
            APP.hrirs = data.hrirs || [];
            renderChainView();
            showToast(`Removed ${btn.dataset.hrirDel}`);
          } catch (err) {
            showToast(err.message, true);
          }
        });
      });
    }

    // Plugin library tables
    const uploaded = APP.plugin_library?.uploaded || [];
    const upBody = $("uploadedPluginsBody");
    if (!uploaded.length) {
      upBody.innerHTML =
        '<tr><td colspan="5" class="muted">No dev plugins uploaded yet. Drop a .so, .zip/.tar.gz LV2 bundle, or .yaml file above.</td></tr>';
    } else {
      upBody.innerHTML = uploaded
        .map(
          (pl) => `
        <tr>
          <td><strong>${escapeHtml(pl.name)}</strong></td>
          <td><span class="role-badge">${escapeHtml(pl.plugin_type)}</span></td>
          <td><div class="mono small">${escapeHtml(pl.uri_or_file || "")}</div><div class="muted small">${escapeHtml(pl.detail || "")}</div></td>
          <td class="mono">${formatBytes(pl.size_bytes)}</td>
          <td class="align-right">
            <div class="btn-row" style="justify-content:flex-end;">
              <button type="button" class="btn btn-xs btn-primary" data-up-attach="${escapeHtml(pl.id)}">+ Attach</button>
              <button type="button" class="btn btn-xs btn-danger" data-up-del="${escapeHtml(pl.id)}">Del</button>
            </div>
          </td>
        </tr>
      `
        )
        .join("");

      upBody.querySelectorAll("[data-up-attach]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = uploaded.find((p) => p.id === btn.dataset.upAttach);
          if (item) attachPluginToChain(item);
        });
      });
      upBody.querySelectorAll("[data-up-del]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const data = await api(
              `/api/assets/plugins/${encodeURIComponent(btn.dataset.upDel)}`,
              { method: "DELETE" }
            );
            APP.plugin_library = data.plugin_library;
            renderAssetsTables(getActiveChain());
            showToast("Uploaded plugin removed");
          } catch (err) {
            showToast(err.message, true);
          }
        });
      });
    }

    // Quick-Add Studio FX bar
    const quickBar = $("fxQuickBar");
    if (quickBar) {
      const rec = fxCatalog.recommended || [];
      if (!rec.length) {
        quickBar.innerHTML =
          '<p class="muted small">No native LV2/LADSPA studio presets found on this host (normal in Windows dev preview).</p>';
      } else {
        quickBar.innerHTML = rec
          .map(
            (r) => `
          <div class="fx-quick-card">
            <div>
              <div class="fx-slot-title-row">
                <strong>${escapeHtml(r.name)}</strong>
                <span class="badge accent">${escapeHtml(r.badge || r.plugin_type)}</span>
              </div>
              <p>${escapeHtml(r.desc || "")}</p>
            </div>
            <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
              <span class="mono small muted">${r.param_count || 0} knobs · ${r.in_count}→${r.out_count}ch</span>
              <button type="button" class="btn btn-xs btn-primary" data-quick-fx="${escapeHtml(r.uri_or_file)}">+ Add</button>
            </div>
          </div>
        `
          )
          .join("");
        quickBar.querySelectorAll("[data-quick-fx]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const item = rec.find((x) => x.uri_or_file === btn.dataset.quickFx);
            if (item) attachPluginToChain(item);
          });
        });
      }
    }

    // Full searchable native LV2/LADSPA catalog
    const allNative =
      (fxCatalog.catalog && fxCatalog.catalog.length)
        ? fxCatalog.catalog
        : (APP.plugin_library?.system || []);
    const q = fxSearchQuery.trim().toLowerCase();
    const filtered = q
      ? allNative.filter(
          (pl) =>
            (pl.name || "").toLowerCase().includes(q) ||
            (pl.uri_or_file || "").toLowerCase().includes(q) ||
            (pl.plugin_type || "").toLowerCase().includes(q)
        )
      : allNative;
    const countEl = $("systemPluginsCount");
    if (countEl) countEl.textContent = String(filtered.length);

    const sysBody = $("systemPluginsBody");
    if (!filtered.length) {
      sysBody.innerHTML =
        '<tr><td colspan="4" class="muted">No matching native LV2/LADSPA plugins found.</td></tr>';
    } else {
      sysBody.innerHTML = filtered
        .slice(0, 120)
        .map(
          (pl) => `
        <tr>
          <td><strong>${escapeHtml(pl.name)}</strong><div class="muted small mono">${escapeHtml(pl.uri_or_file)}</div></td>
          <td><span class="role-badge">${escapeHtml(pl.plugin_type)}</span></td>
          <td class="mono small">${pl.in_count != null ? `${pl.in_count}→${pl.out_count}ch · ${pl.param_count ?? 0} knobs` : escapeHtml(pl.detail || "—")}</td>
          <td class="align-right"><button type="button" class="btn btn-xs btn-primary" data-sys-attach="${escapeHtml(pl.id)}">+ Attach</button></td>
        </tr>
      `
        )
        .join("");

      sysBody.querySelectorAll("[data-sys-attach]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = filtered.find((p) => p.id === btn.dataset.sysAttach);
          if (item) attachPluginToChain(item);
        });
      });
    }
  }

  async function loadPluginCatalog(refresh = false) {
    try {
      const data = await api(`/api/plugins/catalog${refresh ? "?refresh=true" : ""}`);
      fxCatalog = data;
      if (activeView === "chain") renderAssetsTables(getActiveChain());
    } catch (_err) {
      // Non-fatal in dev preview
    }
  }

  async function loadSlotSchema(chainId, slotId) {
    const key = `${chainId}:${slotId}`;
    try {
      const data = await api(
        `/api/chains/${encodeURIComponent(chainId)}/plugins/${encodeURIComponent(slotId)}/schema`
      );
      fxSchemaCache[key] = data.schema;
      return data.schema;
    } catch (err) {
      return { hostable: false, reason: err.message, params: [] };
    }
  }

  function scheduleParamSend(chainId, slotId, key, val) {
    const tKey = `${chainId}:${slotId}:${key}`;
    clearTimeout(fxParamTimers[tKey]);
    fxParamTimers[tKey] = setTimeout(async () => {
      try {
        const res = await api(
          `/api/chains/${encodeURIComponent(chainId)}/plugins/${encodeURIComponent(slotId)}/params`,
          { method: "POST", body: JSON.stringify({ params: { [key]: val } }) }
        );
        const c = getActiveChain();
        if (c && c.id === chainId) {
          const slot = c.plugins.find((p) => p.id === slotId);
          if (slot) slot.params = res.params || { ...(slot.params || {}), [key]: val };
        }
        if (res.live_updated) {
          setStatus(`Live FX: ${key} = ${Number(val).toFixed(2)}`);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    }, 45);
  }

  function renderKnobsDrawerHtml(chainId, slot, schema) {
    if (!schema || schema._loading) {
      return `<div class="muted small">Loading adjustable parameters…</div>`;
    }
    if (!schema.hostable) {
      return `<div class="muted small">${escapeHtml(schema.reason || "No adjustable parameters available.")}</div>`;
    }
    const params = schema.params || [];
    if (!params.length) {
      return `<div class="muted small">This plugin exposes 0 adjustable control ports.</div>`;
    }
    const items = params
      .map((p) => {
        const val = slot.params && slot.params[p.key] !== undefined ? Number(slot.params[p.key]) : Number(p.value ?? p.default);
        if (p.is_toggle) {
          const checked = val >= 0.5 ? "checked" : "";
          return `
            <div class="fx-knob-item">
              <div class="fx-knob-top">
                <label class="inline-check" style="color:var(--text); font-weight:600;">
                  <input type="checkbox" data-fx-toggle="${escapeHtml(p.key)}" ${checked} />
                  <span>${escapeHtml(p.label)}</span>
                </label>
                <span class="fx-knob-val mono">${val >= 0.5 ? "ON" : "OFF"}</span>
              </div>
            </div>
          `;
        }
        const span = Math.max(1e-4, Number(p.max) - Number(p.min));
        const step = p.is_integer ? 1 : (span >= 100 ? 0.5 : span >= 10 ? 0.1 : 0.01);
        const fmt = p.is_integer ? Math.round(val) : (Math.abs(val) >= 100 ? val.toFixed(1) : val.toFixed(2));
        return `
          <div class="fx-knob-item">
            <div class="fx-knob-top">
              <span class="fx-knob-label" title="${escapeHtml(p.label)}">${escapeHtml(p.label)}</span>
              <span class="fx-knob-val mono" data-fx-val="${escapeHtml(p.key)}">${fmt}</span>
            </div>
            <input type="range" min="${p.min}" max="${p.max}" step="${step}" value="${val}" data-fx-slider="${escapeHtml(p.key)}" data-fx-int="${p.is_integer ? "1" : "0"}" />
          </div>
        `;
      })
      .join("");
    return `
      <div class="fx-knobs-head">
        <span class="muted small">${escapeHtml(schema.plugin_type.toUpperCase())} · ${schema.in_count}→${schema.out_count}ch · ${params.length} adjustable parameter(s)</span>
        <button type="button" class="btn btn-xs" data-fx-reset="${escapeHtml(slot.id)}">Reset Defaults</button>
      </div>
      <div class="fx-knobs-grid">${items}</div>
    `;
  }

  function renderPluginsRack(chain) {
    const rack = $("pluginsRackList");
    if (!rack) return;
    if (!chain.plugins.length) {
      rack.innerHTML =
        '<div class="muted" style="padding:10px 2px;">No plugins on this chain yet. Click any plugin in <strong>Quick-Add Studio FX</strong> below (e.g. <strong>ZamCompX2</strong> for ReaComp-style compression) or drop a native LV2/LADSPA plugin.</div>';
      return;
    }

    rack.innerHTML = chain.plugins
      .map((pl, idx) => {
        const expKey = `${chain.id}:${pl.id}`;
        const expanded = fxExpandedSlots.has(expKey);
        const cachedSchema = fxSchemaCache[expKey] || null;
        const canLiveHost = pl.plugin_type === "lv2" || pl.plugin_type === "ladspa";
        return `
          <div class="fx-slot-card ${expanded ? "expanded" : ""}" data-fx-card="${escapeHtml(pl.id)}">
            <div class="fx-slot-head">
              <div class="fx-slot-left">
                <span class="mono muted">${idx + 1}</span>
                <input type="checkbox" data-pl-toggle="${idx}" ${pl.enabled ? "checked" : ""} />
                <div class="fx-slot-info">
                  <div class="fx-slot-title-row">
                    <strong>${escapeHtml(pl.name)}</strong>
                    <span class="role-badge">${escapeHtml(pl.plugin_type)}</span>
                    ${canLiveHost && pl.enabled ? '<span class="badge ok">LIVE</span>' : ""}
                    ${pl.plugin_type === "vst3" ? '<span class="badge warn">VST3 (not live)</span>' : ""}
                  </div>
                  <div class="muted small mono">${escapeHtml(pl.uri_or_file || pl.detail || "—")}</div>
                </div>
              </div>
              <div class="btn-row" style="gap:6px;">
                <button type="button" class="btn btn-xs ${expanded ? "btn-primary" : ""}" data-pl-expand="${escapeHtml(pl.id)}">${expanded ? "Hide Knobs" : "⚙ Adjust Knobs"}</button>
                <button type="button" class="btn btn-xs" data-pl-up="${idx}" ${idx === 0 ? "disabled" : ""}>↑</button>
                <button type="button" class="btn btn-xs" data-pl-down="${idx}" ${idx === chain.plugins.length - 1 ? "disabled" : ""}>↓</button>
                <button type="button" class="btn btn-xs btn-danger" data-pl-del="${idx}">Del</button>
              </div>
            </div>
            ${expanded ? `<div class="fx-knobs-drawer" data-fx-drawer="${escapeHtml(pl.id)}">${renderKnobsDrawerHtml(chain.id, pl, cachedSchema)}</div>` : ""}
          </div>
        `;
      })
      .join("");

    rack.querySelectorAll("[data-pl-toggle]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const idx = parseInt(cb.dataset.plToggle, 10);
        const plugins = JSON.parse(JSON.stringify(chain.plugins));
        plugins[idx].enabled = cb.checked;
        patchChain(chain.id, { plugins });
      });
    });
    rack.querySelectorAll("[data-pl-up]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = parseInt(btn.dataset.plUp, 10);
        if (idx <= 0) return;
        const plugins = JSON.parse(JSON.stringify(chain.plugins));
        [plugins[idx - 1], plugins[idx]] = [plugins[idx], plugins[idx - 1]];
        patchChain(chain.id, { plugins });
      });
    });
    rack.querySelectorAll("[data-pl-down]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = parseInt(btn.dataset.plDown, 10);
        if (idx >= chain.plugins.length - 1) return;
        const plugins = JSON.parse(JSON.stringify(chain.plugins));
        [plugins[idx], plugins[idx + 1]] = [plugins[idx + 1], plugins[idx]];
        patchChain(chain.id, { plugins });
      });
    });
    rack.querySelectorAll("[data-pl-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = parseInt(btn.dataset.plDel, 10);
        const removed = chain.plugins[idx];
        if (removed) fxExpandedSlots.delete(`${chain.id}:${removed.id}`);
        const plugins = chain.plugins.filter((_, i) => i !== idx);
        patchChain(chain.id, { plugins });
      });
    });
    rack.querySelectorAll("[data-pl-expand]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const slotId = btn.dataset.plExpand;
        const expKey = `${chain.id}:${slotId}`;
        if (fxExpandedSlots.has(expKey)) {
          fxExpandedSlots.delete(expKey);
          renderPluginsRack(chain);
          return;
        }
        fxExpandedSlots.add(expKey);
        renderPluginsRack(chain);
        if (!fxSchemaCache[expKey]) {
          await loadSlotSchema(chain.id, slotId);
          const cur = getActiveChain();
          if (cur && cur.id === chain.id) renderPluginsRack(cur);
        }
      });
    });

    // Auto-fetch schema for any newly expanded slot (e.g. just added via Quick-Add)
    for (const pl of chain.plugins) {
      const expKey = `${chain.id}:${pl.id}`;
      if (fxExpandedSlots.has(expKey) && !fxSchemaCache[expKey]) {
        fxSchemaCache[expKey] = { _loading: true };
        loadSlotSchema(chain.id, pl.id).then(() => {
          const cur = getActiveChain();
          if (cur && cur.id === chain.id) renderPluginsRack(cur);
        });
      }
    }

    // Bind live knob sliders, toggles & reset buttons inside open drawers
    rack.querySelectorAll("[data-fx-drawer]").forEach((drawer) => {
      const slotId = drawer.dataset.fxDrawer;
      const expKey = `${chain.id}:${slotId}`;
      drawer.querySelectorAll("[data-fx-slider]").forEach((slider) => {
        slider.addEventListener("input", () => {
          const pKey = slider.dataset.fxSlider;
          const isInt = slider.dataset.fxInt === "1";
          const val = isInt ? Math.round(parseFloat(slider.value)) : parseFloat(slider.value);
          const lbl = drawer.querySelector(`[data-fx-val="${CSS.escape(pKey)}"]`);
          if (lbl) lbl.textContent = isInt ? String(val) : (Math.abs(val) >= 100 ? val.toFixed(1) : val.toFixed(2));
          scheduleParamSend(chain.id, slotId, pKey, val);
        });
      });
      drawer.querySelectorAll("[data-fx-toggle]").forEach((tog) => {
        tog.addEventListener("change", () => {
          const pKey = tog.dataset.fxToggle;
          const val = tog.checked ? 1.0 : 0.0;
          const row = tog.closest(".fx-knob-top");
          const lbl = row?.querySelector(".fx-knob-val");
          if (lbl) lbl.textContent = tog.checked ? "ON" : "OFF";
          scheduleParamSend(chain.id, slotId, pKey, val);
        });
      });
      drawer.querySelectorAll("[data-fx-reset]").forEach((rBtn) => {
        rBtn.addEventListener("click", async () => {
          const sc = fxSchemaCache[expKey];
          if (!sc || !sc.params) return;
          const defaults = {};
          sc.params.forEach((p) => { defaults[p.key] = p.default; });
          try {
            const res = await api(
              `/api/chains/${encodeURIComponent(chain.id)}/plugins/${encodeURIComponent(slotId)}/params`,
              { method: "POST", body: JSON.stringify({ params: defaults }) }
            );
            const slot = chain.plugins.find((p) => p.id === slotId);
            if (slot) slot.params = res.params || defaults;
            renderPluginsRack(chain);
            showToast("Reset plugin parameters to defaults");
          } catch (err) {
            showToast(err.message, true);
          }
        });
      });
    });
  }

  function renderChainView() {
    const chain = getActiveChain();
    if (!chain) return;

    if (selectedBandIdx >= chain.peq_bands.length) {
      selectedBandIdx = Math.max(0, chain.peq_bands.length - 1);
    }

    const bypassed =
      APP.state.global_bypass || chain.bypass || !chain.enabled;

    $("activeChainDot").style.background = chain.color;
    $("activeChainName").textContent = chain.name;
    $("activeChainRole").textContent = chain.role;
    $("activeChainPort").textContent = `:${chain.camilladsp_port}`;

    const chip = $("activeChainStateChip");
    if (APP.state.global_bypass) {
      chip.textContent = "GLOBAL BYPASS";
      chip.className = "status-chip bypass";
    } else if (chain.bypass) {
      chip.textContent = "BYPASSED";
      chip.className = "status-chip bypass";
    } else if (!chain.enabled) {
      chip.textContent = "DISABLED";
      chip.className = "status-chip bypass";
    } else {
      chip.textContent = "DSP ACTIVE";
      chip.className = "status-chip";
    }

    const bypassBtn = $("chainBypassBtn");
    bypassBtn.textContent = chain.bypass ? "Resume DSP" : "Bypass Chain";
    bypassBtn.className = chain.bypass ? "btn btn-warn-active" : "btn";
    $("chainDeleteBtn").disabled = APP.state.chains.length <= 1;

    $("chainInputSelect").innerHTML = buildGroupedDeviceOptions(
      "input",
      chain.input_device_id
    );
    $("chainOutputSelect").innerHTML = buildGroupedDeviceOptions(
      "output",
      chain.output_device_id
    );
    $("chainInputChannels").value = (chain.input_channels || [0, 1]).join(",");
    $("chainOutputChannels").value = (chain.output_channels || [0, 1]).join(",");

    const rates = APP.sample_rates || [44100, 48000, 96000];
    $("chainSampleRate").innerHTML = rates
      .map(
        (r) =>
          `<option value="${r}" ${r === chain.sample_rate ? "selected" : ""}>${r} Hz</option>`
      )
      .join("");

    const chunks = APP.chunksizes || [128, 256, 512, 1024];
    const currentChunk = chain.chunksize || 512;
    $("chainChunksizeSelect").innerHTML = chunks
      .map(
        (cs) =>
          `<option value="${cs}" ${cs === currentChunk ? "selected" : ""}>${cs}</option>`
      )
      .join("");

    // Dynamics toggles (Bass-safe Clip Protection & Upward Compressor)
    const clipProtOn = !!chain.clip_protection;
    const upcompOn = !!chain.upward_compressor;
    const clipBtn = $("chainClipProtectBtn");
    clipBtn.classList.toggle("active", clipProtOn);
    clipBtn.setAttribute("aria-pressed", String(clipProtOn));
    $("clipProtectStateText").textContent = clipProtOn ? "ON" : "OFF";

    const upcompBtn = $("chainUpwardCompBtn");
    upcompBtn.classList.toggle("active", upcompOn);
    upcompBtn.setAttribute("aria-pressed", String(upcompOn));
    $("upwardCompStateText").textContent = upcompOn ? "ON" : "OFF";

    const protectBadge = $("telProtectBadge");
    if (clipProtOn && !bypassed) {
      protectBadge.textContent = "CLIP SAFE";
      protectBadge.classList.remove("hidden");
    } else {
      protectBadge.classList.add("hidden");
    }

    const upcompBadge = $("telUpcompBadge");
    if (upcompOn && !bypassed) {
      upcompBadge.textContent = "UPCOMP ON";
      upcompBadge.classList.remove("hidden");
    } else {
      upcompBadge.classList.add("hidden");
    }

    const safeBadge = $("telSafeModeBadge");
    if (safeBadge) {
      safeBadge.classList.toggle("hidden", !APP.state?.global_safe_mode);
    }

    // Pre-build meter rows for this chain's channel count immediately
    const inChArr = chain.input_channels || [0, 1];
    const outChArr = chain.output_channels || [0, 1];
    const inChCount = Math.max(inChArr.length, inChArr.length ? Math.max(...inChArr) + 1 : 2);
    const outChCount = Math.max(outChArr.length, outChArr.length ? Math.max(...outChArr) + 1 : 2);
    ensureMeterDom(channelLabelsForCount(inChCount), channelLabelsForCount(outChCount));

    const center = $("centerDspBlock");
    center.className = "signal-center" + (bypassed ? " bypass" : "");
    $("centerDspTitle").textContent = bypassed ? "DIRECT BYPASS" : "DSP ACTIVE";
    $("centerDspSub").textContent = bypassed
      ? "0 filters · click to engage"
      : `${chain.peq_bands.filter((b) => b.enabled).length} PEQ · click to bypass`;

    // Sync interactive PEQ graph
    if (peqGraph) {
      peqGraph.setData({
        bands: chain.peq_bands,
        sampleRate: chain.sample_rate,
        preampDb: chain.preamp_db,
        extraFilters: buildExtraFiltersForChain(chain),
        bypassed,
        selectedIndex: selectedBandIdx,
      });
    }
    renderPeqInspector(chain);

    // Presets
    const presetGrid = $("chainPresetGrid");
    presetGrid.innerHTML = Object.values(APP.presets || {})
      .map(
        (p) => `
      <div class="preset-card ${chain.preset === p.id ? "selected" : ""}" data-preset-id="${escapeHtml(p.id)}">
        <strong>${escapeHtml(p.title)}</strong>
        <p>${escapeHtml(p.desc)}</p>
      </div>
    `
      )
      .join("");
    presetGrid.querySelectorAll("[data-preset-id]").forEach((card) => {
      card.addEventListener("click", () =>
        patchChain(chain.id, { preset: card.dataset.presetId })
      );
    });

    // Headroom & loudness
    $("chainPreampSlider").value = chain.preamp_db;
    $("chainPreampLabel").textContent = `${Number(chain.preamp_db).toFixed(1)} dB`;
    $("spatialPreampSlider").value = chain.preamp_db;
    $("spatialPreampLabel").textContent = `${Number(chain.preamp_db).toFixed(1)} dB`;
    $("chainVolumeSlider").value = chain.volume;
    $("chainVolumeLabel").textContent = `${Math.round(chain.volume)}%`;
    $("chainLoudnessCheck").checked = !!chain.dynamic_loudness;
    const [bDb, tDb] = calcLoudness(chain.volume, chain.dynamic_loudness);
    $("loudnessReadout").textContent = `Bass +${bDb.toFixed(1)} dB / Treble +${tDb.toFixed(1)} dB`;

    // PEQ table
    const peqBody = $("peqTableBody");
    if (!chain.peq_bands.length) {
      peqBody.innerHTML =
        '<tr><td colspan="7" class="muted">No EQ bands. Double-click the graph or click "+ Add Band".</td></tr>';
    } else {
      peqBody.innerHTML = chain.peq_bands
        .map((band, idx) => {
          const gainDisabled = GAINLESS_TYPES.has(band.type);
          const color = window.PiDSPPEQ ? window.PiDSPPEQ.bandColor(idx) : "#4da3ff";
          return `
        <tr class="peq-row ${idx === selectedBandIdx ? "peq-row-selected" : ""}" data-peq-row="${idx}">
          <td><span class="color-dot" style="background:${color}; margin-right:6px;"></span><span class="mono">${idx + 1}</span></td>
          <td><input type="checkbox" data-band-idx="${idx}" data-band-field="enabled" ${band.enabled ? "checked" : ""} /></td>
          <td>
            <select data-band-idx="${idx}" data-band-field="type" style="width:128px;">
              ${PEQ_TYPES.map((t) => `<option value="${t}" ${band.type === t ? "selected" : ""}>${t}</option>`).join("")}
            </select>
          </td>
          <td><input type="number" class="mono" min="20" max="20000" step="1" value="${band.freq}" style="width:94px;" data-band-idx="${idx}" data-band-field="freq" /></td>
          <td><input type="number" class="mono" min="-24" max="24" step="0.5" value="${band.gain}" style="width:82px;" data-band-idx="${idx}" data-band-field="gain" ${gainDisabled ? "disabled" : ""} /></td>
          <td><input type="number" class="mono" min="0.1" max="20" step="0.05" value="${band.q}" style="width:76px;" data-band-idx="${idx}" data-band-field="q" /></td>
          <td class="align-right">
            <button type="button" class="btn btn-xs btn-danger" data-band-del="${idx}">Remove</button>
          </td>
        </tr>
      `;
        })
        .join("");

      peqBody.querySelectorAll("[data-peq-row]").forEach((row) => {
        row.addEventListener("click", (e) => {
          if (e.target.closest("input, select, button")) return;
          selectedBandIdx = parseInt(row.dataset.peqRow, 10);
          peqGraph?.setSelectedIndex(selectedBandIdx);
          renderPeqInspector(chain);
          peqBody.querySelectorAll(".peq-row").forEach((r, i) => {
            r.classList.toggle("peq-row-selected", i === selectedBandIdx);
          });
        });
      });

      peqBody.querySelectorAll("[data-band-field]").forEach((el) => {
        el.addEventListener("change", () => {
          const idx = parseInt(el.dataset.bandIdx, 10);
          const field = el.dataset.bandField;
          const bands = JSON.parse(JSON.stringify(chain.peq_bands));
          if (field === "enabled") {
            bands[idx].enabled = el.checked;
          } else if (field === "type") {
            bands[idx].type = el.value;
            if (GAINLESS_TYPES.has(el.value)) bands[idx].gain = 0.0;
          } else {
            const num = parseFloat(el.value);
            if (!Number.isNaN(num)) bands[idx][field] = num;
          }
          selectedBandIdx = idx;
          patchChain(chain.id, { peq_bands: bands });
        });
      });

      peqBody.querySelectorAll("[data-band-del]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = parseInt(btn.dataset.bandDel, 10);
          const bands = chain.peq_bands.filter((_, i) => i !== idx);
          selectedBandIdx = Math.max(0, Math.min(selectedBandIdx, bands.length - 1));
          patchChain(chain.id, { peq_bands: bands });
        });
      });
    }

    // Active live adjustable plugin FX rack
    renderPluginsRack(chain);

    // Spatial / HRIR dropdown
    const hrirSel = $("chainHrirSelect");
    hrirSel.innerHTML =
      `<option value="">(None / Pass-through)</option>` +
      (APP.hrirs || [])
        .map(
          (h) =>
            `<option value="${escapeHtml(h)}" ${chain.hrir_file === h ? "selected" : ""}>${escapeHtml(h)}</option>`
        )
        .join("");

    // SoundID quick tilt cards
    const prefGrid = $("chainPrefGrid");
    prefGrid.innerHTML = Object.entries(APP.preferences || {})
      .map(
        ([id, prof]) => `
      <div class="preset-card ${chain.preference_id === id ? "selected" : ""}" data-pref-id="${escapeHtml(id)}">
        <strong>${escapeHtml(prof.label)}</strong>
        <p>${escapeHtml(prof.desc)}</p>
      </div>
    `
      )
      .join("");
    prefGrid.querySelectorAll("[data-pref-id]").forEach((card) => {
      card.addEventListener("click", () =>
        patchChain(chain.id, { preference_id: card.dataset.prefId })
      );
    });

    renderAssetsTables(chain);
  }

  function renderSubtabs() {
    document.querySelectorAll(".subtab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.subtab === activeSubtab);
    });
    document.querySelectorAll(".subpanel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `subtab-${activeSubtab}`);
    });
    if (activeSubtab === "eq" && peqGraph) {
      requestAnimationFrame(() => peqGraph.draw());
    }
    if (activeSubtab === "soundid" && soundId) {
      requestAnimationFrame(() => soundId._drawWaveform());
    }
  }

  function channelLabelsForCount(count) {
    const n = Math.max(1, Number(count) || 2);
    if (n === 1) return ["M"];
    if (n === 2) return ["L", "R"];
    if (n === 6) return ["FL", "FR", "FC", "LFE", "RL", "RR"];
    if (n === 8) return ["FL", "FR", "FC", "LFE", "RL", "RR", "SL", "SR"];
    return Array.from({ length: n }, (_, i) => `CH${i + 1}`);
  }

  function renderMeterGroupHtml(prefix, labels) {
    return labels
      .map((lbl, idx) => {
        const isLfe = lbl.toUpperCase() === "LFE";
        return `<div class="vu-row${isLfe ? " lfe" : ""}">
          <span class="vu-label mono">${escapeHtml(lbl)}</span>
          <div class="vu-track"><div id="vu_${prefix}_${idx}_fill" class="vu-fill"></div><div id="vu_${prefix}_${idx}_peak" class="vu-peak"></div></div>
          <span class="vu-db mono" id="vu_${prefix}_${idx}_db">-∞ dB</span>
        </div>`;
      })
      .join("");
  }

  function ensureMeterDom(inLabels, outLabels) {
    const sig = `${inLabels.join(",")}|${outLabels.join(",")}`;
    if (sig === lastMeterSig) return;
    lastMeterSig = sig;
    const inEl = $("vuInputMeters");
    const outEl = $("vuOutputMeters");
    if (!inEl || !outEl) return;
    inEl.classList.toggle("multi", inLabels.length > 2);
    outEl.classList.toggle("multi", outLabels.length > 2);
    inEl.innerHTML = renderMeterGroupHtml("in", inLabels);
    outEl.innerHTML = renderMeterGroupHtml("out", outLabels);
    const inHead = $("vuInputHeading");
    const outHead = $("vuOutputHeading");
    if (inHead) inHead.textContent = inLabels.length > 2 ? `INPUT (${inLabels.length} CH)` : "INPUT";
    if (outHead) outHead.textContent = outLabels.length > 2 ? `OUTPUT (${outLabels.length} CH)` : "OUTPUT";
  }

  function dbToMeterPct(db) {
    const minDb = -60;
    const maxDb = 0;
    if (!Number.isFinite(db) || db <= minDb) return 0;
    return Math.max(0, Math.min(100, ((db - minDb) / (maxDb - minDb)) * 100));
  }

  function fmtDb(db) {
    if (!Number.isFinite(db) || db <= -90) return "-∞ dB";
    return `${db >= 0 ? "+" : ""}${db.toFixed(1)} dB`;
  }

  function updateMeterChannel(prefix, idx, liveDb) {
    const fill = $(`vu_${prefix}_${idx}_fill`);
    const peak = $(`vu_${prefix}_${idx}_peak`);
    const dbEl = $(`vu_${prefix}_${idx}_db`);
    if (!fill || !peak || !dbEl) return;
    const key = `${prefix}_${idx}`;
    const db = Number.isFinite(liveDb) ? liveDb : -100;
    const prevHold = Number.isFinite(peakHold[key]) ? peakHold[key] : -60;
    peakHold[key] = db >= prevHold ? db : Math.max(-60, prevHold - 1.2);
    fill.style.width = `${dbToMeterPct(db)}%`;
    peak.style.left = `${dbToMeterPct(peakHold[key])}%`;
    dbEl.textContent = fmtDb(db);
  }

  function renderTelemetry(data) {
    if (!data) return;
    const badge = $("telStateBadge");
    badge.textContent = data.state || "OFFLINE";
    if (data.connected && data.state === "RUNNING") {
      badge.className = "badge mono ok";
    } else if (data.connected) {
      badge.className = "badge mono warn";
    } else {
      badge.className = "badge mono";
    }

    const protectBadge = $("telProtectBadge");
    if (data.clip_protection && !data.bypass) {
      protectBadge.textContent = "CLIP SAFE";
      protectBadge.classList.remove("hidden");
    } else {
      protectBadge.classList.add("hidden");
    }

    const upcompBadge = $("telUpcompBadge");
    if (data.upward_compressor && !data.bypass) {
      upcompBadge.textContent = "UPCOMP ON";
      upcompBadge.classList.remove("hidden");
    } else {
      upcompBadge.classList.add("hidden");
    }

    const safeBadge = $("telSafeModeBadge");
    if (safeBadge) {
      safeBadge.classList.toggle("hidden", !(APP.state?.global_safe_mode || data.safe_mode));
    }

    const clipBadge = $("telClipBadge");
    if ((data.clipped_samples || 0) > 0) {
      clipBadge.textContent = `CLIP ${data.clipped_samples}`;
      clipBadge.classList.remove("hidden");
    } else {
      clipBadge.classList.add("hidden");
    }

    const cap = Array.isArray(data.capture_peak_db) && data.capture_peak_db.length
      ? data.capture_peak_db
      : [-100, -100];
    const pb = Array.isArray(data.playback_peak_db) && data.playback_peak_db.length
      ? data.playback_peak_db
      : [-100, -100];
    const inLabels = Array.isArray(data.input_labels) && data.input_labels.length === cap.length
      ? data.input_labels
      : channelLabelsForCount(cap.length);
    const outLabels = Array.isArray(data.output_labels) && data.output_labels.length === pb.length
      ? data.output_labels
      : channelLabelsForCount(pb.length);

    ensureMeterDom(inLabels, outLabels);
    for (let i = 0; i < cap.length; i += 1) {
      updateMeterChannel("in", i, cap[i] ?? -100);
    }
    for (let i = 0; i < pb.length; i += 1) {
      updateMeterChannel("out", i, pb[i] ?? -100);
    }

    const totalMs = Number(data.total_latency_ms || 0);
    const chunkMs = Number(data.chunk_latency_ms || 0);
    const bufMs = Number(data.buffer_latency_ms || 0);
    $("telTotalLatency").textContent = `${totalMs.toFixed(1)} ms${data.connected ? "" : " est."}`;
    $("telChunkBuffer").textContent = `${chunkMs.toFixed(1)} / ${bufMs.toFixed(1)} ms`;
    $("telLoad").textContent = data.connected ? `${Number(data.processing_load || 0).toFixed(1)}%` : "-- %";
    $("telRateAdj").textContent = `${Number(data.rate_adjust || 1).toFixed(4)}x`;
  }

  async function pollActiveChainTelemetry() {
    if (telemetryInFlight || document.hidden || activeView !== "chain") return;
    const chain = getActiveChain();
    if (!chain) return;
    telemetryInFlight = true;
    try {
      const data = await api(
        `/api/chains/${encodeURIComponent(chain.id)}/telemetry`
      );
      if (getActiveChain()?.id === chain.id) {
        renderTelemetry(data);
      }
    } catch (_err) {
      // Keep meters quiet during transient reconnects
    } finally {
      telemetryInFlight = false;
    }
  }

  function startTelemetryPolling() {
    const desiredMs = APP.state?.global_safe_mode ? 350 : 140;
    if (telemetryTimer && telemetryIntervalMs === desiredMs) return;
    if (telemetryTimer) clearInterval(telemetryTimer);
    telemetryIntervalMs = desiredMs;
    telemetryTimer = setInterval(pollActiveChainTelemetry, desiredMs);
  }

  function renderAll() {
    if (!APP.state) return;
    renderHeader();
    renderChainTabs();

    $("routingView").classList.toggle("active", activeView === "routing");
    $("chainView").classList.toggle("active", activeView === "chain");

    if (activeView === "routing") {
      renderRoutingView();
    } else {
      renderSubtabs();
      renderChainView();
      pollActiveChainTelemetry();
    }
  }

  /* ================= API ACTIONS ================= */

  async function selectChainTab(chainId) {
    activeView = "chain";
    APP.state.active_chain_id = chainId;
    selectedBandIdx = 0;
    peakHold = {};
    renderAll();
    try {
      await api("/api/global", {
        method: "PATCH",
        body: JSON.stringify({ active_chain_id: chainId }),
      });
    } catch (_err) {
      // Non-fatal
    }
  }

  async function patchGlobal(partial) {
    try {
      setStatus("Updating global state…");
      const data = await api("/api/global", {
        method: "PATCH",
        body: JSON.stringify(partial),
      });
      APP.state = data.state;
      setStatus(
        APP.state.global_bypass ? "Global Bypass ON" : "Synced (Global)"
      );
      renderAll();
    } catch (err) {
      showToast(err.message, true);
      setStatus("Error");
    }
  }

  function playBrowserVolumeCue(volPct) {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!cueAudioCtx) cueAudioCtx = new AC();
      if (cueAudioCtx.state === "suspended") cueAudioCtx.resume();
      const now = cueAudioCtx.currentTime;
      const gain = cueAudioCtx.createGain();
      const peak = Math.max(0.0001, (Math.min(100, Math.max(0, volPct)) / 100) * 0.35);
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.linearRampToValueAtTime(peak, now + 0.004);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.095);
      gain.connect(cueAudioCtx.destination);

      const osc1 = cueAudioCtx.createOscillator();
      osc1.type = "sine";
      osc1.frequency.setValueAtTime(587.33, now);
      osc1.connect(gain);
      osc1.start(now);
      osc1.stop(now + 0.1);
    } catch (_err) {
      // Ignore Web Audio blocks
    }
  }

  function updateGlobalVolUiOnly(volVal, muted) {
    const volLabel = $("globalVolLabel");
    const muteBtn = $("globalMuteBtn");
    if (volLabel) {
      volLabel.textContent = muted ? "MUTE" : `${Math.round(volVal)}%`;
      volLabel.className = "mono vol-readout" + (
        muted ? "" : (volVal > 85 ? " vol-high" : (volVal > 70 ? " vol-warn" : ""))
      );
    }
    if (muteBtn) {
      muteBtn.textContent = muted ? "🔇" : "🔊";
      muteBtn.classList.toggle("muted", !!muted);
    }
  }

  async function sendGlobalVolume({ volume, muted, playCue = true }) {
    try {
      const res = await api("/api/global/volume", {
        method: "POST",
        body: JSON.stringify({
          ...(volume !== undefined ? { volume } : {}),
          ...(muted !== undefined ? { muted } : {}),
          play_cue: !!playCue,
        }),
      });
      if (res.state) APP.state = res.state;
      updateGlobalVolUiOnly(res.volume ?? APP.state.global_volume, res.muted ?? APP.state.global_muted);
      if (playCue && !res.muted && (res.volume ?? 0) > 0 && !res.played_on_host) {
        playBrowserVolumeCue(res.volume ?? 40);
      }
      setStatus(res.muted ? "Global Output Muted" : `Global Volume: ${Math.round(res.volume)}%`);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function setUsbMode(mode) {
    try {
      setStatus(`Switching USB to ${mode.toUpperCase()}…`);
      const data = await api("/api/usb-mode", {
        method: "POST",
        body: JSON.stringify({ mode }),
      });
      APP.state = data.state;
      APP.usb_budget = data.usb_budget;
      setStatus(
        data.script_ran
          ? `USB Mode: ${mode.toUpperCase()}`
          : `USB Mode: ${mode.toUpperCase()} (dev preview)`
      );
      showToast(
        data.note || `Switched USB gadget mode to ${mode.toUpperCase()}`
      );
      renderAll();
    } catch (err) {
      showToast(err.message, true);
      setStatus("USB switch failed");
    }
  }

  async function patchChain(chainId, partial) {
    try {
      setStatus("Applying DSP…");
      const data = await api(`/api/chains/${encodeURIComponent(chainId)}`, {
        method: "PATCH",
        body: JSON.stringify(partial),
      });
      APP.state = data.state;
      const cdsp = data.camilladsp || {};
      if (cdsp.connected) {
        setStatus(
          `Synced :${cdsp.port}${cdsp.version ? " v" + cdsp.version : ""} (${cdsp.active_filters ?? 0} filters)`
        );
      } else {
        const why = cdsp.reason ? ` — ${cdsp.reason.slice(0, 60)}` : "";
        setStatus(
          cdsp.bypass
            ? `Saved :${cdsp.port} (Bypassed)`
            : `Saved :${cdsp.port} (Offline${why})`
        );
      }
      renderAll();
    } catch (err) {
      showToast(err.message, true);
      setStatus("Save failed");
    }
  }

  function attachPluginToChain(item) {
    const c = getActiveChain();
    if (!c) return;
    const slotId = `${item.id}_${Date.now().toString(36).slice(-4)}`;
    const plugins = [
      ...c.plugins,
      {
        id: slotId,
        name: item.name,
        plugin_type: item.plugin_type || "custom",
        uri_or_file: item.uri_or_file || "",
        label: item.label || "",
        detail: item.detail || item.desc || "",
        enabled: true,
        params: {},
      },
    ];
    fxExpandedSlots.add(`${c.id}:${slotId}`);
    showToast(`Attached "${item.name}" to ${c.name} — loading live FX rack…`);
    patchChain(c.id, { plugins });
  }

  async function uploadHrirFiles(fileList) {
    for (const file of Array.from(fileList || [])) {
      const fd = new FormData();
      fd.append("file", file);
      try {
        setStatus(`Uploading ${file.name}…`);
        const data = await api("/api/assets/hrirs", { method: "POST", body: fd });
        APP.hrir_items = data.hrir_items || [];
        APP.hrirs = data.hrirs || [];
        showToast(`Uploaded HRIR "${data.uploaded.filename}"`);
        setStatus("HRIR uploaded");
        renderChainView();
      } catch (err) {
        showToast(err.message, true);
        setStatus("HRIR upload failed");
      }
    }
  }

  async function uploadPluginFile(file) {
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const dn = $("pluginUploadName").value.trim();
    const pt = $("pluginUploadType").value;
    if (dn) fd.append("display_name", dn);
    if (pt) fd.append("plugin_type", pt);
    try {
      setStatus(`Uploading ${file.name}…`);
      const data = await api("/api/assets/plugins", { method: "POST", body: fd });
      APP.plugin_library = data.plugin_library;
      $("pluginUploadName").value = "";
      showToast(`Uploaded plugin "${data.uploaded.name}"`);
      setStatus("Plugin uploaded");
      await loadPluginCatalog(true);
      renderAssetsTables(getActiveChain());
    } catch (err) {
      showToast(err.message, true);
      setStatus("Plugin upload failed");
    }
  }

  async function uploadSampleFile(file) {
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const data = await api("/api/assets/samples", { method: "POST", body: fd });
      APP.samples = data.samples || [];
      renderAssetsTables(getActiveChain());
      showToast(`Saved "${data.uploaded.filename}" to Pi`);
      soundId?.loadFromUrl(data.uploaded.url, data.uploaded.filename);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function duplicateActiveChain() {
    const chain = getActiveChain();
    if (!chain) return;
    try {
      const data = await api(
        `/api/chains/${encodeURIComponent(chain.id)}/duplicate`,
        { method: "POST" }
      );
      APP.state = data.state;
      activeView = "chain";
      showToast(`Created ${data.chain.name}`);
      renderAll();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function deleteActiveChain() {
    const chain = getActiveChain();
    if (!chain) return;
    if (!confirm(`Delete DSP chain "${chain.name}"?`)) return;
    try {
      const data = await api(`/api/chains/${encodeURIComponent(chain.id)}`, {
        method: "DELETE",
      });
      APP.state = data.state;
      activeView = "routing";
      showToast(`Deleted ${chain.name}`);
      renderAll();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function showChainYaml() {
    const chain = getActiveChain();
    if (!chain) return;
    try {
      const data = await api(
        `/api/chains/${encodeURIComponent(chain.id)}/camilla-config`
      );
      lastYaml = data.yaml || "";
      $("yamlModalTitle").textContent = `CamillaDSP YAML — ${chain.name} (:${data.port})`;
      $("yamlCode").textContent = lastYaml;
      openModal("yamlModal");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function showDeployPreview() {
    try {
      const data = await api("/api/system/deploy-preview");
      $("deploySummaryBadges").innerHTML = `
        <span class="badge ok">v${escapeHtml(data.version)}</span>
        <span class="badge">${escapeHtml(data.usb_mode.toUpperCase())} mode</span>
        ${data.global_safe_mode ? '<span class="badge ok">SAFE MODE (16-bit USB)</span>' : ""}
        <span class="badge">${data.bundled_assets.hrir_count} HRIR(s)</span>
        <span class="badge">${data.bundled_assets.uploaded_plugin_count} dev plugin(s)</span>
        <span class="badge">${data.bundled_assets.system_plugin_count} system plugin(s)</span>
      `;
      $("deployBuildCmds").textContent =
        `${data.build_command}\n${data.install_command}`;
      $("deployGadgetCode").textContent = data.gadget_script_preview;
      $("deployPipewireCode").textContent = data.pipewire_preview;
      $("deployChainsBody").innerHTML = data.chains
        .map(
          (ch) => `
        <tr>
          <td><strong>${escapeHtml(ch.name)}</strong></td>
          <td class="mono small">${escapeHtml(ch.unit)}</td>
          <td class="mono small">${escapeHtml(ch.config_path)}</td>
          <td class="mono">:${escapeHtml(ch.port)}</td>
          <td>${ch.bypass ? '<span class="bypass-pill">BYPASS</span>' : '<span class="badge ok">ACTIVE</span>'}</td>
        </tr>
      `
        )
        .join("");
      openModal("deployModal");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function applyLiveRouting(applyUsb) {
    const logEl = $("applyRoutingLog");
    logEl.classList.remove("hidden");
    logEl.textContent = applyUsb
      ? "Rebinding USB gadget and restarting PipeWire / CamillaDSP services…"
      : "Generating configs and restarting PipeWire / CamillaDSP services…";
    try {
      const data = await api("/api/system/apply-routing", {
        method: "POST",
        body: JSON.stringify({ apply_usb: !!applyUsb }),
      });
      if (data.applied) {
        logEl.textContent = data.output || "Applied cleanly.";
        showToast(applyUsb ? "USB & audio routing applied!" : "Audio routing applied!");
      } else {
        logEl.textContent = data.note || "Dev mode: scripts not installed yet.";
        showToast(data.note || "Dev mode preview only");
      }
    } catch (err) {
      logEl.textContent = `ERROR: ${err.message}`;
      showToast(err.message, true);
    }
  }

  async function patchCable(cableId, partial) {
    try {
      const data = await api(`/api/cables/${encodeURIComponent(cableId)}`, {
        method: "PATCH",
        body: JSON.stringify(partial),
      });
      APP.state = data.state;
      APP.devices = data.devices;
      APP.usb_budget = data.usb_budget;
      setStatus("Virtual cables updated");
      renderAll();
    } catch (err) {
      showToast(err.message, true);
      renderAll();
    }
  }

  async function deleteCable(cableId) {
    try {
      const data = await api(`/api/cables/${encodeURIComponent(cableId)}`, {
        method: "DELETE",
      });
      APP.state = data.state;
      APP.devices = data.devices;
      APP.usb_budget = data.usb_budget;
      showToast("Virtual cable removed");
      renderAll();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  /* ================= MODALS ================= */

  function openChainModal(editChain = null) {
    $("chainFormId").value = editChain ? editChain.id : "";
    $("chainModalTitle").textContent = editChain
      ? `Edit Chain — ${editChain.name}`
      : "Add DSP Chain";
    $("chainFormSubmit").textContent = editChain ? "Save Changes" : "Create Chain";
    $("chainFormName").value = editChain ? editChain.name : "";
    $("chainFormRole").value = editChain ? editChain.role : "playback";
    $("chainFormColor").value = editChain ? editChain.color : "#38bdf8";
    $("chainFormRate").value = String(editChain ? editChain.sample_rate : 48000);
    $("chainFormInCh").value = editChain
      ? (editChain.input_channels || [0, 1]).join(",")
      : "0,1";
    $("chainFormOutCh").value = editChain
      ? (editChain.output_channels || [0, 1]).join(",")
      : "0,1";
    $("chainFormBypass").checked = editChain ? !!editChain.bypass : false;

    const defaultIn =
      editChain?.input_device_id || APP.devices.inputs?.[0]?.id || "";
    const defaultOut =
      editChain?.output_device_id || APP.devices.outputs?.[0]?.id || "";
    $("chainFormInput").innerHTML = buildGroupedDeviceOptions("input", defaultIn);
    $("chainFormOutput").innerHTML = buildGroupedDeviceOptions("output", defaultOut);
    openModal("chainModal");
  }

  function openCableModal(editCableId = null) {
    const cable = editCableId
      ? APP.state.virtual_cables.find((c) => c.id === editCableId)
      : null;
    $("cableFormId").value = cable ? cable.id : "";
    $("cableModalTitle").textContent = cable
      ? `Edit Virtual Cable — ${cable.name}`
      : "Add Virtual USB Cable";
    $("cableFormSubmit").textContent = cable ? "Save Cable" : "Add Cable";
    $("cableFormName").value = cable ? cable.name : "";
    $("cableFormDirection").value = cable ? cable.direction : "from_host";
    $("cableFormFunction").value = cable ? cable.uac_function : "uac2.0";
    $("cableFormOffset").value = cable ? cable.channel_offset : 0;
    $("cableFormChannels").value = cable ? cable.channels : 2;
    $("cableFormRate").value = String(cable ? cable.sample_rate : 48000);
    $("cableFormEnabled").checked = cable ? !!cable.enabled : true;
    openModal("cableModal");
  }

  /* ================= EVENTS ================= */

  function bindInspectorEvents() {
    const mutateSelected = (fn, commit = true) => {
      const c = getActiveChain();
      if (!c || !c.peq_bands.length || selectedBandIdx < 0) return;
      const bands = JSON.parse(JSON.stringify(c.peq_bands));
      fn(bands[selectedBandIdx]);
      if (commit) {
        patchChain(c.id, { peq_bands: bands });
      } else {
        peqGraph?.setData({ bands, selectedIndex: selectedBandIdx });
        renderPeqInspector(c, bands);
      }
    };

    $("inspEnabledCheck").addEventListener("change", (e) =>
      mutateSelected((b) => { b.enabled = e.target.checked; })
    );
    $("inspDeleteBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (!c || selectedBandIdx < 0) return;
      const bands = c.peq_bands.filter((_, i) => i !== selectedBandIdx);
      selectedBandIdx = Math.max(0, Math.min(selectedBandIdx, bands.length - 1));
      patchChain(c.id, { peq_bands: bands });
    });
    $("inspTypePills").querySelectorAll(".type-pill").forEach((pill) => {
      pill.addEventListener("click", () =>
        mutateSelected((b) => {
          b.type = pill.dataset.ftype;
          if (GAINLESS_TYPES.has(b.type)) b.gain = 0.0;
        })
      );
    });

    $("inspFreqSlider").addEventListener("input", (e) =>
      mutateSelected((b) => { b.freq = sliderToFreq(e.target.value); }, false)
    );
    $("inspFreqSlider").addEventListener("change", (e) =>
      mutateSelected((b) => { b.freq = sliderToFreq(e.target.value); }, true)
    );
    $("inspFreqNum").addEventListener("change", (e) =>
      mutateSelected((b) => { b.freq = Math.max(20, Math.min(20000, parseFloat(e.target.value) || 1000)); })
    );

    $("inspGainSlider").addEventListener("input", (e) =>
      mutateSelected((b) => { b.gain = parseFloat(e.target.value); }, false)
    );
    $("inspGainSlider").addEventListener("change", (e) =>
      mutateSelected((b) => { b.gain = parseFloat(e.target.value); }, true)
    );
    $("inspGainNum").addEventListener("change", (e) =>
      mutateSelected((b) => { b.gain = Math.max(-24, Math.min(24, parseFloat(e.target.value) || 0)); })
    );

    $("inspQSlider").addEventListener("input", (e) =>
      mutateSelected((b) => { b.q = sliderToQ(e.target.value); }, false)
    );
    $("inspQSlider").addEventListener("change", (e) =>
      mutateSelected((b) => { b.q = sliderToQ(e.target.value); }, true)
    );
    $("inspQNum").addEventListener("change", (e) =>
      mutateSelected((b) => { b.q = Math.max(0.1, Math.min(20, parseFloat(e.target.value) || 1)); })
    );
  }

  function bindDropZone(el, onFiles) {
    el.addEventListener("dragover", (e) => {
      e.preventDefault();
      el.classList.add("drag-over");
    });
    el.addEventListener("dragleave", () => el.classList.remove("drag-over"));
    el.addEventListener("drop", (e) => {
      e.preventDefault();
      el.classList.remove("drag-over");
      if (e.dataTransfer?.files?.length) onFiles(e.dataTransfer.files);
    });
  }

  function bindEvents() {
    // Initialize interactive PEQ graph (Step 2)
    if (window.PiDSPPEQ) {
      peqGraph = new window.PiDSPPEQ.PEQGraphController($("peqCanvas"), {
        onSelect: (idx) => {
          selectedBandIdx = idx;
          const c = getActiveChain();
          renderPeqInspector(c);
          $("peqTableBody")?.querySelectorAll(".peq-row").forEach((r, i) => {
            r.classList.toggle("peq-row-selected", i === idx);
          });
        },
        onPreview: (bands, idx) => {
          selectedBandIdx = idx;
          renderPeqInspector(getActiveChain(), bands);
        },
        onCommit: (bands, idx) => {
          selectedBandIdx = idx;
          const c = getActiveChain();
          if (c) patchChain(c.id, { peq_bands: bands });
        },
        onAddBand: ({ freq, gain, type, q }) => {
          const c = getActiveChain();
          if (!c) return;
          const nextId = c.peq_bands.reduce((m, b) => Math.max(m, b.id || 0), 0) + 1;
          const bands = [
            ...c.peq_bands,
            { id: nextId, type: type || "Peaking", freq, gain, q: q || 1.2, enabled: true },
          ];
          selectedBandIdx = bands.length - 1;
          patchChain(c.id, { peq_bands: bands });
        },
        onHeadroom: updateHeadroomBadge,
      });
    }

    // Initialize SoundID preference finder (Step 3)
    if (window.PiDSPSoundID) {
      soundId = new window.PiDSPSoundID.SoundIDController({
        onToast: showToast,
        onUploadSample: uploadSampleFile,
        onApply: ({ bands, mode, autoPreamp }) => {
          const c = getActiveChain();
          if (!c) return;
          let nextBands = bands;
          if (mode === "merge") {
            const startId = c.peq_bands.reduce((m, b) => Math.max(m, b.id || 0), 0);
            nextBands = [
              ...c.peq_bands,
              ...bands.map((b, i) => ({ ...b, id: startId + i + 1 })),
            ];
          }
          selectedBandIdx = 0;
          activeSubtab = "eq";
          showToast(`Applied SoundID curve (${nextBands.length} bands) with ${autoPreamp} dB preamp`);
          patchChain(c.id, {
            peq_bands: nextBands,
            preference_id: "balanced",
            preamp_db: Math.min(c.preamp_db, autoPreamp),
          });
        },
      });
      soundId.init({
        dropZone: $("sidDropZone"),
        fileInput: $("sidFileInput"),
        saveSampleBtn: $("sidSaveSampleInput"),
        builtInBtn: $("sidBuiltInBtn"),
        playBtn: $("sidPlayBtn"),
        trackLabel: $("sidTrackLabel"),
        loopRangeLabel: $("sidLoopRangeLabel"),
        volSlider: $("sidVolSlider"),
        volLabel: $("sidVolLabel"),
        waveCanvas: $("sidWaveCanvas"),
        blindToggle: $("sidBlindToggle"),
        wizardPanel: $("sidWizardPanel"),
        resultPanel: $("sidResultPanel"),
        stepBadge: $("sidStepBadge"),
        roundTitle: $("sidRoundTitle"),
        roundDesc: $("sidRoundDesc"),
        choiceGrid: $("sidChoiceGrid"),
        prevBtn: $("sidPrevBtn"),
        chooseBtn: $("sidChooseBtn"),
        restartBtn: $("sidRestartBtn"),
        resultBypassBtn: $("sidResultBypassBtn"),
        resultCurveCanvas: $("sidResultCurveCanvas"),
        resultTableBody: $("sidResultTableBody"),
        applyModeSelect: $("sidApplyMode"),
        applyBtn: $("sidApplyBtn"),
      });
      $("sidResultRestartBtn").addEventListener("click", () => {
        $("sidRestartBtn").click();
      });
    }

    bindInspectorEvents();

    // Asset drop zones (Step 4)
    bindDropZone($("hrirDropZone"), uploadHrirFiles);
    $("hrirFileInput").addEventListener("change", (e) => {
      if (e.target.files?.length) uploadHrirFiles(e.target.files);
      e.target.value = "";
    });
    bindDropZone($("pluginDropZone"), (files) => uploadPluginFile(files[0]));
    $("pluginFileInput").addEventListener("change", (e) => {
      if (e.target.files?.[0]) uploadPluginFile(e.target.files[0]);
      e.target.value = "";
    });
    $("systemPluginSearch").addEventListener("input", (e) => {
      fxSearchQuery = e.target.value || "";
      renderAssetsTables(getActiveChain());
    });

    // PEQ graph toolbar
    $("peqRangeToggleBtn").addEventListener("click", () => {
      if (!peqGraph) return;
      const next = peqGraph.rangeDb === 18 ? 24 : 18;
      peqGraph.setRangeDb(next);
      $("peqRangeToggleBtn").textContent = `±${next} dB`;
    });
    $("peqOverlayToggleBtn").addEventListener("click", () => {
      if (!peqGraph) return;
      const next = !peqGraph.showTotalOverlay;
      peqGraph.setShowTotalOverlay(next);
      $("peqOverlayToggleBtn").textContent = `Total Curve: ${next ? "ON" : "OFF"}`;
    });
    $("autoPreampBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (!c) return;
      showToast(`Set safety preamp to ${lastHeadroom.suggestedPreamp.toFixed(1)} dB`);
      patchChain(c.id, { preamp_db: lastHeadroom.suggestedPreamp });
    });
    $("autoEqBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (!c || !window.PiDSPPEQ) return;
      $("autoEqTextarea").value = window.PiDSPPEQ.formatAutoEQ(c.peq_bands, c.preamp_db);
      openModal("autoEqModal");
    });
    $("copyAutoEqBtn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("autoEqTextarea").value);
        showToast("AutoEQ text copied");
      } catch (_err) {
        showToast("Select and copy manually", true);
      }
    });
    $("importAutoEqBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (!c || !window.PiDSPPEQ) return;
      const parsed = window.PiDSPPEQ.parseAutoEQ($("autoEqTextarea").value);
      if (!parsed.bands.length) {
        showToast("No valid EqualizerAPO/AutoEQ Filter lines found.", true);
        return;
      }
      const patch = { peq_bands: parsed.bands };
      if (parsed.preampDb !== null) patch.preamp_db = parsed.preampDb;
      selectedBandIdx = 0;
      closeModal("autoEqModal");
      showToast(`Imported ${parsed.bands.length} AutoEQ bands`);
      patchChain(c.id, patch);
    });

    // Core navigation & actions
    $("overviewTabBtn").addEventListener("click", () => {
      activeView = "routing";
      renderAll();
    });
    $("deployPreviewBtn").addEventListener("click", showDeployPreview);
    $("applyRoutingBtn").addEventListener("click", () => applyLiveRouting(false));
    $("applyRoutingUsbBtn").addEventListener("click", () => applyLiveRouting(true));
    $("addChainBtn").addEventListener("click", () => openChainModal(null));
    $("addCableBtn").addEventListener("click", () => openCableModal(null));
    $("addPluginBtn").addEventListener("click", () => {
      $("pluginForm").reset();
      openModal("pluginModal");
    });

    $("globalVolSlider").addEventListener("input", (e) => {
      const vol = parseFloat(e.target.value);
      APP.state.global_volume = vol;
      if (APP.state.global_muted && vol > 0) APP.state.global_muted = false;
      updateGlobalVolUiOnly(vol, APP.state.global_muted);
      const now = Date.now();
      if (now - volLastCueTs >= 180) {
        volLastCueTs = now;
        sendGlobalVolume({ volume: vol, muted: false, playCue: true });
      }
    });
    $("globalVolSlider").addEventListener("change", (e) => {
      const vol = parseFloat(e.target.value);
      clearTimeout(volCommitTimer);
      const shouldCue = Date.now() - volLastCueTs >= 120;
      if (shouldCue) volLastCueTs = Date.now();
      volCommitTimer = setTimeout(() => {
        sendGlobalVolume({ volume: vol, muted: APP.state.global_muted, playCue: shouldCue });
      }, 20);
    });
    $("globalMuteBtn").addEventListener("click", () => {
      const nextMute = !APP.state.global_muted;
      sendGlobalVolume({ volume: APP.state.global_volume, muted: nextMute, playCue: false });
    });
    $("globalVolCueBtn").addEventListener("click", () => {
      sendGlobalVolume({ volume: APP.state.global_volume, muted: false, playCue: true });
    });
    $("globalSafeModeBtn").addEventListener("click", async () => {
      const next = !APP.state.global_safe_mode;
      await patchGlobal({ global_safe_mode: next });
      showToast(
        next
          ? "Global Safe Mode ON: 1024-sample drift-synced buffers, PipeWire 1024 quantum, performance CPU, reduced USB polling (optional 16-bit USB rebind in Pi Deploy / .deb)."
          : "Global Safe Mode OFF: restored normal low-latency buffers & polling."
      );
    });
    $("globalBypassBtn").addEventListener("click", () =>
      patchGlobal({ global_bypass: !APP.state.global_bypass })
    );
    $("usbPcBtn").addEventListener("click", () => setUsbMode("pc"));
    $("usbPs5Btn").addEventListener("click", () => setUsbMode("ps5"));

    $("chainBypassBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { bypass: !c.bypass });
    });
    $("centerDspBlock").addEventListener("click", () => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { bypass: !c.bypass });
    });
    $("chainEditBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (c) openChainModal(c);
    });
    $("chainYamlBtn").addEventListener("click", showChainYaml);
    $("chainDuplicateBtn").addEventListener("click", duplicateActiveChain);
    $("chainDeleteBtn").addEventListener("click", deleteActiveChain);

    $("chainInputSelect").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { input_device_id: e.target.value });
    });
    $("chainOutputSelect").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { output_device_id: e.target.value });
    });
    $("chainInputChannels").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c)
        patchChain(c.id, {
          input_channels: parseChannelsInput(e.target.value, c.input_channels),
        });
    });
    $("chainOutputChannels").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c)
        patchChain(c.id, {
          output_channels: parseChannelsInput(e.target.value, c.output_channels),
        });
    });
    $("chainSampleRate").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { sample_rate: parseInt(e.target.value, 10) });
    });
    $("chainChunksizeSelect").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { chunksize: parseInt(e.target.value, 10) });
    });
    $("chainClipProtectBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { clip_protection: !c.clip_protection });
    });
    $("chainUpwardCompBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { upward_compressor: !c.upward_compressor });
    });

    document.querySelectorAll(".subtab").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeSubtab = btn.dataset.subtab;
        renderSubtabs();
      });
    });

    $("chainPreampSlider").addEventListener("input", (e) => {
      $("chainPreampLabel").textContent = `${parseFloat(e.target.value).toFixed(1)} dB`;
      $("spatialPreampLabel").textContent = `${parseFloat(e.target.value).toFixed(1)} dB`;
    });
    $("chainPreampSlider").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { preamp_db: parseFloat(e.target.value) });
    });
    $("spatialPreampSlider").addEventListener("input", (e) => {
      $("spatialPreampLabel").textContent = `${parseFloat(e.target.value).toFixed(1)} dB`;
      $("chainPreampLabel").textContent = `${parseFloat(e.target.value).toFixed(1)} dB`;
    });
    $("spatialPreampSlider").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { preamp_db: parseFloat(e.target.value) });
    });
    $("chainVolumeSlider").addEventListener("input", (e) => {
      const vol = parseFloat(e.target.value);
      $("chainVolumeLabel").textContent = `${Math.round(vol)}%`;
      const [b, t] = calcLoudness(vol, $("chainLoudnessCheck").checked);
      $("loudnessReadout").textContent = `Bass +${b.toFixed(1)} dB / Treble +${t.toFixed(1)} dB`;
    });
    $("chainVolumeSlider").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { volume: parseFloat(e.target.value) });
    });
    $("chainLoudnessCheck").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { dynamic_loudness: e.target.checked });
    });

    $("chainHrirSelect").addEventListener("change", (e) => {
      const c = getActiveChain();
      if (c) patchChain(c.id, { hrir_file: e.target.value });
    });

    $("addBandBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (!c) return;
      const nextId =
        c.peq_bands.reduce((max, b) => Math.max(max, b.id || 0), 0) + 1;
      const bands = [
        ...c.peq_bands,
        {
          id: nextId,
          type: "Peaking",
          freq: 1000.0,
          gain: 0.0,
          q: 1.0,
          enabled: true,
        },
      ];
      selectedBandIdx = bands.length - 1;
      patchChain(c.id, { peq_bands: bands });
    });

    $("resetPeqBtn").addEventListener("click", () => {
      const c = getActiveChain();
      if (!c) return;
      const bands = c.peq_bands.map((b) => ({
        ...b,
        gain: 0.0,
        enabled: true,
      }));
      patchChain(c.id, { peq_bands: bands });
    });

    document.querySelectorAll("[data-close-modal]").forEach((el) => {
      el.addEventListener("click", () => closeModal(el.dataset.closeModal));
    });

    $("chainForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const editId = $("chainFormId").value;
      const payload = {
        name: $("chainFormName").value.trim(),
        role: $("chainFormRole").value,
        color: $("chainFormColor").value,
        sample_rate: parseInt($("chainFormRate").value, 10),
        input_device_id: $("chainFormInput").value,
        output_device_id: $("chainFormOutput").value,
        input_channels: parseChannelsInput($("chainFormInCh").value, [0, 1]),
        output_channels: parseChannelsInput($("chainFormOutCh").value, [0, 1]),
        bypass: $("chainFormBypass").checked,
      };
      try {
        if (editId) {
          await patchChain(editId, payload);
          showToast(`Updated ${payload.name}`);
        } else {
          const data = await api("/api/chains", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          APP.state = data.state;
          activeView = "chain";
          selectedBandIdx = 0;
          showToast(`Created ${data.chain.name}`);
          renderAll();
        }
        closeModal("chainModal");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("cableForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const editId = $("cableFormId").value;
      const payload = {
        name: $("cableFormName").value.trim(),
        direction: $("cableFormDirection").value,
        uac_function: $("cableFormFunction").value.trim() || "uac2.0",
        channel_offset: parseInt($("cableFormOffset").value, 10) || 0,
        channels: parseInt($("cableFormChannels").value, 10) || 2,
        sample_rate: parseInt($("cableFormRate").value, 10) || 48000,
        enabled: $("cableFormEnabled").checked,
      };
      try {
        const data = editId
          ? await api(`/api/cables/${encodeURIComponent(editId)}`, {
              method: "PATCH",
              body: JSON.stringify(payload),
            })
          : await api("/api/cables", {
              method: "POST",
              body: JSON.stringify(payload),
            });
        APP.state = data.state;
        APP.devices = data.devices;
        APP.usb_budget = data.usb_budget;
        closeModal("cableModal");
        showToast(editId ? "Virtual cable updated" : "Virtual cable added");
        renderAll();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("pluginForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const c = getActiveChain();
      if (!c) return;
      const name = $("pluginFormName").value.trim();
      const pluginId =
        name
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "_")
          .replace(/^_|_$/g, "") || `plugin_${Date.now()}`;
      const plugins = [
        ...c.plugins,
        {
          id: `${pluginId}_${c.plugins.length + 1}`,
          name,
          plugin_type: $("pluginFormType").value,
          uri_or_file: $("pluginFormUri").value.trim(),
          detail: $("pluginFormDetail").value.trim(),
          enabled: true,
          params: {},
        },
      ];
      closeModal("pluginModal");
      patchChain(c.id, { plugins });
    });

    $("copyYamlBtn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(lastYaml);
        showToast("YAML copied to clipboard");
      } catch (_err) {
        showToast("Could not copy automatically — select text manually", true);
      }
    });

    window.addEventListener("resize", () => {
      if (activeView === "routing") drawPatchbayWires();
    });
  }

  async function init() {
    bindEvents();
    try {
      const data = await api("/api/bootstrap");
      APP = data;
      setStatus("Ready");
      renderAll();
      loadPluginCatalog(false);
      startTelemetryPolling();
    } catch (err) {
      setStatus("Failed to load");
      showToast(err.message, true);
    }
  }

  init();
})();
