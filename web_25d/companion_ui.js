/**
 * Sophie Neuenmuller · Stage 2 Companion Brain Frontend Controller (`companion_ui.js`)
 *
 * Implements:
 * 1. Realtime WebSocket + HTTP bridge to `companion_core` (`127.0.0.1:18790`), with pure-offline
 *    local `manifest.json` fallback so offline pre-baked Japanese voices & lip-sync ALWAYS work even
 *    in standalone browser preview or zero-network environments!
 * 2. Ordered WebAudio Lip-Sync Queue driving BOTH Full-Body 2.5D (`fullEngine.analyser` / `audioMouthOpen`)
 *    and Chibi (`chibi.update(dt, smoothedMouthOpen)`) 3-stage mouths + instant Stop cancellation.
 * 3. All 13 Claude UX Polish Guardrails:
 *    - Draft Preservation (input text & image attachment NEVER cleared until backend `chat.ack` arrives;
 *      disconnection/upstream failure keeps 100% draft + one-click Retry).
 *    - Dirty-State Esc / Close Guard on Settings & Handbook edits (`isDirty` prompts Save/Discard/Cancel).
 *    - 100% Config-Driven Shortcuts with live key recorder & F8/F9 / OS conflict warnings.
 *    - Smart Speech Bubble: `clamp(3.5s + chars*0.16s, 4.5s, 16s)` + audio coverage + pause timer on mouse hover.
 *    - 6-Line (~140 chars) Bubble Collapse + "展开全文" / "📖 在手账看全文".
 *    - Adjustable High-DPI Font Tiers (`normal` 14.5px / `large` 16px / `xlarge` 17.5px) & >=13.5px~14px forms.
 *    - Layered Settings ("常用直出 + 高级折叠").
 *    - First-Run 3-Step Alchemical Resonance Wizard (`#firstRunWizard`).
 *    - Prominent "⏹ 停止" button on both Bubble and Chat Input during thinking/speaking.
 *    - Bubble Hover Quick Trio: "📋 复制" / "🔊 重听" / "📖 记手账".
 *    - Auto-Launch toggle synced between Settings & System Tray.
 */
