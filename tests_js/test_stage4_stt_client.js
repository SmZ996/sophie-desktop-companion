"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const {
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
} = require("../web_25d/stt_audio_client.js");

// =============================================================================
// Offline Test Doubles (Fake WebSocket, Fake AudioContext, Fake Window)
// =============================================================================

class FakeWebSocket {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = 0; // CONNECTING
    this.binaryType = "blob";
    this.sent = [];
    this.closed = false;
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
    FakeWebSocket.instances.push(this);
  }

  triggerOpen() {
    this.readyState = 1; // OPEN
    if (this.onopen) this.onopen({});
  }

  triggerMessage(data) {
    if (this.onmessage) this.onmessage({ data });
  }

  triggerClose() {
    this.readyState = 3; // CLOSED
    if (this.onclose) this.onclose({});
  }

  send(payload) {
    this.sent.push(payload);
  }

  close() {
    this.closed = true;
    this.readyState = 3;
  }
}

function createFakeAudioEnv(sampleRate = 48000) {
  let activeProcessor = null;
  let tracksStopped = 0;
  let ctxClosed = 0;
  let lastConstraints = null;

  class FakeAudioContext {
    constructor() {
      this.sampleRate = sampleRate;
      this.state = "running";
      this.destination = { kind: "destination" };
      this.audioWorklet = null; // forces ScriptProcessorNode fallback in Node
    }
    createMediaStreamSource(_stream) {
      return {
        connect() {},
        disconnect() {},
      };
    }
    createGain() {
      return {
        gain: { value: 1 },
        connect() {},
        disconnect() {},
      };
    }
    createScriptProcessor(_bufSize, _inCh, _outCh) {
      const node = {
        onaudioprocess: null,
        connect() {},
        disconnect() {},
      };
      activeProcessor = node;
      return node;
    }
    close() {
      ctxClosed += 1;
      this.state = "closed";
    }
  }

  function makeStream() {
    return {
      getTracks() {
        return [
          {
            stop() {
              tracksStopped += 1;
            },
          },
        ];
      },
    };
  }

  async function getUserMediaFn(constraints) {
    lastConstraints = constraints;
    return makeStream();
  }

  function emitFloatChunk(float32Array) {
    if (activeProcessor && typeof activeProcessor.onaudioprocess === "function") {
      activeProcessor.onaudioprocess({
        inputBuffer: {
          getChannelData() {
            return float32Array;
          },
        },
      });
    }
  }

  return {
    FakeAudioContext,
    getUserMediaFn,
    makeStream,
    emitFloatChunk,
    getStats: () => ({ tracksStopped, ctxClosed, lastConstraints }),
  };
}

function createFakeWindowAndDoc() {
  const listeners = new Map();
  const win = {
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type);
      if (!arr) return;
      const idx = arr.indexOf(fn);
      if (idx >= 0) arr.splice(idx, 1);
    },
    dispatch(type, event) {
      const arr = listeners.get(type) || [];
      for (const fn of arr.slice()) {
        fn(event);
      }
    },
  };
  const doc = {
    activeElement: null,
  };
  return { win, doc };
}

// =============================================================================
// 10 Offline Unit Tests
// =============================================================================

test("1. float32ToInt16Sample boundary & NaN/Infinity clamping", () => {
  assert.equal(float32ToInt16Sample(0), 0);
  assert.equal(float32ToInt16Sample(1.0), 32767);
  assert.equal(float32ToInt16Sample(-1.0), -32768);
  assert.equal(float32ToInt16Sample(2.5), 32767);
  assert.equal(float32ToInt16Sample(-3.2), -32768);
  assert.equal(float32ToInt16Sample(NaN), 0);
  assert.equal(float32ToInt16Sample(Infinity), 0);
  assert.equal(float32ToInt16Sample(-Infinity), 0);
});

