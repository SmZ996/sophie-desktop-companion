(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.SophieStage4Panels = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
  "use strict";

  const AMBIENT_STORAGE_KEY = "sophie.stage4.ambient";
  const MASK_INDICATOR = "••••";

  const DAYS_IN_MONTH = {
    1: 31,
    2: 29,
    3: 31,
    4: 30,
    5: 31,
    6: 30,
    7: 31,
    8: 31,
    9: 30,
    10: 31,
    11: 30,
    12: 31,
  };

  // ===========================================================================
  // 1. Pure Helpers (XSS-safe HTML, Validators, Formatters, Settings Patch)
  // ===========================================================================

  function escapeHtml(value) {
    const str = value === null || value === undefined ? "" : String(value);
    return str
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isMaskedSecretValue(value) {
    if (typeof value !== "string") {
      return false;
    }
    return value.includes(MASK_INDICATOR) || value.includes("••");
  }

  function validateBirthdayMmdd(raw) {
    const trimmed = typeof raw === "string" ? raw.trim() : "";
    if (!trimmed) {
      return { valid: true, normalized: "", error: "" };
    }
    const m = /^(\d{1,2})\s*[-/.]\s*(\d{1,2})$/.exec(trimmed);
    if (!m) {
      return {
        valid: false,
        normalized: "",
        error: "请输入 MM-DD 格式的生日（例如 05-20），或留空",
      };
    }
    const month = parseInt(m[1], 10);
    const day = parseInt(m[2], 10);
    if (month < 1 || month > 12) {
      return { valid: false, normalized: "", error: "月份必须在 01 到 12 之间" };
    }
    const maxDay = DAYS_IN_MONTH[month] || 31;
    if (day < 1 || day > maxDay) {
      return {
        valid: false,
        normalized: "",
        error: `${String(month).padStart(2, "0")} 月的日期必须在 01 到 ${maxDay} 之间`,
      };
    }
    const normalized = `${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
    return { valid: true, normalized, error: "" };
  }

  function formatPttHotkeyFromEvent(event) {
    if (!event || typeof event !== "object") {
      return "";
    }
    if (typeof event.button === "number") {
      if (event.button === 3) return "Mouse4";
      if (event.button === 4) return "Mouse5";
      return "";
    }

    const rawKey = typeof event.key === "string" ? event.key : "";
    const rawCode = typeof event.code === "string" ? event.code : "";
    const lowKey = rawKey.toLowerCase();
    if (
      !rawKey ||
      lowKey === "escape" ||
      lowKey === "control" ||
      lowKey === "alt" ||
      lowKey === "shift" ||
      lowKey === "meta"
    ) {
      return "";
    }

    const parts = [];
    if (event.ctrlKey) parts.push("Ctrl");
    if (event.altKey) parts.push("Alt");
    if (event.shiftKey) parts.push("Shift");
    if (event.metaKey) parts.push("Meta");

    let keyLabel = "";
    if (/^Key([A-Z])$/.test(rawCode)) {
      keyLabel = rawCode.slice(3);
    } else if (/^Digit([0-9])$/.test(rawCode)) {
      keyLabel = rawCode.slice(5);
    } else if (rawCode === "Space" || rawKey === " ") {
      keyLabel = "Space";
    } else if (/^F\d{1,2}$/i.test(rawKey)) {
      keyLabel = rawKey.toUpperCase();
    } else if (rawKey.length === 1) {
      keyLabel = rawKey.toUpperCase();
    } else {
      keyLabel = rawKey;
    }

    parts.push(keyLabel);
    return parts.join("+");
  }

  function formatRemainingDays(expiresTs, nowTs) {
    const now = typeof nowTs === "number" ? nowTs : Date.now() / 1000;
    const exp = Number(expiresTs) || 0;
    if (exp <= 0) {
      return "长期惦记";
    }
    const diffSec = exp - now;
    if (diffSec <= 0) {
      return "即将淡忘";
    }
    const days = Math.ceil(diffSec / 86400);
    if (days <= 1) {
      const hours = Math.max(1, Math.ceil(diffSec / 3600));
      return `剩余 ${hours} 小时`;
    }
    return `剩余 ${days} 天`;
  }

  function formatRelativeTime(ts, nowTs) {
    const now = typeof nowTs === "number" ? nowTs : Date.now() / 1000;
    const t = Number(ts) || 0;
    if (t <= 0) return "";
    const diff = Math.max(0, now - t);
    if (diff < 60) return "刚刚";
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    return `${Math.floor(diff / 86400)} 天前`;
  }

  function mapDomainBucketLabel(bucket) {
    const map = {
      deep_work: "深度专注",
      casual_browse: "休闲浏览",
      gaming: "娱乐游戏",
      entertainment: "娱乐游戏",
      creative: "创作绘图",
      communication: "交流聊天",
    };
    return map[bucket] || (bucket ? String(bucket) : "常规场景");
  }

  function countUnreadLetters(letters) {
    if (!Array.isArray(letters)) return 0;
    let count = 0;
    for (let i = 0; i < letters.length; i++) {
      if (letters[i] && letters[i].is_read === false) {
        count += 1;
      }
    }
    return count;
  }

  function buildStage4SettingsPatch(state) {
    const s = state || {};
    const stt = s.stt || {};
    const bailian = stt.bailian || {};
    const soniox = stt.soniox || {};
    const localOffline = stt.local_offline || {};
    const sw = s.season_weather || {};

    const bailianPatch = {
      model: String(bailian.model || "qwen-audio-3.1-asr-flash-streaming").trim(),
      region: String(bailian.region || "auto").trim() || "auto",
    };
    if (bailian.clear_api_key) {
      bailianPatch.clear_api_key = true;
    } else if (typeof bailian.api_key_input === "string") {
      const candidate = bailian.api_key_input.trim();
      if (candidate && !isMaskedSecretValue(candidate)) {
        bailianPatch.api_key = candidate;
      }
    }

    const sonioxPatch = {
      model: String(soniox.model || "stt-rt-v6").trim(),
    };
    if (soniox.clear_api_key) {
      sonioxPatch.clear_api_key = true;
    } else if (typeof soniox.api_key_input === "string") {
      const candidate = soniox.api_key_input.trim();
      if (candidate && !isMaskedSecretValue(candidate)) {
        sonioxPatch.api_key = candidate;
      }
    }

    const bdayCheck = validateBirthdayMmdd(sw.birthday_mmdd || "");
    const birthdayNormalized = bdayCheck.valid ? bdayCheck.normalized : "";

    return {
      stt: {
        enabled: Boolean(stt.enabled),
        mode: stt.mode === "auto" ? "auto" : "ptt",
        provider:
          stt.provider === "soniox" || stt.provider === "local_offline"
            ? stt.provider
            : "bailian",
        ptt_hotkey: String(stt.ptt_hotkey || "Mouse4").trim() || "Mouse4",
        pause_in_companion_game: Boolean(stt.pause_in_companion_game),
        hotwords_enabled: Boolean(stt.hotwords_enabled),
        proxy_url: String(stt.proxy_url || "").trim(),
        bailian: bailianPatch,
        soniox: sonioxPatch,
        local_offline: {
          base_url: String(localOffline.base_url || "http://127.0.0.1:9890").trim(),
          endpoint: String(localOffline.endpoint || "/api/v1/asr").trim(),
          model: String(localOffline.model || "sensevoice-small").trim(),
        },
      },
      season_weather: {
        enabled: Boolean(sw.enabled),
        birthday_mmdd: birthdayNormalized,
        weather_enabled: Boolean(sw.weather_enabled),
        city: String(sw.city || "").trim(),
      },
    };
  }

  // ===========================================================================
  // 2. Pure HTML Renderers (100% XSS-escaped)
  // ===========================================================================

  function renderPartnerLettersHtml(letters, openIdSet, nowTs) {
    const list = Array.isArray(letters) ? letters : [];
    const unread = countUnreadLetters(list);
    const itemsHtml =
      list.length === 0
        ? `<p class="s4-empty-hint">暂时还没有收到来自基尔亨·贝尔工坊伙伴的新信件。</p>`
        : `<div class="s4-list">${list
            .map((item) => {
              const hid = Number(item.history_id);
              const isUnread = item.is_read === false;
              const isOpen = openIdSet && openIdSet.has(hid);
              const cls = `s4-letter-item${isUnread ? " is-unread" : ""}${isOpen ? " is-open" : ""}`;
              return `
                <article class="${cls}" data-history-id="${escapeHtml(hid)}">
                  <button type="button" class="s4-letter-head" data-action="toggle-letter" data-history-id="${escapeHtml(hid)}">
                    <span class="s4-letter-meta">
                      <span class="s4-wax-sender">${escapeHtml(item.sender || "工坊伙伴")}</span>
                      <span class="s4-letter-title">${escapeHtml(item.title || "无题来信")}</span>
                      ${isUnread ? `<span class="s4-badge-unread">未读</span>` : ""}
                    </span>
                    <span class="s4-letter-time">${escapeHtml(formatRelativeTime(item.triggered_ts, nowTs))}</span>
                  </button>
                  <div class="s4-letter-body">${escapeHtml(item.letter_excerpt || "")}</div>
                </article>`;
            })
            .join("")}</div>`;

    return `
      <div class="s4-parchment-header">
        <h3 class="s4-parchment-title">💌 工坊伙伴信箱</h3>
        <div class="s4-parchment-badges">
          <span class="s4-badge-count">共 ${list.length} 封</span>
          ${unread > 0 ? `<span class="s4-badge-unread">${unread} 封未读</span>` : ""}
        </div>
      </div>
      ${itemsHtml}`;
  }

  function renderOpenThreadsHtml(threads, nowTs) {
    const list = Array.isArray(threads) ? threads.filter((t) => t && t.status !== "resolved") : [];
    const itemsHtml =
      list.length === 0
        ? `<p class="s4-empty-hint">苏菲目前没有记挂着尚未办妥的事，一切都很安心！</p>`
        : `<div class="s4-list">${list
            .map((t) => {
              const rel = t.related_process_key
                ? `<span class="s4-chip">${escapeHtml(t.related_process_key)}</span>`
                : "";
              const rem = formatRemainingDays(t.expires_ts, nowTs);
              return `
                <div class="s4-thread-item" data-thread-id="${escapeHtml(t.id)}">
                  <div class="s4-thread-main">
                    <p class="s4-thread-summary">${escapeHtml(t.summary || "")}</p>
                    <div class="s4-thread-meta">
                      ${rel}
                      <span>⏳ ${escapeHtml(rem)}</span>
                    </div>
                  </div>
                  <button type="button" class="s4-btn-parchment" data-action="resolve-thread" data-thread-id="${escapeHtml(t.id)}">✓ 已办妥/不再追问</button>
                </div>`;
            })
            .join("")}</div>`;

    return `
      <div class="s4-parchment-header">
        <h3 class="s4-parchment-title">🧶 苏菲惦记的未完待续</h3>
        <span class="s4-badge-count">${list.length} 件挂念</span>
      </div>
      ${itemsHtml}`;
  }

  function renderConceptCardsHtml(cards, editingId) {
    const list = Array.isArray(cards) ? cards : [];
    const itemsHtml =
      list.length === 0
        ? `<p class="s4-empty-hint">还没有沉淀出异界通用见闻卡，多陪苏菲看看不同的画面就会慢慢积累啦。</p>`
        : `<div class="s4-list">${list
            .map((c) => {
              const cid = Number(c.id);
              const sources = Array.isArray(c.source_apps)
                ? c.source_apps.map((s) => `<span class="s4-chip">${escapeHtml(s)}</span>`).join("")
                : "";
              if (editingId === cid) {
                return `
                  <div class="s4-concept-item" data-card-id="${escapeHtml(cid)}">
                    <div class="s4-concept-edit-form">
                      <input type="text" class="s4-parchment-input" data-edit-field="title" value="${escapeHtml(c.title || "")}" placeholder="通用见闻标题" />
                      <input type="text" class="s4-parchment-input" data-edit-field="phenomenon_pattern" value="${escapeHtml(c.phenomenon_pattern || "")}" placeholder="客观画面特征" />
                      <input type="text" class="s4-parchment-input" data-edit-field="sophie_analogy" value="${escapeHtml(c.sophie_analogy || "")}" placeholder="苏菲炼金类比" />
                      <div class="s4-concept-actions">
                        <button type="button" class="s4-btn-parchment" data-action="save-card" data-card-id="${escapeHtml(cid)}">💾 保存</button>
                        <button type="button" class="s4-btn-parchment" data-action="cancel-edit-card">取消</button>
                      </div>
                    </div>
                  </div>`;
              }
              return `
                <div class="s4-concept-item" data-card-id="${escapeHtml(cid)}">
                  <div class="s4-concept-top">
                    <h4 class="s4-concept-title">${escapeHtml(c.title || "")}</h4>
                    <div class="s4-concept-actions">
                      <button type="button" class="s4-btn-parchment" data-action="edit-card" data-card-id="${escapeHtml(cid)}">✎ 编辑</button>
                      <button type="button" class="s4-btn-parchment is-danger" data-action="delete-card" data-card-id="${escapeHtml(cid)}">🗑 删除</button>
                    </div>
                  </div>
                  <p class="s4-concept-field"><span class="s4-concept-label">画面特征：</span>${escapeHtml(c.phenomenon_pattern || "")}</p>
                  <p class="s4-concept-field"><span class="s4-concept-label">苏菲类比：</span>${escapeHtml(c.sophie_analogy || "")}</p>
                  ${sources ? `<div class="s4-thread-meta" style="margin-top:6px;">来源：${sources}</div>` : ""}
                </div>`;
            })
            .join("")}</div>`;

    return `
      <div class="s4-parchment-header">
        <h3 class="s4-parchment-title">🧩 异界通用见闻卡</h3>
        <span class="s4-badge-count">${list.length} 张见闻</span>
      </div>
      ${itemsHtml}
      <div class="s4-reveal-bar">
        <span class="s4-concept-label">🔓 亲口告诉苏菲某个陌生器物的真名</span>
        <div class="s4-reveal-row">
          <input type="text" class="s4-parchment-input" data-reveal-field="process_key" placeholder="进程名（如 escapefromtarkov）" />
          <input type="text" class="s4-parchment-input" data-reveal-field="player_taught_alias" placeholder="教她的称呼（如 逃离塔科夫）" />
          <button type="button" class="s4-btn-parchment" data-action="reveal-app">告诉苏菲</button>
        </div>
      </div>`;
  }

  function renderRhythmSpectrumHtml(spectrum) {
    const profiles =
      spectrum && Array.isArray(spectrum.app_profiles) ? spectrum.app_profiles : [];
    if (profiles.length === 0) {
      return `<p class="s4-hint">暂未积累应用作息数据，正常使用电脑时苏菲会自动学习节奏。</p>`;
    }
    return `<div class="s4-rhythm-list">${profiles
      .map((p) => {
        const densityPct = Math.max(0, Math.min(100, Math.round((Number(p.ewma_activity_density) || 0) * 100)));
        const receptPct = Math.max(0, Math.min(100, Math.round((Number(p.receptivity_ewma) || 0) * 100)));
        return `
          <div class="s4-rhythm-item" data-process-key="${escapeHtml(p.process_key || "")}">
            <div class="s4-rhythm-info">
              <div class="s4-field-row">
                <strong>${escapeHtml(p.process_key || "")}</strong>
                <span class="s4-hint">${escapeHtml(mapDomainBucketLabel(p.domain_bucket))} · 欢迎度 ${receptPct}%</span>
              </div>
              <div class="s4-rhythm-bar-track" title="活跃密度 ${densityPct}%">
                <div class="s4-rhythm-bar-fill" style="width:${densityPct}%"></div>
              </div>
            </div>
            <button type="button" class="s4-btn-dark" data-action="reset-rhythm-one" data-process-key="${escapeHtml(p.process_key || "")}">重置</button>
          </div>`;
      })
      .join("")}</div>`;
  }

  // ===========================================================================
  // 3. Main Controller (`SophieStage4Panels`)
  // ===========================================================================

  class SophieStage4Panels {
    constructor(options) {
      const opts = options || {};
      this.apiBase = typeof opts.apiBase === "string" ? opts.apiBase.replace(/\/+$/, "") : "";
      this.fetchFn =
        typeof opts.fetchFn === "function"
          ? opts.fetchFn
          : typeof globalThis !== "undefined" && typeof globalThis.fetch === "function"
            ? globalThis.fetch.bind(globalThis)
            : null;
      this.storage =
        opts.storage ||
        (typeof globalThis !== "undefined" && globalThis.localStorage
          ? globalThis.localStorage
          : null);
      this.doc = opts.documentTarget || (typeof document !== "undefined" ? document : null);
      this.win = opts.windowTarget || (typeof window !== "undefined" ? window : null);

      this.onDirtyChange = typeof opts.onDirtyChange === "function" ? opts.onDirtyChange : null;
      this.onAmbientConfigChange =
        typeof opts.onAmbientConfigChange === "function" ? opts.onAmbientConfigChange : null;
      this.onHotkeyRecordingChange =
        typeof opts.onHotkeyRecordingChange === "function" ? opts.onHotkeyRecordingChange : null;

      this._dirty = false;
      this._openLetterIds = new Set();
      this._editingCardId = null;
      this._recordingHotkey = false;
      this._cancelHotkeyRecording = null;

      this.handbook = {
        partner_letters: [],
        concept_cards: [],
        open_threads: [],
      };
      this.rhythmSpectrum = {
        active_window: null,
        app_profiles: [],
      };
      this.formState = this._defaultFormState();
      this.ambientConfig = this._loadAmbientConfig();

      this._handbookRoot = null;
      this._handbookTabBtnEl = null;
      this._unreadDotEl = null;
      this._settingsRoot = null;
    }

    _defaultFormState() {
      return {
        stt: {
          enabled: false,
          mode: "ptt",
          provider: "bailian",
          ptt_hotkey: "Mouse4",
          pause_in_companion_game: true,
          hotwords_enabled: true,
          proxy_url: "",
          bailian: {
            model: "qwen-audio-3.1-asr-flash-streaming",
            region: "auto",
            has_api_key: false,
            api_key_masked: "",
            api_key_input: "",
            clear_api_key: false,
          },
          soniox: {
            model: "stt-rt-v6",
            has_api_key: false,
            api_key_masked: "",
            api_key_input: "",
            clear_api_key: false,
          },
          local_offline: {
            base_url: "http://127.0.0.1:9890",
            endpoint: "/api/v1/asr",
            model: "sensevoice-small",
          },
        },
        season_weather: {
          enabled: true,
          birthday_mmdd: "",
          weather_enabled: false,
          city: "",
        },
      };
    }

    _loadAmbientConfig() {
      const fallback = { enabled: true, nightDimStrength: 1.0 };
      if (!this.storage || typeof this.storage.getItem !== "function") {
        return fallback;
      }
      try {
        const raw = this.storage.getItem(AMBIENT_STORAGE_KEY);
        if (!raw) return fallback;
        const parsed = JSON.parse(raw);
        return {
          enabled: typeof parsed.enabled === "boolean" ? parsed.enabled : true,
          nightDimStrength:
            typeof parsed.nightDimStrength === "number"
              ? Math.max(0.5, Math.min(1.5, parsed.nightDimStrength))
              : 1.0,
        };
      } catch (_err) {
        return fallback;
      }
    }

    _saveAmbientConfig() {
      if (this.storage && typeof this.storage.setItem === "function") {
        try {
          this.storage.setItem(AMBIENT_STORAGE_KEY, JSON.stringify(this.ambientConfig));
        } catch (_err) {}
      }
      if (this.onAmbientConfigChange) {
        this.onAmbientConfigChange(Object.assign({}, this.ambientConfig));
      }
    }

    isDirty() {
      return this._dirty;
    }

    setDirty(flag) {
      const next = Boolean(flag);
      if (this._dirty !== next) {
        this._dirty = next;
        if (this.onDirtyChange) {
          this.onDirtyChange(this._dirty);
        }
      }
    }

    markClean() {
      this.setDirty(false);
    }

    async _postJson(path, body) {
      if (!this.fetchFn) {
        throw new Error("fetchFn is not available");
      }
      const res = await this.fetchFn(`${this.apiBase}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      if (!res || (typeof res.ok === "boolean" && !res.ok)) {
        throw new Error(`HTTP error on ${path}`);
      }
      return typeof res.json === "function" ? await res.json() : {};
    }

    hydrateFromBootstrap(bootPayload) {
      const boot = bootPayload || {};
      const stt = (boot.settings && boot.settings.stt) || {};
      const bailian = stt.bailian || {};
      const soniox = stt.soniox || {};
      const localOff = stt.local_offline || {};
      const sw = (boot.settings && boot.settings.season_weather) || {};

      this.formState = {
        stt: {
          enabled: Boolean(stt.enabled),
          mode: stt.mode === "auto" ? "auto" : "ptt",
          provider:
            stt.provider === "soniox" || stt.provider === "local_offline"
              ? stt.provider
              : "bailian",
          ptt_hotkey: String(stt.ptt_hotkey || "Mouse4"),
          pause_in_companion_game:
            typeof stt.pause_in_companion_game === "boolean" ? stt.pause_in_companion_game : true,
          hotwords_enabled:
            typeof stt.hotwords_enabled === "boolean" ? stt.hotwords_enabled : true,
          proxy_url: String(stt.proxy_url || ""),
          bailian: {
            model: String(bailian.model || "qwen-audio-3.1-asr-flash-streaming"),
            region: String(bailian.region || "auto"),
            has_api_key: Boolean(bailian.has_api_key),
            api_key_masked: String(bailian.api_key_masked || ""),
            api_key_input: "",
            clear_api_key: false,
          },
          soniox: {
            model: String(soniox.model || "stt-rt-v6"),
            has_api_key: Boolean(soniox.has_api_key),
            api_key_masked: String(soniox.api_key_masked || ""),
            api_key_input: "",
            clear_api_key: false,
          },
          local_offline: {
            base_url: String(localOff.base_url || "http://127.0.0.1:9890"),
            endpoint: String(localOff.endpoint || "/api/v1/asr"),
            model: String(localOff.model || "sensevoice-small"),
          },
        },
        season_weather: {
          enabled: typeof sw.enabled === "boolean" ? sw.enabled : true,
          birthday_mmdd: String(sw.birthday_mmdd || ""),
          weather_enabled: Boolean(sw.weather_enabled),
          city: String(sw.city || ""),
        },
      };

      if (boot.rhythm_spectrum) {
        this.rhythmSpectrum = boot.rhythm_spectrum;
      }
      if (boot.handbook) {
        this.updateHandbookData(boot.handbook);
      }

      this._dirty = false;
      this._renderSettingsDOM();
    }

    updateHandbookData(handbookPayload) {
      const hb = handbookPayload || {};
      if (Array.isArray(hb.partner_letters)) {
        this.handbook.partner_letters = hb.partner_letters.slice();
      }
      if (Array.isArray(hb.concept_cards)) {
        this.handbook.concept_cards = hb.concept_cards.slice();
      }
      if (Array.isArray(hb.open_threads)) {
        this.handbook.open_threads = hb.open_threads.slice();
      }
      this._renderHandbookDOM();
      this._syncUnreadBadge();
    }

    buildSettingsPatch() {
      this._saveAmbientConfig();
      return buildStage4SettingsPatch(this.formState);
    }

    // =========================================================================
    // REST Actions (Testable without DOM)
    // =========================================================================

    async openLetter(historyId) {
      const hid = Number(historyId);
      if (this._openLetterIds.has(hid)) {
        this._openLetterIds.delete(hid);
        this._renderHandbookDOM();
        return { opened: false, markedRead: false };
      }
      this._openLetterIds.add(hid);
      const target = this.handbook.partner_letters.find((l) => Number(l.history_id) === hid);
      let markedRead = false;
      if (target && target.is_read === false) {
        await this._postJson("/api/handbook/letter/read", { history_id: hid });
        target.is_read = true;
        markedRead = true;
      }
      this._renderHandbookDOM();
      this._syncUnreadBadge();
      return { opened: true, markedRead };
    }

    async resolveOpenThread(threadId) {
      const id = Number(threadId);
      await this._postJson("/api/handbook/open-thread/resolve", { id });
      this.handbook.open_threads = this.handbook.open_threads.filter((t) => Number(t.id) !== id);
      this._renderHandbookDOM();
      return true;
    }

    async updateConceptCard(cardId, fields) {
      const id = Number(cardId);
      const payload = {
        action: "update",
        id,
        title: String((fields && fields.title) || "").trim(),
        phenomenon_pattern: String((fields && fields.phenomenon_pattern) || "").trim(),
        sophie_analogy: String((fields && fields.sophie_analogy) || "").trim(),
      };
      const res = await this._postJson("/api/handbook/concept-card", payload);
      const target = this.handbook.concept_cards.find((c) => Number(c.id) === id);
      if (target) {
        target.title = payload.title;
        target.phenomenon_pattern = payload.phenomenon_pattern;
        target.sophie_analogy = payload.sophie_analogy;
      }
      this._editingCardId = null;
      this._renderHandbookDOM();
      return res;
    }

    async deleteConceptCard(cardId) {
      const id = Number(cardId);
      const res = await this._postJson("/api/handbook/concept-card", {
        action: "delete",
        id,
      });
      this.handbook.concept_cards = this.handbook.concept_cards.filter((c) => Number(c.id) !== id);
      this._renderHandbookDOM();
      return res;
    }

    async revealAppTrueName(processKey, playerTaughtAlias) {
      const pkey = String(processKey || "").trim();
      const alias = String(playerTaughtAlias || "").trim();
      if (!pkey) {
        return { ok: false };
      }
      return await this._postJson("/api/handbook/concept-card", {
        action: "reveal_app",
        process_key: pkey,
        player_taught_alias: alias,
      });
    }

    async resetRhythm(processKey) {
      const body = processKey ? { process_key: String(processKey).trim() } : {};
      const res = await this._postJson("/api/rhythm/reset", body);
      if (res && res.rhythm_spectrum) {
        this.rhythmSpectrum = res.rhythm_spectrum;
      } else if (!processKey) {
        this.rhythmSpectrum = { active_window: null, app_profiles: [] };
      } else {
        this.rhythmSpectrum.app_profiles = (this.rhythmSpectrum.app_profiles || []).filter(
          (p) => p.process_key !== processKey
        );
      }
      this._renderSettingsDOM();
      return res;
    }

    // =========================================================================
    // DOM Mounting & Event Delegation
    // =========================================================================

    mountHandbookPanels(handbookPaneEl, handbookTabBtnEl) {
      if (!this.doc || !handbookPaneEl) return;
      this._handbookTabBtnEl = handbookTabBtnEl || null;
      if (this._handbookTabBtnEl && !this._unreadDotEl) {
        const badge = this.doc.createElement("span");
        badge.className = "s4-unread-dot-badge";
        badge.hidden = true;
        this._handbookTabBtnEl.appendChild(badge);
        this._unreadDotEl = badge;
      }

      if (!this._handbookRoot) {
        const root = this.doc.createElement("section");
        root.className = "s4-handbook-root";
        root.innerHTML = `
          <div class="s4-parchment-card" data-s4-slot="letters"></div>
          <div class="s4-parchment-card" data-s4-slot="threads"></div>
          <div class="s4-parchment-card" data-s4-slot="concepts"></div>`;
        root.addEventListener("click", (e) => this._onHandbookClick(e));
        handbookPaneEl.appendChild(root);
        this._handbookRoot = root;
      }
      this._renderHandbookDOM();
      this._syncUnreadBadge();
    }

    async _onHandbookClick(e) {
      const btn = e.target && e.target.closest ? e.target.closest("[data-action]") : null;
      if (!btn) return;
      const action = btn.getAttribute("data-action");
      try {
        if (action === "toggle-letter") {
          await this.openLetter(btn.getAttribute("data-history-id"));
        } else if (action === "resolve-thread") {
          await this.resolveOpenThread(btn.getAttribute("data-thread-id"));
        } else if (action === "edit-card") {
          this._editingCardId = Number(btn.getAttribute("data-card-id"));
          this._renderHandbookDOM();
        } else if (action === "cancel-edit-card") {
          this._editingCardId = null;
          this._renderHandbookDOM();
        } else if (action === "save-card") {
          const cid = Number(btn.getAttribute("data-card-id"));
          const item = btn.closest(".s4-concept-item");
          if (item) {
            const title = item.querySelector('[data-edit-field="title"]').value;
            const phenomenon_pattern = item.querySelector('[data-edit-field="phenomenon_pattern"]').value;
            const sophie_analogy = item.querySelector('[data-edit-field="sophie_analogy"]').value;
            await this.updateConceptCard(cid, { title, phenomenon_pattern, sophie_analogy });
          }
        } else if (action === "delete-card") {
          await this.deleteConceptCard(btn.getAttribute("data-card-id"));
        } else if (action === "reveal-app") {
          const bar = btn.closest(".s4-reveal-bar");
          if (bar) {
            const pk = bar.querySelector('[data-reveal-field="process_key"]').value;
            const alias = bar.querySelector('[data-reveal-field="player_taught_alias"]').value;
            await this.revealAppTrueName(pk, alias);
            bar.querySelector('[data-reveal-field="process_key"]').value = "";
            bar.querySelector('[data-reveal-field="player_taught_alias"]').value = "";
          }
        }
      } catch (_err) {}
    }

    _syncUnreadBadge() {
      const unread = countUnreadLetters(this.handbook.partner_letters);
      if (this._unreadDotEl) {
        this._unreadDotEl.textContent = unread > 0 ? String(unread) : "";
        this._unreadDotEl.hidden = unread <= 0;
      }
    }

    _renderHandbookDOM() {
      if (!this._handbookRoot) return;
      const lettersSlot = this._handbookRoot.querySelector('[data-s4-slot="letters"]');
      const threadsSlot = this._handbookRoot.querySelector('[data-s4-slot="threads"]');
      const conceptsSlot = this._handbookRoot.querySelector('[data-s4-slot="concepts"]');
      if (lettersSlot) {
        lettersSlot.innerHTML = renderPartnerLettersHtml(
          this.handbook.partner_letters,
          this._openLetterIds
        );
      }
      if (threadsSlot) {
        threadsSlot.innerHTML = renderOpenThreadsHtml(this.handbook.open_threads);
      }
      if (conceptsSlot) {
        conceptsSlot.innerHTML = renderConceptCardsHtml(
          this.handbook.concept_cards,
          this._editingCardId
        );
      }
    }

    _sttSummaryBadge() {
      const stt = this.formState.stt;
      if (!stt.enabled) return "已关闭";
      const providerMap = {
        bailian: "百炼",
        soniox: "Soniox",
        local_offline: "本地离线",
      };
      const prov = providerMap[stt.provider] || stt.provider;
      return stt.mode === "auto"
        ? `免提常驻 · ${prov}`
        : `按住 ${stt.ptt_hotkey} 说话 · ${prov}`;
    }

    _seasonSummaryBadge() {
      const sw = this.formState.season_weather;
      const parts = [];
      if (sw.birthday_mmdd) parts.push(`生日 ${sw.birthday_mmdd}`);
      if (sw.weather_enabled) parts.push(sw.city ? `天气 ${sw.city}` : "免定位天气");
      if (this.ambientConfig.enabled) parts.push("昼夜护眼开");
      return parts.length > 0 ? parts.join(" · ") : "默认";
    }

    mountSettingsPanels(settingsPaneEl) {
      if (!this.doc || !settingsPaneEl) return;
      if (!this._settingsRoot) {
        const root = this.doc.createElement("div");
        root.className = "s4-settings-root";
        const footer = settingsPaneEl.querySelector
          ? settingsPaneEl.querySelector(".settings-footer-save")
          : null;
        if (footer && footer.parentNode) {
          footer.parentNode.insertBefore(root, footer);
        } else {
          settingsPaneEl.appendChild(root);
        }
        this._settingsRoot = root;
        this._settingsRoot.addEventListener("input", (e) => this._onSettingsFieldMutated(e));
        this._settingsRoot.addEventListener("change", (e) => this._onSettingsFieldMutated(e));
        this._settingsRoot.addEventListener("click", (e) => this._onSettingsClick(e));
      }
      this._renderSettingsDOM();
    }

    _onSettingsFieldMutated(e) {
      const el = e.target;
      if (!el || !el.getAttribute) return;
      const field = el.getAttribute("data-s4-field");
      if (!field) return;

      const stt = this.formState.stt;
      const sw = this.formState.season_weather;

      if (field === "stt.enabled") stt.enabled = Boolean(el.checked);
      else if (field === "stt.mode") stt.mode = el.value === "auto" ? "auto" : "ptt";
      else if (field === "stt.pause_in_companion_game") stt.pause_in_companion_game = Boolean(el.checked);
      else if (field === "stt.hotwords_enabled") stt.hotwords_enabled = Boolean(el.checked);
      else if (field === "stt.provider") {
        stt.provider = el.value;
        this._renderSettingsDOM();
      } else if (field === "stt.proxy_url") stt.proxy_url = el.value;
      else if (field === "stt.bailian.model") stt.bailian.model = el.value;
      else if (field === "stt.bailian.region") stt.bailian.region = el.value;
      else if (field === "stt.bailian.api_key") {
        stt.bailian.api_key_input = el.value;
        stt.bailian.clear_api_key = false;
      } else if (field === "stt.soniox.model") stt.soniox.model = el.value;
      else if (field === "stt.soniox.api_key") {
        stt.soniox.api_key_input = el.value;
        stt.soniox.clear_api_key = false;
      } else if (field === "stt.local_offline.base_url") stt.local_offline.base_url = el.value;
      else if (field === "stt.local_offline.endpoint") stt.local_offline.endpoint = el.value;
      else if (field === "stt.local_offline.model") stt.local_offline.model = el.value;
      else if (field === "sw.enabled") sw.enabled = Boolean(el.checked);
      else if (field === "sw.birthday_mmdd") {
        sw.birthday_mmdd = el.value;
        const chk = validateBirthdayMmdd(el.value);
        const errEl = this._settingsRoot && this._settingsRoot.querySelector('[data-s4-bday-err]');
        if (errEl) errEl.textContent = chk.valid ? "" : chk.error;
      } else if (field === "sw.weather_enabled") sw.weather_enabled = Boolean(el.checked);
      else if (field === "sw.city") sw.city = el.value;
      else if (field === "ambient.enabled") {
        this.ambientConfig.enabled = Boolean(el.checked);
        this._saveAmbientConfig();
      } else if (field === "ambient.nightDimStrength") {
        this.ambientConfig.nightDimStrength = Math.max(0.5, Math.min(1.5, parseFloat(el.value) || 1.0));
        this._saveAmbientConfig();
      }

      this._syncSettingsBadges();
      this.setDirty(true);
    }

    async _onSettingsClick(e) {
      const btn = e.target && e.target.closest ? e.target.closest("[data-action]") : null;
      if (!btn) return;
      const action = btn.getAttribute("data-action");
      if (action === "record-hotkey") {
        this._startHotkeyRecording(btn);
      } else if (action === "reset-hotkey") {
        this.formState.stt.ptt_hotkey = "Mouse4";
        this.setDirty(true);
        this._renderSettingsDOM();
      } else if (action === "clear-bailian-key") {
        this.formState.stt.bailian.api_key_input = "";
        this.formState.stt.bailian.clear_api_key = true;
        this.formState.stt.bailian.has_api_key = false;
        this.formState.stt.bailian.api_key_masked = "";
        this.setDirty(true);
        this._renderSettingsDOM();
      } else if (action === "clear-soniox-key") {
        this.formState.stt.soniox.api_key_input = "";
        this.formState.stt.soniox.clear_api_key = true;
        this.formState.stt.soniox.has_api_key = false;
        this.formState.stt.soniox.api_key_masked = "";
        this.setDirty(true);
        this._renderSettingsDOM();
      } else if (action === "reset-rhythm-all") {
        await this.resetRhythm("");
      } else if (action === "reset-rhythm-one") {
        await this.resetRhythm(btn.getAttribute("data-process-key"));
      }
    }

    _startHotkeyRecording(btnEl) {
      if (!this.win) return;
      if (this._recordingHotkey) {
        if (typeof this._cancelHotkeyRecording === "function") {
          this._cancelHotkeyRecording();
        }
        return;
      }
      this._recordingHotkey = true;
      btnEl.classList.add("is-recording");
      btnEl.textContent = "请按下按键或鼠标侧键 (Esc/再点取消)...";
      if (this.onHotkeyRecordingChange) {
        this.onHotkeyRecordingChange(true);
      }

      const cleanup = () => {
        if (!this._recordingHotkey) return;
        this._recordingHotkey = false;
        this._cancelHotkeyRecording = null;
        this.win.removeEventListener("keydown", onKey, true);
        this.win.removeEventListener("mousedown", onMouse, true);
        this.win.removeEventListener("blur", onBlur, true);
        if (this.onHotkeyRecordingChange) {
          this.onHotkeyRecordingChange(false);
        }
        this._renderSettingsDOM();
      };
      this._cancelHotkeyRecording = cleanup;

      const onKey = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (ev.key === "Escape") {
          cleanup();
          return;
        }
        const formatted = formatPttHotkeyFromEvent(ev);
        if (formatted) {
          this.formState.stt.ptt_hotkey = formatted;
          this.setDirty(true);
          cleanup();
        }
      };

      const onMouse = (ev) => {
        const formatted = formatPttHotkeyFromEvent(ev);
        if (formatted) {
          ev.preventDefault();
          ev.stopPropagation();
          this.formState.stt.ptt_hotkey = formatted;
          this.setDirty(true);
          cleanup();
          return;
        }
        // Left/right click cancels recording cleanly so _recordingHotkey can never get stuck
        if (ev && (ev.button === 0 || ev.button === 2)) {
          cleanup();
        }
      };

      const onBlur = () => {
        cleanup();
      };

      this.win.addEventListener("keydown", onKey, true);
      this.win.addEventListener("mousedown", onMouse, true);
      this.win.addEventListener("blur", onBlur, true);
    }

    _syncSettingsBadges() {
      if (!this._settingsRoot) return;
      const sttBadge = this._settingsRoot.querySelector('[data-s4-badge="stt"]');
      if (sttBadge) sttBadge.textContent = this._sttSummaryBadge();
      const swBadge = this._settingsRoot.querySelector('[data-s4-badge="season"]');
      if (swBadge) swBadge.textContent = this._seasonSummaryBadge();
    }

    _renderSettingsDOM() {
      if (!this._settingsRoot) return;
      const openCards = new Set();
      if (typeof this._settingsRoot.querySelectorAll === "function") {
        const prevDetails = this._settingsRoot.querySelectorAll("details[data-s4-card]");
        for (let i = 0; i < prevDetails.length; i++) {
          const dEl = prevDetails[i];
          if (dEl && dEl.open) {
            const cardKey = dEl.getAttribute ? dEl.getAttribute("data-s4-card") : "";
            if (cardKey) openCards.add(cardKey);
          }
        }
      }
      const stt = this.formState.stt;
      const sw = this.formState.season_weather;
      const profilesCount = (this.rhythmSpectrum && this.rhythmSpectrum.app_profiles
        ? this.rhythmSpectrum.app_profiles.length
        : 0);

      const bailianPlaceholder = stt.bailian.has_api_key
        ? `已配置 (${stt.bailian.api_key_masked || "sk-••••"})，留空保持不变`
        : "输入百炼 DashScope API Key";
      const sonioxPlaceholder = stt.soniox.has_api_key
        ? `已配置 (${stt.soniox.api_key_masked || "••••"})，留空保持不变`
        : "输入 Soniox API Key";

      let providerSubform = "";
      if (stt.provider === "bailian") {
        providerSubform = `
          <div class="s4-subform">
            <div class="s4-field-col">
              <label class="s4-label">百炼接入节点</label>
              <select class="s4-select" data-s4-field="stt.bailian.region">
                <option value="auto" ${stt.bailian.region === "auto" ? "selected" : ""}>自动 (auto)</option>
                <option value="beijing" ${stt.bailian.region === "beijing" ? "selected" : ""}>北京 (beijing)</option>
                <option value="singapore" ${stt.bailian.region === "singapore" ? "selected" : ""}>新加坡 (singapore)</option>
              </select>
            </div>
            <div class="s4-field-col">
              <label class="s4-label">百炼 API Key</label>
              <div class="s4-key-row">
                <input type="password" class="s4-input" data-s4-field="stt.bailian.api_key" value="${escapeHtml(stt.bailian.api_key_input)}" placeholder="${escapeHtml(bailianPlaceholder)}" autocomplete="off" />
                <button type="button" class="s4-btn-dark" data-action="clear-bailian-key">清空密钥</button>
              </div>
            </div>
            <div class="s4-field-col">
              <label class="s4-label">网络代理（可选）</label>
              <input type="text" class="s4-input" data-s4-field="stt.proxy_url" value="${escapeHtml(stt.proxy_url)}" placeholder="例如 http://127.0.0.1:7897" />
            </div>
          </div>`;
      } else if (stt.provider === "soniox") {
        providerSubform = `
          <div class="s4-subform">
            <div class="s4-field-col">
              <label class="s4-label">Soniox API Key</label>
              <div class="s4-key-row">
                <input type="password" class="s4-input" data-s4-field="stt.soniox.api_key" value="${escapeHtml(stt.soniox.api_key_input)}" placeholder="${escapeHtml(sonioxPlaceholder)}" autocomplete="off" />
                <button type="button" class="s4-btn-dark" data-action="clear-soniox-key">清空密钥</button>
              </div>
            </div>
            <div class="s4-field-col">
              <label class="s4-label">网络代理（可选）</label>
              <input type="text" class="s4-input" data-s4-field="stt.proxy_url" value="${escapeHtml(stt.proxy_url)}" placeholder="例如 http://127.0.0.1:7897" />
            </div>
          </div>`;
      } else {
        providerSubform = `
          <div class="s4-subform">
            <div class="s4-field-col">
              <label class="s4-label">本地服务地址</label>
              <input type="text" class="s4-input" data-s4-field="stt.local_offline.base_url" value="${escapeHtml(stt.local_offline.base_url)}" />
            </div>
            <div class="s4-field-col">
              <label class="s4-label">识别接口路径</label>
              <input type="text" class="s4-input" data-s4-field="stt.local_offline.endpoint" value="${escapeHtml(stt.local_offline.endpoint)}" />
            </div>
            <div class="s4-field-col">
              <label class="s4-label">模型名称</label>
              <input type="text" class="s4-input" data-s4-field="stt.local_offline.model" value="${escapeHtml(stt.local_offline.model)}" />
            </div>
          </div>`;
      }

      this._settingsRoot.innerHTML = `
        <details class="settings-fold-card" data-s4-card="stt" ${openCards.has("stt") ? "open" : ""}>
          <summary class="settings-fold-summary">
            <span>🎤 实时语音听写与按键对讲（STT）</span>
            <span class="s4-summary-badge" data-s4-badge="stt">${escapeHtml(this._sttSummaryBadge())}</span>
          </summary>
          <div class="s4-fold-body">
            <label class="s4-field-row">
              <span class="s4-label">启用语音听写总开关</span>
              <input type="checkbox" data-s4-field="stt.enabled" ${stt.enabled ? "checked" : ""} />
            </label>
            <div class="s4-pill-group">
              <label class="s4-pill-option">
                <input type="radio" name="s4_stt_mode" value="ptt" data-s4-field="stt.mode" ${stt.mode === "ptt" ? "checked" : ""} />
                <span>🎙 按住说话 (PTT · 推荐防误触)</span>
              </label>
              <label class="s4-pill-option">
                <input type="radio" name="s4_stt_mode" value="auto" data-s4-field="stt.mode" ${stt.mode === "auto" ? "checked" : ""} />
                <span>🟢 免提自动对话 (防回声+秒打断)</span>
              </label>
            </div>
            <div class="s4-field-row">
              <span class="s4-label">PTT 按住热键：<strong>${escapeHtml(stt.ptt_hotkey)}</strong></span>
              <div class="s4-pill-group">
                <button type="button" class="s4-btn-dark" data-action="record-hotkey">点击录制按键</button>
                <button type="button" class="s4-btn-dark" data-action="reset-hotkey">恢复 Mouse4</button>
              </div>
            </div>
            <label class="s4-field-row">
              <span class="s4-label">游戏陪玩时自动暂停常驻听写</span>
              <input type="checkbox" data-s4-field="stt.pause_in_companion_game" ${stt.pause_in_companion_game ? "checked" : ""} />
            </label>
            <label class="s4-field-row">
              <span class="s4-label">《苏菲》专属炼金热词增强</span>
              <input type="checkbox" data-s4-field="stt.hotwords_enabled" ${stt.hotwords_enabled ? "checked" : ""} />
            </label>
            <div class="s4-field-col">
              <label class="s4-label">识别通道</label>
              <select class="s4-select" data-s4-field="stt.provider">
                <option value="bailian" ${stt.provider === "bailian" ? "selected" : ""}>阿里百炼（实时流式）</option>
                <option value="soniox" ${stt.provider === "soniox" ? "selected" : ""}>Soniox（多语实时）</option>
                <option value="local_offline" ${stt.provider === "local_offline" ? "selected" : ""}>本地离线 SenseVoice（免 Key）</option>
              </select>
            </div>
            ${providerSubform}
          </div>
        </details>

        <details class="settings-fold-card" data-s4-card="rhythm" ${openCards.has("rhythm") ? "open" : ""}>
          <summary class="settings-fold-summary">
            <span>🕰 场景默契作息光谱（自适应陪伴节奏）</span>
            <span class="s4-summary-badge">已学习 ${profilesCount} 个软件</span>
          </summary>
          <div class="s4-fold-body">
            ${renderRhythmSpectrumHtml(this.rhythmSpectrum)}
            <div class="s4-field-row">
              <span class="s4-hint">重置后苏菲会重新观察你使用各软件的专注节奏。</span>
              <button type="button" class="s4-btn-dark" data-action="reset-rhythm-all">🔄 一键重置全部作息习惯</button>
            </div>
          </div>
        </details>

        <details class="settings-fold-card" data-s4-card="season" ${openCards.has("season") ? "open" : ""}>
          <summary class="settings-fold-summary">
            <span>🌤 节气生日天气 & 昼夜护眼着色</span>
            <span class="s4-summary-badge" data-s4-badge="season">${escapeHtml(this._seasonSummaryBadge())}</span>
          </summary>
          <div class="s4-fold-body">
            <label class="s4-field-row">
              <span class="s4-label">启用节气与纪念日关怀</span>
              <input type="checkbox" data-s4-field="sw.enabled" ${sw.enabled ? "checked" : ""} />
            </label>
            <div class="s4-field-col">
              <label class="s4-label">搭档生日（MM-DD，可留空）</label>
              <input type="text" class="s4-input" data-s4-field="sw.birthday_mmdd" value="${escapeHtml(sw.birthday_mmdd)}" placeholder="例如 05-20" />
              <span class="s4-error-text" data-s4-bday-err></span>
            </div>
            <label class="s4-field-row">
              <span class="s4-label">免定位低频天气关怀</span>
              <input type="checkbox" data-s4-field="sw.weather_enabled" ${sw.weather_enabled ? "checked" : ""} />
            </label>
            <div class="s4-field-col">
              <label class="s4-label">城市名（留空则自动免定位）</label>
              <input type="text" class="s4-input" data-s4-field="sw.city" value="${escapeHtml(sw.city)}" placeholder="例如 Shanghai / 上海" />
            </div>
            <label class="s4-field-row">
              <span class="s4-label">WebGL2 昼夜环境光护眼着色</span>
              <input type="checkbox" data-s4-field="ambient.enabled" ${this.ambientConfig.enabled ? "checked" : ""} />
            </label>
            <div class="s4-field-col">
              <label class="s4-label">深夜柔和压暗护眼强度：${this.ambientConfig.nightDimStrength.toFixed(1)}x</label>
              <input type="range" min="0.5" max="1.5" step="0.1" data-s4-field="ambient.nightDimStrength" value="${this.ambientConfig.nightDimStrength}" />
            </div>
          </div>
        </details>`;
    }
  }

  return {
    AMBIENT_STORAGE_KEY,
    escapeHtml,
    isMaskedSecretValue,
    validateBirthdayMmdd,
    formatPttHotkeyFromEvent,
    formatRemainingDays,
    formatRelativeTime,
    mapDomainBucketLabel,
    countUnreadLetters,
    buildStage4SettingsPatch,
    renderPartnerLettersHtml,
    renderOpenThreadsHtml,
    renderConceptCardsHtml,
    renderRhythmSpectrumHtml,
    SophieStage4Panels,
  };
});
