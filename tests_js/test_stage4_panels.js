"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const {
  AMBIENT_STORAGE_KEY,
  escapeHtml,
  validateBirthdayMmdd,
  formatPttHotkeyFromEvent,
  formatRemainingDays,
  countUnreadLetters,
  renderPartnerLettersHtml,
  renderRhythmSpectrumHtml,
  SophieStage4Panels,
} = require("../web_25d/stage4_panels.js");

function createMockFetch() {
  const calls = [];
  async function fetchFn(url, init) {
    const body = init && init.body ? JSON.parse(init.body) : {};
    calls.push({ url, method: init && init.method, body });
    if (url.endsWith("/api/rhythm/reset")) {
      const remaining = body.process_key ? [] : [];
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            cleared: 1,
            rhythm_spectrum: { active_window: null, app_profiles: remaining },
          };
        },
      };
    }
    return {
      ok: true,
      async json() {
        return { ok: true };
      },
    };
  }
  return { fetchFn, calls };
}

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
  };
}

// =============================================================================
// 10 Offline Unit Tests
// =============================================================================

test("1. escapeHtml prevents XSS injection in letter title & excerpt", () => {
  const payload = `<img src=x onerror=alert(1)>"'&`;
  const escaped = escapeHtml(payload);
  assert.equal(escaped.includes("<img"), false);
  assert.equal(escaped.includes("onerror"), true); // text preserved, tag neutralized
  assert.equal(escaped, "&lt;img src=x onerror=alert(1)&gt;&quot;&#39;&amp;");

  const html = renderPartnerLettersHtml([
    {
      history_id: 1,
      sender: "<b>普拉芙妲</b>",
      title: `<script>alert("xss")</script>`,
      letter_excerpt: `<img src=x onerror=alert(1)>`,
      is_read: false,
      triggered_ts: 1767244800,
    },
  ]);
  assert.equal(html.includes("<script>"), false);
  assert.equal(html.includes("<img src=x"), false);
  assert.equal(html.includes("&lt;script&gt;"), true);
});

test("2. Secret zero-mask writeback: untouched key omitted, new plaintext sent, clear sends clear_api_key", () => {
  const storage = createMemoryStorage();
  const panels = new SophieStage4Panels({ storage });
  panels.hydrateFromBootstrap({
    settings: {
      stt: {
        enabled: true,
        mode: "ptt",
        provider: "bailian",
        bailian: {
          model: "qwen-audio-3.1-asr-flash-streaming",
          region: "auto",
          has_api_key: true,
          api_key_masked: "sk-b••••8888",
        },
        soniox: {
          model: "stt-rt-v6",
          has_api_key: false,
          api_key_masked: "",
        },
      },
      season_weather: { enabled: true, birthday_mmdd: "05-20", weather_enabled: false, city: "" },
    },
  });

  // Untouched password input -> must NOT include api_key
  const patch1 = panels.buildSettingsPatch();
  assert.equal("api_key" in patch1.stt.bailian, false);
  assert.equal("clear_api_key" in patch1.stt.bailian, false);

  // User enters a new real plaintext key -> api_key is included
  panels.formState.stt.bailian.api_key_input = "sk-new-real-key";
  const patch2 = panels.buildSettingsPatch();
  assert.equal(patch2.stt.bailian.api_key, "sk-new-real-key");

  // User clicks clear key -> clear_api_key: true, no api_key
  panels.formState.stt.bailian.api_key_input = "";
  panels.formState.stt.bailian.clear_api_key = true;
  const patch3 = panels.buildSettingsPatch();
  assert.equal(patch3.stt.bailian.clear_api_key, true);
  assert.equal("api_key" in patch3.stt.bailian, false);

  // Ambient config saved to storage
  assert.ok(storage.getItem(AMBIENT_STORAGE_KEY));
});

test("3. Masked secret accidental paste guard rejects values containing '••••'", () => {
  const panels = new SophieStage4Panels({ storage: createMemoryStorage() });
  panels.formState.stt.bailian.api_key_input = "sk-b••••8888";
  panels.formState.stt.soniox.api_key_input = "snx-••••-9999";

  const patch = panels.buildSettingsPatch();
  assert.equal("api_key" in patch.stt.bailian, false);
  assert.equal("api_key" in patch.stt.soniox, false);
});