test("2. downsampleFloat32ToInt16 48kHz & 44.1kHz -> 16kHz precision & sine energy", () => {
  // 48kHz: 0.1s = 4800 samples -> 1600 samples @ 16kHz
  const in48 = new Float32Array(4800);
  for (let i = 0; i < in48.length; i++) {
    in48[i] = 0.5 * Math.sin((2 * Math.PI * 440 * i) / 48000);
  }
  const out48 = downsampleFloat32ToInt16(in48, 48000, TARGET_STT_SAMPLE_RATE);
  assert.equal(out48.length, 1600);
  const rms48 = computeInt16Rms(out48);
  // 0.5 * sin RMS is ~0.3535
  assert.ok(rms48 > 0.30 && rms48 < 0.40, `Expected RMS near 0.353, got ${rms48}`);

  // 44.1kHz: 0.1s = 4410 samples -> 1600 samples @ 16kHz
  const in44 = new Float32Array(4410);
  for (let i = 0; i < in44.length; i++) {
    in44[i] = 0.5 * Math.sin((2 * Math.PI * 440 * i) / 44100);
  }
  const out44 = downsampleFloat32ToInt16(in44, 44100, TARGET_STT_SAMPLE_RATE);
  assert.equal(out44.length, 1600);
  const rms44 = computeInt16Rms(out44);
  assert.ok(rms44 > 0.30 && rms44 < 0.40, `Expected RMS near 0.353, got ${rms44}`);
});

test("3. PcmFramePacker produces exact 3200B s16le frames & zero-padded tail flush", () => {
  const packer = new PcmFramePacker(PCM_FRAME_SAMPLES);
  assert.equal(packer.flushPadded(), null);

  // Feed 1000 + 1000 samples -> should emit 1 full frame (1600 samples = 3200B) and keep 400
  const chunkA = new Int16Array(1000).fill(1000);
  const chunkB = new Int16Array(1000).fill(-2000);
  const framesA = packer.pushInt16(chunkA);
  assert.equal(framesA.length, 0);

  const framesB = packer.pushInt16(chunkB);
  assert.equal(framesB.length, 1);
  assert.equal(framesB[0].sampleCount, 1600);
  assert.equal(framesB[0].buffer.byteLength, PCM_FRAME_BYTES);

  // Verify little-endian encoding at boundary (index 999 = 1000, index 1000 = -2000)
  const dv = new DataView(framesB[0].buffer);
  assert.equal(dv.getInt16(999 * 2, true), 1000);
  assert.equal(dv.getInt16(1000 * 2, true), -2000);

  // Flush remaining 400 samples -> zero-padded to 3200B
  const tail = packer.flushPadded();
  assert.ok(tail !== null);
  assert.equal(tail.buffer.byteLength, PCM_FRAME_BYTES);
  const tailView = new DataView(tail.buffer);
  assert.equal(tailView.getInt16(399 * 2, true), -2000);
  assert.equal(tailView.getInt16(400 * 2, true), 0);
  assert.equal(tailView.getInt16(1599 * 2, true), 0);
  assert.equal(packer.flushPadded(), null);
});

test("4. parseAudioServerMessage handles valid frames and rejects malformed JSON safely", () => {
  const statusMsg = parseAudioServerMessage(
    JSON.stringify({
      type: "stt.status",
      state: "listening",
      provider: "bailian",
      mode: "auto",
      detail: "ready",
      enabled: true,
      is_active: true,
    })
  );
  assert.equal(statusMsg.type, "stt.status");
  assert.equal(statusMsg.state, "listening");
  assert.equal(statusMsg.provider, "bailian");
  assert.equal(statusMsg.mode, "auto");
  assert.equal(statusMsg.enabled, true);

  const txMsg = parseAudioServerMessage(
    JSON.stringify({ type: "stt.transcript", text: "苏菲早安", is_final: true })
  );
  assert.deepEqual(txMsg, { type: "stt.transcript", text: "苏菲早安", is_final: true });

  const intMsg = parseAudioServerMessage(
    JSON.stringify({ type: "stt.interrupt", turn_epoch: 3, action: "abort", reason: "ptt" })
  );
  assert.deepEqual(intMsg, {
    type: "stt.interrupt",
    turn_epoch: 3,
    action: "abort",
    reason: "ptt",
  });

  assert.equal(parseAudioServerMessage("{broken json"), null);
  assert.equal(parseAudioServerMessage(JSON.stringify({ type: "unknown.event" })), null);
  assert.equal(parseAudioServerMessage(""), null);
});

