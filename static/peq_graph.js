(() => {
  "use strict";

  const F_MIN = 20;
  const F_MAX = 20000;
  const GAINLESS_TYPES = new Set(["Highpass", "Lowpass", "Bandpass", "Notch"]);

  const BAND_COLORS = [
    "#4da3ff",
    "#a78bfa",
    "#22c55e",
    "#f59e0b",
    "#f472b6",
    "#38bdf8",
    "#fb7185",
    "#34d399",
    "#c084fc",
    "#facc15",
  ];

  const TYPE_SHORT = {
    Peaking: "PK",
    Lowshelf: "LS",
    Highshelf: "HS",
    Highpass: "HP",
    Lowpass: "LP",
    Bandpass: "BP",
    Notch: "NT",
  };

  const GRID_FREQS = [20, 30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function formatFreq(f) {
    if (f >= 1000) {
      const k = f / 1000;
      return k >= 10 ? `${k.toFixed(1)}k` : `${k.toFixed(2).replace(/\.?0+$/, "")}k`;
    }
    return `${Math.round(f)}`;
  }

  function bandColor(idx) {
    return BAND_COLORS[idx % BAND_COLORS.length];
  }

  /**
   * RBJ / CamillaDSP normalized digital biquad coefficients.
   */
  function computeBiquadCoeffs(type, freq, gainDb, q, sampleRate) {
    const fs = sampleRate || 48000;
    const fc = clamp(Number(freq) || 1000, 10, fs * 0.49);
    const Q = clamp(Number(q) || 1.0, 0.1, 20.0);
    const gain = clamp(Number(gainDb) || 0, -24, 24);
    const w0 = (2 * Math.PI * fc) / fs;
    const cosw = Math.cos(w0);
    const sinw = Math.sin(w0);
    const alpha = sinw / (2 * Q);
    const A = Math.pow(10, gain / 40);
    const sqrtA = Math.sqrt(A);

    let b0 = 1, b1 = 0, b2 = 0, a0 = 1, a1 = 0, a2 = 0;

    switch (type) {
      case "Peaking":
        b0 = 1 + alpha * A;
        b1 = -2 * cosw;
        b2 = 1 - alpha * A;
        a0 = 1 + alpha / A;
        a1 = -2 * cosw;
        a2 = 1 - alpha / A;
        break;
      case "Lowshelf": {
        const twoSqrtAAlpha = 2 * sqrtA * alpha;
        b0 = A * (A + 1 - (A - 1) * cosw + twoSqrtAAlpha);
        b1 = 2 * A * (A - 1 - (A + 1) * cosw);
        b2 = A * (A + 1 - (A - 1) * cosw - twoSqrtAAlpha);
        a0 = A + 1 + (A - 1) * cosw + twoSqrtAAlpha;
        a1 = -2 * (A - 1 + (A + 1) * cosw);
        a2 = A + 1 + (A - 1) * cosw - twoSqrtAAlpha;
        break;
      }
      case "Highshelf": {
        const twoSqrtAAlpha = 2 * sqrtA * alpha;
        b0 = A * (A + 1 + (A - 1) * cosw + twoSqrtAAlpha);
        b1 = -2 * A * (A - 1 + (A + 1) * cosw);
        b2 = A * (A + 1 + (A - 1) * cosw - twoSqrtAAlpha);
        a0 = A + 1 - (A - 1) * cosw + twoSqrtAAlpha;
        a1 = 2 * (A - 1 - (A + 1) * cosw);
        a2 = A + 1 - (A - 1) * cosw - twoSqrtAAlpha;
        break;
      }
      case "Highpass":
        b0 = (1 + cosw) / 2;
        b1 = -(1 + cosw);
        b2 = (1 + cosw) / 2;
        a0 = 1 + alpha;
        a1 = -2 * cosw;
        a2 = 1 - alpha;
        break;
      case "Lowpass":
        b0 = (1 - cosw) / 2;
        b1 = 1 - cosw;
        b2 = (1 - cosw) / 2;
        a0 = 1 + alpha;
        a1 = -2 * cosw;
        a2 = 1 - alpha;
        break;
      case "Bandpass":
        b0 = alpha;
        b1 = 0;
        b2 = -alpha;
        a0 = 1 + alpha;
        a1 = -2 * cosw;
        a2 = 1 - alpha;
        break;
      case "Notch":
        b0 = 1;
        b1 = -2 * cosw;
        b2 = 1;
        a0 = 1 + alpha;
        a1 = -2 * cosw;
        a2 = 1 - alpha;
        break;
      default:
        return { b0: 1, b1: 0, b2: 0, a1: 0, a2: 0 };
    }

    return {
      b0: b0 / a0,
      b1: b1 / a0,
      b2: b2 / a0,
      a1: a1 / a0,
      a2: a2 / a0,
    };
  }

  function evalMagnitudeDb(coeffs, freq, sampleRate) {
    const fs = sampleRate || 48000;
    const w = (2 * Math.PI * clamp(freq, 1, fs * 0.499)) / fs;
    const c1 = Math.cos(w);
    const s1 = Math.sin(w);
    const c2 = Math.cos(2 * w);
    const s2 = Math.sin(2 * w);

    const numRe = coeffs.b0 + coeffs.b1 * c1 + coeffs.b2 * c2;
    const numIm = -(coeffs.b1 * s1 + coeffs.b2 * s2);
    const denRe = 1 + coeffs.a1 * c1 + coeffs.a2 * c2;
    const denIm = -(coeffs.a1 * s1 + coeffs.a2 * s2);

    const numMag2 = numRe * numRe + numIm * numIm;
    const denMag2 = denRe * denRe + denIm * denIm;
    const mag2 = numMag2 / Math.max(denMag2, 1e-18);
    return 10 * Math.log10(Math.max(mag2, 1e-12));
  }

  function evalBandsResponseDb(bands, freq, sampleRate) {
    let sum = 0;
    for (let i = 0; i < bands.length; i++) {
      const b = bands[i];
      if (!b || b.enabled === false) continue;
      if (!GAINLESS_TYPES.has(b.type) && Math.abs(Number(b.gain) || 0) < 0.005) {
        continue;
      }
      const c = computeBiquadCoeffs(b.type, b.freq, b.gain, b.q, sampleRate);
      sum += evalMagnitudeDb(c, freq, sampleRate);
    }
    return sum;
  }

  function computeHeadroom(bands, preampDb, sampleRate, extraFilters) {
    const steps = 220;
    const logMin = Math.log10(F_MIN);
    const logMax = Math.log10(F_MAX);
    let peakDb = 0;
    for (let i = 0; i <= steps; i++) {
      const f = Math.pow(10, logMin + (i / steps) * (logMax - logMin));
      let db = evalBandsResponseDb(bands, f, sampleRate);
      if (extraFilters && extraFilters.length) {
        db += evalBandsResponseDb(extraFilters, f, sampleRate);
      }
      if (db > peakDb) peakDb = db;
    }
    const netPeakDb = peakDb + (Number(preampDb) || 0);
    const suggestedPreamp = Math.max(-24, Math.min(0, -Math.ceil((peakDb + 0.5) * 2) / 2));
    return {
      peakDb: +peakDb.toFixed(1),
      netPeakDb: +netPeakDb.toFixed(1),
      clipping: netPeakDb > 0.1,
      suggestedPreamp: +suggestedPreamp.toFixed(1),
    };
  }

  function parseAutoEQ(text) {
    const lines = String(text || "").split(/\r?\n/);
    let preampDb = null;
    const bands = [];
    const typeMap = {
      PK: "Peaking",
      PEAKING: "Peaking",
      LS: "Lowshelf",
      LSC: "Lowshelf",
      LOWSHELF: "Lowshelf",
      HS: "Highshelf",
      HSC: "Highshelf",
      HIGHSHELF: "Highshelf",
      HP: "Highpass",
      HPQ: "Highpass",
      HIGHPASS: "Highpass",
      LP: "Lowpass",
      LPQ: "Lowpass",
      LOWPASS: "Lowpass",
      BP: "Bandpass",
      BANDPASS: "Bandpass",
      NO: "Notch",
      NOTCH: "Notch",
    };

    for (const raw of lines) {
      const line = raw.trim();
      if (!line) continue;
      const preMatch = line.match(/^Preamp:\s*([+-]?\d+(?:\.\d+)?)\s*dB/i);
      if (preMatch) {
        preampDb = clamp(parseFloat(preMatch[1]), -24, 12);
        continue;
      }
      const fMatch = line.match(
        /^Filter\s+(\d+):\s*(ON|OFF)\s+([A-Za-z]+)\s+Fc\s+(\d+(?:\.\d+)?)\s*Hz(?:\s+Gain\s+([+-]?\d+(?:\.\d+)?)\s*dB)?(?:\s+Q\s+(\d+(?:\.\d+)?))?/i
      );
      if (!fMatch) continue;
      const enabled = fMatch[2].toUpperCase() === "ON";
      const mappedType = typeMap[fMatch[3].toUpperCase()] || "Peaking";
      const freq = clamp(parseFloat(fMatch[4]), F_MIN, F_MAX);
      const gain = fMatch[5] !== undefined && !GAINLESS_TYPES.has(mappedType)
        ? clamp(parseFloat(fMatch[5]), -24, 24)
        : 0.0;
      const q = fMatch[6] !== undefined ? clamp(parseFloat(fMatch[6]), 0.1, 20) : 1.0;
      bands.push({
        id: bands.length + 1,
        type: mappedType,
        freq: +freq.toFixed(1),
        gain: +gain.toFixed(2),
        q: +q.toFixed(2),
        enabled,
      });
    }
    return { preampDb, bands };
  }

  function formatAutoEQ(bands, preampDb) {
    const revMap = {
      Peaking: "PK",
      Lowshelf: "LSC",
      Highshelf: "HSC",
      Highpass: "HPQ",
      Lowpass: "LPQ",
      Bandpass: "BP",
      Notch: "NO",
    };
    const lines = [`Preamp: ${Number(preampDb || 0).toFixed(1)} dB`];
    (bands || []).forEach((b, i) => {
      const code = revMap[b.type] || "PK";
      const state = b.enabled ? "ON" : "OFF";
      const freq = Math.round(Number(b.freq) || 1000);
      const q = Number(b.q || 1).toFixed(2);
      if (GAINLESS_TYPES.has(b.type)) {
        lines.push(`Filter ${i + 1}: ${state} ${code} Fc ${freq} Hz Q ${q}`);
      } else {
        const gain = Number(b.gain || 0).toFixed(1);
        lines.push(`Filter ${i + 1}: ${state} ${code} Fc ${freq} Hz Gain ${gain} dB Q ${q}`);
      }
    });
    return lines.join("\n") + "\n";
  }

  class PEQGraphController {
    constructor(canvas, opts = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.bands = [];
      this.sampleRate = 48000;
      this.preampDb = 0;
      this.extraFilters = [];
      this.rangeDb = opts.rangeDb || 18;
      this.showTotalOverlay = true;
      this.bypassed = false;
      this.selectedIndex = 0;
      this.hoverIndex = -1;
      this.dragIndex = -1;
      this.dragStart = null;
      this.width = 800;
      this.height = 310;
      this.pad = { left: 48, right: 20, top: 18, bottom: 30 };

      this.onSelect = opts.onSelect || (() => {});
      this.onPreview = opts.onPreview || (() => {});
      this.onCommit = opts.onCommit || (() => {});
      this.onAddBand = opts.onAddBand || (() => {});
      this.onHeadroom = opts.onHeadroom || (() => {});

      this._resizeObserver = null;
      this._bindEvents();
      this._observeSize();
    }

    _observeSize() {
      const resize = () => {
        const rect = this.canvas.getBoundingClientRect();
        if (rect.width < 10 || rect.height < 10) return;
        const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
        this.width = rect.width;
        this.height = rect.height;
        this.canvas.width = Math.round(rect.width * dpr);
        this.canvas.height = Math.round(rect.height * dpr);
        this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        this.draw();
      };
      if (typeof ResizeObserver !== "undefined") {
        this._resizeObserver = new ResizeObserver(resize);
        this._resizeObserver.observe(this.canvas);
      }
      window.addEventListener("resize", resize);
      requestAnimationFrame(resize);
    }

    setData({ bands, sampleRate, preampDb, extraFilters, bypassed, selectedIndex }) {
      if (Array.isArray(bands)) {
        this.bands = JSON.parse(JSON.stringify(bands));
      }
      if (sampleRate) this.sampleRate = sampleRate;
      if (preampDb !== undefined) this.preampDb = Number(preampDb) || 0;
      if (Array.isArray(extraFilters)) this.extraFilters = extraFilters;
      if (bypassed !== undefined) this.bypassed = !!bypassed;
      if (selectedIndex !== undefined) {
        this.selectedIndex = clamp(selectedIndex, -1, Math.max(-1, this.bands.length - 1));
      } else if (this.selectedIndex >= this.bands.length) {
        this.selectedIndex = this.bands.length - 1;
      }
      this.draw();
      this._emitHeadroom();
    }

    setRangeDb(rangeDb) {
      this.rangeDb = rangeDb === 24 ? 24 : 18;
      this.draw();
    }

    setShowTotalOverlay(show) {
      this.showTotalOverlay = !!show;
      this.draw();
    }

    setSelectedIndex(idx) {
      this.selectedIndex = idx;
      this.draw();
    }

    _plotRect() {
      return {
        x: this.pad.left,
        y: this.pad.top,
        w: Math.max(40, this.width - this.pad.left - this.pad.right),
        h: Math.max(40, this.height - this.pad.top - this.pad.bottom),
      };
    }

    _freqToX(freq) {
      const p = this._plotRect();
      const t = (Math.log10(clamp(freq, F_MIN, F_MAX)) - Math.log10(F_MIN)) /
        (Math.log10(F_MAX) - Math.log10(F_MIN));
      return p.x + t * p.w;
    }

    _xToFreq(x) {
      const p = this._plotRect();
      const t = clamp((x - p.x) / p.w, 0, 1);
      return Math.pow(10, Math.log10(F_MIN) + t * (Math.log10(F_MAX) - Math.log10(F_MIN)));
    }

    _dbToY(db) {
      const p = this._plotRect();
      const clamped = clamp(db, -this.rangeDb, this.rangeDb);
      const t = (this.rangeDb - clamped) / (2 * this.rangeDb);
      return p.y + t * p.h;
    }

    _yToDb(y) {
      const p = this._plotRect();
      const t = clamp((y - p.y) / p.h, 0, 1);
      return this.rangeDb - t * (2 * this.rangeDb);
    }

    _qToY(q) {
      // Map logarithmic Q [0.1..20] into graph height for gainless filter nodes
      const p = this._plotRect();
      const t = (Math.log10(clamp(q, 0.1, 20)) - Math.log10(0.1)) /
        (Math.log10(20) - Math.log10(0.1));
      return p.y + (1 - t) * p.h;
    }

    _yToQ(y) {
      const p = this._plotRect();
      const t = 1 - clamp((y - p.y) / p.h, 0, 1);
      return Math.pow(10, Math.log10(0.1) + t * (Math.log10(20) - Math.log10(0.1)));
    }

    _nodePos(band) {
      const x = this._freqToX(band.freq);
      const y = GAINLESS_TYPES.has(band.type)
        ? this._qToY(band.q)
        : this._dbToY(band.gain);
      return { x, y };
    }

    _hitTest(mx, my) {
      let bestIdx = -1;
      let bestDist = 17;
      for (let i = 0; i < this.bands.length; i++) {
        const pos = this._nodePos(this.bands[i]);
        const d = Math.hypot(mx - pos.x, my - pos.y);
        if (d <= bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      }
      return bestIdx;
    }

    _pointerPos(evt) {
      const rect = this.canvas.getBoundingClientRect();
      return { x: evt.clientX - rect.left, y: evt.clientY - rect.top };
    }

    _emitHeadroom() {
      const info = computeHeadroom(
        this.bands,
        this.preampDb,
        this.sampleRate,
        this.showTotalOverlay ? this.extraFilters : []
      );
      this.onHeadroom(info);
    }

    _bindEvents() {
      this.canvas.addEventListener("pointerdown", (e) => {
        const pt = this._pointerPos(e);
        const hit = this._hitTest(pt.x, pt.y);
        if (hit >= 0) {
          this.dragIndex = hit;
          this.selectedIndex = hit;
          this.dragStart = {
            x: pt.x,
            y: pt.y,
            q: Number(this.bands[hit].q) || 1.0,
          };
          this.canvas.setPointerCapture(e.pointerId);
          this.onSelect(hit);
          this.draw();
        }
      });

      this.canvas.addEventListener("pointermove", (e) => {
        const pt = this._pointerPos(e);
        if (this.dragIndex >= 0) {
          const band = this.bands[this.dragIndex];
          if (e.shiftKey && this.dragStart) {
            const dy = this.dragStart.y - pt.y;
            band.q = +clamp(this.dragStart.q * Math.pow(10, dy / 140), 0.1, 20).toFixed(2);
          } else {
            band.freq = +clamp(this._xToFreq(pt.x), F_MIN, F_MAX).toFixed(1);
            if (GAINLESS_TYPES.has(band.type)) {
              band.q = +clamp(this._yToQ(pt.y), 0.1, 20).toFixed(2);
              band.gain = 0.0;
            } else {
              band.gain = +clamp(this._yToDb(pt.y), -24, 24).toFixed(1);
            }
          }
          this.onPreview(this.bands, this.dragIndex);
          this._emitHeadroom();
          this.draw();
          return;
        }
        const hit = this._hitTest(pt.x, pt.y);
        if (hit !== this.hoverIndex) {
          this.hoverIndex = hit;
          this.canvas.style.cursor = hit >= 0 ? "grab" : "crosshair";
          this.draw();
        }
      });

      const finishDrag = (e) => {
        if (this.dragIndex < 0) return;
        const idx = this.dragIndex;
        this.dragIndex = -1;
        this.dragStart = null;
        try {
          this.canvas.releasePointerCapture(e.pointerId);
        } catch (_err) {
          // ignore
        }
        this.canvas.style.cursor = this.hoverIndex >= 0 ? "grab" : "crosshair";
        this.onCommit(JSON.parse(JSON.stringify(this.bands)), idx);
        this.draw();
      };

      this.canvas.addEventListener("pointerup", finishDrag);
      this.canvas.addEventListener("pointercancel", finishDrag);

      this.canvas.addEventListener("pointerleave", () => {
        if (this.dragIndex < 0 && this.hoverIndex >= 0) {
          this.hoverIndex = -1;
          this.draw();
        }
      });

      this.canvas.addEventListener(
        "wheel",
        (e) => {
          const pt = this._pointerPos(e);
          const hit = this._hitTest(pt.x, pt.y);
          const idx = hit >= 0 ? hit : this.selectedIndex;
          if (idx < 0 || idx >= this.bands.length) return;
          e.preventDefault();
          const band = this.bands[idx];
          const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
          band.q = +clamp((Number(band.q) || 1) * factor, 0.1, 20).toFixed(2);
          this.selectedIndex = idx;
          this.onPreview(this.bands, idx);
          this._emitHeadroom();
          clearTimeout(this._wheelCommitTimer);
          this._wheelCommitTimer = setTimeout(() => {
            this.onCommit(JSON.parse(JSON.stringify(this.bands)), idx);
          }, 180);
          this.draw();
        },
        { passive: false }
      );

      this.canvas.addEventListener("dblclick", (e) => {
        const pt = this._pointerPos(e);
        const hit = this._hitTest(pt.x, pt.y);
        if (hit >= 0) {
          const band = this.bands[hit];
          if (e.shiftKey) {
            band.enabled = !band.enabled;
          } else {
            band.gain = 0.0;
          }
          this.selectedIndex = hit;
          this.onCommit(JSON.parse(JSON.stringify(this.bands)), hit);
          this._emitHeadroom();
          this.draw();
          return;
        }
        const p = this._plotRect();
        if (pt.x < p.x || pt.x > p.x + p.w || pt.y < p.y || pt.y > p.y + p.h) {
          return;
        }
        const freq = +clamp(this._xToFreq(pt.x), F_MIN, F_MAX).toFixed(0);
        const gain = +clamp(this._yToDb(pt.y), -18, 18).toFixed(1);
        this.onAddBand({ freq, gain, type: "Peaking", q: 1.2 });
      });
    }

    draw() {
      const ctx = this.ctx;
      const p = this._plotRect();
      ctx.clearRect(0, 0, this.width, this.height);

      // Background
      const bgGrad = ctx.createLinearGradient(0, p.y, 0, p.y + p.h);
      bgGrad.addColorStop(0, "#0d131f");
      bgGrad.addColorStop(1, "#090d16");
      ctx.fillStyle = bgGrad;
      ctx.fillRect(p.x, p.y, p.w, p.h);

      // Horizontal dB grid
      const stepDb = this.rangeDb === 24 ? 6 : 3;
      ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (let db = -this.rangeDb; db <= this.rangeDb; db += stepDb) {
        const y = this._dbToY(db);
        const isZero = db === 0;
        const isMajor = db % 6 === 0;
        ctx.beginPath();
        ctx.moveTo(p.x, y);
        ctx.lineTo(p.x + p.w, y);
        ctx.strokeStyle = isZero
          ? "rgba(226, 232, 240, 0.38)"
          : isMajor
            ? "rgba(148, 163, 184, 0.16)"
            : "rgba(148, 163, 184, 0.07)";
        ctx.lineWidth = isZero ? 1.25 : 1;
        ctx.stroke();

        if (isMajor || isZero) {
          ctx.fillStyle = isZero ? "#cbd5e1" : "#64748b";
          ctx.fillText(db > 0 ? `+${db}` : `${db}`, p.x - 8, y);
        }
      }

      // Vertical logarithmic frequency grid
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      for (const f of GRID_FREQS) {
        const x = this._freqToX(f);
        ctx.beginPath();
        ctx.moveTo(x, p.y);
        ctx.lineTo(x, p.y + p.h);
        ctx.strokeStyle = "rgba(148, 163, 184, 0.13)";
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = "#64748b";
        ctx.fillText(formatFreq(f), x, p.y + p.h + 7);
      }

      // Clip to plot area for curves
      ctx.save();
      ctx.beginPath();
      ctx.rect(p.x, p.y, p.w, p.h);
      ctx.clip();

      const samples = Math.min(360, Math.max(160, Math.floor(p.w / 2)));
      const logMin = Math.log10(F_MIN);
      const logMax = Math.log10(F_MAX);
      const freqs = new Float64Array(samples + 1);
      const xs = new Float64Array(samples + 1);
      for (let i = 0; i <= samples; i++) {
        const f = Math.pow(10, logMin + (i / samples) * (logMax - logMin));
        freqs[i] = f;
        xs[i] = p.x + (i / samples) * p.w;
      }

      const zeroY = this._dbToY(0);

      // Per-band translucent curves
      for (let bi = 0; bi < this.bands.length; bi++) {
        const band = this.bands[bi];
        if (!band.enabled) continue;
        const color = bandColor(bi);
        const isFocus = bi === this.selectedIndex || bi === this.hoverIndex || bi === this.dragIndex;
        const coeffs = computeBiquadCoeffs(
          band.type,
          band.freq,
          band.gain,
          band.q,
          this.sampleRate
        );

        ctx.beginPath();
        for (let i = 0; i <= samples; i++) {
          const y = this._dbToY(evalMagnitudeDb(coeffs, freqs[i], this.sampleRate));
          if (i === 0) ctx.moveTo(xs[i], y);
          else ctx.lineTo(xs[i], y);
        }
        ctx.strokeStyle = color;
        ctx.globalAlpha = isFocus ? 0.85 : 0.28;
        ctx.lineWidth = isFocus ? 1.8 : 1.1;
        ctx.stroke();

        if (isFocus) {
          ctx.lineTo(xs[samples], zeroY);
          ctx.lineTo(xs[0], zeroY);
          ctx.closePath();
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.14;
          ctx.fill();
        }
        ctx.globalAlpha = 1;
      }

      // Optional total chain overlay (PEQ + presets + dynamic loudness + tilt + preamp)
      if (this.showTotalOverlay) {
        ctx.beginPath();
        for (let i = 0; i <= samples; i++) {
          const peqDb = evalBandsResponseDb(this.bands, freqs[i], this.sampleRate);
          const extraDb = this.extraFilters.length
            ? evalBandsResponseDb(this.extraFilters, freqs[i], this.sampleRate)
            : 0;
          const totalDb = peqDb + extraDb + this.preampDb;
          const y = this._dbToY(totalDb);
          if (i === 0) ctx.moveTo(xs[i], y);
          else ctx.lineTo(xs[i], y);
        }
        ctx.strokeStyle = "rgba(148, 163, 184, 0.72)";
        ctx.setLineDash([5, 4]);
        ctx.lineWidth = 1.4;
        ctx.stroke();
        ctx.setLineDash([]);
      }

      // Combined PEQ curve with gradient fill
      ctx.beginPath();
      for (let i = 0; i <= samples; i++) {
        const db = evalBandsResponseDb(this.bands, freqs[i], this.sampleRate);
        const y = this._dbToY(db);
        if (i === 0) ctx.moveTo(xs[i], y);
        else ctx.lineTo(xs[i], y);
      }

      const mainColor = this.bypassed ? "#f59e0b" : "#4da3ff";
      ctx.save();
      ctx.shadowColor = this.bypassed ? "rgba(245, 158, 11, 0.45)" : "rgba(77, 163, 255, 0.55)";
      ctx.shadowBlur = 10;
      ctx.strokeStyle = mainColor;
      ctx.lineWidth = 2.6;
      ctx.stroke();
      ctx.restore();

      ctx.lineTo(xs[samples], zeroY);
      ctx.lineTo(xs[0], zeroY);
      ctx.closePath();
      const fillGrad = ctx.createLinearGradient(0, p.y, 0, p.y + p.h);
      if (this.bypassed) {
        fillGrad.addColorStop(0, "rgba(245, 158, 11, 0.22)");
        fillGrad.addColorStop(0.5, "rgba(245, 158, 11, 0.04)");
        fillGrad.addColorStop(1, "rgba(245, 158, 11, 0.22)");
      } else {
        fillGrad.addColorStop(0, "rgba(77, 163, 255, 0.26)");
        fillGrad.addColorStop(0.5, "rgba(77, 163, 255, 0.03)");
        fillGrad.addColorStop(1, "rgba(77, 163, 255, 0.22)");
      }
      ctx.fillStyle = fillGrad;
      ctx.fill();

      ctx.restore(); // end plot clip

      // Border frame
      ctx.strokeStyle = "rgba(148, 163, 184, 0.22)";
      ctx.lineWidth = 1;
      ctx.strokeRect(p.x, p.y, p.w, p.h);

      // Draggable numbered band nodes
      for (let bi = 0; bi < this.bands.length; bi++) {
        const band = this.bands[bi];
        const pos = this._nodePos(band);
        const color = bandColor(bi);
        const isSelected = bi === this.selectedIndex;
        const isHover = bi === this.hoverIndex || bi === this.dragIndex;
        const r = isSelected || isHover ? 12 : 10;

        if (isSelected || isHover) {
          ctx.beginPath();
          ctx.arc(pos.x, pos.y, r + 5, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.24;
          ctx.fill();
          ctx.globalAlpha = 1;
        }

        ctx.beginPath();
        ctx.arc(pos.x, pos.y, r, 0, Math.PI * 2);
        if (band.enabled) {
          ctx.fillStyle = isSelected ? color : "#121a28";
          ctx.fill();
          ctx.lineWidth = isSelected ? 2.4 : 2;
          ctx.strokeStyle = color;
          ctx.stroke();
          ctx.fillStyle = isSelected ? "#06101c" : "#eef2f9";
        } else {
          ctx.fillStyle = "#0f1623";
          ctx.fill();
          ctx.lineWidth = 1.6;
          ctx.setLineDash([2, 2]);
          ctx.strokeStyle = "#64748b";
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = "#64748b";
        }

        ctx.font = "bold 10px system-ui, -apple-system, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(bi + 1), pos.x, pos.y + 0.5);
      }

      // Floating HUD tooltip on hover or drag
      const hudIdx = this.dragIndex >= 0 ? this.dragIndex : this.hoverIndex;
      if (hudIdx >= 0 && hudIdx < this.bands.length) {
        const band = this.bands[hudIdx];
        const pos = this._nodePos(band);
        const shortType = TYPE_SHORT[band.type] || band.type;
        const gainText = GAINLESS_TYPES.has(band.type)
          ? "—"
          : `${band.gain >= 0 ? "+" : ""}${Number(band.gain).toFixed(1)} dB`;
        const label = `B${hudIdx + 1} · ${shortType} · ${formatFreq(band.freq)} Hz · ${gainText} · Q ${Number(band.q).toFixed(2)}`;
        ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
        const tw = ctx.measureText(label).width + 16;
        const th = 24;
        let tx = pos.x - tw / 2;
        let ty = pos.y - 36;
        tx = clamp(tx, p.x + 4, p.x + p.w - tw - 4);
        if (ty < p.y + 4) ty = pos.y + 20;

        ctx.fillStyle = "rgba(11, 16, 26, 0.92)";
        ctx.strokeStyle = bandColor(hudIdx);
        ctx.lineWidth = 1;
        ctx.beginPath();
        if (ctx.roundRect) {
          ctx.roundRect(tx, ty, tw, th, 6);
        } else {
          ctx.rect(tx, ty, tw, th);
        }
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = "#eef2f9";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(label, tx + tw / 2, ty + th / 2 + 0.5);
      }

      // Subtle bypass watermark
      if (this.bypassed) {
        ctx.font = "bold 11px system-ui, sans-serif";
        ctx.textAlign = "right";
        ctx.textBaseline = "top";
        ctx.fillStyle = "#fbbf24";
        ctx.fillText("BYPASSED — EDITING STORED CURVE", p.x + p.w - 8, p.y + 8);
      }
    }
  }

  window.PiDSPPEQ = {
    PEQGraphController,
    computeBiquadCoeffs,
    evalMagnitudeDb,
    evalBandsResponseDb,
    computeHeadroom,
    parseAutoEQ,
    formatAutoEQ,
    bandColor,
    formatFreq,
    GAINLESS_TYPES,
    TYPE_SHORT,
  };
})();