test("4. validateBirthdayMmdd normalizes valid dates and rejects invalid ones", () => {
  assert.deepEqual(validateBirthdayMmdd(""), { valid: true, normalized: "", error: "" });
  assert.deepEqual(validateBirthdayMmdd("5-9"), { valid: true, normalized: "05-09", error: "" });
  assert.deepEqual(validateBirthdayMmdd("02-29"), { valid: true, normalized: "02-29", error: "" });

  const bad1 = validateBirthdayMmdd("13-45");
  assert.equal(bad1.valid, false);
  assert.ok(bad1.error.length > 0);

  const bad2 = validateBirthdayMmdd("abc");
  assert.equal(bad2.valid, false);
  assert.ok(bad2.error.length > 0);

  const bad3 = validateBirthdayMmdd("02-30");
  assert.equal(bad3.valid, false);
});

test("5. formatPttHotkeyFromEvent formats mouse side buttons & keyboard combos", () => {
  assert.equal(formatPttHotkeyFromEvent({ button: 3 }), "Mouse4");
  assert.equal(formatPttHotkeyFromEvent({ button: 4 }), "Mouse5");
  assert.equal(formatPttHotkeyFromEvent({ button: 0 }), "");
  assert.equal(
    formatPttHotkeyFromEvent({ key: "v", code: "KeyV", altKey: true }),
    "Alt+V"
  );
  assert.equal(formatPttHotkeyFromEvent({ key: "F4", code: "F4" }), "F4");
  assert.equal(formatPttHotkeyFromEvent({ key: " ", code: "Space" }), "Space");
  assert.equal(formatPttHotkeyFromEvent({ key: "Escape", code: "Escape" }), "");
});

test("6. Partner letters unread count & mark-as-read API call deduplication", async () => {
  const { fetchFn, calls } = createMockFetch();
  const panels = new SophieStage4Panels({ fetchFn });
  panels.updateHandbookData({
    partner_letters: [
      { history_id: 1, sender: "普拉芙妲", title: "信1", letter_excerpt: "正文1", is_read: false },
      { history_id: 2, sender: "摩妮卡", title: "信2", letter_excerpt: "正文2", is_read: false },
    ],
  });

  assert.equal(countUnreadLetters(panels.handbook.partner_letters), 2);

  // Open letter 1 -> calls POST /api/handbook/letter/read and decrements unread to 1
  const res1 = await panels.openLetter(1);
  assert.deepEqual(res1, { opened: true, markedRead: true });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/handbook/letter/read");
  assert.deepEqual(calls[0].body, { history_id: 1 });
  assert.equal(countUnreadLetters(panels.handbook.partner_letters), 1);

  // Close and re-open letter 1 -> already read, must NOT send another POST
  await panels.openLetter(1);
  const res2 = await panels.openLetter(1);
  assert.deepEqual(res2, { opened: true, markedRead: false });
  assert.equal(calls.length, 1);
});

test("7. Concept card update, delete & reveal_app match server.py contract", async () => {
  const { fetchFn, calls } = createMockFetch();
  const panels = new SophieStage4Panels({ fetchFn });
  panels.updateHandbookData({
    concept_cards: [
      {
        id: 1,
        title: "旧标题",
        phenomenon_pattern: "旧现象",
        sophie_analogy: "旧类比",
        source_apps: ["cs2"],
      },
    ],
  });

  await panels.updateConceptCard(1, {
    title: "新标题",
    phenomenon_pattern: "新现象",
    sophie_analogy: "新类比",
  });
  assert.equal(calls[0].url, "/api/handbook/concept-card");
  assert.deepEqual(calls[0].body, {
    action: "update",
    id: 1,
    title: "新标题",
    phenomenon_pattern: "新现象",
    sophie_analogy: "新类比",
  });
  assert.equal(panels.handbook.concept_cards[0].title, "新标题");

  await panels.revealAppTrueName("escapefromtarkov", "逃离塔科夫");
  assert.deepEqual(calls[1].body, {
    action: "reveal_app",
    process_key: "escapefromtarkov",
    player_taught_alias: "逃离塔科夫",
  });

  await panels.deleteConceptCard(1);
  assert.deepEqual(calls[2].body, { action: "delete", id: 1 });
  assert.equal(panels.handbook.concept_cards.length, 0);
});