test("5. AudioWsClient reconnects and auto-resumes 'auto' mode but NEVER auto-starts 'ptt'", async () => {
  FakeWebSocket.instances = [];
  const client = new AudioWsClient({
    port: 18790,
    WebSocketImpl: FakeWebSocket,
    baseReconnectMs: 20,
    maxReconnectMs: 80,
  });

  client.connect();
  const ws1 = FakeWebSocket.instances[0];
  ws1.triggerOpen();
  client.sendSessionStart("auto");
  assert.equal(ws1.sent.length, 1);
  assert.equal(JSON.parse(ws1.sent[0]).mode, "auto");

  // Simulate disconnect -> reconnect -> auto session should auto-resume
  ws1.triggerClose();
  await new Promise((r) => setTimeout(r, 40));
  assert.equal(FakeWebSocket.instances.length, 2);
  const ws2 = FakeWebSocket.instances[1];
  ws2.triggerOpen();
  assert.equal(ws2.sent.length, 1);
  assert.deepEqual(JSON.parse(ws2.sent[0]), {
    type: "audio.session_start",
    mode: "auto",
    sample_rate: 16000,
  });

  // Switch to PTT, disconnect and reconnect -> must NOT auto-send session_start
  client.sendSessionStart("ptt");
  ws2.triggerClose();
  await new Promise((r) => setTimeout(r, 40));
  const ws3 = FakeWebSocket.instances[2];
  ws3.triggerOpen();
  assert.equal(ws3.sent.length, 0);

  client.dispose();
});

test("6. PTT full lifecycle: start -> PCM 3200B -> release flushes tail, sends ptt_end & stops mic", async () => {
  FakeWebSocket.instances = [];
  const audioEnv = createFakeAudioEnv(48000);
  const ctrl = new SophieSTTController({
    WebSocketImpl: FakeWebSocket,
    getUserMediaFn: audioEnv.getUserMediaFn,
    AudioContextCtor: audioEnv.FakeAudioContext,
  });
  ctrl.connect();
  const ws = FakeWebSocket.instances[0];
  ws.triggerOpen();
  ctrl.applySettings({ enabled: true, mode: "ptt", ptt_hotkey: "Mouse4" });

  // Press PTT
  const ok = await ctrl.startPttHold("ui_btn");
  assert.equal(ok, true);
  assert.equal(ctrl.mic.isActive(), true);
  assert.deepEqual(audioEnv.getStats().lastConstraints.audio, {
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: true,
    channelCount: 1,
  });

  // Emit 5400 samples @ 48kHz = 1800 samples @ 16kHz -> 1 full 3200B frame + 200 samples tail
  const chunk = new Float32Array(5400).fill(0.25);
  audioEnv.emitFloatChunk(chunk);

  // Release PTT -> should flush tail (3200B), send audio.ptt_end, and stop mic immediately
  ctrl.stopPttHold("ui_btn");
  assert.equal(ctrl.mic.isActive(), false);
  assert.equal(audioEnv.getStats().tracksStopped, 1);
  assert.equal(audioEnv.getStats().ctxClosed, 1);

  // Verify wire order: session_start -> binary(3200) -> binary(3200 tail) -> ptt_end
  assert.equal(ws.sent.length, 4);
  assert.equal(JSON.parse(ws.sent[0]).type, "audio.session_start");
  assert.equal(JSON.parse(ws.sent[0]).mode, "ptt");
  assert.ok(ws.sent[1] instanceof ArrayBuffer);
  assert.equal(ws.sent[1].byteLength, PCM_FRAME_BYTES);
  assert.ok(ws.sent[2] instanceof ArrayBuffer);
  assert.equal(ws.sent[2].byteLength, PCM_FRAME_BYTES);
  assert.equal(JSON.parse(ws.sent[3]).type, "audio.ptt_end");

  ctrl.dispose();
});