(function () {
  "use strict";

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  window.addEventListener("sophie:chibi-ready", async (ev) => {
    const {
      fullEngine,
      chibi,
      unifiedAdapter,
      updateFloatingOverlays,
      syncExpChips,
      syncModeChips,
      isDesktopHost,
    } = ev.detail;

    const params = new URLSearchParams(window.location.search);
    const isSmokeTest = params.get("smoke") === "1";
    const defaultPort = Number(params.get("corePort") || 18790);
    let coreAuthToken = String(params.get("token") || "").trim();
    let httpBase = `http://127.0.0.1:${defaultPort}`;
    let wsUrl = `ws://127.0.0.1:${defaultPort}/ws`;
    const previewedBubbleChunks = new Set();

    function withWsToken(rawUrl) {
      const base = String(rawUrl || "");
      if (!coreAuthToken || !base || base.includes("token=")) return base;
      const sep = base.includes("?") ? "&" : "?";
      return `${base}${sep}token=${encodeURIComponent(coreAuthToken)}`;
    }

    function buildAudioWsUrl() {
      return withWsToken(`${httpBase.replace(/^http/i, "ws")}/ws/audio`);
    }

    function apiFetch(pathOrUrl, init = {}) {
      const target = /^https?:\/\//i.test(String(pathOrUrl || ""))
        ? String(pathOrUrl)
        : `${httpBase}${pathOrUrl}`;
      const nextHeaders = Object.assign({}, init.headers || {});
      if (coreAuthToken && !nextHeaders["X-Sophie-Token"]) {
        nextHeaders["X-Sophie-Token"] = coreAuthToken;
      }
      return fetch(target, Object.assign({}, init, { headers: nextHeaders }));
    }

    // DOM Elements
    const speechBubble = document.getElementById("speechBubble");
    const speechSpeaker = document.getElementById("speechSpeaker");
    const speechText = document.getElementById("speechText");
    const bubbleHoverTools = document.getElementById("bubbleHoverTools");
    const bubbleFoldBar = document.getElementById("bubbleFoldBar");
    const btnBubbleExpand = document.getElementById("btnBubbleExpand");
    const btnBubbleReadInHandbook = document.getElementById("btnBubbleReadInHandbook");
    const btnBubbleCopy = document.getElementById("btnBubbleCopy");
    const btnBubbleReplay = document.getElementById("btnBubbleReplay");
    const btnBubblePin = document.getElementById("btnBubblePin");
    const btnBubbleStop = document.getElementById("btnBubbleStop");

    const floatingChatBar = document.getElementById("floatingChatBar");
    const chatInputBox = document.getElementById("chatInputBox");
    const chatImageInput = document.getElementById("chatImageInput");
    const lblChatImageUpload = document.getElementById("lblChatImageUpload");
    const btnCaptureScreen = document.getElementById("btnCaptureScreen");
    const chatAttachPreviewRow = document.getElementById("chatAttachPreviewRow");
    const chatAttachLabel = document.getElementById("chatAttachLabel");
    const btnRemoveAttach = document.getElementById("btnRemoveAttach");
    const chatErrorBanner = document.getElementById("chatErrorBanner");
    const chatErrorText = document.getElementById("chatErrorText");
    const btnChatRetry = document.getElementById("btnChatRetry");
    const btnChatSend = document.getElementById("btnChatSend");
    const btnChatStop = document.getElementById("btnChatStop");
    const btnChatClose = document.getElementById("btnChatClose");

    const controlPanel = document.getElementById("controlPanel");
    const panelToggle = document.getElementById("panelToggle");
    const btnDrawerClose = document.getElementById("btnDrawerClose");
    const drawerTabNav = document.getElementById("drawerTabNav");

    const firstRunWizard = document.getElementById("firstRunWizard");
    const dirtyConfirmModal = document.getElementById("dirtyConfirmModal");

    // Runtime State
    let ws = null;
    let wsConnected = false;
    let wsReconnectTimer = null;
    let bootstrapData = null;
    let localOfflineClips = [];
    let activeEraTitle = "苏菲 · 初代新手期";
    let collapseCharsLimit = 140;
    let currentAffectionScore = 10.0;
    let visionEnabled = true;
    let proactiveScreenEnabled = false;
    let llmTouchEnabled = true;
    let llmConfigured = false;
    let gameCompanionMode = "idle";
    let currentDrawerTab = "handbook";

    const MAJOR_TOUCH_ZONES = new Set(["headtop", "face", "chest", "thighs", "legs", "skirt", "feet", "boots"]);

    // Game Companion Confirm Card State
    const gameConfirmCard = document.getElementById("gameConfirmCard");
    const gameConfirmApp = document.getElementById("gameConfirmApp");
    const gameConfirmText = document.getElementById("gameConfirmText");
    const btnGameConfirmYes = document.getElementById("btnGameConfirmYes");
    const btnGameConfirmNo = document.getElementById("btnGameConfirmNo");
    const chkGameConfirmRemember = document.getElementById("chkGameConfirmRemember");
    const chkGameConfirmNoScreen = document.getElementById("chkGameConfirmNoScreen");
    const gameConfirmProgressFill = document.getElementById("gameConfirmProgressFill");
    const pillGameCompanion = document.getElementById("pillGameCompanion");
    let activeGamePrompt = null;
    let gameConfirmTimer = null;

    // Draft Preservation State
    let pendingReq = null; // { reqId, text, attachments, acked }
    let stagedAttachment = null; // { name, mime_type, data }
    let assistantBusy = false;

    // Smart Bubble Timer & Hover Pause State
    let currentBubbleState = {
      fullText: "",
      ja: "",
      exp: "normal",
      offlineAudioUrl: null,
      folded: false,
      hovered: false,
      remainingMs: 0,
      lastTickAt: 0,
      timerId: null,
      utteranceId: null,
    };

    // Ordered Audio Queue for Seamless Streaming Sentence Playback
    const audioQueue = [];
    let audioPlaying = false;
    let currentAudioSource = null;
    let currentAudioItemSource = "";
    const spokenUtteranceIds = [];
    let ttsDuckGainNode = null;
    let ttsAnalyserConnected = false;

    // Stage 4 Controllers (STT Full-Duplex Bridge, Declarative Motion Micro-Theater, Handbook/Settings Panels)
    let stage4Panels = null;
    let sttController = null;
    let motionPlayer = null;
    let microTheater = null;

    function ensureTtsDuckGain() {
      fullEngine._ensureAudioCtx();
      if (!ttsDuckGainNode || ttsDuckGainNode.context !== fullEngine.audioCtx) {
        ttsDuckGainNode = fullEngine.audioCtx.createGain();
        ttsDuckGainNode.gain.value = 1.0;
        ttsDuckGainNode.connect(fullEngine.audioCtx.destination);
        ttsAnalyserConnected = false;
      }
      if (!ttsAnalyserConnected) {
        try {
          fullEngine.analyser.disconnect();
        } catch (_e) {}
        fullEngine.analyser.connect(ttsDuckGainNode);
        ttsAnalyserConnected = true;
      }
      return ttsDuckGainNode;
    }

    function setTtsDuckGainSmooth(targetGain, rampSec = 0.08) {
      if (!fullEngine.audioCtx || !ttsDuckGainNode) return;
      const g = clamp(Number(targetGain) || 1.0, 0.05, 1.0);
      const now = fullEngine.audioCtx.currentTime;
      try {
        ttsDuckGainNode.gain.cancelScheduledValues(now);
        ttsDuckGainNode.gain.setValueAtTime(ttsDuckGainNode.gain.value, now);
        ttsDuckGainNode.gain.linearRampToValueAtTime(g, now + Math.max(0.015, rampSec));
      } catch (_e) {
        ttsDuckGainNode.gain.value = g;
      }
    }

    // Dirty-State Tracking for Settings & Handbook Note Editing
    let isSettingsDirty = false;
    let isHandbookDirty = false;
    let pendingCloseAction = null;

    // Rapid Touch Spam & Anti-Repeat Voice State
    let tapTimestamps = [];
    let lastTouchVoiceAt = 0;
    let lastAnnoyedVoiceAt = 0;

    const SLOT_META = [
      { id: "fast_gate", title: "Slot A · 极速打分与浓缩", hint: "好感异步打分 / 搜索浓缩 / 漏标日语补译" },
      { id: "visual_mind", title: "Slot B · 多模态看图感知", hint: "发图 / Ctrl+V 截图 / 👀 看当前屏幕（推荐多模态模型）" },
      { id: "persona_replyer", title: "Slot C · 苏菲灵魂对白", hint: "日常主聊天与桌面主动即兴搭话" },
      { id: "tool_planner", title: "Slot D · 工具与 MCP 编排", hint: "切歌 / 报时 / 外部 MCP Function Calling" },
      { id: "memory_archivist", title: "Slot E · 手账记忆归档", hint: "空闲后台提炼观测手账笔记与长期记忆" },
    ];

    // =========================================================================
    // 1. Focus Management Helper (Non-Focus-Stealing Until Explicit Typing!)
    // =========================================================================
    function syncDesktopKeyboardFocus() {
      if (!isDesktopHost || !window.sophieDesktop || !window.sophieDesktop.setKeyboardFocus) return;
      const chatVisible = floatingChatBar && !floatingChatBar.hidden;
      const wizardVisible = firstRunWizard && !firstRunWizard.hidden;
      const modalVisible = dirtyConfirmModal && !dirtyConfirmModal.hidden;
      const drawerOpen = controlPanel && !controlPanel.classList.contains("is-collapsed");
      const activeEl = document.activeElement;
      const inEditable =
        activeEl &&
        (activeEl.tagName === "TEXTAREA" || activeEl.tagName === "INPUT" || activeEl.tagName === "SELECT");
      const wantFocus = Boolean(chatVisible || wizardVisible || modalVisible || (drawerOpen && inEditable));
      window.sophieDesktop.setKeyboardFocus(wantFocus);
    }

    document.addEventListener("focusin", (e) => {
      const t = e.target;
      if (
        isDesktopHost &&
        window.sophieDesktop &&
        t &&
        (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT")
      ) {
        window.sophieDesktop.setKeyboardFocus(true);
      }
    });

    // =========================================================================
    // 2. Smart Bubble (Dynamic Duration, Hover Pause, 6-Line Fold, Quick Trio)
    // =========================================================================
    function computeBubbleStayMs(text, minOverrideMs = 0) {
      const charCount = Array.from(String(text || "")).length;
      const calcMs = clamp(3500 + charCount * 160, 4500, 16000);
      return Math.max(calcMs, minOverrideMs);
    }

    function clearBubbleCountdown() {
      if (currentBubbleState.timerId) {
        clearTimeout(currentBubbleState.timerId);
        currentBubbleState.timerId = null;
      }
    }

    function armBubbleCountdown(ms) {
      clearBubbleCountdown();
      if (ms <= 0) return;
      currentBubbleState.remainingMs = ms;
      currentBubbleState.lastTickAt = performance.now();
      if (currentBubbleState.hovered || audioPlaying || assistantBusy) {
        return; // Paused while mouse hovers or while Sophie is still speaking!
      }
      currentBubbleState.timerId = setTimeout(() => {
        if (currentBubbleState.hovered || audioPlaying || assistantBusy) return;
        speechBubble.hidden = true;
      }, ms);
    }

    speechBubble.addEventListener("mouseenter", () => {
      currentBubbleState.hovered = true;
      if (currentBubbleState.timerId) {
        const elapsed = performance.now() - currentBubbleState.lastTickAt;
        currentBubbleState.remainingMs = Math.max(1800, currentBubbleState.remainingMs - elapsed);
        clearBubbleCountdown();
      }
    });

    speechBubble.addEventListener("mouseleave", () => {
      currentBubbleState.hovered = false;
      if (!audioPlaying && !assistantBusy) {
        armBubbleCountdown(Math.max(2200, currentBubbleState.remainingMs || 3500));
      }
    });

    function applyBubbleFoldUI(text, forceExpanded = false) {
      const clean = String(text || "");
      const lineCount = clean.split("\n").length;
      const shouldFold = !forceExpanded && (clean.length > collapseCharsLimit || lineCount > 6);
      currentBubbleState.folded = shouldFold;
      speechText.textContent = clean;
      speechText.classList.toggle("is-folded", shouldFold);
      bubbleFoldBar.hidden = !(clean.length > collapseCharsLimit || lineCount > 6);
      btnBubbleExpand.textContent = shouldFold ? "展开全文 ▾" : "收起长文 ▴";
    }

    function showSmartBubble(text, durationMs = 0, meta = null) {
      const m = meta || {};
      const clean = String(text || "").trim();
      if (!clean) return;

      if (m.append && currentBubbleState.utteranceId && m.utteranceId === currentBubbleState.utteranceId && !speechBubble.hidden) {
        currentBubbleState.fullText = `${currentBubbleState.fullText}${clean}`;
      } else {
        currentBubbleState.fullText = clean;
        currentBubbleState.utteranceId = m.utteranceId || null;
      }

      if (m.ja) currentBubbleState.ja = m.ja;
      if (m.exp) currentBubbleState.exp = m.exp;
      if (m.offlineAudioUrl !== undefined) currentBubbleState.offlineAudioUrl = m.offlineAudioUrl;

      speechSpeaker.textContent = activeEraTitle;
      applyBubbleFoldUI(currentBubbleState.fullText, false);
      speechBubble.hidden = false;
      updateFloatingOverlays();
      requestAnimationFrame(() => updateFloatingOverlays());

      const stay = durationMs > 0 ? computeBubbleStayMs(currentBubbleState.fullText, durationMs) : computeBubbleStayMs(currentBubbleState.fullText);
      armBubbleCountdown(stay);
    }

    window.__sophieShowSmartBubble = showSmartBubble;

    btnBubbleExpand.addEventListener("click", () => {
      applyBubbleFoldUI(currentBubbleState.fullText, currentBubbleState.folded);
      updateFloatingOverlays();
      requestAnimationFrame(() => updateFloatingOverlays());
    });

    btnBubbleReadInHandbook.addEventListener("click", () => {
      const card = document.getElementById("hbFullReplyCard");
      const txt = document.getElementById("hbFullReplyText");
      if (card && txt) {
        txt.textContent = currentBubbleState.fullText;
        card.hidden = false;
      }
      openDrawerTab("handbook");
    });

    document.getElementById("btnCloseFullReply")?.addEventListener("click", () => {
      document.getElementById("hbFullReplyCard").hidden = true;
    });

    btnBubbleCopy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(currentBubbleState.fullText);
        btnBubbleCopy.textContent = "✓";
        setTimeout(() => (btnBubbleCopy.textContent = "📋"), 1400);
      } catch (_e) {}
    });

    btnBubbleReplay.addEventListener("click", () => {
      if (currentBubbleState.offlineAudioUrl) {
        enqueueVoicePlayback({
          offlineAudioUrl: currentBubbleState.offlineAudioUrl,
          exp: currentBubbleState.exp,
        });
      } else if (wsConnected && (currentBubbleState.ja || currentBubbleState.fullText)) {
        sendWs("user.replay_ja", {
          text: currentBubbleState.fullText,
          ja: currentBubbleState.ja,
          exp: currentBubbleState.exp,
        });
      }
    });

    btnBubblePin.addEventListener("click", async () => {
      if (!currentBubbleState.fullText) return;
      try {
        const res = await apiPost("/api/handbook/pin", {
          kind: "pinned_quote",
          title: `${activeEraTitle} 对话摘记`,
          content: currentBubbleState.fullText,
          ja: currentBubbleState.ja || "",
        });
        if (res.ok) {
          btnBubblePin.textContent = "✓";
          setTimeout(() => (btnBubblePin.textContent = "📖"), 1500);
          await refreshHandbookUI();
        }
      } catch (_e) {}
    });

    // =========================================================================
    // 3. WebAudio Ordered Lip-Sync Playback & Instant Stop Button
    // =========================================================================
    function setBusyStopUI(busy) {
      assistantBusy = Boolean(busy);
      const showStop = assistantBusy || audioPlaying;
      btnBubbleStop.hidden = !showStop;
      btnChatStop.hidden = !showStop;
      btnChatSend.disabled = assistantBusy;
    }

    function stopCurrentTouchAudioOnly() {
      const droppable = new Set(["touch", "touch_llm", "proactive", "proactive_care"]);
      for (let i = audioQueue.length - 1; i >= 0; i--) {
        if (droppable.has(audioQueue[i].source)) {
          audioQueue.splice(i, 1);
        }
      }
      if (currentAudioSource && droppable.has(currentAudioItemSource)) {
        try {
          currentAudioSource.stop();
        } catch (_e) {}
        currentAudioSource = null;
        fullEngine.audioMouthOpen = 0;
      }
    }

    function stopAllVoiceAndGeneration(notifyServer = true) {
      audioQueue.length = 0;
      if (currentAudioSource) {
        try {
          currentAudioSource.stop();
        } catch (_e) {}
        currentAudioSource = null;
      }
      currentAudioItemSource = "";
      audioPlaying = false;
      fullEngine.stopAudioSpeech();
      fullEngine.audioMouthOpen = 0;
      setTtsDuckGainSmooth(1.0, 0.03);
      if (sttController) {
        sttController.notifyPlaybackState({
          playing: false,
          activeUtteranceId: null,
          spokenUtteranceIds,
        });
      }
      setBusyStopUI(false);
      if (notifyServer && wsConnected) {
        sendWs("user.stop", {});
      }
      armBubbleCountdown(3200);
    }

    btnBubbleStop.addEventListener("click", () => stopAllVoiceAndGeneration(true));
    btnChatStop.addEventListener("click", () => stopAllVoiceAndGeneration(true));

    async function decodeVoiceBuffer(item) {
      fullEngine._ensureAudioCtx();
      let arrayBuf = null;
      if (item.audioB64) {
        const bin = atob(item.audioB64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        arrayBuf = bytes.buffer;
      } else if (item.offlineAudioUrl) {
        const resp = await fetch(item.offlineAudioUrl);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        arrayBuf = await resp.arrayBuffer();
      }
      if (!arrayBuf) return null;
      return await fullEngine.audioCtx.decodeAudioData(arrayBuf);
    }

    function enqueueVoicePlayback(item) {
      const srcTag = item.source || "system";
      const isProactive = srcTag === "proactive" || srcTag === "proactive_care";
      const isTouch = srcTag === "touch" || srcTag === "touch_llm";

      if (isProactive) {
        // Background proactive remarks NEVER queue behind any ongoing speech!
        if (audioPlaying || audioQueue.length > 0) {
          return;
        }
      } else if (isTouch) {
        if (item.isInterrupt) {
          stopCurrentTouchAudioOnly();
        } else {
          // If a background proactive monologue is currently playing, let the user's touch interrupt it cleanly!
          if (currentAudioItemSource === "proactive" || currentAudioItemSource === "proactive_care") {
            stopCurrentTouchAudioOnly();
          } else if (
            audioPlaying ||
            audioQueue.some((q) => q.source === "touch" || q.source === "touch_llm")
          ) {
            return;
          }
        }
      } else if (srcTag === "llm_stream") {
        // Explicit user chat reply interrupts any leftover background proactive/touch clip!
        if (
          currentAudioItemSource === "proactive" ||
          currentAudioItemSource === "proactive_care" ||
          currentAudioItemSource === "touch" ||
          currentAudioItemSource === "touch_llm"
        ) {
          stopCurrentTouchAudioOnly();
        }
      }
      audioQueue.push(item);
      if (!audioPlaying) {
        void drainAudioQueue();
      }
    }

    async function drainAudioQueue() {
      if (audioPlaying) return;
      audioPlaying = true;
      setBusyStopUI(assistantBusy);
      clearBubbleCountdown();

      while (audioQueue.length > 0) {
        const item = audioQueue.shift();
        try {
          currentAudioItemSource = item.source || "system";
          if (item.onStart) item.onStart();
          const audioBuf = await decodeVoiceBuffer(item);
          if (!audioBuf) continue;

          await new Promise((resolve) => {
            ensureTtsDuckGain();
            setTtsDuckGainSmooth(1.0, 0.03);
            const src = fullEngine.audioCtx.createBufferSource();
            src.buffer = audioBuf;
            src.connect(fullEngine.analyser);
            fullEngine.audioSource = src;
            currentAudioSource = src;
            fullEngine.wakeFramePacing(audioBuf.duration + 1.2);
            if (item.utteranceId && !spokenUtteranceIds.includes(item.utteranceId)) {
              spokenUtteranceIds.push(item.utteranceId);
              if (spokenUtteranceIds.length > 24) {
                spokenUtteranceIds.shift();
              }
            }
            if (sttController) {
              sttController.notifyPlaybackState({
                playing: true,
                activeUtteranceId: item.utteranceId || currentBubbleState.utteranceId || null,
                spokenUtteranceIds,
              });
            }
            src.onended = () => {
              if (currentAudioSource === src) {
                currentAudioSource = null;
                currentAudioItemSource = "";
                fullEngine.audioSource = null;
                fullEngine.audioMouthOpen = 0;
              }
              resolve();
            };
            src.start(0);
          });
        } catch (err) {
          console.warn("Voice playback degraded gently to bubble:", err);
        }
      }

      currentAudioItemSource = "";
      audioPlaying = false;
      fullEngine.audioMouthOpen = 0;
      setTtsDuckGainSmooth(1.0, 0.05);
      if (sttController) {
        sttController.notifyPlaybackState({
          playing: false,
          activeUtteranceId: null,
          spokenUtteranceIds,
        });
      }
      setBusyStopUI(assistantBusy);
      if (!assistantBusy && !speechBubble.hidden) {
        armBubbleCountdown(Math.max(2400, currentBubbleState.remainingMs || 2800));
      }
    }

    // =========================================================================
    // 4. Local Offline Clips Fallback + Touch Linkage
    // =========================================================================
    async function loadLocalOfflineManifestFallback() {
      try {
        const resp = await fetch("assets/voices/a17_novice/manifest.json?v=17");
        if (resp.ok) {
          const data = await resp.json();
          if (Array.isArray(data.clips)) {
            localOfflineClips = data.clips;
          }
        }
      } catch (_e) {}
    }

    function playLocalClipFallback(category, opts = {}) {
      if (!localOfflineClips.length) return false;
      const tier = currentAffectionScore < 20.0 ? "low" : currentAffectionScore >= 45.0 ? "high" : "normal";
      let cands = localOfflineClips.filter((c) => c.category === category && c.affection_tier === tier);
      if (!cands.length) {
        cands = localOfflineClips.filter((c) => c.category === category && (c.affection_tier === "any" || c.affection_tier === "normal"));
      }
      if (!cands.length) {
        cands = localOfflineClips.filter((c) => c.category === category);
      }
      const chosen = cands.length ? cands[Math.floor(Math.random() * cands.length)] : localOfflineClips[0];
      if (!chosen) return false;
      if (chosen.exp) unifiedAdapter.setExpression(chosen.exp);
      if (chosen.posture && unifiedAdapter.getForm() === "full") fullEngine.setActionMode(chosen.posture);
      if (chosen.motion && unifiedAdapter.getForm() === "full") fullEngine.playMotion(chosen.motion);
      showSmartBubble(chosen.zh, 0, {
        ja: chosen.ja,
        exp: chosen.exp,
        offlineAudioUrl: chosen.file,
      });
      if (chosen.file) {
        enqueueVoicePlayback({
          offlineAudioUrl: chosen.file,
          exp: chosen.exp,
          source: opts.source || "touch",
          isInterrupt: Boolean(opts.isInterrupt),
        });
      }
      return true;
    }

    window.__sophieCompanionHandleTouch = (zone, form) => {
      const now = Date.now();
      tapTimestamps = tapTimestamps.filter((t) => now - t < 3000);
      tapTimestamps.push(now);
      const isSpam = tapTimestamps.length >= 5;
      if (isSpam) tapTimestamps = [];

      // 1. Immediate 0ms physics reaction on EVERY tap (so Q-version juggling/flying feels snappy!)
      if (form === "chibi") {
        if (isSpam) {
          chibi.setExpression("pout");
          chibi.triggerJellyHop(1.14);
        } else if (zone === "headtop") {
          chibi.setExpression(currentAffectionScore >= 45 ? "soft" : "happy");
          chibi.squashSpring.impulse(-2.8);
        } else if (zone === "face") {
          chibi.setExpression("shy");
          chibi.headShearSpring.impulse(80);
        } else if (zone === "chest") {
          chibi.setExpression(currentAffectionScore < 20 ? "shocked" : "shy");
          chibi.squashSpring.impulse(-2.1);
          chibi.headShearSpring.impulse(-95);
        } else if (zone === "thighs") {
          chibi.setExpression(currentAffectionScore >= 45 ? "soft" : "shy");
          chibi.triggerJellyHop(0.86);
        } else if (zone === "feet" || zone === "boots") {
          chibi.setExpression("happy");
          chibi.triggerJellyHop(1.0);
        } else {
          chibi.triggerJellyHop(0.88);
        }
      } else {
        if (zone === "flask" && Math.random() < 0.45) {
          fullEngine.triggerFlaskPuff();
          zone = "flask_puff";
        } else if (zone === "staff") {
          fullEngine.triggerStaffFlourish();
        }
      }

      // 2. Smart Anti-Repeat Voice Scheduling:
      // - Normal taps while Sophie is already speaking (or within 1.85s cooldown) only bounce physically, 0 repeat backlog!
      // - Rapid juggle (>=5 taps) immediately interrupts current touch voice ONCE to protest, then cools down for 4.2s!
      let shouldSpeak = false;
      if (isSpam) {
        if (now - lastAnnoyedVoiceAt >= 4200 && !pendingReq) {
          lastAnnoyedVoiceAt = now;
          lastTouchVoiceAt = now;
          stopCurrentTouchAudioOnly();
          shouldSpeak = true;
        }
      } else {
        if (!audioPlaying && !assistantBusy && now - lastTouchVoiceAt >= 1850) {
          lastTouchVoiceAt = now;
          shouldSpeak = true;
        }
      }

      const currentPose = form === "chibi" ? chibi.pose || "idle" : fullEngine.actionMode || "idle";
      const useLlmTouch = Boolean(
        wsConnected && llmTouchEnabled && llmConfigured && !isSpam && MAJOR_TOUCH_ZONES.has(zone)
      );

      if (useLlmTouch) {
        // Single-route mutex: major touch zones route directly to live Slot C without local offline audio!
        if (shouldSpeak) {
          sendWs("user.touch", {
            zone,
            form,
            pose: currentPose,
            is_spam: false,
            prefer_llm: true,
            speak_offline: false,
          });
        }
        return true;
      }

      if (wsConnected) {
        if (shouldSpeak || isSpam) {
          sendWs("user.touch", {
            zone,
            form,
            pose: currentPose,
            is_spam: isSpam,
            prefer_llm: false,
            speak_offline: shouldSpeak,
          });
        }
        return true;
      }

      if (!shouldSpeak) return true;

      // Standalone offline browser fallback using real baked Japanese MP3s!
      const catMap = {
        headtop: "touch_headtop",
        face: "touch_face",
        chest: "touch_chest",
        thighs: "touch_thighs",
        legs: "touch_thighs",
        feet: "touch_feet",
        boots: "touch_feet",
        skirt: "touch_skirt",
        pendant: "touch_pendant",
        flask: "touch_flask",
        flask_puff: "touch_flask_puff",
        staff: "touch_staff",
        book: "touch_book",
        hand: "touch_hand",
        teleport: "teleport",
      };
      return playLocalClipFallback(isSpam ? "touch_annoyed" : catMap[zone] || "touch_body", {
        source: "touch",
        isInterrupt: isSpam,
      });
    };

    // =========================================================================
    // 5. Floating Chat Bar with Strict Draft Preservation
    // =========================================================================
    function positionFloatingChatBar() {
      if (!floatingChatBar || floatingChatBar.hidden) return;
      const panelOpen = controlPanel && !controlPanel.classList.contains("is-collapsed");
      const stageW = isDesktopHost ? Math.max(260, window.innerWidth - (panelOpen ? 436 : 0)) : window.innerWidth;
      const barW = Math.min(460, stageW - 16);
      floatingChatBar.style.width = `${Math.round(barW)}px`;
      floatingChatBar.style.left = `${Math.round(stageW * 0.5)}px`;
    }

    function toggleChatBar(forceOpen) {
      const nextOpen = typeof forceOpen === "boolean" ? forceOpen : floatingChatBar.hidden;
      floatingChatBar.hidden = !nextOpen;
      if (nextOpen) {
        positionFloatingChatBar();
        if (isDesktopHost && window.sophieDesktop) {
          window.sophieDesktop.setKeyboardFocus(true);
        }
        setTimeout(() => chatInputBox.focus(), 25);
      } else {
        chatInputBox.blur();
        syncDesktopKeyboardFocus();
      }
    }

    document.getElementById("pillOpenChat")?.addEventListener("click", () => toggleChatBar(true));
    btnChatClose.addEventListener("click", () => toggleChatBar(false));

    chatInputBox.addEventListener("input", () => {
      chatInputBox.style.height = "auto";
      chatInputBox.style.height = `${Math.min(108, chatInputBox.scrollHeight)}px`;
    });

    function syncVisionControlsUI() {
      if (lblChatImageUpload) lblChatImageUpload.hidden = !visionEnabled;
      if (btnCaptureScreen) btnCaptureScreen.hidden = !visionEnabled || !isDesktopHost;
      const proRow = document.getElementById("lblProactiveScreenRow");
      const proChk = document.getElementById("chkProactiveScreen");
      if (proRow) proRow.style.opacity = visionEnabled ? "1" : "0.45";
      if (proChk) proChk.disabled = !visionEnabled;
      if (!visionEnabled && stagedAttachment) {
        stagedAttachment = null;
        chatAttachPreviewRow.hidden = true;
      }
      chatInputBox.placeholder = visionEnabled
        ? "跟苏菲说点什么…（Enter发送 / 可 Ctrl+V 粘贴截图）"
        : "跟苏菲说点什么…（Enter 发送 / Shift+Enter 换行）";
    }

    function stageImageFileOrBlob(file, fallbackName = "剪贴板截图.png") {
      if (!visionEnabled) {
        showSmartBubble("当前已在设置里关闭了「画面识别」，如需发图可以在设置里打开哦～", 3500);
        return;
      }
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        const fname = String(file.name || fallbackName);
        stagedAttachment = {
          type: "image",
          name: fname,
          mime_type: file.type || "image/png",
          data: String(reader.result || ""),
        };
        chatAttachLabel.textContent = `🖼 ${fname.slice(0, 26)}`;
        chatAttachPreviewRow.hidden = false;
      };
      reader.readAsDataURL(file);
    }

    chatImageInput.addEventListener("change", (e) => {
      const file = e.target.files && e.target.files[0];
      if (file) stageImageFileOrBlob(file);
      e.target.value = "";
    });

    // Support Ctrl+V direct screenshot paste in chat input!
    chatInputBox.addEventListener("paste", (e) => {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return;
      for (const item of items) {
        if (item.type && item.type.startsWith("image/")) {
          e.preventDefault();
          const blob = item.getAsFile();
          if (blob) stageImageFileOrBlob(blob, "剪贴板截图.png");
          return;
        }
      }
    });

    // Support drag-and-drop image into floating chat bar!
    floatingChatBar.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (visionEnabled) floatingChatBar.classList.add("is-dragover");
    });
    floatingChatBar.addEventListener("dragleave", () => {
      floatingChatBar.classList.remove("is-dragover");
    });
    floatingChatBar.addEventListener("drop", (e) => {
      e.preventDefault();
      floatingChatBar.classList.remove("is-dragover");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length > 0 && files[0].type.startsWith("image/")) {
        stageImageFileOrBlob(files[0]);
      }
    });

    // One-click "👀 让苏菲看一眼当前屏幕" button!
    if (btnCaptureScreen) {
      btnCaptureScreen.addEventListener("click", async () => {
        if (!visionEnabled) {
          showSmartBubble("当前已在设置里关闭「画面识别」开关啦～", 3200);
          return;
        }
        if (!isDesktopHost || !window.sophieDesktop || !window.sophieDesktop.captureDesktopScreen) {
          showSmartBubble("浏览器预览模式下可点 🖼 传图或直接按 Ctrl+V 粘贴截图给苏菲看哦！", 3600);
          return;
        }
        const snap = await window.sophieDesktop.captureDesktopScreen();
        if (!snap || !snap.ok) {
          showSmartBubble(snap && snap.error ? snap.error : "未能截取屏幕画面，可以试试用 Ctrl+V 粘贴截图哦。", 3800);
          return;
        }
        stagedAttachment = {
          type: "image",
          name: snap.name || "当前屏幕画面.jpg",
          mime_type: snap.mime_type || "image/jpeg",
          data: snap.data,
        };
        chatAttachLabel.textContent = "👀 已附带当前屏幕画面（按 Enter 直接让苏菲看）";
        chatAttachPreviewRow.hidden = false;
        chatInputBox.focus();
      });
    }

    btnRemoveAttach.addEventListener("click", () => {
      stagedAttachment = null;
      chatAttachPreviewRow.hidden = true;
    });

    function submitChatDraft() {
      const text = chatInputBox.value.trim();
      const atts = stagedAttachment ? [stagedAttachment] : [];
      if (!text && !atts.length) return;

      chatErrorBanner.hidden = true;
      const reqId = `req-${Date.now()}`;
      // CRITICAL DRAFT PRESERVATION RULE:
      // Keep `chatInputBox.value` and `stagedAttachment` untouched until `chat.ack` arrives from backend!
      pendingReq = { reqId, text, attachments: atts, acked: false };

      if (!wsConnected) {
        chatErrorText.textContent = "本地陪伴服务尚未连通，你的草稿已完整保留，可点击重试或先用离线互动。";
        chatErrorBanner.hidden = false;
        connectWebSocket();
        return;
      }

      setBusyStopUI(true);
      const sentOk = sendWs("user.chat", { req_id: reqId, text, attachments: atts });
      if (!sentOk) {
        setBusyStopUI(false);
        chatErrorText.textContent = "发送通道断开，已 100% 保留刚才输入的文字与图片！";
        chatErrorBanner.hidden = false;
      }
    }

    btnChatSend.addEventListener("click", submitChatDraft);
    btnChatRetry.addEventListener("click", () => {
      if (pendingReq && !chatInputBox.value.trim() && pendingReq.text) {
        chatInputBox.value = pendingReq.text;
        if (pendingReq.attachments && pendingReq.attachments[0]) {
          stagedAttachment = pendingReq.attachments[0];
          chatAttachPreviewRow.hidden = false;
        }
      }
      submitChatDraft();
    });

    chatInputBox.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (!assistantBusy) submitChatDraft();
      } else if (e.key === "Escape") {
        e.preventDefault();
        toggleChatBar(false);
      }
    });

    // =========================================================================
    // 6. Right Drawer Tabs & Dirty-State Esc / Close Guard
    // =========================================================================
    function hasAnyUnsavedEdits() {
      return Boolean(isSettingsDirty || isHandbookDirty || (stage4Panels && stage4Panels.isDirty()));
    }

    function setSettingsDirty(flag) {
      isSettingsDirty = Boolean(flag);
      const bar = document.getElementById("settingsDirtyBar");
      if (bar) bar.hidden = !isSettingsDirty;
    }

    function requestSafeCloseDrawerOrSwitch(onProceed) {
      if (!hasAnyUnsavedEdits()) {
        onProceed();
        return;
      }
      pendingCloseAction = onProceed;
      dirtyConfirmModal.hidden = false;
      syncDesktopKeyboardFocus();
    }

    document.getElementById("btnDirtySaveAndClose").addEventListener("click", async () => {
      dirtyConfirmModal.hidden = true;
      if (isSettingsDirty) await saveSettingsFromUI();
      isHandbookDirty = false;
      const act = pendingCloseAction;
      pendingCloseAction = null;
      if (act) act();
      syncDesktopKeyboardFocus();
    });

    document.getElementById("btnDirtyDiscard").addEventListener("click", () => {
      dirtyConfirmModal.hidden = true;
      setSettingsDirty(false);
      isHandbookDirty = false;
      if (stage4Panels) stage4Panels.markClean();
      if (bootstrapData && bootstrapData.settings) {
        populateSettingsForm(bootstrapData.settings);
      }
      if (bootstrapData && stage4Panels) {
        stage4Panels.hydrateFromBootstrap(bootstrapData);
      }
      const act = pendingCloseAction;
      pendingCloseAction = null;
      if (act) act();
      syncDesktopKeyboardFocus();
    });

    document.getElementById("btnDirtyCancel").addEventListener("click", () => {
      dirtyConfirmModal.hidden = true;
      pendingCloseAction = null;
      syncDesktopKeyboardFocus();
    });

    function syncBottomDrawerPills() {
      const isOpen = Boolean(controlPanel && !controlPanel.classList.contains("is-collapsed"));
      document.getElementById("pillOpenHandbook")?.classList.toggle("is-on", isOpen && currentDrawerTab === "handbook");
      document.getElementById("pillOpenWardrobe")?.classList.toggle("is-on", isOpen && currentDrawerTab === "wardrobe");
      document.getElementById("pillOpenSettings")?.classList.toggle("is-on", isOpen && currentDrawerTab === "settings");
    }

    function openDrawerTab(tabName) {
      const tabs = ["handbook", "wardrobe", "settings", "sandbox"];
      const target = tabs.includes(tabName) ? tabName : "handbook";
      currentDrawerTab = target;
      drawerTabNav.querySelectorAll(".drawer-tab").forEach((b) => {
        b.classList.toggle("is-active", b.dataset.tab === target);
      });
      document.getElementById("tabPaneHandbook").hidden = target !== "handbook";
      document.getElementById("tabPaneWardrobe").hidden = target !== "wardrobe";
      document.getElementById("tabPaneSettings").hidden = target !== "settings";
      document.getElementById("tabPaneSandbox").hidden = target !== "sandbox";

      if (controlPanel.classList.contains("is-collapsed")) {
        controlPanel.classList.remove("is-collapsed");
        if (isDesktopHost && window.sophieDesktop) {
          window.sophieDesktop.toggleDrawer(true);
        } else if (panelToggle) {
          panelToggle.textContent = "收起手账面板";
        }
      }
      if (target === "handbook") {
        void refreshHandbookUI();
      }
      syncBottomDrawerPills();
      updateFloatingOverlays();
      positionFloatingChatBar();
    }

    function closeRightDrawerSafely() {
      requestSafeCloseDrawerOrSwitch(() => {
        controlPanel.classList.add("is-collapsed");
        if (isDesktopHost && window.sophieDesktop) {
          window.sophieDesktop.toggleDrawer(false);
        } else if (panelToggle) {
          panelToggle.textContent = "展开手账面板";
        }
        syncBottomDrawerPills();
        syncDesktopKeyboardFocus();
        updateFloatingOverlays();
      });
    }

    function toggleDrawerTab(tabName) {
      const isOpen = Boolean(controlPanel && !controlPanel.classList.contains("is-collapsed"));
      if (isOpen && currentDrawerTab === tabName) {
        closeRightDrawerSafely();
        return;
      }
      if (isOpen && isSettingsDirty && currentDrawerTab === "settings" && tabName !== "settings") {
        requestSafeCloseDrawerOrSwitch(() => openDrawerTab(tabName));
        return;
      }
      openDrawerTab(tabName);
    }

    drawerTabNav.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-tab]");
      if (!btn) return;
      const desired = btn.dataset.tab;
      if (isSettingsDirty && desired !== "settings") {
        requestSafeCloseDrawerOrSwitch(() => openDrawerTab(desired));
        return;
      }
      openDrawerTab(desired);
    });

    btnDrawerClose.addEventListener("click", closeRightDrawerSafely);
    document.getElementById("pillOpenHandbook")?.addEventListener("click", () => toggleDrawerTab("handbook"));
    document.getElementById("pillOpenWardrobe")?.addEventListener("click", () => toggleDrawerTab("wardrobe"));
    document.getElementById("pillOpenSettings")?.addEventListener("click", () => toggleDrawerTab("settings"));
    document.getElementById("pillProactivePoke")?.addEventListener("click", async () => {
      if (!wsConnected) {
        playLocalClipFallback("greeting");
        return;
      }
      let atts = [];
      const wantScreen = visionEnabled && (proactiveScreenEnabled || gameCompanionMode === "companion_game");
      if (wantScreen && isDesktopHost && window.sophieDesktop && window.sophieDesktop.captureDesktopScreen) {
        const snap = await window.sophieDesktop.captureDesktopScreen();
        if (snap && snap.ok) {
          atts = [{ type: "image", name: snap.name, mime_type: snap.mime_type, data: snap.data }];
        }
      }
      sendWs("user.proactive_poke", { trigger_kind: "manual_poke", attachments: atts });
    });

    // Game Companion Mode: Confirm Card & Manual Pill Toggle (Mouse-only, zero F8/F9 conflict)
    function clearGameConfirmTimer() {
      if (gameConfirmTimer) {
        clearInterval(gameConfirmTimer);
        gameConfirmTimer = null;
      }
    }

    function dismissGameConfirmCard() {
      clearGameConfirmTimer();
      activeGamePrompt = null;
      if (gameConfirmCard) gameConfirmCard.hidden = true;
    }

    function resolveGameConfirm(choice) {
      const prompt = activeGamePrompt;
      if (!prompt) return;
      const remember = Boolean(chkGameConfirmRemember && chkGameConfirmRemember.checked);
      const noScreen = Boolean(chkGameConfirmNoScreen && chkGameConfirmNoScreen.checked);
      dismissGameConfirmCard();
      sendWs("game.confirm_reply", {
        prompt_id: prompt.prompt_id,
        choice: choice === "yes" ? "yes" : "no",
        remember_for_app: remember,
        watch_screen: !noScreen,
      });
    }

    function showGameConfirmCard(payload) {
      if (!gameConfirmCard || !payload) return;
      clearGameConfirmTimer();
      activeGamePrompt = payload;
      if (gameConfirmApp) gameConfirmApp.textContent = payload.app_name || "当前应用";
      if (gameConfirmText) gameConfirmText.textContent = payload.text || "要开启游戏陪玩模式吗？";
      if (btnGameConfirmYes) btnGameConfirmYes.textContent = payload.yes_label || "🎮 一起玩（开启陪玩）";
      if (btnGameConfirmNo) btnGameConfirmNo.textContent = payload.no_label || "🌙 先安静退下";
      if (chkGameConfirmRemember) chkGameConfirmRemember.checked = false;
      if (chkGameConfirmNoScreen) chkGameConfirmNoScreen.checked = false;
      if (gameConfirmProgressFill) gameConfirmProgressFill.style.width = "100%";
      gameConfirmCard.hidden = false;

      const totalMs = Math.max(2000, Number(payload.timeout_sec || 15) * 1000);
      const expiresAt = Date.now() + totalMs;
      gameConfirmTimer = setInterval(() => {
        if (!activeGamePrompt) {
          clearGameConfirmTimer();
          return;
        }
        const rem = Math.max(0, expiresAt - Date.now());
        if (gameConfirmProgressFill) {
          gameConfirmProgressFill.style.width = `${((rem / totalMs) * 100).toFixed(1)}%`;
        }
        if (rem <= 0) {
          resolveGameConfirm(activeGamePrompt.default_choice || "no");
        }
      }, 100);
    }

    function syncGameCompanionUI(gstate) {
      if (!gstate || typeof gstate !== "object") return;
      gameCompanionMode = String(gstate.mode || "idle");
      if (sttController) {
        sttController.setCompanionMode(gameCompanionMode);
      }
      const isPlaying = gameCompanionMode === "companion_game";
      if (pillGameCompanion) {
        pillGameCompanion.classList.toggle("is-on", isPlaying);
        pillGameCompanion.textContent = isPlaying ? "🎮 陪玩中" : "🎮 陪玩";
      }
      if (gameCompanionMode !== "prompting") {
        dismissGameConfirmCard();
      }
      if (isPlaying && gstate.move_corner && isDesktopHost && window.sophieDesktop) {
        if (unifiedAdapter.getForm() === "chibi" && window.sophieDesktop.requestQuickDock) {
          void window.sophieDesktop.requestQuickDock("side_right");
        } else if (window.sophieDesktop.teleportAcrossDesktop) {
          void window.sophieDesktop.teleportAcrossDesktop(4);
        }
      }
    }

    btnGameConfirmYes?.addEventListener("click", () => resolveGameConfirm("yes"));
    btnGameConfirmNo?.addEventListener("click", () => resolveGameConfirm("no"));
    pillGameCompanion?.addEventListener("click", () => {
      if (!wsConnected) {
        showSmartBubble("游戏陪玩模式需要连接本地共鸣服务后使用哦～", 3200);
        return;
      }
      sendWs("game.toggle_manual", {});
    });

    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!dirtyConfirmModal.hidden) {
          dirtyConfirmModal.hidden = true;
          return;
        }
        if (controlPanel && !controlPanel.classList.contains("is-collapsed")) {
          e.preventDefault();
          closeRightDrawerSafely();
        } else if (floatingChatBar && !floatingChatBar.hidden) {
          e.preventDefault();
          toggleChatBar(false);
        }
      }
    });

    // =========================================================================
    // 7. Parchment 《苏菲观测手账》 & Era/Skin Wardrobe Rendering
    // =========================================================================
    function renderAffectionUI(aff) {
      if (!aff) return;
      const score = Number(aff.score || 10);
      currentAffectionScore = score;
      const badgeText = aff.tier ? `${aff.tier.badge} · ${score.toFixed(1)}` : `好感 ${score.toFixed(1)}`;
      const hbBadge = document.getElementById("hbAffectionBadge");
      const setBadge = document.getElementById("setAffectionTierBadge");
      if (hbBadge) hbBadge.textContent = badgeText + (aff.locked ? " 🔒" : "");
      if (setBadge) setBadge.textContent = badgeText;

      const pct = clamp(((score + 20) / 120) * 100, 2, 100);
      const bar = document.getElementById("setAffectionBarFill");
      if (bar) bar.style.width = `${pct.toFixed(1)}%`;

      const scoreIn = document.getElementById("setAffectionScoreInput");
      if (scoreIn && document.activeElement !== scoreIn) scoreIn.value = score;
      const lockChk = document.getElementById("chkAffectionLocked");
      if (lockChk) lockChk.checked = Boolean(aff.locked);

      const logEl = document.getElementById("setAffectionLogList");
      if (logEl && Array.isArray(aff.logs)) {
        logEl.innerHTML = aff.logs.length
          ? aff.logs
              .map((l) => {
                const sign = l.delta >= 0 ? `+${Number(l.delta).toFixed(2)}` : Number(l.delta).toFixed(2);
                return `<div><strong>${sign}</strong> → ${Number(l.score_after).toFixed(1)} · ${escapeHtml(l.reason)}</div>`;
              })
              .join("")
          : "<div>暂无好感度变动记录</div>";
      }
    }

    function renderHandbookData(hb) {
      if (!hb) return;
      if (hb.affection) renderAffectionUI(hb.affection);
      if (hb.embedding_status) renderEmbeddingStatusUI(hb.embedding_status);
      if (stage4Panels) {
        stage4Panels.updateHandbookData(hb);
        if (hb.rhythm_spectrum) {
          stage4Panels.rhythmSpectrum = hb.rhythm_spectrum;
          stage4Panels._renderSettingsDOM();
        }
      }

      const recipes = hb.recipes || [];
      document.getElementById("hbRecipeCount").textContent = `${recipes.length} 篇`;
      const rList = document.getElementById("hbRecipeList");
      if (!recipes.length) {
        rList.innerHTML = `<p class="parch-empty">陪你在某个软件或游戏里多待一会儿（或点击下方器物旁的“发想配方”），苏菲就会灵光一闪写出新炼金配方！</p>`;
      } else {
        rList.innerHTML = recipes
          .map(
            (r) => `
          <article class="parch-item">
            <div class="parch-item-head">
              <span>✦ ${escapeHtml(r.title)}</span>
              <span class="parch-tag">${escapeHtml(r.source_app || "桌面共鸣")}</span>
            </div>
            <div><strong>调合素材：</strong>${escapeHtml(r.ingredients)}</div>
            <div class="parch-meta">“${escapeHtml(r.sophie_quote)}”</div>
          </article>`
          )
          .join("");
      }

      const cogs = hb.cognitions || [];
      document.getElementById("hbCognitionCount").textContent = `${cogs.length} 项`;
      const cList = document.getElementById("hbCognitionList");
      if (!cogs.length) {
        cList.innerHTML = `<p class="parch-empty">切换桌面活动窗口后，这里会自动累计真实陪伴时长与四阶段异世界认知锁状态。</p>`;
      } else {
        cList.innerHTML = cogs
          .map(
            (c) => `
          <article class="parch-item" data-pkey="${escapeHtml(c.process_key)}">
            <div class="parch-item-head">
              <span>${escapeHtml(c.display_name)}</span>
              <span class="parch-tag">${escapeHtml(c.stage_label)}</span>
            </div>
            <div class="parch-meta">陪伴 ${Number(c.accompanied_minutes).toFixed(1)} 分钟 · 启动 ${c.launch_count} 次</div>
            ${c.web_phenomenon ? `<div class="parch-meta">👁 异界滤镜景象：${escapeHtml(c.web_phenomenon)}</div>` : ""}
            <div class="parch-note-edit-row">
              <input type="text" class="cog-note-input" value="${escapeHtml(c.sophie_notes)}" placeholder="亲口教苏菲这是什么（回车或点保存记入她的手账）" />
              <button type="button" class="parch-mini-btn btn-save-cog-note">记笔记</button>
              <button type="button" class="parch-mini-btn btn-spark-cog-recipe" title="立即为该器物触发一次炼金配方发想">✦发想</button>
            </div>
          </article>`
          )
          .join("");

        cList.querySelectorAll(".cog-note-input").forEach((inp) => {
          inp.addEventListener("input", () => {
            isHandbookDirty = true;
          });
        });
        cList.querySelectorAll(".btn-save-cog-note").forEach((btn) => {
          btn.addEventListener("click", async (e) => {
            const card = e.target.closest("[data-pkey]");
            const pkey = card.dataset.pkey;
            const noteVal = card.querySelector(".cog-note-input").value.trim();
            await apiPost("/api/handbook/app-note", { process_key: pkey, sophie_notes: noteVal });
            isHandbookDirty = false;
            await refreshHandbookUI();
          });
        });
        cList.querySelectorAll(".btn-spark-cog-recipe").forEach((btn) => {
          btn.addEventListener("click", async (e) => {
            const card = e.target.closest("[data-pkey]");
            const pkey = card.dataset.pkey;
            const noteVal = card.querySelector(".cog-note-input").value.trim();
            const res = await apiPost("/api/handbook/app-note", {
              process_key: pkey,
              sophie_notes: noteVal,
              unlock_recipe: true,
            });
            isHandbookDirty = false;
            if (res.recipe) {
              unifiedAdapter.setExpression("excited");
              if (unifiedAdapter.getForm() === "full") {
                fullEngine.setActionMode("book");
                fullEngine.playMotion("bounce");
              }
              showSmartBubble(`好耶——灵光一闪！发想出新配方${res.recipe.title}啦！已经记进观测手账咯！`, 5500);
            }
            await refreshHandbookUI();
          });
        });
      }

      const entries = hb.entries || [];
      const mList = document.getElementById("hbMemoryList");
      if (!entries.length) {
        mList.innerHTML = `<p class="parch-empty">气泡右上角点「📖 记手账」或手写随笔后，会永久保存在这里供苏菲聊天时回想。</p>`;
      } else {
        mList.innerHTML = entries
          .map(
            (en) => `
          <article class="parch-item">
            <div class="parch-item-head">
              <span>${escapeHtml(en.title || "手账记录")}</span>
              <button type="button" class="parch-mini-btn" data-del-entry="${en.id}">删除</button>
            </div>
            <div>${escapeHtml(en.content)}</div>
          </article>`
          )
          .join("");
        mList.querySelectorAll("[data-del-entry]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            await apiFetch(`/api/handbook/entry/${btn.dataset.delEntry}`, { method: "DELETE" });
            await refreshHandbookUI();
          });
        });
      }
    }

    async function refreshHandbookUI() {
      try {
        const resp = await apiFetch(`/api/handbook`);
        if (resp.ok) {
          const data = await resp.json();
          if (data.ok) renderHandbookData(data);
        }
      } catch (_e) {}
    }

    // Manual Handbook Note Editor
    const manualNoteEditor = document.getElementById("manualNoteEditor");
    const manualNoteInput = document.getElementById("manualNoteInput");
    document.getElementById("btnAddManualNote").addEventListener("click", () => {
      manualNoteEditor.hidden = false;
      manualNoteInput.focus();
    });
    manualNoteInput.addEventListener("input", () => {
      isHandbookDirty = manualNoteInput.value.trim().length > 0;
    });
    document.getElementById("btnCancelManualNote").addEventListener("click", () => {
      manualNoteInput.value = "";
      isHandbookDirty = false;
      manualNoteEditor.hidden = true;
    });
    document.getElementById("btnSaveManualNote").addEventListener("click", async () => {
      const val = manualNoteInput.value.trim();
      if (!val) return;
      await apiPost("/api/handbook/pin", {
        kind: "memory_fact",
        title: "搭档手写备忘",
        content: val,
      });
      manualNoteInput.value = "";
      isHandbookDirty = false;
      manualNoteEditor.hidden = true;
      await refreshHandbookUI();
    });

    const OFFLINE_FALLBACK_SKINS = [
      {
        skin_id: "sophie_a17",
        name: "A17 经典青蓝炼金外套（初版清爽动画风）",
        description: "全身同源赛璐璐线条，长句对口型与全表情切换协调顺眼",
        era_tags: ["a17_novice", "a19_teacher"],
        full_25d_manifest: "assets/skins/sophie_a17_full/manifest.json?v=24",
        chibi_manifest: "assets/skins/sophie_a17_chibi/manifest.json?v=24",
        preview_badge: "默认 · 动态顺眼",
      },
      {
        skin_id: "sophie_a17_noco",
        name: "A17 经典青蓝炼金外套（官方动画/Live2D 幼态精修版）",
        description: "初版深酒红发色与中段高光 + 右侧饱满厚发外挂双细发环 + 短下庭小尖下巴与上酒红下暖金瞳",
        era_tags: ["a17_novice", "a19_teacher"],
        full_25d_manifest: "assets/skins/sophie_a17_noco_full/manifest.json?v=24",
        chibi_manifest: "assets/skins/sophie_a17_chibi/manifest.json?v=24",
        preview_badge: "可替换 · 幼态精修",
      },
    ];
    let skinSwitchBusy = false;

    async function applyActiveSkinToEngines(skinObj) {
      if (!skinObj || skinSwitchBusy) return;
      skinSwitchBusy = true;
      try {
        if (skinObj.full_25d_manifest && fullEngine && typeof fullEngine.loadManifest === "function") {
          await fullEngine.loadManifest(skinObj.full_25d_manifest);
        }
        if (skinObj.chibi_manifest && chibi && typeof chibi.loadManifest === "function") {
          await chibi.loadManifest(skinObj.chibi_manifest);
        }
        updateFloatingOverlays();
      } catch (err) {
        console.error("切换皮肤图层清单异常:", err);
      } finally {
        skinSwitchBusy = false;
      }
    }

    function renderWardrobeAndPlugins(boot) {
      if (!boot) return;
      const activeEraId = boot.active_era ? boot.active_era.era_id : "a17_novice";
      const activeSkinId = boot.active_skin ? boot.active_skin.skin_id : "sophie_a17";
      activeEraTitle = (boot.active_era && boot.active_era.short_title) || "苏菲 · 初代新手期";
      speechSpeaker.textContent = activeEraTitle;

      const eraList = document.getElementById("eraCardList");
      eraList.innerHTML = (boot.eras || [])
        .map(
          (er) => `
        <div class="era-card ${er.era_id === activeEraId ? "is-selected" : ""}" data-switch-era="${escapeHtml(er.era_id)}">
          <div class="era-card-title">
            <span>${escapeHtml(er.name)}</span>
            <span class="val-badge">${escapeHtml(er.age_desc || "")}</span>
          </div>
          <div class="era-card-desc">${escapeHtml(er.source_work || "")} · 好感倍率 ${er.affection_multiplier || 1.0}x</div>
        </div>`
        )
        .join("");
      eraList.querySelectorAll("[data-switch-era]").forEach((card) => {
        card.addEventListener("click", async () => {
          const nextEra = card.dataset.switchEra;
          const res = await apiPost("/api/era-skin/switch", { era_id: nextEra });
          if (res.ok) {
            bootstrapData.active_era = res.active_era;
            bootstrapData.active_skin = res.active_skin;
            renderWardrobeAndPlugins(bootstrapData);
          }
        });
      });

      const skinList = document.getElementById("skinCardList");
      skinList.innerHTML = (boot.skins || [])
        .map(
          (sk) => `
        <div class="era-card ${sk.skin_id === activeSkinId ? "is-selected" : ""}" data-switch-skin="${escapeHtml(sk.skin_id)}">
          <div class="era-card-title">
            <span>${escapeHtml(sk.name)}</span>
            <span class="val-badge">${escapeHtml(sk.preview_badge || "双形态")}</span>
          </div>
          <div class="era-card-desc">${escapeHtml(sk.description || "配套 58 层等比全身 WebGL2 + 16 层二头身 Q 版果冻物理")}</div>
        </div>`
        )
        .join("");
      skinList.querySelectorAll("[data-switch-skin]").forEach((card) => {
        card.addEventListener("click", async () => {
          const nextSkinId = card.dataset.switchSkin;
          if (!nextSkinId || skinSwitchBusy) return;
          const res = await apiPost("/api/era-skin/switch", {
            era_id: activeEraId,
            skin_id: nextSkinId,
          });
          if (res.ok && res.active_skin) {
            bootstrapData.active_skin = res.active_skin;
            await applyActiveSkinToEngines(res.active_skin);
            renderWardrobeAndPlugins(bootstrapData);
            showSmartBubble(`换装确认完毕！已切换为「${res.active_skin.name}」，当前对话记忆保持不断连哦～`, 3200);
          } else {
            // Standalone offline preview fallback (without Python companion_core server)
            const localSkin = (boot.skins || OFFLINE_FALLBACK_SKINS).find((s) => s.skin_id === nextSkinId);
            if (localSkin) {
              try {
                localStorage.setItem("sophie_offline_skin_id", nextSkinId);
              } catch (_e) {}
              boot.active_skin = localSkin;
              await applyActiveSkinToEngines(localSkin);
              renderWardrobeAndPlugins(boot);
              showSmartBubble(`已切换为「${localSkin.name}」～`, 2800);
            }
          }
        });
      });

      const plugins = boot.plugins || [];
      document.getElementById("pluginActiveCountBadge").textContent = `${plugins.filter((p) => p.status === "active").length} 个运行中`;
      document.getElementById("pluginStatusList").innerHTML = plugins
        .map(
          (p) => `
        <div class="era-card" style="cursor: default">
          <div class="era-card-title">
            <span>🔌 ${escapeHtml(p.name || p.id)}</span>
            <span class="val-badge">${p.status === "active" ? "已启用" : escapeHtml(p.status)}</span>
          </div>
          <div class="era-card-desc">${escapeHtml(p.description || "")}</div>
        </div>`
        )
        .join("");
    }

    // =========================================================================
    // 8. Layered Settings Console, 5-Slot Independent Config, Key Recorder & Auto-Launch
    // =========================================================================
    function buildSlotOverrideCardsOnce() {
      const host = document.getElementById("slotOverrideList");
      if (!host || host.children.length > 0) return;
      host.innerHTML = SLOT_META.map(
        (sm) => `
        <details class="slot-override-card" data-slot-card="${sm.id}">
          <summary class="slot-override-summary">
            <span>${escapeHtml(sm.title)}</span>
            <span class="slot-override-badge" id="slotBadge_${sm.id}">跟随主模型</span>
          </summary>
          <div class="slot-override-body">
            <div class="section-hint">${escapeHtml(sm.hint)}</div>
            <label class="check-label">
              <input type="checkbox" id="slotEnabled_${sm.id}" />
              <span>启用该槽位独立接口 / 模型覆盖</span>
            </label>
            <label class="field-label">
              <span>协议类型</span>
              <select id="slotKind_${sm.id}">
                <option value="openai_compatible">OpenAI 兼容接口 (/chat/completions)</option>
                <option value="gemini">Google Gemini 原生 (v1beta)</option>
              </select>
            </label>
            <label class="field-label">
              <span>接口地址 (Base URL)</span>
              <input type="text" id="slotBaseUrl_${sm.id}" placeholder="留空则复用主模型接口地址" />
            </label>
            <label class="field-label">
              <span>专属 API Key <em class="masked-hint" id="slotKeyMask_${sm.id}"></em></span>
              <input type="password" id="slotApiKey_${sm.id}" placeholder="留空保持已存密钥或复用主模型 Key" />
            </label>
            <label class="field-label">
              <span>模型名称 (Model)</span>
              <input type="text" id="slotModel_${sm.id}" placeholder="例如 deepseek-chat / qwen-vl-max / gemini-2.5-flash" />
            </label>
            <div class="btn-row">
              <button type="button" class="btn-secondary btn-compact" data-probe-slot="${sm.id}">⚡ 测通此槽位</button>
              <span class="probe-inline-status" id="slotProbeStatus_${sm.id}"></span>
            </div>
          </div>
        </details>`
      ).join("");

      host.querySelectorAll("[data-probe-slot]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const sid = btn.dataset.probeSlot;
          const st = document.getElementById(`slotProbeStatus_${sid}`);
          st.style.color = "#e6dccb";
          st.textContent = "正在测通槽位…";
          const res = await apiPost("/api/llm/probe", {
            slot: sid,
            kind: document.getElementById(`slotKind_${sid}`).value,
            base_url: document.getElementById(`slotBaseUrl_${sid}`).value.trim(),
            model: document.getElementById(`slotModel_${sid}`).value.trim(),
            api_key: document.getElementById(`slotApiKey_${sid}`).value.trim(),
          });
          st.style.color = res.ok ? "#8cf2be" : "#ff9fb0";
          st.textContent = res.ok ? `✓ ${res.latency_ms}ms (${res.model})` : `✕ ${res.error}`;
        });
      });

      SLOT_META.forEach((sm) => {
        const syncBadge = () => {
          const en = document.getElementById(`slotEnabled_${sm.id}`).checked;
          const m = document.getElementById(`slotModel_${sm.id}`).value.trim();
          const u = document.getElementById(`slotBaseUrl_${sm.id}`).value.trim();
          const badge = document.getElementById(`slotBadge_${sm.id}`);
          const active = en || Boolean(m) || Boolean(u);
          badge.classList.toggle("is-custom", active);
          badge.textContent = active ? `独立 · ${m || "自定义接口"}` : "跟随主模型";
        };
        document.getElementById(`slotEnabled_${sm.id}`).addEventListener("change", syncBadge);
        document.getElementById(`slotModel_${sm.id}`).addEventListener("input", () => {
          if (document.getElementById(`slotModel_${sm.id}`).value.trim()) {
            document.getElementById(`slotEnabled_${sm.id}`).checked = true;
          }
          syncBadge();
        });
        document.getElementById(`slotBaseUrl_${sm.id}`).addEventListener("input", () => {
          if (document.getElementById(`slotBaseUrl_${sm.id}`).value.trim()) {
            document.getElementById(`slotEnabled_${sm.id}`).checked = true;
          }
          syncBadge();
        });
      });
    }
    buildSlotOverrideCardsOnce();

    function applyUiPreferences(uiCfg) {
      if (!uiCfg) return;
      const tier = uiCfg.bubble_font_tier || "normal";
      document.body.dataset.bubbleSize = tier;
      collapseCharsLimit = Number(uiCfg.bubble_collapse_chars || 140);
      const roamMins = Math.max(1, Number(uiCfg.auto_roam_interval_minutes || 10));
      fullEngine.roamIntervalSec = roamMins * 60;
      if (fullEngine.autoRoamMoveTimer > fullEngine.roamIntervalSec) {
        fullEngine.autoRoamMoveTimer = fullEngine.roamIntervalSec;
      }
    }

    async function applyShortcutsToHost(sc) {
      if (!sc) return;
      const wizHint = document.getElementById("wizHotkeyHint");
      if (wizHint && sc.toggle_chat) wizHint.textContent = sc.toggle_chat;

      if (isDesktopHost && window.sophieDesktop && window.sophieDesktop.registerShortcuts) {
        const res = await window.sophieDesktop.registerShortcuts(sc);
        const conflicts = Object.values(res || {}).filter((x) => x && x.conflict);
        const hintEl = document.getElementById("setShortcutConflictHint");
        if (hintEl) {
          if (conflicts.length) {
            hintEl.style.color = "#ff9fb0";
            hintEl.textContent = "⚠️ " + conflicts.map((c) => `${c.accelerator}: ${c.reason}`).join("；");
          } else {
            hintEl.style.color = "#9ce6c0";
            hintEl.textContent = "✓ 快捷键已就绪（零 F8/F9 游戏热键冲突）";
          }
        }
      }
    }

    function renderEmbeddingStatusUI(est) {
      if (!est || typeof est !== "object") return;
      const hbBadge = document.getElementById("hbMemoryModeBadge");
      const advBadge = document.getElementById("setFoldAdvancedBadge");
      const probeSt = document.getElementById("setEmbeddingProbeStatus");

      const isLive = Boolean(est.enabled && est.available);
      const vecCnt = Number(est.vector_entries_count || 0);
      const totCnt = Number(est.total_entries_count || 0);

      if (hbBadge) {
        if (isLive) {
          hbBadge.textContent = `🧠 向量混合 (${est.resolved_model || est.model} · ${vecCnt}/${totCnt})`;
          hbBadge.title = est.label || "语义向量 + FTS5 混合记忆在线";
        } else if (!est.enabled) {
          hbBadge.textContent = "📖 FTS5 记忆 (嵌入已关)";
          hbBadge.title = "已在高级设置手动关闭本地嵌入，当前使用 FTS5 关键词手账记忆";
        } else {
          hbBadge.textContent = "📖 FTS5 记忆 (未开嵌入自动降级)";
          hbBadge.title = "本地嵌入服务未启动，已 0 报错无缝降级至 FTS5 关键词手账记忆；开启 Ollama 后自动升级";
        }
      }
      if (advBadge) {
        advBadge.textContent = isLive ? `向量 · ${est.resolved_model || est.model}` : "FTS5 降级";
      }
      if (probeSt && !probeSt.dataset.manualProbing) {
        if (isLive) {
          probeSt.style.color = "#8cf2be";
          probeSt.textContent = `✓ 在线：${est.resolved_model || est.model} (${est.dimension}维 · 已向量化 ${vecCnt}/${totCnt} 条)`;
        } else if (!est.enabled) {
          probeSt.style.color = "#c8bfb2";
          probeSt.textContent = "当前已关闭本地嵌入，固定使用 FTS5 手账记忆";
        } else {
          probeSt.style.color = "#ffd996";
          probeSt.textContent = "↺ 本地嵌入服务未开启，当前自动复用 FTS5 记忆（开启服务后自动升级）";
        }
      }
    }

    function updateSettingsFoldBadges() {
      const ttsMap = { fish_audio: "Fish在线", gpt_sovits: "本地SoVITS", bubble_only: "纯气泡静音" };
      const freqMap = { high: "活泼", normal: "适中", quiet: "安静", off: "关闭" };
      const ttsVal = document.getElementById("setTtsMode")?.value || "fish_audio";
      const freqVal = document.getElementById("setBanterFreq")?.value || "normal";
      const voiceBadge = document.getElementById("setFoldVoiceBadge");
      if (voiceBadge) {
        voiceBadge.textContent = `${ttsMap[ttsVal] || ttsVal} · ${freqMap[freqVal] || freqVal}`;
      }
      const scBadge = document.getElementById("setFoldShortcutBadge");
      const chatKey = document.getElementById("setShortcutChat")?.value.trim() || "未设热键";
      if (scBadge) {
        scBadge.textContent = chatKey;
      }
    }

    function populateSettingsForm(s) {
      if (!s) return;
      applyUiPreferences(s.ui);

      llmConfigured = Boolean(s.llm_configured);
      document.getElementById("setLlmStatusBadge").textContent = llmConfigured ? "✓ 已配密钥" : "离线语音态";
      const p = (s.models && s.models.primary) || {};
      document.getElementById("setPrimaryKind").value = p.kind || "openai_compatible";
      document.getElementById("setPrimaryBaseUrl").value = p.base_url || "";
      document.getElementById("setPrimaryModel").value = p.model || "";
      document.getElementById("setPrimaryApiKey").value = "";
      document.getElementById("setPrimaryKeyMask").textContent = p.has_api_key ? `(已存 ${p.api_key_masked})` : "(未填)";

      const ov = (s.models && s.models.slot_overrides) || {};
      buildSlotOverrideCardsOnce();
      SLOT_META.forEach((sm) => {
        const scfg = ov[sm.id] || {};
        const isEn = Boolean(scfg.enabled || scfg.model || scfg.base_url || scfg.has_api_key);
        document.getElementById(`slotEnabled_${sm.id}`).checked = isEn;
        document.getElementById(`slotKind_${sm.id}`).value = scfg.kind || "openai_compatible";
        document.getElementById(`slotBaseUrl_${sm.id}`).value = scfg.base_url || "";
        document.getElementById(`slotModel_${sm.id}`).value = scfg.model || "";
        document.getElementById(`slotApiKey_${sm.id}`).value = "";
        document.getElementById(`slotKeyMask_${sm.id}`).textContent = scfg.has_api_key
          ? `(已存 ${scfg.api_key_masked})`
          : "(未填则复用主Key)";
        const badge = document.getElementById(`slotBadge_${sm.id}`);
        badge.classList.toggle("is-custom", isEn);
        badge.textContent = isEn ? `独立 · ${scfg.model || "自定义接口"}` : "跟随主模型";
      });

      const tts = s.tts || {};
      document.getElementById("setTtsMode").value = tts.mode || "fish_audio";
      document.getElementById("setBubbleFontTier").value = (s.ui && s.ui.bubble_font_tier) || "normal";
      document.getElementById("setRoamIntervalMin").value = (s.ui && s.ui.auto_roam_interval_minutes) || 10;
      const perc = s.perception || {};
      document.getElementById("setBanterFreq").value = perc.banter_frequency || "normal";
      visionEnabled = perc.vision_enabled !== false;
      proactiveScreenEnabled = Boolean(perc.proactive_screen_enabled);
      llmTouchEnabled = perc.llm_touch_enabled !== false;
      document.getElementById("chkVisionEnabled").checked = visionEnabled;
      document.getElementById("chkProactiveScreen").checked = proactiveScreenEnabled;
      const chkLlmTouch = document.getElementById("chkLlmTouchEnabled");
      if (chkLlmTouch) chkLlmTouch.checked = llmTouchEnabled;
      syncVisionControlsUI();

      const fish = tts.fish_audio || {};
      document.getElementById("setFishApiKey").value = "";
      document.getElementById("setFishKeyMask").textContent = fish.has_api_key ? `(已存 ${fish.api_key_masked})` : "";
      document.getElementById("setFishRefId").value = fish.reference_id || "4b0ce1a9f71f4551a8923b69a112705a";
      document.getElementById("setFishProxy").value = fish.proxy_url || "";

      const gsv = tts.gpt_sovits || {};
      document.getElementById("setSovitsUrl").value = gsv.base_url || "http://127.0.0.1:9880";
      document.getElementById("setSovitsRefAudio").value = gsv.default_ref_audio_path || "";
      document.getElementById("setSovitsPromptText").value = gsv.default_prompt_text || "";

      const aff = s.affection || {};
      document.getElementById("setAffectionCapMode").value = aff.relationship_cap_mode || "open_romance";
      document.getElementById("chkAffectionLocked").checked = Boolean(aff.locked);

      const sc = s.shortcuts || {};
      document.getElementById("setShortcutChat").value = sc.toggle_chat || "Alt+Space";
      document.getElementById("setShortcutHandbook").value = sc.toggle_handbook || "Ctrl+Alt+H";
      document.getElementById("setShortcutMute").value = sc.emergency_mute || "Ctrl+Alt+M";
      void applyShortcutsToHost(sc);

      const autoLaunch = Boolean(s.app && s.app.auto_launch);
      document.getElementById("chkAutoLaunch").checked = autoLaunch;
      if (isDesktopHost && window.sophieDesktop) {
        window.sophieDesktop.syncRendererState({ autoLaunch });
      }

      const sr = s.search || {};
      document.getElementById("setSearchProvider").value = sr.provider || "duckduckgo";
      document.getElementById("setSearchProxy").value = sr.proxy_url || "";

      const emb = s.embedding || {};
      const chkEmbEn = document.getElementById("chkEmbeddingEnabled");
      if (chkEmbEn) chkEmbEn.checked = emb.enabled !== false;
      const selEmbProv = document.getElementById("setEmbeddingProvider");
      if (selEmbProv) selEmbProv.value = emb.provider || "ollama";
      const inpEmbUrl = document.getElementById("setEmbeddingBaseUrl");
      if (inpEmbUrl) inpEmbUrl.value = emb.base_url || "http://127.0.0.1:11434";
      const inpEmbModel = document.getElementById("setEmbeddingModel");
      if (inpEmbModel) inpEmbModel.value = emb.model || "bge-m3";
      const inpEmbKey = document.getElementById("setEmbeddingApiKey");
      if (inpEmbKey) inpEmbKey.value = "";
      const embMask = document.getElementById("setEmbeddingKeyMask");
      if (embMask) embMask.textContent = emb.has_api_key ? `(已存 ${emb.api_key_masked})` : "";
      const chkEmbCpu = document.getElementById("chkEmbeddingGameCpu");
      if (chkEmbCpu) chkEmbCpu.checked = emb.game_mode_cpu_only !== false;

      if (sttController && s.stt) {
        sttController.applySettings(s.stt);
      }
      if (isDesktopHost && window.sophieDesktop && window.sophieDesktop.setPttHotkey) {
        const sttCfg = s.stt || {};
        window.sophieDesktop.setPttHotkey(sttCfg.enabled ? String(sttCfg.ptt_hotkey || "Mouse4") : "");
      }

      updateSettingsFoldBadges();
      setSettingsDirty(false);
    }

    // Mark dirty on any form change inside #tabPaneSettings (toggling <details> never fires input/change)
    document.getElementById("tabPaneSettings").addEventListener("input", (e) => {
      if (e.target.id === "setAffectionScoreInput") return;
      updateSettingsFoldBadges();
      setSettingsDirty(true);
    });
    document.getElementById("tabPaneSettings").addEventListener("change", (e) => {
      if (e.target.id === "setAffectionScoreInput") return;
      updateSettingsFoldBadges();
      setSettingsDirty(true);
    });

    // Live Hotkey Recorder Inputs
    document.querySelectorAll(".hotkey-capture").forEach((inp) => {
      inp.addEventListener("focus", () => inp.classList.add("is-recording"));
      inp.addEventListener("blur", () => inp.classList.remove("is-recording"));
      inp.addEventListener("keydown", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (e.key === "Backspace" || e.key === "Delete") {
          inp.value = "";
          setSettingsDirty(true);
          return;
        }
        if (["Control", "Alt", "Shift", "Meta"].includes(e.key)) return;
        const parts = [];
        if (e.ctrlKey) parts.push("Ctrl");
        if (e.altKey) parts.push("Alt");
        if (e.shiftKey) parts.push("Shift");
        let k = e.key === " " ? "Space" : e.key.length === 1 ? e.key.toUpperCase() : e.key;
        parts.push(k);
        inp.value = parts.join("+");
        setSettingsDirty(true);
      });
    });

    document.getElementById("chkVisionEnabled")?.addEventListener("change", (e) => {
      visionEnabled = Boolean(e.target.checked);
      syncVisionControlsUI();
    });

    async function saveSettingsFromUI() {
      const slotOverridesOut = {};
      SLOT_META.forEach((sm) => {
        const en = document.getElementById(`slotEnabled_${sm.id}`).checked;
        const kind = document.getElementById(`slotKind_${sm.id}`).value;
        const baseUrl = document.getElementById(`slotBaseUrl_${sm.id}`).value.trim();
        const model = document.getElementById(`slotModel_${sm.id}`).value.trim();
        const apiKey = document.getElementById(`slotApiKey_${sm.id}`).value.trim();
        slotOverridesOut[sm.id] = {
          enabled: en,
          source: en ? "custom" : "primary",
          kind,
          base_url: baseUrl,
          model,
          api_key: apiKey,
        };
      });

      const roamMins = clamp(parseInt(document.getElementById("setRoamIntervalMin").value, 10) || 10, 1, 180);

      const payload = {
        app: {
          auto_launch: document.getElementById("chkAutoLaunch").checked,
        },
        ui: {
          bubble_font_tier: document.getElementById("setBubbleFontTier").value,
          auto_roam_interval_minutes: roamMins,
        },
        shortcuts: {
          toggle_chat: document.getElementById("setShortcutChat").value.trim(),
          toggle_handbook: document.getElementById("setShortcutHandbook").value.trim(),
          emergency_mute: document.getElementById("setShortcutMute").value.trim(),
        },
        models: {
          primary: {
            kind: document.getElementById("setPrimaryKind").value,
            base_url: document.getElementById("setPrimaryBaseUrl").value.trim(),
            model: document.getElementById("setPrimaryModel").value.trim(),
            api_key: document.getElementById("setPrimaryApiKey").value.trim(),
          },
          slot_overrides: slotOverridesOut,
        },
        tts: {
          mode: document.getElementById("setTtsMode").value,
          fish_audio: {
            api_key: document.getElementById("setFishApiKey").value.trim(),
            reference_id: document.getElementById("setFishRefId").value.trim(),
            proxy_url: document.getElementById("setFishProxy").value.trim(),
          },
          gpt_sovits: {
            base_url: document.getElementById("setSovitsUrl").value.trim(),
            default_ref_audio_path: document.getElementById("setSovitsRefAudio").value.trim(),
            default_prompt_text: document.getElementById("setSovitsPromptText").value.trim(),
          },
        },
        perception: {
          banter_frequency: document.getElementById("setBanterFreq").value,
          vision_enabled: document.getElementById("chkVisionEnabled").checked,
          proactive_screen_enabled: document.getElementById("chkProactiveScreen").checked,
          llm_touch_enabled: document.getElementById("chkLlmTouchEnabled")
            ? document.getElementById("chkLlmTouchEnabled").checked
            : true,
        },
        affection: {
          relationship_cap_mode: document.getElementById("setAffectionCapMode").value,
          locked: document.getElementById("chkAffectionLocked").checked,
        },
        embedding: {
          enabled: document.getElementById("chkEmbeddingEnabled")
            ? document.getElementById("chkEmbeddingEnabled").checked
            : true,
          provider: document.getElementById("setEmbeddingProvider")
            ? document.getElementById("setEmbeddingProvider").value
            : "ollama",
          base_url: document.getElementById("setEmbeddingBaseUrl")
            ? document.getElementById("setEmbeddingBaseUrl").value.trim()
            : "http://127.0.0.1:11434",
          model: document.getElementById("setEmbeddingModel")
            ? document.getElementById("setEmbeddingModel").value.trim()
            : "bge-m3",
          api_key: document.getElementById("setEmbeddingApiKey")
            ? document.getElementById("setEmbeddingApiKey").value.trim()
            : "",
          game_mode_cpu_only: document.getElementById("chkEmbeddingGameCpu")
            ? document.getElementById("chkEmbeddingGameCpu").checked
            : true,
        },
        search: {
          provider: document.getElementById("setSearchProvider").value,
          proxy_url: document.getElementById("setSearchProxy").value.trim(),
        },
      };

      if (stage4Panels) {
        const bdayVal =
          stage4Panels.formState &&
          stage4Panels.formState.season_weather &&
          stage4Panels.formState.season_weather.birthday_mmdd;
        if (window.SophieStage4Panels && typeof window.SophieStage4Panels.validateBirthdayMmdd === "function") {
          const bdayChk = window.SophieStage4Panels.validateBirthdayMmdd(bdayVal || "");
          if (!bdayChk.valid) {
            const toast = document.getElementById("settingsSaveToast");
            if (toast) toast.textContent = `✕ ${bdayChk.error || "生日格式请填 MM-DD"}`;
            return;
          }
        }
        Object.assign(payload, stage4Panels.buildSettingsPatch());
      }

      const res = await apiPost("/api/settings", payload);
      if (res.ok && res.settings) {
        if (bootstrapData) bootstrapData.settings = res.settings;
        populateSettingsForm(res.settings);
        if (stage4Panels) {
          stage4Panels.hydrateFromBootstrap({
            settings: res.settings,
            rhythm_spectrum: stage4Panels.rhythmSpectrum,
          });
          stage4Panels.markClean();
        }
        if (res.affection) renderAffectionUI(res.affection);
        if (res.embedding_status) renderEmbeddingStatusUI(res.embedding_status);
        const toast = document.getElementById("settingsSaveToast");
        toast.textContent = "✓ 设置已保存并立即生效！";
        setTimeout(() => (toast.textContent = ""), 2400);
      }
    }

    document.getElementById("btnSaveSettingsTop").addEventListener("click", saveSettingsFromUI);
    document.getElementById("btnSaveSettingsBottom").addEventListener("click", saveSettingsFromUI);
    document.getElementById("btnResetSettingsTop").addEventListener("click", () => {
      if (bootstrapData && bootstrapData.settings) populateSettingsForm(bootstrapData.settings);
      if (bootstrapData && stage4Panels) {
        stage4Panels.hydrateFromBootstrap(bootstrapData);
        stage4Panels.markClean();
      }
    });

    document.getElementById("btnProbePrimaryLlm").addEventListener("click", async () => {
      const st = document.getElementById("setLlmProbeStatus");
      st.textContent = "正在连接测试…";
      const res = await apiPost("/api/llm/probe", {
        kind: document.getElementById("setPrimaryKind").value,
        base_url: document.getElementById("setPrimaryBaseUrl").value.trim(),
        model: document.getElementById("setPrimaryModel").value.trim(),
        api_key: document.getElementById("setPrimaryApiKey").value.trim(),
      });
      st.style.color = res.ok ? "#8cf2be" : "#ff9fb0";
      st.textContent = res.ok ? `✓ ${res.latency_ms}ms (${res.reply_preview})` : `✕ ${res.error}`;
    });

    document.getElementById("btnProbeEmbedding")?.addEventListener("click", async () => {
      const st = document.getElementById("setEmbeddingProbeStatus");
      if (!st) return;
      st.dataset.manualProbing = "1";
      st.style.color = "#e6dccb";
      st.textContent = "正在探测本地嵌入服务…";
      try {
        const res = await apiPost("/api/embedding/probe", {
          provider: document.getElementById("setEmbeddingProvider")?.value || "ollama",
          base_url: document.getElementById("setEmbeddingBaseUrl")?.value.trim() || "http://127.0.0.1:11434",
          model: document.getElementById("setEmbeddingModel")?.value.trim() || "bge-m3",
          api_key: document.getElementById("setEmbeddingApiKey")?.value.trim() || "",
        });
        delete st.dataset.manualProbing;
        if (res.embedding_status) {
          renderEmbeddingStatusUI(res.embedding_status);
        }
        st.style.color = res.ok ? "#8cf2be" : "#ffd996";
        st.textContent = res.ok ? `✓ ${res.message}` : `↺ ${res.message || res.error}`;
      } catch (_err) {
        delete st.dataset.manualProbing;
        st.style.color = "#ffd996";
        st.textContent = "↺ 本地嵌入未连通，当前已优雅降级复用 FTS5 记忆";
      }
    });

    document.getElementById("btnProbeTtsVoice").addEventListener("click", async () => {
      const st = document.getElementById("setTtsProbeStatus");
      st.textContent = "正在合成苏菲试听语音…";
      const engine = document.getElementById("setTtsMode").value;
      const res = await apiPost("/api/tts/probe", { engine: engine === "bubble_only" ? "offline" : engine });
      if (res.ok) {
        st.style.color = "#8cf2be";
        st.textContent = `✓ 试听播报 (${res.provider})`;
        unifiedAdapter.setExpression("happy");
        showSmartBubble(res.text, 5000, { ja: res.ja, offlineAudioUrl: res.offline_audio_url || null });
        enqueueVoicePlayback({
          audioB64: res.audio_b64 || null,
          offlineAudioUrl: res.offline_audio_url || null,
          exp: "happy",
        });
      } else {
        st.style.color = "#ffd08a";
        st.textContent = res.error;
        playLocalClipFallback("greeting");
      }
    });

    document.getElementById("btnApplyManualAffection").addEventListener("click", async () => {
      const val = parseFloat(document.getElementById("setAffectionScoreInput").value);
      const locked = document.getElementById("chkAffectionLocked").checked;
      const res = await apiPost("/api/affection/manual", {
        score: Number.isFinite(val) ? val : 10,
        locked,
        reason: "设置页手动设定好感度",
      });
      if (res.ok) renderAffectionUI(res.affection);
    });

    // =========================================================================
    // 9. First-Run 3-Step Alchemical Resonance Wizard
    // =========================================================================
    let wizTtsChoice = "fish_audio";

    function showWizardStep(stepNum) {
      firstRunWizard.hidden = false;
      document.getElementById("wizardStepBadge").textContent = `第 ${stepNum} / 3 步`;
      document.getElementById("wizardStep1").hidden = stepNum !== 1;
      document.getElementById("wizardStep2").hidden = stepNum !== 2;
      document.getElementById("wizardStep3").hidden = stepNum !== 3;
      syncDesktopKeyboardFocus();
    }

    document.getElementById("btnWizProbeLlm").addEventListener("click", async () => {
      const msgEl = document.getElementById("wizLlmProbeMsg");
      const baseUrl = document.getElementById("wizBaseUrl").value.trim();
      const apiKey = document.getElementById("wizApiKey").value.trim();
      const model = document.getElementById("wizModel").value.trim();
      msgEl.textContent = "正在校准共鸣水晶回路…";
      const probe = await apiPost("/api/llm/probe", {
        kind: "openai_compatible",
        base_url: baseUrl,
        api_key: apiKey,
        model,
      });
      if (!probe.ok) {
        msgEl.style.color = "#ff9fb0";
        msgEl.textContent = `连接未通过：${probe.error}`;
        return;
      }
      await apiPost("/api/settings", {
        models: { primary: { kind: "openai_compatible", base_url: baseUrl, api_key: apiKey, model } },
      });
      msgEl.style.color = "#8cf2be";
      msgEl.textContent = `✓ 共鸣成功 (${probe.latency_ms}ms)！`;
      showWizardStep(2);
    });

    document.getElementById("btnWizSkipOffline").addEventListener("click", () => {
      showWizardStep(2);
    });

    document.getElementById("wizTtsModeGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-wtts]");
      if (!btn) return;
      wizTtsChoice = btn.dataset.wtts;
      document.querySelectorAll("#wizTtsModeGroup .chip").forEach((b) => b.classList.toggle("is-active", b === btn));
    });

    document.getElementById("btnWizAuditionVoice").addEventListener("click", async () => {
      const msgEl = document.getElementById("wizTtsProbeMsg");
      if (wizTtsChoice === "bubble_only") {
        msgEl.textContent = "当前为纯气泡静音陪伴，直接显示中文气泡台词。";
        showSmartBubble("嘿嘿～安静纯文字陪伴模式也准备就绪啦！", 3500);
        return;
      }
      msgEl.textContent = "正在唤醒苏菲日语声线…";
      const res = await apiPost("/api/tts/probe", { engine: wizTtsChoice });
      if (res.ok) {
        msgEl.textContent = `✓ 苏菲日语原声试听正常 (${res.provider})`;
        showSmartBubble(res.text, 5000, { ja: res.ja, offlineAudioUrl: res.offline_audio_url || null });
        enqueueVoicePlayback({
          audioB64: res.audio_b64 || null,
          offlineAudioUrl: res.offline_audio_url || null,
          exp: "happy",
        });
      } else {
        msgEl.textContent = "在线语音未填密钥，已自动启用内置 32 条苏菲真日语离线语音包！";
        playLocalClipFallback("greeting");
      }
    });

    document.getElementById("btnWizToStep3").addEventListener("click", async () => {
      await apiPost("/api/settings", { tts: { mode: wizTtsChoice } });
      showWizardStep(3);
    });

    document.getElementById("btnWizFinishGreet").addEventListener("click", async () => {
      firstRunWizard.hidden = true;
      syncDesktopKeyboardFocus();
      await apiPost("/api/settings", { app: { first_run_completed: true } });
      if (wsConnected) {
        sendWs("wizard.greet", {});
      } else {
        playLocalClipFallback("greeting");
      }
    });

    // =========================================================================
    // 10. HTTP & WebSocket Connection + Host Commands
    // =========================================================================
    async function apiPost(pathName, bodyObj) {
      try {
        const resp = await apiFetch(pathName, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(bodyObj || {}),
        });
        return await resp.json();
      } catch (err) {
        return { ok: false, error: String(err.message || err) };
      }
    }

    function sendWs(type, payload) {
      if (!ws || ws.readyState !== WebSocket.OPEN) return false;
      try {
        ws.send(JSON.stringify({ type, ts: Date.now() / 1000, payload: payload || {} }));
        return true;
      } catch (_e) {
        return false;
      }
    }

    function handleServerMessage(msg) {
      if (!msg || !msg.type) return;
      const p = msg.payload || {};

      if (msg.type === "chat.ack") {
        // Backend confirmed receipt -> NOW safe to clear input box & staged attachment!
        if (pendingReq && p.req_id === pendingReq.reqId) {
          pendingReq.acked = true;
          chatInputBox.value = "";
          chatInputBox.style.height = "auto";
          stagedAttachment = null;
          chatAttachPreviewRow.hidden = true;
          chatErrorBanner.hidden = true;
        }
        return;
      }

      if (msg.type === "chat.error") {
        setBusyStopUI(false);
        // Restore draft back into input box if it had already been cleared after ACK before upstream LLM errored!
        if (pendingReq && p.req_id === pendingReq.reqId && !chatInputBox.value.trim() && pendingReq.text) {
          chatInputBox.value = pendingReq.text;
          if (pendingReq.attachments && pendingReq.attachments[0]) {
            stagedAttachment = pendingReq.attachments[0];
            chatAttachPreviewRow.hidden = false;
          }
        }
        chatErrorText.textContent = p.friendly_message || p.error || "共鸣连接异常，已为你保留刚才打的字。";
        chatErrorBanner.hidden = false;
        return;
      }

      if (msg.type === "assistant.state") {
        if (p.status === "thinking") {
          setBusyStopUI(true);
          unifiedAdapter.setExpression("thinking");
          showSmartBubble("（苏菲正歪着头感应共鸣水晶……）", 15000);
        } else if (p.status === "generating" || p.status === "speaking") {
          // Silently mark Sophie busy during proactive/touch LLM synthesis so clicks don't stack during the 2~3s wait!
          setBusyStopUI(true);
        } else if (p.status === "idle") {
          setBusyStopUI(false);
        }
        return;
      }

      if (msg.type === "assistant.stopped") {
        stopAllVoiceAndGeneration(false);
        return;
      }

      if (msg.type === "assistant.bubble_preview") {
        if (p.text) {
          if (p.utterance_id) {
            if (previewedBubbleChunks.size > 48) previewedBubbleChunks.clear();
            previewedBubbleChunks.add(`${p.utterance_id}:${p.text}`);
          }
          showSmartBubble(p.text, 0, {
            ja: p.ja || "",
            exp: p.exp || "normal",
            utteranceId: p.utterance_id || null,
            append: !p.is_first_chunk && p.source === "llm_stream",
          });
        }
        return;
      }

      if (msg.type === "assistant.perform") {
        const applyVisuals = () => {
          if (p.exp) {
            unifiedAdapter.setExpression(p.exp);
            syncExpChips(p.exp);
          }
          if (p.posture && unifiedAdapter.getForm() === "full") {
            fullEngine.setActionMode(p.posture);
            syncModeChips(p.posture);
          }
          if (p.motion) {
            if (motionPlayer && motionPlayer.clips && motionPlayer.clips[p.motion]) {
              motionPlayer.play(p.motion, { isSpeaking: true });
            } else if (unifiedAdapter.getForm() === "full") {
              if (p.motion === "teleport") fullEngine.triggerBlinkTeleport();
              else fullEngine.playMotion(p.motion);
            }
          }
          if (p.text) {
            const chunkKey = p.utterance_id ? `${p.utterance_id}:${p.text}` : "";
            const alreadyShown =
              Boolean(p.bubble_previewed) &&
              Boolean(chunkKey) &&
              previewedBubbleChunks.has(chunkKey) &&
              currentBubbleState.utteranceId === p.utterance_id;
            if (alreadyShown) {
              previewedBubbleChunks.delete(chunkKey);
              if (p.ja) currentBubbleState.ja = p.ja;
              if (p.exp) currentBubbleState.exp = p.exp;
              if (p.offline_audio_url) currentBubbleState.offlineAudioUrl = p.offline_audio_url;
              speechBubble.hidden = false;
              armBubbleCountdown(computeBubbleStayMs(currentBubbleState.fullText));
            } else {
              showSmartBubble(p.text, 0, {
                ja: p.ja || "",
                exp: p.exp || "normal",
                offlineAudioUrl: p.offline_audio_url || null,
                utteranceId: p.utterance_id || null,
                append: !p.is_first_chunk && p.source === "llm_stream",
              });
            }
          }
        };

        const hasAudio = (p.mode === "voice" && p.audio_b64) || (p.mode === "offline_file" && p.offline_audio_url);
        if (hasAudio) {
          enqueueVoicePlayback({
            audioB64: p.audio_b64 || null,
            offlineAudioUrl: p.offline_audio_url || null,
            utteranceId: p.utterance_id || null,
            text: p.text || "",
            ja: p.ja || "",
            exp: p.exp || "normal",
            source: p.source || "system",
            isInterrupt: Boolean(p.is_interrupt),
            onStart: applyVisuals,
          });
        } else {
          applyVisuals();
        }
        return;
      }

      if (msg.type === "server.hello") {
        llmConfigured = Boolean(p.llm_configured);
        if (p.game_companion) syncGameCompanionUI(p.game_companion);
        if (p.embedding_status) renderEmbeddingStatusUI(p.embedding_status);
        return;
      }

      if (msg.type === "embedding.status") {
        renderEmbeddingStatusUI(p);
        return;
      }

      if (msg.type === "game.confirm_prompt") {
        showGameConfirmCard(p);
        return;
      }

      if (msg.type === "game.state") {
        syncGameCompanionUI(p);
        return;
      }

      if (msg.type === "proactive.request_screen") {
        if (fullEngine.hibernated) return;
        (async () => {
          let atts = [];
          const allowScreen =
            visionEnabled &&
            (proactiveScreenEnabled || Boolean(p.force_screen) || gameCompanionMode === "companion_game");
          if (allowScreen && isDesktopHost && window.sophieDesktop && window.sophieDesktop.captureDesktopScreen) {
            const snap = await window.sophieDesktop.captureDesktopScreen();
            if (snap && snap.ok) {
              atts = [{ type: "image", name: snap.name, mime_type: snap.mime_type, data: snap.data }];
            }
          }
          sendWs("desktop.proactive_screen", { trigger_kind: p.trigger_kind || "window_dwell", attachments: atts });
        })();
        return;
      }

      if (msg.type === "assistant.turn_done") {
        setBusyStopUI(false);
        if (pendingReq && p.req_id === pendingReq.reqId) {
          pendingReq = null;
        }
        return;
      }

      if (msg.type === "affection.updated") {
        renderAffectionUI(p);
        return;
      }

      if (
        msg.type === "handbook.cognition_updated" ||
        msg.type === "handbook.recipe_unlocked" ||
        msg.type === "handbook.entry_added" ||
        msg.type === "handbook.letter_received" ||
        msg.type === "handbook.concept_updated" ||
        msg.type === "handbook.thread_updated"
      ) {
        if (msg.type === "handbook.recipe_unlocked" && p.title) {
          unifiedAdapter.setExpression("excited");
          if (unifiedAdapter.getForm() === "full") {
            fullEngine.setActionMode("book");
            fullEngine.playMotion("bounce");
          }
        }
        if (msg.type === "handbook.letter_received" || !document.getElementById("tabPaneHandbook").hidden) {
          void refreshHandbookUI();
        }
        return;
      }

      if (msg.type === "settings.updated") {
        if (bootstrapData) bootstrapData.settings = p;
        if (!isSettingsDirty && !(stage4Panels && stage4Panels.isDirty())) {
          populateSettingsForm(p);
          if (stage4Panels) {
            stage4Panels.hydrateFromBootstrap({
              settings: p,
              rhythm_spectrum: stage4Panels.rhythmSpectrum,
            });
          }
        }
        return;
      }

      if (msg.type === "era_skin.switched") {
        if (p.active_era) {
          activeEraTitle = p.active_era.short_title || p.active_era.name;
          speechSpeaker.textContent = activeEraTitle;
        }
        if (p.active_skin) {
          if (bootstrapData) bootstrapData.active_skin = p.active_skin;
          void applyActiveSkinToEngines(p.active_skin);
        }
        void refreshHandbookUI();
      }
    }

    function connectWebSocket() {
      if (isSmokeTest) return;
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
      try {
        ws = new WebSocket(withWsToken(wsUrl));
        ws.onopen = () => {
          wsConnected = true;
          if (wsReconnectTimer) {
            clearTimeout(wsReconnectTimer);
            wsReconnectTimer = null;
          }
          if (isDesktopHost) {
            sendWs("desktop.visibility", { hidden: Boolean(fullEngine.hibernated) });
          }
        };
        ws.onmessage = (e) => {
          try {
            handleServerMessage(JSON.parse(e.data));
          } catch (_err) {}
        };
        ws.onclose = () => {
          wsConnected = false;
          setBusyStopUI(false);
          if (!wsReconnectTimer && !isSmokeTest) {
            wsReconnectTimer = setTimeout(() => {
              wsReconnectTimer = null;
              connectWebSocket();
            }, 2600);
          }
        };
        ws.onerror = () => {
          wsConnected = false;
        };
      } catch (_e) {
        wsConnected = false;
      }
    }

    // Listen to Desktop Host Extra Commands (Tray menu, global shortcuts, outside click, foreground telemetry)
    window.addEventListener("sophie:host-extra-cmd", async (e) => {
      const msg = e.detail;
      if (!msg || !msg.cmd) return;

      if (msg.cmd === "open_companion_panel") {
        if (msg.panel === "chat") toggleChatBar(true);
        else if (msg.panel === "wizard") showWizardStep(1);
        else openDrawerTab(msg.panel);
      } else if (msg.cmd === "shortcut_trigger") {
        if (msg.action === "toggle_chat") toggleChatBar();
        else if (msg.action === "toggle_handbook") toggleDrawerTab("handbook");
        else if (msg.action === "emergency_mute") stopAllVoiceAndGeneration(true);
      } else if (msg.cmd === "outside_desktop_click") {
        if (document.activeElement && typeof document.activeElement.blur === "function") {
          document.activeElement.blur();
        }
      } else if (msg.cmd === "toggle_auto_launch") {
        const chk = document.getElementById("chkAutoLaunch");
        const nextVal = !(chk && chk.checked);
        if (chk) chk.checked = nextVal;
        await apiPost("/api/settings", { app: { auto_launch: nextVal } });
      } else if (msg.cmd === "core_daemon_status") {
        if (msg.message) {
          showSmartBubble(msg.message, 6500);
        }
      } else if (msg.cmd === "ptt_hotkey_state") {
        if (sttController) {
          if (!msg.pressed) {
            sttController.handleGlobalHotkeyState(false, msg.hotkey || "win32");
          } else if (!(stage4Panels && stage4Panels._recordingHotkey)) {
            sttController.handleGlobalHotkeyState(true, msg.hotkey || "win32");
          }
        }
      }
    });

    let lastReportedHibernated = Boolean(fullEngine.hibernated);
    if (isDesktopHost && window.sophieDesktop) {
      if (window.sophieDesktop.onStateUpdated) {
        window.sophieDesktop.onStateUpdated((st) => {
          if (!st) return;
          const nextHib = Boolean(st.hibernated);
          if (nextHib !== lastReportedHibernated) {
            lastReportedHibernated = nextHib;
            if (nextHib) {
              stopAllVoiceAndGeneration(true);
            }
            if (wsConnected) {
              sendWs("desktop.visibility", { hidden: nextHib });
            }
          }
        });
      }
      if (window.sophieDesktop.onForegroundTelemetry) {
        window.sophieDesktop.onForegroundTelemetry((sample) => {
          if (wsConnected && sample && !fullEngine.hibernated && !lastReportedHibernated) {
            sendWs("desktop.telemetry", sample);
          }
        });
      }
    }

    window.addEventListener("resize", () => {
      positionFloatingChatBar();
    });

    // =========================================================================
    // 10.5 Stage 4 Modules Mounting (Synchronous DOM Mount + PreUpdate Tick)
    // =========================================================================
    let ambientCfg = { enabled: true, nightDimStrength: 1.0 };

    function applyAmbientToEngines() {
      if (!window.SophieMotionSystem || typeof window.SophieMotionSystem.computeDayNightAmbient !== "function") {
        return;
      }
      const amb = window.SophieMotionSystem.computeDayNightAmbient(new Date(), {
        enabled: ambientCfg.enabled !== false,
        nightDimStrength: typeof ambientCfg.nightDimStrength === "number" ? ambientCfg.nightDimStrength : 1.0,
        breathPhaseSec: fullEngine.time || 0,
      });
      fullEngine.ambientTint = amb.tintRGB;
      fullEngine.propEmissiveGlow = amb.propEmissiveGlow;
      chibi.ambientTint = amb.tintRGB;
      const nightVal = amb.isNightBubbleTheme ? "1" : "0";
      if (document.body.dataset.nightTheme !== nightVal) {
        document.body.dataset.nightTheme = nightVal;
      }
    }

    if (window.SophieStage4Panels && typeof window.SophieStage4Panels.SophieStage4Panels === "function") {
      stage4Panels = new window.SophieStage4Panels.SophieStage4Panels({
        apiBase: "",
        fetchFn: (url, init) => apiFetch(url, init),
        onDirtyChange: (flag) => {
          if (flag) setSettingsDirty(true);
        },
        onAmbientConfigChange: (cfg) => {
          if (cfg && typeof cfg === "object") {
            ambientCfg = cfg;
            applyAmbientToEngines();
          }
        },
        onHotkeyRecordingChange: (recording) => {
          if (isDesktopHost && window.sophieDesktop && window.sophieDesktop.setKeyboardFocus) {
            if (recording) {
              window.sophieDesktop.setKeyboardFocus(true);
              if (typeof window.focus === "function") window.focus();
            } else {
              syncDesktopKeyboardFocus();
            }
          }
        },
      });
      if (stage4Panels.ambientConfig) {
        ambientCfg = Object.assign({}, stage4Panels.ambientConfig);
      }
      const hbPane = document.getElementById("tabPaneHandbook");
      const hbTabBtn = document.querySelector('.drawer-tab[data-tab="handbook"]');
      stage4Panels.mountHandbookPanels(hbPane, hbTabBtn);
      // Place Partner Letters / Open Threads / Concept Cards right below #hbFullReplyCard for top visibility
      const fullReplyCard = document.getElementById("hbFullReplyCard");
      if (hbPane && stage4Panels._handbookRoot && fullReplyCard && fullReplyCard.nextSibling) {
        hbPane.insertBefore(stage4Panels._handbookRoot, fullReplyCard.nextSibling);
      }
      stage4Panels.mountSettingsPanels(document.getElementById("tabPaneSettings"));
    }

    if (window.SophieSTTAudio && typeof window.SophieSTTAudio.SophieSTTController === "function") {
      sttController = new window.SophieSTTAudio.SophieSTTController({
        wsUrl: buildAudioWsUrl(),
        onFinalTranscript: () => {
          fullEngine.wakeFramePacing(3.0);
        },
        onInterrupt: (msg) => {
          if (!msg || !msg.action) return;
          if (msg.action === "duck") {
            ensureTtsDuckGain();
            setTtsDuckGainSmooth(typeof msg.gain === "number" ? msg.gain : 0.22, 0.06);
          } else if (msg.action === "unduck") {
            setTtsDuckGainSmooth(1.0, 0.12);
          } else if (msg.action === "abort" || msg.action === "hard_stop") {
            stopAllVoiceAndGeneration(false);
          }
        },
      });
      const chatInputRowEl = document.querySelector("#floatingChatBar .chat-input-main");
      sttController.mountUI({
        chatInputRowEl,
        stageWrapEl: document.getElementById("stageWrap"),
      });
      if (chatInputRowEl && sttController._micBtnEl && chatInputBox && chatInputBox.parentNode === chatInputRowEl) {
        chatInputRowEl.insertBefore(sttController._micBtnEl, chatInputBox);
      }
    }

    if (window.SophieMotionSystem) {
      motionPlayer = new window.SophieMotionSystem.MotionTrackPlayer();
      microTheater = new window.SophieMotionSystem.IdleMicroTheater(motionPlayer);

      fullEngine.onPreUpdateTick = (dt) => {
        applyAmbientToEngines();
        const speakingNow = audioPlaying || fullEngine.smoothedMouthOpen > 0.03;
        const busyState = {
          isSpeaking: speakingNow,
          isGenerating: assistantBusy,
          isDragging: Boolean(chibi.isDragging),
          hibernated: Boolean(fullEngine.hibernated),
          companion_game: gameCompanionMode === "companion_game",
        };
        microTheater.update(dt, busyState);
        motionPlayer.update(dt, {
          fullEngine,
          chibi,
          currentForm: unifiedAdapter.getForm(),
          isSpeaking: speakingNow,
        });
      };

      const reportCursorToTheater = (localX, localY) => {
        if (!microTheater || isSmokeTest) return;
        let faceX = 280;
        let faceY = 240;
        if (unifiedAdapter.getForm() === "chibi") {
          const [cx, cy] = chibi.chibiLocalToScreen(512, 340);
          faceX = cx;
          faceY = cy;
        } else {
          const dpr = fullEngine.canvas.width / Math.max(1, fullEngine.canvas.clientWidth);
          const [fx, fy] = fullEngine.worldToScreen(864, 385);
          faceX = fx / dpr;
          faceY = fy / dpr;
        }
        const triggered = microTheater.reportCursor(localX, localY, faceX, faceY, performance.now() * 0.001, {
          isSpeaking: audioPlaying || fullEngine.smoothedMouthOpen > 0.03,
          isGenerating: assistantBusy,
          isDragging: Boolean(chibi.isDragging),
          hibernated: Boolean(fullEngine.hibernated),
          companion_game: gameCompanionMode === "companion_game",
        });
        if (triggered) {
          fullEngine.wakeFramePacing(4.5);
        }
      };

      window.addEventListener("pointermove", (ev) => {
        reportCursorToTheater(ev.clientX, ev.clientY);
      });
      if (isDesktopHost && window.sophieDesktop && window.sophieDesktop.onCursorUpdate) {
        window.sophieDesktop.onCursorUpdate((cur) => {
          if (cur && typeof cur.localX === "number" && typeof cur.localY === "number") {
            reportCursorToTheater(cur.localX, cur.localY);
          }
        });
      }

      document.getElementById("s4MotionTrackGroup")?.addEventListener("click", (ev) => {
        const btn = ev.target.closest("[data-s4-motion]");
        if (!btn) return;
        const mid = btn.getAttribute("data-s4-motion");
        if (mid && motionPlayer.play(mid, { isSpeaking: false })) {
          fullEngine.wakeFramePacing(6.5);
        }
      });
    }

    // =========================================================================
    // 11. Bootstrap Initialization
    // =========================================================================
    await loadLocalOfflineManifestFallback();

    if (!isSmokeTest) {
      try {
        if (isDesktopHost && window.sophieDesktop && window.sophieDesktop.getCoreEndpoint) {
          const ep = await window.sophieDesktop.getCoreEndpoint();
          if (ep && ep.httpBase) {
            httpBase = ep.httpBase;
            wsUrl = ep.wsUrl;
            if (ep.authToken) {
              coreAuthToken = String(ep.authToken).trim();
            }
            if (sttController && sttController.ws) {
              sttController.ws.url = buildAudioWsUrl();
            }
          }
        }
        const resp = await apiFetch(`/api/bootstrap`);
        if (resp.ok) {
          bootstrapData = await resp.json();
          if (bootstrapData.ok) {
            if (stage4Panels) {
              stage4Panels.hydrateFromBootstrap(bootstrapData);
            }
            populateSettingsForm(bootstrapData.settings);
            if (bootstrapData.active_skin) {
              await applyActiveSkinToEngines(bootstrapData.active_skin);
            }
            if (bootstrapData.embedding_status) renderEmbeddingStatusUI(bootstrapData.embedding_status);
            if (bootstrapData.game_companion) syncGameCompanionUI(bootstrapData.game_companion);
            renderWardrobeAndPlugins(bootstrapData);
            renderHandbookData({
              cognitions: bootstrapData.handbook.cognitions,
              concept_cards: bootstrapData.handbook.concept_cards,
              open_threads: bootstrapData.handbook.open_threads,
              partner_letters: bootstrapData.handbook.partner_letters,
              rhythm_spectrum: bootstrapData.rhythm_spectrum,
              recipes: bootstrapData.handbook.recipes,
              entries: bootstrapData.handbook.entries,
              affection: bootstrapData.affection,
              embedding_status: bootstrapData.embedding_status,
            });
            if (!bootstrapData.settings.app.first_run_completed) {
              showWizardStep(1);
            }
          }
        }
      } catch (_e) {
        // Standalone static preview without Python server running: offline pre-baked Japanese voices & Wardrobe dual-skin switching remain 100% usable!
        let savedSkinId = "sophie_a17";
        try {
          savedSkinId = localStorage.getItem("sophie_offline_skin_id") || "sophie_a17";
        } catch (_err) {}
        const offlineActiveSkin =
          OFFLINE_FALLBACK_SKINS.find((s) => s.skin_id === savedSkinId) || OFFLINE_FALLBACK_SKINS[0];
        bootstrapData = {
          active_era: { era_id: "a17_novice", name: "初代新手炼金期", short_title: "苏菲 · 初代新手期", age_desc: "16 岁", source_work: "苏菲的炼金工房", affection_multiplier: 1.0 },
          eras: [{ era_id: "a17_novice", name: "初代新手炼金期", short_title: "苏菲 · 初代新手期", age_desc: "16 岁", source_work: "苏菲的炼金工房", affection_multiplier: 1.0 }],
          active_skin: offlineActiveSkin,
          skins: OFFLINE_FALLBACK_SKINS,
          plugins: [],
        };
        await applyActiveSkinToEngines(offlineActiveSkin);
        renderWardrobeAndPlugins(bootstrapData);
      }
      connectWebSocket();
      if (sttController) {
        sttController.connect();
      }
    }
  });
})();
