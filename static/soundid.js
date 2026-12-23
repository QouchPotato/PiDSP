(() => {
  "use strict";

  const ROUNDS = [
    {
      key: "sub",
      title: "Sub-Bass Weight",
      desc: "Feel the lowest rumble & kick body without clouding the mix.",
      type: "Lowshelf",
      webType: "lowshelf",
      freq: 60,
      q: 0.71,
      options: [
        { label: "Tight & Clean", gain: -2.5 },
        { label: "Neutral", gain: 0.0 },
        { label: "Deep & Full", gain: 3.5 },
      ],
    },
    {
      key: "warmth",
      title: "Bass & Warmth",
      desc: "Balance chest warmth and low-mid clarity on vocals & basslines.",
      type: "Peaking",
      webType: "peaking",
      freq: 180,
      q: 1.0,
      options: [
        { label: "Lean", gain: -2.0 },
        { label: "Neutral", gain: 0.0 },
        { label: "Warm", gain: 2.5 },
      ],
    },
    {
      key: "mids",
      title: "Midrange & Vocals",
      desc: "Position lead vocals and core instruments forward or relaxed.",
      type: "Peaking",
      webType: "peaking",
      freq: 900,
      q: 1.1,
      options: [
        { label: "Relaxed", gain: -1.5 },
        { label: "Neutral", gain: 0.0 },
        { label: "Forward", gain: 2.0 },
      ],
    },
    {
      key: "presence",
      title: "Presence & Detail",
      desc: "Adjust articulation, snare snap, and positional cue definition.",
      type: "Peaking",
      webType: "peaking",
      freq: 3000,
      q: 1.4,
      options: [
        { label: "Smooth", gain: -2.0 },
        { label: "Neutral", gain: 0.0 },
        { label: "Crisp", gain: 2.5 },
      ],
    },
    {
      key: "air",
      title: "Treble & Air",
      desc: "Shape shimmer, cymbal sparkle, and open spatial atmosphere.",
      type: "Highshelf",
      webType: "highshelf",
      freq: 9500,
      q: 0.71,
      options: [
        { label: "Smooth", gain: -2.0 },
        { label: "Neutral", gain: 0.0 },
        { label: "Airy", gain: 3.0 },
      ],
    },
  ];

  const LETTERS = ["A", "B", "C"];

  function shuffle(arr) {
    const copy = arr.slice();
    for (let i = copy.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [copy[i], copy[j]] = [copy[j], copy[i]];
    }
    return copy;
  }

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function formatTime(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const r = s - m * 60;
    return `${m}:${r.toFixed(1).padStart(4, "0")}`;
  }

  class SoundIDController {
    constructor(opts = {}) {
      this.onApply = opts.onApply || (() => {});
      this.onToast = opts.onToast || (() => {});
      this.onUploadSample = opts.onUploadSample || null;

      this.audioCtx = null;
      this.buffer = null;
      this.source = null;
      this.filters = [];
      this.preampGain = null;
      this.masterGain = null;
      this.isPlaying = false;
      this.playStartCtxTime = 0;
      this.loopStart = 0;
      this.loopEnd = 8;
      this.volume = 0.72;
      this.trackName = "";

      this.roundIndex = 0;
      this.blindMode = true;
      this.completed = false;
      this.bypassResult = false;
      this.choices = ROUNDS.map(() => 0.0); // chosen gain per round
      this.roundOrders = ROUNDS.map(() => [0, 1, 2]);
      this.auditionSlot = 1; // 0,1,2 in current roundOrder
      this.dragHandle = null; // "start" | "end" | "move"
      this.dragAnchor = null;
      this.rafId = null;

      this.els = {};
    }

    init(els) {
      this.els = els;
      this._generateOrders();
      this._bindEvents();
      this.render();
      this._drawWaveform();
      this._drawMiniCurve();
    }

    _ensureAudioCtx() {
      if (!this.audioCtx) {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) {
          throw new Error("Web Audio API is not supported in this browser.");
        }
        this.audioCtx = new AudioCtx();
        this.preampGain = this.audioCtx.createGain();
        this.masterGain = this.audioCtx.createGain();
        this.masterGain.gain.value = this.volume;

        this.filters = ROUNDS.map((r) => {
          const node = this.audioCtx.createBiquadFilter();
          node.type = r.webType;
          node.frequency.value = r.freq;
          node.Q.value = r.q;
          node.gain.value = 0.0;
          return node;
        });

        let cur = this.preampGain;
        for (const f of this.filters) {
          cur.connect(f);
          cur = f;
        }
        cur.connect(this.masterGain);
        this.masterGain.connect(this.audioCtx.destination);
      }
      if (this.audioCtx.state === "suspended") {
        this.audioCtx.resume();
      }
      return this.audioCtx;
    }

    _generateOrders() {
      this.roundOrders = ROUNDS.map(() =>
        this.blindMode ? shuffle([0, 1, 2]) : [0, 1, 2]
      );
      this.auditionSlot = this.roundOrders[this.roundIndex]?.indexOf(1) ?? 1;
      if (this.auditionSlot < 0) this.auditionSlot = 0;
    }

    _applyFilterGains() {
      if (!this.audioCtx || !this.filters.length) return;
      const now = this.audioCtx.currentTime;
      let maxBoost = 0;

      for (let i = 0; i < ROUNDS.length; i++) {
        let g = 0;
        if (this.completed) {
          g = this.bypassResult ? 0 : this.choices[i];
        } else if (i < this.roundIndex) {
          g = this.choices[i];
        } else if (i === this.roundIndex) {
          const optIdx = this.roundOrders[i][this.auditionSlot] ?? 1;
          g = ROUNDS[i].options[optIdx].gain;
        }
        if (g > maxBoost) maxBoost = g;
        this.filters[i].gain.setTargetAtTime(g, now, 0.025);
      }

      // Loudness-match & protect against digital clipping when comparing boosts
      const compDb = this.completed && this.bypassResult ? -3.0 : -Math.max(3.0, maxBoost * 0.65);
      const lin = Math.pow(10, compDb / 20);
      this.preampGain.gain.setTargetAtTime(lin, now, 0.025);
    }

    _setBuffer(buf, name) {
      this.stop();
      this.buffer = buf;
      this.trackName = name;
      const dur = buf.duration || 0;
      if (dur <= 12) {
        this.loopStart = 0;
        this.loopEnd = dur;
      } else {
        this.loopStart = dur * 0.25;
        this.loopEnd = Math.min(dur, this.loopStart + Math.min(12, dur * 0.25));
      }
      this.els.trackLabel.textContent = `${name} (${formatTime(dur)})`;
      this._updateLoopLabels();
      this._drawWaveform();
      this.render();
    }

    async loadFile(file) {
      if (!file) return;
      try {
        const ctx = this._ensureAudioCtx();
        const ab = await file.arrayBuffer();
        const decoded = await ctx.decodeAudioData(ab.slice(0));
        this._setBuffer(decoded, file.name);
        this.onToast(`Loaded "${file.name}" for SoundID loop`);
      } catch (err) {
        this.onToast(`Could not decode audio file: ${err.message || err}`, true);
      }
    }

    async loadFromUrl(url, label) {
      try {
        const ctx = this._ensureAudioCtx();
        const res = await fetch(url);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const ab = await res.arrayBuffer();
        const decoded = await ctx.decodeAudioData(ab);
        this._setBuffer(decoded, label || url.split("/").pop());
        this.onToast(`Loaded "${label}" from Pi samples`);
      } catch (err) {
        this.onToast(`Could not load sample: ${err.message || err}`, true);
      }
    }

    loadBuiltInReference() {
      const ctx = this._ensureAudioCtx();
      const sr = ctx.sampleRate;
      const duration = 8.0; // 8-second stereo loop at 120 BPM
      const len = Math.floor(sr * duration);
      const buf = ctx.createBuffer(2, len, sr);
      const L = buf.getChannelData(0);
      const R = buf.getChannelData(1);

      const chords = [
        [130.81, 196.0, 246.94, 329.63, 392.0], // Cmaj9-ish
        [110.0, 164.81, 220.0, 261.63, 329.63], // Am7
        [87.31, 130.81, 174.61, 220.0, 261.63], // Fmaj7
        [98.0, 146.83, 196.0, 246.94, 293.66],  // G
      ];

      let noiseSeed = 1337;
      const rand = () => {
        noiseSeed = (noiseSeed * 16807) % 2147483647;
        return (noiseSeed / 1073741824) - 1;
      };

      let lpL = 0, lpR = 0;
      for (let i = 0; i < len; i++) {
        const t = i / sr;
        const bar = Math.floor(t / 2.0) % chords.length;
        const beat = (t * 2.0) % 1.0;
        const eighth = (t * 4.0) % 1.0;
        const chord = chords[bar];

        // Sub-bass + punchy kick
        const kickEnv = Math.exp(-beat * 14);
        const kickFreq = 48 + 95 * Math.exp(-beat * 26);
        const kick = Math.sin(2 * Math.PI * kickFreq * beat) * kickEnv * 0.34;
        const bass = Math.sin(2 * Math.PI * (chord[0] * 0.5) * t) * 0.22 +
          Math.sin(2 * Math.PI * chord[0] * t) * 0.08;

        // Warm harmonic pad across mids/presence
        let padL = 0, padR = 0;
        for (let k = 1; k < chord.length; k++) {
          const f = chord[k];
          const det = k % 2 === 0 ? 1.0025 : 0.9975;
          const swell = 0.72 + 0.28 * Math.sin(2 * Math.PI * 0.5 * t + k);
          padL += Math.sin(2 * Math.PI * f * t) * swell * 0.075;
          padR += Math.sin(2 * Math.PI * f * det * t + 0.35) * swell * 0.075;
        }

        // Crisp hi-hat air texture (simple high-passed noise)
        const n = rand();
        lpL = 0.94 * lpL + 0.06 * n;
        lpR = 0.92 * lpR + 0.08 * rand();
        const hatEnv = Math.exp(-eighth * 28) * (eighth < 0.4 ? 1 : 0.25);
        const hatL = (n - lpL) * hatEnv * 0.12;
        const hatR = (rand() - lpR) * hatEnv * 0.12;

        // Soft clap/snare presence on beats 2 & 4
        const beatInBar = Math.floor(t * 2) % 4;
        const snareEnv = (beatInBar === 1 || beatInBar === 3) ? Math.exp(-beat * 20) : 0;
        const snare = (n * 0.6 + Math.sin(2 * Math.PI * 195 * beat) * 0.4) * snareEnv * 0.14;

        // Gentle fade edges for seamless looping
        const edge = Math.min(1, t / 0.02, (duration - t) / 0.02);
        L[i] = clamp((kick + bass + padL + hatL + snare) * edge * 0.72, -0.98, 0.98);
        R[i] = clamp((kick + bass + padR + hatR + snare) * edge * 0.72, -0.98, 0.98);
      }

      this._setBuffer(buf, "Built-in Full-Range Reference Loop");
      this.onToast("Built-in reference loop ready — press Play Loop!");
    }

    start() {
      if (!this.buffer) {
        this.loadBuiltInReference();
      }
      const ctx = this._ensureAudioCtx();
      this._stopSourceOnly();

      const src = ctx.createBufferSource();
      src.buffer = this.buffer;
      src.loop = true;
      src.loopStart = this.loopStart;
      src.loopEnd = Math.max(this.loopStart + 0.2, this.loopEnd);
      src.connect(this.preampGain);
      src.start(0, this.loopStart);

      this.source = src;
      this.isPlaying = true;
      this.playStartCtxTime = ctx.currentTime;
      this._applyFilterGains();
      this.render();
      this._startAnim();
    }

    _stopSourceOnly() {
      if (this.source) {
        try {
          this.source.stop();
          this.source.disconnect();
        } catch (_err) {
          // ignore
        }
        this.source = null;
      }
    }

    stop() {
      this._stopSourceOnly();
      this.isPlaying = false;
      if (this.rafId) {
        cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
      this.render();
      this._drawWaveform();
    }

    _startAnim() {
      if (this.rafId) cancelAnimationFrame(this.rafId);
      const tick = () => {
        if (!this.isPlaying) return;
        this._drawWaveform();
        this.rafId = requestAnimationFrame(tick);
      };
      this.rafId = requestAnimationFrame(tick);
    }

    _updateLoopLabels() {
      if (!this.els.loopRangeLabel) return;
      this.els.loopRangeLabel.textContent =
        `${formatTime(this.loopStart)} → ${formatTime(this.loopEnd)} (${(this.loopEnd - this.loopStart).toFixed(1)}s)`;
    }

    _generatedBands() {
      return ROUNDS.map((r, idx) => ({
        id: idx + 1,
        type: r.type,
        freq: r.freq,
        gain: +Number(this.choices[idx] || 0).toFixed(1),
        q: r.q,
        enabled: true,
      }));
    }

    _drawWaveform() {
      const canvas = this.els.waveCanvas;
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      if (rect.width < 10 || rect.height < 10) return;
      const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
      const w = rect.width;
      const h = rect.height;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      ctx.clearRect(0, 0, w, h);
      ctx.fillStyle = "#0a101b";
      ctx.fillRect(0, 0, w, h);

      if (!this.buffer) {
        ctx.fillStyle = "#64748b";
        ctx.font = "12px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("Drop an audio track above or click 'Built-in Reference'", w / 2, h / 2);
        return;
      }

      const dur = this.buffer.duration;
      const ch0 = this.buffer.getChannelData(0);
      const ch1 = this.buffer.numberOfChannels > 1 ? this.buffer.getChannelData(1) : ch0;
      const mid = h / 2;

      // Waveform bars
      const cols = Math.floor(w);
      const samplesPerCol = Math.max(1, Math.floor(ch0.length / cols));
      ctx.fillStyle = "rgba(148, 163, 184, 0.34)";
      for (let x = 0; x < cols; x += 2) {
        const start = x * samplesPerCol;
        const end = Math.min(ch0.length, start + samplesPerCol * 2);
        let peak = 0;
        const step = Math.max(1, Math.floor((end - start) / 64));
        for (let i = start; i < end; i += step) {
          const v = Math.max(Math.abs(ch0[i]), Math.abs(ch1[i]));
          if (v > peak) peak = v;
        }
        const bh = Math.max(2, peak * (h - 14));
        ctx.fillRect(x, mid - bh / 2, 1.5, bh);
      }

      // Loop window overlay
      const lx1 = (this.loopStart / dur) * w;
      const lx2 = (this.loopEnd / dur) * w;
      ctx.fillStyle = "rgba(77, 163, 255, 0.16)";
      ctx.fillRect(lx1, 0, Math.max(4, lx2 - lx1), h);
      ctx.fillStyle = "#4da3ff";
      ctx.fillRect(lx1, 0, 3, h);
      ctx.fillRect(lx2 - 3, 0, 3, h);

      // Live playhead
      if (this.isPlaying && this.audioCtx) {
        const loopDur = Math.max(0.2, this.loopEnd - this.loopStart);
        const elapsed = (this.audioCtx.currentTime - this.playStartCtxTime) % loopDur;
        const curTime = this.loopStart + elapsed;
        const px = (curTime / dur) * w;
        ctx.strokeStyle = "#22c55e";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(px, 0);
        ctx.lineTo(px, h);
        ctx.stroke();
      }
    }

    _drawMiniCurve() {
      const canvas = this.els.resultCurveCanvas;
      if (!canvas || !window.PiDSPPEQ) return;
      const rect = canvas.getBoundingClientRect();
      if (rect.width < 10 || rect.height < 10) return;
      const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
      const w = rect.width;
      const h = rect.height;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      ctx.fillStyle = "#0a101b";
      ctx.fillRect(0, 0, w, h);
      const zeroY = h / 2;
      ctx.strokeStyle = "rgba(226,232,240,0.28)";
      ctx.beginPath();
      ctx.moveTo(0, zeroY);
      ctx.lineTo(w, zeroY);
      ctx.stroke();

      const bands = this._generatedBands();
      const range = 8;
      ctx.beginPath();
      const steps = 160;
      for (let i = 0; i <= steps; i++) {
        const f = Math.pow(10, Math.log10(20) + (i / steps) * (Math.log10(20000) - Math.log10(20)));
        const db = window.PiDSPPEQ.evalBandsResponseDb(bands, f, 48000);
        const x = (i / steps) * w;
        const y = ((range - clamp(db, -range, range)) / (2 * range)) * h;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = this.bypassResult ? "#f59e0b" : "#22c55e";
      ctx.lineWidth = 2.4;
      ctx.stroke();
    }

    _bindEvents() {
      const e = this.els;
      e.playBtn.addEventListener("click", () => {
        if (this.isPlaying) this.stop();
        else this.start();
      });
      e.builtInBtn.addEventListener("click", () => {
        this.loadBuiltInReference();
      });
      e.volSlider.addEventListener("input", () => {
        this.volume = parseFloat(e.volSlider.value) / 100;
        e.volLabel.textContent = `${Math.round(this.volume * 100)}%`;
        if (this.masterGain && this.audioCtx) {
          this.masterGain.gain.setTargetAtTime(this.volume, this.audioCtx.currentTime, 0.02);
        }
      });

      e.fileInput.addEventListener("change", () => {
        const file = e.fileInput.files?.[0];
        if (file) this.loadFile(file);
        e.fileInput.value = "";
      });

      e.dropZone.addEventListener("dragover", (ev) => {
        ev.preventDefault();
        e.dropZone.classList.add("drag-over");
      });
      e.dropZone.addEventListener("dragleave", () => {
        e.dropZone.classList.remove("drag-over");
      });
      e.dropZone.addEventListener("drop", (ev) => {
        ev.preventDefault();
        e.dropZone.classList.remove("drag-over");
        const file = ev.dataTransfer?.files?.[0];
        if (file) this.loadFile(file);
      });

      if (e.saveSampleBtn && this.onUploadSample) {
        e.saveSampleBtn.addEventListener("change", () => {
          const file = e.saveSampleBtn.files?.[0];
          if (file) this.onUploadSample(file);
          e.saveSampleBtn.value = "";
        });
      }

      e.blindToggle.addEventListener("change", () => {
        this.blindMode = e.blindToggle.checked;
        this._generateOrders();
        this._applyFilterGains();
        this.render();
      });

      e.prevBtn.addEventListener("click", () => {
        if (this.completed) {
          this.completed = false;
          this.roundIndex = ROUNDS.length - 1;
        } else if (this.roundIndex > 0) {
          this.roundIndex -= 1;
        }
        this._applyFilterGains();
        this.render();
      });

      e.chooseBtn.addEventListener("click", () => {
        const round = ROUNDS[this.roundIndex];
        const optIdx = this.roundOrders[this.roundIndex][this.auditionSlot] ?? 1;
        this.choices[this.roundIndex] = round.options[optIdx].gain;
        if (this.roundIndex < ROUNDS.length - 1) {
          this.roundIndex += 1;
          this.auditionSlot = this.roundOrders[this.roundIndex].indexOf(1);
        } else {
          this.completed = true;
          this.bypassResult = false;
        }
        this._applyFilterGains();
        this.render();
        this._drawMiniCurve();
      });

      e.restartBtn.addEventListener("click", () => {
        this.roundIndex = 0;
        this.completed = false;
        this.bypassResult = false;
        this.choices = ROUNDS.map(() => 0.0);
        this._generateOrders();
        this._applyFilterGains();
        this.render();
      });

      e.resultBypassBtn.addEventListener("click", () => {
        this.bypassResult = !this.bypassResult;
        this._applyFilterGains();
        this.render();
        this._drawMiniCurve();
      });

      e.applyBtn.addEventListener("click", () => {
        const mode = e.applyModeSelect?.value || "replace";
        const bands = this._generatedBands();
        const peak = bands.reduce((m, b) => Math.max(m, b.gain), 0);
        const autoPreamp = Math.max(-24, Math.min(0, -Math.ceil((peak + 0.5) * 2) / 2));
        this.stop();
        this.onApply({ bands, mode, autoPreamp });
      });

      // Waveform loop handle dragging
      const c = e.waveCanvas;
      const toTime = (clientX) => {
        if (!this.buffer) return 0;
        const rect = c.getBoundingClientRect();
        return clamp((clientX - rect.left) / Math.max(1, rect.width), 0, 1) * this.buffer.duration;
      };

      c.addEventListener("pointerdown", (ev) => {
        if (!this.buffer) return;
        const rect = c.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const lx1 = (this.loopStart / this.buffer.duration) * rect.width;
        const lx2 = (this.loopEnd / this.buffer.duration) * rect.width;
        if (Math.abs(x - lx1) <= 12) this.dragHandle = "start";
        else if (Math.abs(x - lx2) <= 12) this.dragHandle = "end";
        else if (x > lx1 && x < lx2) {
          this.dragHandle = "move";
          this.dragAnchor = {
            time: toTime(ev.clientX),
            origStart: this.loopStart,
            origEnd: this.loopEnd,
          };
        } else {
          this.dragHandle = "start";
          this.loopStart = clamp(toTime(ev.clientX), 0, Math.max(0, this.loopEnd - 0.5));
        }
        c.setPointerCapture(ev.pointerId);
        this._updateLoopLabels();
        this._drawWaveform();
      });

      c.addEventListener("pointermove", (ev) => {
        if (!this.dragHandle || !this.buffer) return;
        const t = toTime(ev.clientX);
        if (this.dragHandle === "start") {
          this.loopStart = clamp(t, 0, Math.max(0, this.loopEnd - 0.5));
        } else if (this.dragHandle === "end") {
          this.loopEnd = clamp(t, Math.min(this.buffer.duration, this.loopStart + 0.5), this.buffer.duration);
        } else if (this.dragHandle === "move" && this.dragAnchor) {
          const span = this.dragAnchor.origEnd - this.dragAnchor.origStart;
          const delta = t - this.dragAnchor.time;
          this.loopStart = clamp(this.dragAnchor.origStart + delta, 0, Math.max(0, this.buffer.duration - span));
          this.loopEnd = this.loopStart + span;
        }
        this._updateLoopLabels();
        this._drawWaveform();
      });

      const endLoopDrag = (ev) => {
        if (!this.dragHandle) return;
        this.dragHandle = null;
        this.dragAnchor = null;
        try {
          c.releasePointerCapture(ev.pointerId);
        } catch (_err) {
          // ignore
        }
        if (this.isPlaying && this.source) {
          this.source.loopStart = this.loopStart;
          this.source.loopEnd = Math.max(this.loopStart + 0.5, this.loopEnd);
        }
      };

      c.addEventListener("pointerup", endLoopDrag);
      c.addEventListener("pointercancel", endLoopDrag);
    }

    render() {
      const e = this.els;
      if (!e.playBtn) return;
      e.playBtn.textContent = this.isPlaying ? "❚❚ Pause Loop" : "▶ Play Loop";
      e.playBtn.classList.toggle("btn-primary", !this.isPlaying);
      e.blindToggle.checked = this.blindMode;

      e.wizardPanel.classList.toggle("hidden", this.completed);
      e.resultPanel.classList.toggle("hidden", !this.completed);

      if (!this.completed) {
        const round = ROUNDS[this.roundIndex];
        e.stepBadge.textContent = `Round ${this.roundIndex + 1} / ${ROUNDS.length}`;
        e.roundTitle.textContent = `${round.title} (${round.freq >= 1000 ? round.freq / 1000 + " kHz" : round.freq + " Hz"} ${round.type})`;
        e.roundDesc.textContent = round.desc;
        e.prevBtn.disabled = this.roundIndex === 0;

        const order = this.roundOrders[this.roundIndex];
        e.choiceGrid.innerHTML = order
          .map((optIdx, slot) => {
            const opt = round.options[optIdx];
            const active = slot === this.auditionSlot;
            const gainStr = `${opt.gain > 0 ? "+" : ""}${opt.gain.toFixed(1)} dB`;
            return `
              <button type="button" class="soundid-choice ${active ? "active" : ""}" data-sid-slot="${slot}">
                <span class="soundid-letter">${LETTERS[slot]}</span>
                <strong>${this.blindMode ? `Profile ${LETTERS[slot]}` : opt.label}</strong>
                <span class="mono muted small">${this.blindMode ? "Blind audition" : gainStr}</span>
              </button>
            `;
          })
          .join("");

        e.choiceGrid.querySelectorAll("[data-sid-slot]").forEach((btn) => {
          btn.addEventListener("click", () => {
            this.auditionSlot = parseInt(btn.dataset.sidSlot, 10);
            if (!this.isPlaying) {
              this.start();
            } else {
              this._applyFilterGains();
            }
            this.render();
          });
        });
      } else {
        e.resultBypassBtn.textContent = this.bypassResult
          ? "Bypass: ON (Original)"
          : "Bypass: OFF (My SoundID)";
        e.resultBypassBtn.className = this.bypassResult ? "btn btn-warn-active" : "btn";
        e.resultTableBody.innerHTML = this._generatedBands()
          .map(
            (b, i) => `
          <tr>
            <td class="mono">${i + 1}</td>
            <td><strong>${ROUNDS[i].title}</strong></td>
            <td>${b.type}</td>
            <td class="mono">${b.freq} Hz</td>
            <td class="mono ${b.gain > 0 ? "text-ok" : b.gain < 0 ? "text-accent" : "muted"}">${b.gain > 0 ? "+" : ""}${b.gain.toFixed(1)} dB</td>
            <td class="mono">${b.q}</td>
          </tr>
        `
          )
          .join("");
        requestAnimationFrame(() => this._drawMiniCurve());
      }
    }
  }

  window.PiDSPSoundID = {
    SoundIDController,
    ROUNDS,
  };
})();