test("7. Concurrency race protection: releasing PTT before getUserMedia resolves releases mic cleanly", async () => {
  FakeWebSocket.instances = [];
  const audioEnv = createFakeAudioEnv(48000);
  let resolveGUM;
  const slowGetUserMedia = () =>
    new Promise((resolve) => {
      resolveGUM = () => resolve(audioEnv.makeStream());
    });

  const ctrl = new SophieSTTController({
    WebSocketImpl: FakeWebSocket,
    getUserMediaFn: slowGetUserMedia,
    AudioContextCtor: audioEnv.FakeAudioContext,
  });
  ctrl.connect();
  FakeWebSocket.instances[0].triggerOpen();
  ctrl.applySettings({ enabled: true, mode: "ptt" });

  // Press PTT, then immediately release BEFORE getUserMedia resolves
  const startPromise = ctrl.startPttHold("global:Mouse4");
  ctrl.stopPttHold("global:Mouse4");

  // Now resolve getUserMedia
  resolveGUM();
  const started = await startPromise;
  assert.equal(started, false);
  assert.equal(ctrl.mic.isActive(), false);
  assert.equal(audioEnv.getStats().tracksStopped, 1);

  ctrl.dispose();
});

test("8. Input focus guard blocks keyboard hotkey inside <textarea>, while global Mouse4 works", async () => {
  FakeWebSocket.instances = [];
  const audioEnv = createFakeAudioEnv(48000);
  const { win, doc } = createFakeWindowAndDoc();
  doc.activeElement = { tagName: "TEXTAREA", isContentEditable: false };

  const ctrl = new SophieSTTController({
    WebSocketImpl: FakeWebSocket,
    getUserMediaFn: audioEnv.getUserMediaFn,
    AudioContextCtor: audioEnv.FakeAudioContext,
    windowTarget: win,
    documentTarget: doc,
  });
  ctrl.connect();
  FakeWebSocket.instances[0].triggerOpen();
  ctrl.applySettings({ enabled: true, mode: "ptt", ptt_hotkey: "Alt+V" });

  // Pressing Alt+V while focused in <textarea> must NOT trigger PTT
  win.dispatch("keydown", {
    key: "v",
    code: "KeyV",
    altKey: true,
    ctrlKey: false,
    shiftKey: false,
    metaKey: false,
    repeat: false,
    target: doc.activeElement,
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ctrl.mic.isActive(), false);

  // Global hardware Mouse4 still works regardless of focus
  await ctrl.handleGlobalHotkeyState(true, "Mouse4");
  assert.equal(ctrl.mic.isActive(), true);
  ctrl.handleGlobalHotkeyState(false, "Mouse4");
  assert.equal(ctrl.mic.isActive(), false);

  ctrl.dispose();
});

test("9. companion_game pauses 'auto' mic while allowing PTT; hibernated blocks all capture", async () => {
  FakeWebSocket.instances = [];
  const audioEnv = createFakeAudioEnv(48000);
  const ctrl = new SophieSTTController({
    WebSocketImpl: FakeWebSocket,
    getUserMediaFn: audioEnv.getUserMediaFn,
    AudioContextCtor: audioEnv.FakeAudioContext,
  });
  ctrl.connect();
  FakeWebSocket.instances[0].triggerOpen();
  ctrl.applySettings({
    enabled: true,
    mode: "auto",
    pause_in_companion_game: true,
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ctrl.mic.isActive(), true);

  // Enter companion_game -> auto mic stops
  ctrl.setCompanionMode("companion_game");
  assert.equal(ctrl.mic.isActive(), false);

  // PTT still works during companion_game
  const pttOk = await ctrl.handleGlobalHotkeyState(true, "Mouse4");
  assert.equal(pttOk, true);
  assert.equal(ctrl.mic.isActive(), true);
  ctrl.handleGlobalHotkeyState(false, "Mouse4");
  assert.equal(ctrl.mic.isActive(), false);

  // Enter hibernated -> PTT is completely blocked
  ctrl.setCompanionMode("hibernated");
  const blocked = await ctrl.handleGlobalHotkeyState(true, "Mouse4");
  assert.equal(blocked, false);
  assert.equal(ctrl.mic.isActive(), false);

  ctrl.dispose();
});

test("10. stt.interrupt invokes onInterrupt and notifyPlaybackState sends audio.playback_state", () => {
  FakeWebSocket.instances = [];
  const interrupts = [];
  const finals = [];
  const ctrl = new SophieSTTController({
    WebSocketImpl: FakeWebSocket,
    onInterrupt: (msg) => interrupts.push(msg),
    onFinalTranscript: (text) => finals.push(text),
  });
  ctrl.connect();
  const ws = FakeWebSocket.instances[0];
  ws.triggerOpen();

  ws.triggerMessage(
    JSON.stringify({
      type: "stt.interrupt",
      turn_epoch: 2,
      action: "abort",
      reason: "speech_word",
    })
  );
  assert.equal(interrupts.length, 1);
  assert.equal(interrupts[0].action, "abort");
  assert.equal(interrupts[0].turn_epoch, 2);

  // Final transcript notifies UI callback without sending duplicate user.chat
  ws.triggerMessage(
    JSON.stringify({
      type: "stt.transcript",
      text: "苏菲帮我看看配方",
      is_final: true,
    })
  );
  assert.deepEqual(finals, ["苏菲帮我看看配方"]);
  assert.equal(ws.sent.length, 0);

  // Playback state sync
  const sentOk = ctrl.notifyPlaybackState({
    playing: true,
    activeUtteranceId: "utt_42",
    spokenUtteranceIds: ["utt_40", "utt_41"],
  });
  assert.equal(sentOk, true);
  assert.deepEqual(JSON.parse(ws.sent[0]), {
    type: "audio.playback_state",
    playing: true,
    active_utterance_id: "utt_42",
    spoken_utterance_ids: ["utt_40", "utt_41"],
  });

  ctrl.dispose();
});

test("11. Non-Alt single-key PTT hold (e.g. F4) ignores unrelated keyup while releasing cleanly on F4 keyup", async () => {
  FakeWebSocket.instances = [];
  const audioEnv = createFakeAudioEnv(48000);
  const { win, doc } = createFakeWindowAndDoc();
  doc.activeElement = { tagName: "BODY", isContentEditable: false };

  const ctrl = new SophieSTTController({
    WebSocketImpl: FakeWebSocket,
    getUserMediaFn: audioEnv.getUserMediaFn,
    AudioContextCtor: audioEnv.FakeAudioContext,
    windowTarget: win,
    documentTarget: doc,
  });
  ctrl.connect();
  FakeWebSocket.instances[0].triggerOpen();
  ctrl.applySettings({ enabled: true, mode: "ptt", ptt_hotkey: "F4" });

  win.dispatch("keydown", {
    key: "F4",
    code: "F4",
    altKey: false,
    ctrlKey: false,
    shiftKey: false,
    metaKey: false,
    repeat: false,
    target: doc.activeElement,
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ctrl.mic.isActive(), true);

  // Releasing an unrelated movement key (e.g. 'w' with altKey: false) must NOT cut off F4 PTT
  win.dispatch("keyup", {
    key: "w",
    code: "KeyW",
    altKey: false,
    ctrlKey: false,
    shiftKey: false,
    metaKey: false,
  });
  assert.equal(ctrl.mic.isActive(), true);

  // Releasing F4 itself cleanly ends PTT
  win.dispatch("keyup", {
    key: "F4",
    code: "F4",
    altKey: false,
    ctrlKey: false,
    shiftKey: false,
    metaKey: false,
  });
  assert.equal(ctrl.mic.isActive(), false);

  ctrl.dispose();
});
