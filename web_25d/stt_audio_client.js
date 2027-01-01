(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.SophieSTTAudio = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
  "use strict";

  const TARGET_STT_SAMPLE_RATE = 16000;
  const PCM_FRAME_SAMPLES = 1600; // 100ms @ 16kHz
  const PCM_FRAME_BYTES = PCM_FRAME_SAMPLES * 2; // 3200 bytes (s16le)

  // ===========================================================================
  // 1. Pure-Memory Anti-Aliasing DSP & Little-Endian PCM Frame Packer
  // ===========================================================================

  function float32ToInt16Sample(v) {
    if (typeof v !== "number" || !Number.isFinite(v)) {
      return 0;
    }
    const clamped = v < -1 ? -1 : v > 1 ? 1 : v;
    if (clamped < 0) {
      const scaled = Math.round(clamped * 0x8000);
      return scaled < -32768 ? -32768 : scaled;
    }
    const scaled = Math.round(clamped * 0x7fff);
    return scaled > 32767 ? 32767 : scaled;
  }

  function downsampleFloat32ToInt16(input, inputSampleRate, targetSampleRate) {
    const outRate =
      typeof targetSampleRate === "number" && targetSampleRate > 0
        ? targetSampleRate
        : TARGET_STT_SAMPLE_RATE;
    if (!input || input.length === 0) {
      return new Int16Array(0);
    }
    const inRate =
      typeof inputSampleRate === "number" && inputSampleRate > 0
        ? inputSampleRate
        : outRate;

    if (inRate === outRate) {
      const direct = new Int16Array(input.length);
      for (let i = 0; i < input.length; i++) {
        direct[i] = float32ToInt16Sample(input[i]);
      }
      return direct;
    }

    // Box-Filter interval average anti-aliasing downsampler
    const ratio = inRate / outRate;
    const outLen = Math.max(1, Math.round(input.length / ratio));
    const output = new Int16Array(outLen);

    for (let i = 0; i < outLen; i++) {
      const start = Math.floor(i * ratio);
      let end = Math.floor((i + 1) * ratio);
      if (end <= start) {
        end = start + 1;
      }
      if (end > input.length) {
        end = input.length;
      }
      let sum = 0;
      let count = 0;
      for (let j = start; j < end; j++) {
        const s = input[j];
        if (Number.isFinite(s)) {
          sum += s;
        }
        count++;
      }
      const avg = count > 0 ? sum / count : 0;
      output[i] = float32ToInt16Sample(avg);
    }
    return output;
  }

  function computeInt16Rms(samples) {
    if (!samples || samples.length === 0) {
      return 0;
    }
    let sumSq = 0;
    for (let i = 0; i < samples.length; i++) {
      const norm = samples[i] / 32768;
      sumSq += norm * norm;
    }
    const rms = Math.sqrt(sumSq / samples.length);
    return rms > 1 ? 1 : rms;
  }

  function encodeInt16LittleEndian(samples) {
    const len = samples ? samples.length : 0;
    const buf = new ArrayBuffer(len * 2);
    const view = new DataView(buf);
    for (let i = 0; i < len; i++) {
      view.setInt16(i * 2, samples[i], true);
    }
    return buf;
  }

  class PcmFramePacker {
    constructor(frameSamples) {
      this.frameSamples =
        typeof frameSamples === "number" && frameSamples > 0
          ? Math.floor(frameSamples)
          : PCM_FRAME_SAMPLES;
      this._buf = new Int16Array(this.frameSamples * 4);
      this._len = 0;
    }

    _ensureCapacity(extra) {
      const needed = this._len + extra;
      if (needed <= this._buf.length) {
        return;
      }
      let nextCap = this._buf.length;
      while (nextCap < needed) {
        nextCap *= 2;
      }
      const next = new Int16Array(nextCap);
      next.set(this._buf.subarray(0, this._len), 0);
      this._buf = next;
    }

    pushFloat32(float32Chunk, inputSampleRate) {
      if (!float32Chunk || float32Chunk.length === 0) {
        return [];
      }
      const int16 = downsampleFloat32ToInt16(
        float32Chunk,
        inputSampleRate,
        TARGET_STT_SAMPLE_RATE
      );
      return this.pushInt16(int16);
    }

    pushInt16(int16Chunk) {
      if (!int16Chunk || int16Chunk.length === 0) {
        return [];
      }
      this._ensureCapacity(int16Chunk.length);
      this._buf.set(int16Chunk, this._len);
      this._len += int16Chunk.length;

      const frames = [];
      let offset = 0;
      while (this._len - offset >= this.frameSamples) {
        const slice = this._buf.subarray(offset, offset + this.frameSamples);
        frames.push({
          buffer: encodeInt16LittleEndian(slice),
          rms: computeInt16Rms(slice),
          sampleCount: this.frameSamples,
        });
        offset += this.frameSamples;
      }

      if (offset > 0) {
        const remaining = this._len - offset;
        if (remaining > 0) {
          this._buf.copyWithin(0, offset, this._len);
        }
        this._len = remaining;
      }
      return frames;
    }

    flushPadded() {
      if (this._len <= 0) {
        return null;
      }
      const padded = new Int16Array(this.frameSamples);
      const copyLen = Math.min(this._len, this.frameSamples);
      padded.set(this._buf.subarray(0, copyLen), 0);
      this._len = 0;
      return {
        buffer: encodeInt16LittleEndian(padded),
        rms: computeInt16Rms(padded),
        sampleCount: this.frameSamples,
      };
    }

    reset() {
      this._len = 0;
    }
  }

  // ===========================================================================
  // 2. `/ws/audio` Protocol Parser & Auto-Reconnecting WebSocket Client
  // ===========================================================================

  function parseAudioServerMessage(rawText) {
    if (typeof rawText !== "string" || !rawText.trim()) {
      return null;
    }
    let obj;
    try {
      obj = JSON.parse(rawText);
    } catch (_err) {
      return null;
    }
    if (!obj || typeof obj !== "object" || typeof obj.type !== "string") {
      return null;
    }

    if (obj.type === "stt.status") {
      return {
        type: "stt.status",
        state: typeof obj.state === "string" ? obj.state : "idle",
        provider: typeof obj.provider === "string" ? obj.provider : "disabled",
        mode: obj.mode === "auto" ? "auto" : "ptt",
        detail: typeof obj.detail === "string" ? obj.detail : "",
        enabled: typeof obj.enabled === "boolean" ? obj.enabled : undefined,
        is_active: typeof obj.is_active === "boolean" ? obj.is_active : undefined,
        companion_mode:
          typeof obj.companion_mode === "string" ? obj.companion_mode : undefined,
      };
    }

    if (obj.type === "stt.transcript") {
      return {
        type: "stt.transcript",
        text: typeof obj.text === "string" ? obj.text : "",
        is_final: Boolean(obj.is_final),
      };
    }

    if (obj.type === "stt.interrupt") {
      const action =
        obj.action === "abort" || obj.action === "duck" || obj.action === "restore"
          ? obj.action
          : "abort";
      return {
        type: "stt.interrupt",
        turn_epoch: typeof obj.turn_epoch === "number" ? obj.turn_epoch : 0,
        action: action,
        reason: typeof obj.reason === "string" ? obj.reason : "",
      };
    }

    return null;
  }

  class AudioWsClient {
    constructor(options) {
      const opts = options || {};
      const port = typeof opts.port === "number" && opts.port > 0 ? opts.port : 18790;
      this.url = typeof opts.url === "string" && opts.url ? opts.url : `ws://127.0.0.1:${port}/ws/audio`;
      this.WebSocketImpl =
        opts.WebSocketImpl || (typeof globalThis !== "undefined" ? globalThis.WebSocket : null);
      this.baseReconnectMs =
        typeof opts.baseReconnectMs === "number" && opts.baseReconnectMs > 0
          ? opts.baseReconnectMs
          : 800;
      this.maxReconnectMs =
        typeof opts.maxReconnectMs === "number" && opts.maxReconnectMs >= this.baseReconnectMs
          ? opts.maxReconnectMs
          : 8000;

      this.onStatus = typeof opts.onStatus === "function" ? opts.onStatus : null;
      this.onTranscript = typeof opts.onTranscript === "function" ? opts.onTranscript : null;
      this.onInterrupt = typeof opts.onInterrupt === "function" ? opts.onInterrupt : null;
      this.onConnectionChange =
        typeof opts.onConnectionChange === "function" ? opts.onConnectionChange : null;

      this._ws = null;
      this._disposed = false;
      this._reconnectTimer = null;
      this._reconnectAttempt = 0;
      this.activeSessionMode = null; // "auto" | "ptt" | null
      this._lastStatus = {
        type: "stt.status",
        state: "idle",
        provider: "disabled",
        mode: "ptt",
        detail: "",
      };
    }

    getStatus() {
      return Object.assign({}, this._lastStatus, {
        connected: this.isConnected(),
        activeSessionMode: this.activeSessionMode,
      });
    }

    isConnected() {
      return Boolean(this._ws && this._ws.readyState === 1);
    }

    connect() {
      if (this._disposed) {
        return;
      }
      if (this._ws && (this._ws.readyState === 0 || this._ws.readyState === 1)) {
        return;
      }
      if (typeof this.WebSocketImpl !== "function") {
        return;
      }
      this._clearReconnectTimer();

      const ws = new this.WebSocketImpl(this.url);
      ws.binaryType = "arraybuffer";
      this._ws = ws;

      ws.onopen = () => {
        if (this._disposed || this._ws !== ws) {
          try {
            ws.close();
          } catch (_e) {}
          return;
        }
        this._reconnectAttempt = 0;
        if (this.onConnectionChange) {
          this.onConnectionChange(true);
        }
        // Only auto-resume continuous "auto" sessions on reconnect; NEVER auto-start "ptt".
        if (this.activeSessionMode === "auto") {
          this._sendJson({
            type: "audio.session_start",
            mode: "auto",
            sample_rate: TARGET_STT_SAMPLE_RATE,
          });
        }
      };

      ws.onmessage = (event) => {
        if (this._disposed || this._ws !== ws) {
          return;
        }
        const data = event && typeof event.data === "string" ? event.data : "";
        const msg = parseAudioServerMessage(data);
        if (!msg) {
          return;
        }
        if (msg.type === "stt.status") {
          this._lastStatus = msg;
          if (this.onStatus) {
            this.onStatus(msg);
          }
        } else if (msg.type === "stt.transcript") {
          if (this.onTranscript) {
            this.onTranscript(msg);
          }
        } else if (msg.type === "stt.interrupt") {
          if (this.onInterrupt) {
            this.onInterrupt(msg);
          }
        }
      };

      ws.onerror = () => {
        // Reconnect is driven by onclose.
      };

      ws.onclose = () => {
        if (this._ws === ws) {
          this._ws = null;
        }
        if (this.onConnectionChange) {
          this.onConnectionChange(false);
        }
        if (!this._disposed) {
          this._scheduleReconnect();
        }
      };
    }

    _scheduleReconnect() {
      this._clearReconnectTimer();
      const delay = Math.min(
        this.maxReconnectMs,
        Math.round(this.baseReconnectMs * Math.pow(1.6, this._reconnectAttempt))
      );
      this._reconnectAttempt += 1;
      this._reconnectTimer = setTimeout(() => {
        this._reconnectTimer = null;
        if (!this._disposed) {
          this.connect();
        }
      }, delay);
    }

    _clearReconnectTimer() {
      if (this._reconnectTimer !== null) {
        clearTimeout(this._reconnectTimer);
        this._reconnectTimer = null;
      }
    }

    _sendJson(payload) {
      if (!this.isConnected()) {
        return false;
      }
      try {
        this._ws.send(JSON.stringify(payload));
        return true;
      } catch (_err) {
        return false;
      }
    }

    sendSessionStart(mode) {
      const normalized = mode === "auto" ? "auto" : "ptt";
      this.activeSessionMode = normalized;
      return this._sendJson({
        type: "audio.session_start",
        mode: normalized,
        sample_rate: TARGET_STT_SAMPLE_RATE,
      });
    }

    sendPttEnd() {
      if (this.activeSessionMode === "ptt") {
        this.activeSessionMode = null;
      }
      return this._sendJson({ type: "audio.ptt_end" });
    }

    sendSessionStop() {
      this.activeSessionMode = null;
      return this._sendJson({ type: "audio.session_stop" });
    }

    sendPlaybackState(payload) {
      const p = payload || {};
      return this._sendJson({
        type: "audio.playback_state",
        playing: Boolean(p.playing),
        active_utterance_id:
          typeof p.activeUtteranceId === "string"
            ? p.activeUtteranceId
            : typeof p.active_utterance_id === "string"
              ? p.active_utterance_id
              : null,
        spoken_utterance_ids: Array.isArray(p.spokenUtteranceIds)
          ? p.spokenUtteranceIds.slice()
          : Array.isArray(p.spoken_utterance_ids)
            ? p.spoken_utterance_ids.slice()
            : [],
      });
    }

    sendPcmChunk(arrayBuffer) {
      if (!this.isConnected() || !(arrayBuffer instanceof ArrayBuffer)) {
        return false;
      }
      try {
        this._ws.send(arrayBuffer);
        return true;
      } catch (_err) {
        return false;
      }
    }

    dispose() {
      this._disposed = true;
      this.activeSessionMode = null;
      this._clearReconnectTimer();
      if (this._ws) {
        const ws = this._ws;
        this._ws = null;
        ws.onopen = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        try {
          ws.close();
        } catch (_e) {}
      }
    }
  }

  // ===========================================================================
  // 3. Chromium AEC3 Microphone Capture Engine (AudioWorklet + ScriptProcessor Fallback)
  // ===========================================================================

  const WORKLET_PROCESSOR_CODE = [
    "class SophiePcmCaptureProcessor extends AudioWorkletProcessor {",
    "  process(inputs) {",
    "    const input = inputs && inputs[0] && inputs[0][0];",
    "    if (input && input.length > 0) {",
    "      const copy = new Float32Array(input.length);",
    "      copy.set(input);",
    "      this.port.postMessage(copy, [copy.buffer]);",
    "    }",
    "    return true;",
    "  }",
    "}",
    "registerProcessor('sophie-pcm-capture', SophiePcmCaptureProcessor);",
  ].join("\n");

  class MicCaptureEngine {
    constructor(options) {
      const opts = options || {};
      this.deviceId = typeof opts.deviceId === "string" ? opts.deviceId : "";
      this.onFrame = typeof opts.onFrame === "function" ? opts.onFrame : null;
      this.onError = typeof opts.onError === "function" ? opts.onError : null;
      this._getUserMediaFn = typeof opts.getUserMediaFn === "function" ? opts.getUserMediaFn : null;
      this._AudioContextCtor = typeof opts.AudioContextCtor === "function" ? opts.AudioContextCtor : null;

      this._packer = new PcmFramePacker(PCM_FRAME_SAMPLES);
      this._stream = null;
      this._audioCtx = null;
      this._sourceNode = null;
      this._processorNode = null;
      this._silentGain = null;
      this._workletUrl = null;
      this._active = false;
      this._startToken = 0;
    }

    isActive() {
      return this._active;
    }

    _resolveGetUserMedia() {
      if (this._getUserMediaFn) {
        return this._getUserMediaFn;
      }
      if (
        typeof navigator !== "undefined" &&
        navigator.mediaDevices &&
        typeof navigator.mediaDevices.getUserMedia === "function"
      ) {
        return (constraints) => navigator.mediaDevices.getUserMedia(constraints);
      }
      return null;
    }

    _resolveAudioContextCtor() {
      if (this._AudioContextCtor) {
        return this._AudioContextCtor;
      }
      if (typeof globalThis !== "undefined") {
        return globalThis.AudioContext || globalThis.webkitAudioContext || null;
      }
      return null;
    }

    _buildConstraints(useDeviceId) {
      const audio = {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
      };
      if (useDeviceId && this.deviceId) {
        audio.deviceId = { exact: this.deviceId };
      }
      return { audio: audio, video: false };
    }

    _handleFloatChunk(float32Chunk, sampleRate) {
      if (!this._active) {
        return;
      }
      const frames = this._packer.pushFloat32(float32Chunk, sampleRate);
      if (this.onFrame) {
        for (let i = 0; i < frames.length; i++) {
          this.onFrame(frames[i]);
        }
      }
    }

    async start() {
      if (this._active) {
        return true;
      }
      const getUserMedia = this._resolveGetUserMedia();
      const AudioCtxCtor = this._resolveAudioContextCtor();
      if (!getUserMedia || !AudioCtxCtor) {
        const err = new Error("Microphone capture APIs are unavailable in this environment");
        if (this.onError) this.onError(err);
        return false;
      }

      const token = ++this._startToken;
      this._packer.reset();

      let stream = null;
      try {
        try {
          stream = await getUserMedia(this._buildConstraints(Boolean(this.deviceId)));
        } catch (firstErr) {
          if (this.deviceId) {
            stream = await getUserMedia(this._buildConstraints(false));
          } else {
            throw firstErr;
          }
        }
      } catch (err) {
        if (this.onError) this.onError(err);
        return false;
      }

      // Race protection: caller already stopped before getUserMedia resolved!
      if (token !== this._startToken) {
        this._stopStreamTracks(stream);
        return false;
      }

      let audioCtx = null;
      try {
        audioCtx = new AudioCtxCtor();
        if (typeof audioCtx.resume === "function" && audioCtx.state === "suspended") {
          await audioCtx.resume();
        }
      } catch (err) {
        this._stopStreamTracks(stream);
        if (audioCtx && typeof audioCtx.close === "function") {
          try {
            audioCtx.close();
          } catch (_e) {}
        }
        if (this.onError) this.onError(err);
        return false;
      }

      if (token !== this._startToken) {
        this._stopStreamTracks(stream);
        try {
          audioCtx.close();
        } catch (_e) {}
        return false;
      }

      this._stream = stream;
      this._audioCtx = audioCtx;
      this._active = true;

      const source = audioCtx.createMediaStreamSource(stream);
      const silentGain = audioCtx.createGain();
      if (silentGain.gain) {
        silentGain.gain.value = 0;
      }
      this._sourceNode = source;
      this._silentGain = silentGain;

      const sampleRate =
        typeof audioCtx.sampleRate === "number" && audioCtx.sampleRate > 0
          ? audioCtx.sampleRate
          : 48000;

      // Prefer inline Blob AudioWorkletProcessor; fall back to ScriptProcessorNode(2048, 1, 1).
      let usedWorklet = false;
      if (
        audioCtx.audioWorklet &&
        typeof audioCtx.audioWorklet.addModule === "function" &&
        typeof globalThis !== "undefined" &&
        typeof globalThis.AudioWorkletNode === "function" &&
        typeof globalThis.Blob === "function" &&
        typeof globalThis.URL !== "undefined" &&
        typeof globalThis.URL.createObjectURL === "function"
      ) {
        try {
          const blob = new globalThis.Blob([WORKLET_PROCESSOR_CODE], {
            type: "application/javascript",
          });
          const url = globalThis.URL.createObjectURL(blob);
          this._workletUrl = url;
          await audioCtx.audioWorklet.addModule(url);

          if (token !== this._startToken || !this._active) {
            this._cleanupAudioGraph();
            return false;
          }

          const workletNode = new globalThis.AudioWorkletNode(audioCtx, "sophie-pcm-capture");
          workletNode.port.onmessage = (evt) => {
            if (evt && evt.data) {
              this._handleFloatChunk(evt.data, sampleRate);
            }
          };
          source.connect(workletNode);
          workletNode.connect(silentGain);
          silentGain.connect(audioCtx.destination);
          this._processorNode = workletNode;
          usedWorklet = true;
        } catch (_workletErr) {
          this._revokeWorkletUrl();
        }
      }

      if (!usedWorklet) {
        if (typeof audioCtx.createScriptProcessor === "function") {
          const sp = audioCtx.createScriptProcessor(2048, 1, 1);
          sp.onaudioprocess = (evt) => {
            if (!this._active || !evt || !evt.inputBuffer) {
              return;
            }
            const chan = evt.inputBuffer.getChannelData(0);
            if (chan && chan.length > 0) {
              this._handleFloatChunk(chan, sampleRate);
            }
          };
          source.connect(sp);
          sp.connect(silentGain);
          silentGain.connect(audioCtx.destination);
          this._processorNode = sp;
        } else {
          this._cleanupAudioGraph();
          const err = new Error("Neither AudioWorklet nor ScriptProcessorNode is supported");
          if (this.onError) this.onError(err);
          return false;
        }
      }

      return true;
    }

    flushAndStop() {
      const wasActive = this._active;
      this._startToken += 1;
      this._active = false;
      const tail = wasActive ? this._packer.flushPadded() : null;
      this._packer.reset();
      if (tail && this.onFrame) {
        this.onFrame(tail);
      }
      this._cleanupAudioGraph();
      return tail;
    }

    stop() {
      this._startToken += 1;
      this._active = false;
      this._packer.reset();
      this._cleanupAudioGraph();
    }

    _stopStreamTracks(stream) {
      if (!stream || typeof stream.getTracks !== "function") {
        return;
      }
      const tracks = stream.getTracks();
      for (let i = 0; i < tracks.length; i++) {
        try {
          tracks[i].stop();
        } catch (_e) {}
      }
    }

    _revokeWorkletUrl() {
      if (
        this._workletUrl &&
        typeof globalThis !== "undefined" &&
        typeof globalThis.URL !== "undefined" &&
        typeof globalThis.URL.revokeObjectURL === "function"
      ) {
        try {
          globalThis.URL.revokeObjectURL(this._workletUrl);
        } catch (_e) {}
      }
      this._workletUrl = null;
    }

    _cleanupAudioGraph() {
      if (this._processorNode) {
        try {
          if (this._processorNode.port) {
            this._processorNode.port.onmessage = null;
          }
          this._processorNode.onaudioprocess = null;
          this._processorNode.disconnect();
        } catch (_e) {}
        this._processorNode = null;
      }
      if (this._sourceNode) {
        try {
          this._sourceNode.disconnect();
        } catch (_e) {}
        this._sourceNode = null;
      }
      if (this._silentGain) {
        try {
          this._silentGain.disconnect();
        } catch (_e) {}
        this._silentGain = null;
      }
      if (this._stream) {
        this._stopStreamTracks(this._stream);
        this._stream = null;
      }
      if (this._audioCtx) {
        const ctx = this._audioCtx;
        this._audioCtx = null;
        if (typeof ctx.close === "function") {
          try {
            ctx.close();
          } catch (_e) {}
        }
      }
      this._revokeWorkletUrl();
    }
  }

  // ===========================================================================
  // 4. High-Level State Machine & Lightweight Capsule UI (`SophieSTTController`)
  // ===========================================================================

  function isEditableElement(el) {
    if (!el || typeof el !== "object") {
      return false;
    }
    const tag = typeof el.tagName === "string" ? el.tagName.toUpperCase() : "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
      return true;
    }
    if (el.isContentEditable) {
      return true;
    }
    return false;
  }

  function matchKeyboardHotkey(event, hotkeySpec) {
    if (!event || typeof hotkeySpec !== "string") {
      return false;
    }
    const spec = hotkeySpec.trim();
    if (!spec || /^mouse[45]$/i.test(spec)) {
      return false;
    }
    const parts = spec.split("+").map((p) => p.trim().toLowerCase()).filter(Boolean);
    if (parts.length === 0) {
      return false;
    }
    const needAlt = parts.includes("alt");
    const needCtrl = parts.includes("ctrl") || parts.includes("control");
    const needShift = parts.includes("shift");
    const needMeta = parts.includes("meta") || parts.includes("cmd");
    const mainKey = parts.find(
      (p) => !["alt", "ctrl", "control", "shift", "meta", "cmd"].includes(p)
    );
    if (!mainKey) {
      return false;
    }
    if (Boolean(event.altKey) !== needAlt) return false;
    if (Boolean(event.ctrlKey) !== needCtrl) return false;
    if (Boolean(event.shiftKey) !== needShift) return false;
    if (Boolean(event.metaKey) !== needMeta) return false;

    const evKey = typeof event.key === "string" ? event.key.toLowerCase() : "";
    const evCode = typeof event.code === "string" ? event.code.toLowerCase() : "";
    if (mainKey === "space") {
      return evKey === " " || evKey === "spacebar" || evCode === "space";
    }
    return evKey === mainKey || evCode === mainKey || evCode === `key${mainKey}`;
  }

  function isKeyboardHotkeyReleased(event, hotkeySpec) {
    if (!event || typeof hotkeySpec !== "string") {
      return false;
    }
    const spec = hotkeySpec.trim();
    if (!spec || /^mouse[45]$/i.test(spec)) {
      return false;
    }
    const parts = spec.split("+").map((p) => p.trim().toLowerCase()).filter(Boolean);
    if (parts.length === 0) {
      return false;
    }
    const needAlt = parts.includes("alt");
    const needCtrl = parts.includes("ctrl") || parts.includes("control");
    const needShift = parts.includes("shift");
    const needMeta = parts.includes("meta") || parts.includes("cmd");
    const mainKey = parts.find(
      (p) => !["alt", "ctrl", "control", "shift", "meta", "cmd"].includes(p)
    );

    if (needAlt && !event.altKey) return true;
    if (needCtrl && !event.ctrlKey) return true;
    if (needShift && !event.shiftKey) return true;
    if (needMeta && !event.metaKey) return true;
    if (!mainKey) return false;

    const evKey = typeof event.key === "string" ? event.key.toLowerCase() : "";
    const evCode = typeof event.code === "string" ? event.code.toLowerCase() : "";
    if (mainKey === "space") {
      return evKey === " " || evKey === "spacebar" || evCode === "space";
    }
    return evKey === mainKey || evCode === mainKey || evCode === `key${mainKey}`;
  }

  function matchMouseHotkey(event, hotkeySpec) {
    if (!event || typeof hotkeySpec !== "string") {
      return false;
    }
    const spec = hotkeySpec.trim().toLowerCase();
    if (spec === "mouse4") {
      return event.button === 3;
    }
    if (spec === "mouse5") {
      return event.button === 4;
    }
    return false;
  }

  class SophieSTTController {
    constructor(options) {
      const opts = options || {};
      this.onFinalTranscript =
        typeof opts.onFinalTranscript === "function" ? opts.onFinalTranscript : null;
      this.onInterimTranscript =
        typeof opts.onInterimTranscript === "function" ? opts.onInterimTranscript : null;
      this.onInterrupt = typeof opts.onInterrupt === "function" ? opts.onInterrupt : null;
      this.onStatusChange = typeof opts.onStatusChange === "function" ? opts.onStatusChange : null;

      this.settings = {
        enabled: false,
        mode: "ptt",
        provider: "disabled",
        ptt_hotkey: "Mouse4",
        pause_in_companion_game: true,
      };
      this.companionMode = "idle"; // "idle" | "companion_game" | "hibernated"
      this._autoMuted = false;
      this._pttHeld = false;
      this._pttSource = null;
      this._pttSeq = 0;
      this._disposed = false;

      this.ws =
        opts.wsClient ||
        new AudioWsClient({
          url: opts.wsUrl,
          port: opts.corePort || 18790,
          WebSocketImpl: opts.WebSocketImpl,
          onStatus: (msg) => this._handleServerStatus(msg),
          onTranscript: (msg) => this._handleServerTranscript(msg),
          onInterrupt: (msg) => this._handleServerInterrupt(msg),
          onConnectionChange: () => this._syncUI(),
        });

      this.mic =
        opts.micEngine ||
        new MicCaptureEngine({
          deviceId: opts.deviceId || "",
          getUserMediaFn: opts.getUserMediaFn,
          AudioContextCtor: opts.AudioContextCtor,
          onFrame: (frame) => this._handleMicFrame(frame),
          onError: (err) => this._handleMicError(err),
        });

      this._windowTarget = opts.windowTarget || (typeof window !== "undefined" ? window : null);
      this._documentTarget =
        opts.documentTarget || (typeof document !== "undefined" ? document : null);

      this._micBtnEl = null;
      this._capsuleEl = null;
      this._capsuleTextEl = null;
      this._capsuleStateEl = null;
      this._capsuleBars = [];
      this._boundListeners = [];

      this._bindGlobalDomEvents();
    }

    connect() {
      if (!this._disposed) {
        this.ws.connect();
      }
    }

    applySettings(sttSettings) {
      if (!sttSettings || typeof sttSettings !== "object") {
        return;
      }
      const prevMode = this.settings.mode;
      this.settings = {
        enabled: Boolean(sttSettings.enabled),
        mode: sttSettings.mode === "auto" ? "auto" : "ptt",
        provider:
          typeof sttSettings.provider === "string" ? sttSettings.provider : this.settings.provider,
        ptt_hotkey:
          typeof sttSettings.ptt_hotkey === "string" && sttSettings.ptt_hotkey.trim()
            ? sttSettings.ptt_hotkey.trim()
            : this.settings.ptt_hotkey,
        pause_in_companion_game:
          typeof sttSettings.pause_in_companion_game === "boolean"
            ? sttSettings.pause_in_companion_game
            : this.settings.pause_in_companion_game,
      };

      if (!this.settings.enabled) {
        this._stopAllCaptureAndSession();
        this._syncUI();
        return;
      }

      if (this.settings.mode === "ptt") {
        if (prevMode === "auto" || this.ws.activeSessionMode === "auto") {
          this.mic.stop();
          this.ws.sendSessionStop();
        }
      } else if (this.settings.mode === "auto") {
        this._reconcileAutoMode();
      }
      this._syncUI();
    }

    setCompanionMode(mode) {
      const normalized =
        mode === "companion_game" || mode === "hibernated" ? mode : "idle";
      this.companionMode = normalized;
      if (normalized === "hibernated") {
        this._stopAllCaptureAndSession();
      } else if (this.settings.enabled && this.settings.mode === "auto") {
        this._reconcileAutoMode();
      }
      this._syncUI();
    }

    notifyPlaybackState(payload) {
      return this.ws.sendPlaybackState(payload);
    }

    async _reconcileAutoMode() {
      const shouldRunAuto =
        !this._disposed &&
        this.settings.enabled &&
        this.settings.mode === "auto" &&
        !this._autoMuted &&
        this.companionMode !== "hibernated" &&
        !(this.companionMode === "companion_game" && this.settings.pause_in_companion_game);

      if (shouldRunAuto) {
        if (!this.mic.isActive() && !this._pttHeld) {
          this.ws.sendSessionStart("auto");
          const ok = await this.mic.start();
          if (!ok) {
            this.ws.sendSessionStop();
          }
        }
      } else {
        if (!this._pttHeld) {
          if (this.mic.isActive()) {
            this.mic.stop();
          }
          if (this.ws.activeSessionMode === "auto") {
            this.ws.sendSessionStop();
          }
        }
      }
      this._syncUI();
    }

    _stopAllCaptureAndSession() {
      this._pttHeld = false;
      this._pttSource = null;
      this._pttSeq += 1;
      if (this.mic.isActive()) {
        this.mic.stop();
      }
      if (this.ws.activeSessionMode !== null) {
        this.ws.sendSessionStop();
      }
    }

    async startPttHold(source) {
      if (this._disposed || !this.settings.enabled || this.companionMode === "hibernated") {
        return false;
      }
      if (this._pttHeld) {
        return true;
      }
      this._pttHeld = true;
      this._pttSource = source || "manual";
      const seq = ++this._pttSeq;

      this.ws.sendSessionStart("ptt");
      this._updateCapsule({ visible: true, stateText: "正在倾听...", transcript: "" });
      this._syncUI();

      const started = await this.mic.start();
      // Race protection: user released PTT before getUserMedia resolved!
      if (!this._pttHeld || seq !== this._pttSeq || this._disposed) {
        this.mic.stop();
        return false;
      }
      if (!started) {
        this._pttHeld = false;
        this._pttSource = null;
        this.ws.sendSessionStop();
        this._updateCapsule({ visible: false });
        this._syncUI();
        return false;
      }
      return true;
    }

    stopPttHold(source) {
      if (!this._pttHeld) {
        return false;
      }
      if (source && this._pttSource && source !== this._pttSource && source !== "force") {
        return false;
      }
      this._pttHeld = false;
      this._pttSource = null;
      this._pttSeq += 1;

      // Flush tail audio first, then send audio.ptt_end, and immediately release mic hardware.
      this.mic.flushAndStop();
      this.ws.sendPttEnd();
      this._updateCapsule({ visible: false });
      this._syncUI();
      return true;
    }

    handleGlobalHotkeyState(pressed, sourceKey) {
      const keyTag = `global:${sourceKey || "hotkey"}`;
      if (pressed) {
        return this.startPttHold(keyTag);
      }
      return this.stopPttHold(keyTag);
    }

    _handleMicFrame(frame) {
      if (!frame || !(frame.buffer instanceof ArrayBuffer)) {
        return;
      }
      this.ws.sendPcmChunk(frame.buffer);
      this._updateCapsuleRms(frame.rms || 0);
    }

    _handleMicError(err) {
      this._updateCapsule({
        visible: true,
        stateText: "麦克风不可用",
        transcript: err && err.message ? err.message : "",
      });
    }

    _handleServerStatus(msg) {
      if (this.onStatusChange) {
        this.onStatusChange(msg);
      }
      this._syncUI();
    }

    _handleServerTranscript(msg) {
      if (msg.is_final) {
        this._updateCapsule({ visible: false, transcript: msg.text });
        // IMPORTANT: Backend already triggers launch_chat; never re-send user.chat here.
        if (this.onFinalTranscript) {
          this.onFinalTranscript(msg.text, msg);
        }
      } else {
        this._updateCapsule({
          visible: true,
          stateText: "听写中...",
          transcript: msg.text,
        });
        if (this.onInterimTranscript) {
          this.onInterimTranscript(msg.text, msg);
        }
      }
    }

    _handleServerInterrupt(msg) {
      if (this.onInterrupt) {
        this.onInterrupt(msg);
      }
    }

    _bindGlobalDomEvents() {
      const win = this._windowTarget;
      if (!win || typeof win.addEventListener !== "function") {
        return;
      }

      const onKeyDown = (e) => {
        if (!this.settings.enabled || this.companionMode === "hibernated") return;
        if (e.repeat) return;
        const activeEl =
          (this._documentTarget && this._documentTarget.activeElement) || e.target;
        if (isEditableElement(activeEl)) {
          return;
        }
        if (matchKeyboardHotkey(e, this.settings.ptt_hotkey)) {
          if (typeof e.preventDefault === "function") e.preventDefault();
          this.startPttHold("dom_key");
        }
      };

      const onKeyUp = (e) => {
        if (this._pttHeld && this._pttSource === "dom_key") {
          if (isKeyboardHotkeyReleased(e, this.settings.ptt_hotkey)) {
            this.stopPttHold("dom_key");
          }
        }
      };

      const onMouseDown = (e) => {
        if (!this.settings.enabled || this.companionMode === "hibernated") return;
        if (matchMouseHotkey(e, this.settings.ptt_hotkey)) {
          if (typeof e.preventDefault === "function") e.preventDefault();
          this.startPttHold("dom_mouse");
        }
      };

      const onMouseUp = (e) => {
        if (this._pttHeld && this._pttSource === "dom_mouse") {
          if (matchMouseHotkey(e, this.settings.ptt_hotkey)) {
            this.stopPttHold("dom_mouse");
          }
        }
      };

      const onBlur = () => {
        if (this._pttHeld && (this._pttSource === "dom_key" || this._pttSource === "dom_mouse")) {
          this.stopPttHold("force");
        }
      };

      const pairs = [
        ["keydown", onKeyDown],
        ["keyup", onKeyUp],
        ["mousedown", onMouseDown],
        ["mouseup", onMouseUp],
        ["blur", onBlur],
      ];
      for (let i = 0; i < pairs.length; i++) {
        win.addEventListener(pairs[i][0], pairs[i][1]);
        this._boundListeners.push({ target: win, type: pairs[i][0], fn: pairs[i][1] });
      }
    }

    mountUI(targets) {
      const doc = this._documentTarget;
      if (!doc || !targets) {
        return;
      }
      const chatInputRowEl = targets.chatInputRowEl || null;
      const stageWrapEl = targets.stageWrapEl || null;

      if (chatInputRowEl && !this._micBtnEl) {
        const btn = doc.createElement("button");
        btn.type = "button";
        btn.id = "sophieSttMicBtn";
        btn.className = "sophie-stt-mic-btn";
        btn.textContent = "🎤";
        btn.title = "按住说话 (PTT)";

        const onPointerDown = (e) => {
          if (!this.settings.enabled) return;
          if (this.settings.mode === "ptt") {
            if (typeof e.preventDefault === "function") e.preventDefault();
            this.startPttHold("ui_btn");
          } else {
            this._autoMuted = !this._autoMuted;
            this._reconcileAutoMode();
          }
        };
        const onPointerUp = () => {
          if (this.settings.mode === "ptt") {
            this.stopPttHold("ui_btn");
          }
        };

        btn.addEventListener("pointerdown", onPointerDown);
        btn.addEventListener("pointerup", onPointerUp);
        btn.addEventListener("pointercancel", onPointerUp);
        btn.addEventListener("pointerleave", onPointerUp);
        this._boundListeners.push(
          { target: btn, type: "pointerdown", fn: onPointerDown },
          { target: btn, type: "pointerup", fn: onPointerUp },
          { target: btn, type: "pointercancel", fn: onPointerUp },
          { target: btn, type: "pointerleave", fn: onPointerUp }
        );

        chatInputRowEl.appendChild(btn);
        this._micBtnEl = btn;
      }

      if (stageWrapEl && !this._capsuleEl) {
        const cap = doc.createElement("div");
        cap.id = "sophieSttCapsule";
        cap.style.cssText =
          "display:none;position:absolute;bottom:14px;left:50%;transform:translateX(-50%);" +
          "padding:6px 12px;border-radius:999px;background:rgba(32,24,18,0.82);" +
          "border:1px solid rgba(235,190,108,0.55);color:#fff6e5;font-size:12px;" +
          "align-items:center;gap:8px;pointer-events:none;z-index:40;";

        const barsWrap = doc.createElement("span");
        barsWrap.style.cssText = "display:inline-flex;align-items:flex-end;gap:2px;height:14px;";
        this._capsuleBars = [];
        for (let i = 0; i < 4; i++) {
          const bar = doc.createElement("i");
          bar.style.cssText =
            "display:inline-block;width:3px;height:4px;border-radius:2px;background:#f0c36d;" +
            "transition:height 60ms linear;";
          barsWrap.appendChild(bar);
          this._capsuleBars.push(bar);
        }

        const stateEl = doc.createElement("span");
        stateEl.style.cssText = "opacity:0.85;font-size:11px;color:#f5d28b;";
        const textEl = doc.createElement("span");
        textEl.style.cssText = "max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";

        cap.appendChild(barsWrap);
        cap.appendChild(stateEl);
        cap.appendChild(textEl);
        stageWrapEl.appendChild(cap);

        this._capsuleEl = cap;
        this._capsuleStateEl = stateEl;
        this._capsuleTextEl = textEl;
      }

      this._syncUI();
    }

    _updateCapsule(patch) {
      if (!this._capsuleEl || !patch) {
        return;
      }
      if (typeof patch.visible === "boolean") {
        this._capsuleEl.style.display = patch.visible ? "inline-flex" : "none";
      }
      if (typeof patch.stateText === "string" && this._capsuleStateEl) {
        this._capsuleStateEl.textContent = patch.stateText;
      }
      if (typeof patch.transcript === "string" && this._capsuleTextEl) {
        this._capsuleTextEl.textContent = patch.transcript;
      }
    }

    _updateCapsuleRms(rms) {
      if (!this._capsuleBars || this._capsuleBars.length === 0) {
        return;
      }
      const weights = [0.65, 1.0, 0.85, 0.55];
      for (let i = 0; i < this._capsuleBars.length; i++) {
        const h = Math.max(3, Math.min(14, Math.round(3 + rms * 28 * weights[i])));
        this._capsuleBars[i].style.height = `${h}px`;
      }
    }

    _syncUI() {
      if (!this._micBtnEl) {
        return;
      }
      const enabled = this.settings.enabled && this.companionMode !== "hibernated";
      const activelyListening =
        enabled && (this._pttHeld || (this.settings.mode === "auto" && !this._autoMuted));
      this._micBtnEl.disabled = !enabled;
      this._micBtnEl.style.opacity = enabled ? "1" : "0.45";
      if (this._micBtnEl.classList && typeof this._micBtnEl.classList.toggle === "function") {
        this._micBtnEl.classList.toggle("is-listening", activelyListening);
      }
      if (!enabled) {
        this._micBtnEl.title = "语音听写未启用";
      } else if (this.settings.mode === "auto") {
        this._micBtnEl.title = this._autoMuted ? "点击恢复免提听写" : "免提听写中（点击静音）";
      } else {
        this._micBtnEl.title = this._pttHeld ? "正在收音（松开发送）" : "按住说话 (PTT)";
      }
    }

    dispose() {
      this._disposed = true;
      this._stopAllCaptureAndSession();
      this.ws.dispose();
      for (let i = 0; i < this._boundListeners.length; i++) {
        const item = this._boundListeners[i];
        try {
          item.target.removeEventListener(item.type, item.fn);
        } catch (_e) {}
      }
      this._boundListeners = [];
    }
  }

  return {
    TARGET_STT_SAMPLE_RATE,
    PCM_FRAME_SAMPLES,
    PCM_FRAME_BYTES,
    float32ToInt16Sample,
    downsampleFloat32ToInt16,
    computeInt16Rms,
    encodeInt16LittleEndian,
    PcmFramePacker,
    parseAudioServerMessage,
    AudioWsClient,
    MicCaptureEngine,
    SophieSTTController,
  };
});