test("8. Open thread remaining days formatting & resolve API removal", async () => {
  const now = 1_767_230_000;
  assert.equal(formatRemainingDays(now + 3 * 86400, now), "剩余 3 天");
  assert.equal(formatRemainingDays(now - 10, now), "即将淡忘");

  const { fetchFn, calls } = createMockFetch();
  const panels = new SophieStage4Panels({ fetchFn });
  panels.updateHandbookData({
    open_threads: [
      { id: 7, summary: "搭档昨晚卡关了", related_process_key: "eldenring", status: "open" },
    ],
  });

  await panels.resolveOpenThread(7);
  assert.equal(calls[0].url, "/api/handbook/open-thread/resolve");
  assert.deepEqual(calls[0].body, { id: 7 });
  assert.equal(panels.handbook.open_threads.length, 0);
});

test("9. Rhythm spectrum rendering & POST /api/rhythm/reset (all & single app)", async () => {
  const { fetchFn, calls } = createMockFetch();
  const panels = new SophieStage4Panels({ fetchFn });
  panels.hydrateFromBootstrap({
    rhythm_spectrum: {
      active_window: { process_key: "code", domain_bucket: "deep_work", window_title: "main.py" },
      app_profiles: [
        {
          process_key: "code",
          domain_bucket: "deep_work",
          ewma_activity_density: 0.82,
          receptivity_ewma: 0.55,
        },
      ],
    },
  });

  const html = renderRhythmSpectrumHtml(panels.rhythmSpectrum);
  assert.ok(html.includes("code"));
  assert.ok(html.includes("深度专注"));
  assert.ok(html.includes("欢迎度 55%"));

  await panels.resetRhythm("code");
  assert.equal(calls[0].url, "/api/rhythm/reset");
  assert.deepEqual(calls[0].body, { process_key: "code" });

  await panels.resetRhythm("");
  assert.equal(calls[1].url, "/api/rhythm/reset");
  assert.deepEqual(calls[1].body, {});
});

test("10. Dirty-state precision: hydrate is clean, <details> toggle stays clean, field edit marks dirty", () => {
  const dirtyEvents = [];
  const panels = new SophieStage4Panels({
    onDirtyChange: (flag) => dirtyEvents.push(flag),
  });

  panels.hydrateFromBootstrap({
    settings: {
      stt: { enabled: false, mode: "ptt", provider: "bailian" },
      season_weather: { enabled: true, birthday_mmdd: "05-20" },
    },
  });
  assert.equal(panels.isDirty(), false);

  // Simulating <details> toggle event (no data-s4-field) must NOT trigger dirty!
  panels._onSettingsFieldMutated({
    target: {
      getAttribute() {
        return null;
      },
    },
  });
  assert.equal(panels.isDirty(), false);
  assert.equal(dirtyEvents.length, 0);

  // Editing an actual setting field triggers dirty + onDirtyChange(true)
  panels._onSettingsFieldMutated({
    target: {
      checked: true,
      getAttribute(name) {
        return name === "data-s4-field" ? "stt.enabled" : null;
      },
    },
  });
  assert.equal(panels.isDirty(), true);
  assert.deepEqual(dirtyEvents, [true]);

  panels.markClean();
  assert.equal(panels.isDirty(), false);
  assert.deepEqual(dirtyEvents, [true, false]);
});

test("11. Settings DOM re-render preserves open <details data-s4-card> fold state across provider switches", () => {
  let renderedHtml = "";
  const mockRoot = {
    get innerHTML() {
      return renderedHtml;
    },
    set innerHTML(val) {
      renderedHtml = String(val);
    },
    addEventListener() {},
    querySelector() {
      return null;
    },
    querySelectorAll(sel) {
      if (sel === "details[data-s4-card]" && renderedHtml) {
        return [
          {
            open: true,
            getAttribute(attr) {
              return attr === "data-s4-card" ? "stt" : "";
            },
          },
          {
            open: false,
            getAttribute(attr) {
              return attr === "data-s4-card" ? "season" : "";
            },
          },
        ];
      }
      return [];
    },
  };
  const panels = new SophieStage4Panels({
    documentTarget: {
      createElement() {
        return mockRoot;
      },
    },
  });
  panels.mountSettingsPanels({ appendChild() {} });
  panels._onSettingsFieldMutated({
    target: {
      value: "local_offline",
      getAttribute(name) {
        return name === "data-s4-field" ? "stt.provider" : null;
      },
    },
  });
  assert.match(renderedHtml, /data-s4-card="stt"\s+open/);
  assert.doesNotMatch(renderedHtml, /data-s4-card="season"\s+open/);
});
