(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.SophieMotionSystem = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
  "use strict";

  const EASING_PRESETS = Object.freeze({
    linear: Object.freeze([0.0, 0.0, 1.0, 1.0]),
    easeIn: Object.freeze([0.42, 0.0, 1.0, 1.0]),
    easeOut: Object.freeze([0.0, 0.0, 0.58, 1.0]),
    easeInOut: Object.freeze([0.42, 0.0, 0.58, 1.0]),
    easeOutBack: Object.freeze([0.34, 1.56, 0.64, 1.0]),
  });

  const PRIORITY_RANK = Object.freeze({
    idle: 1,
    ambient: 2,
    reaction: 3,
    override: 4,
  });

  const CHANNEL_LIMITS = Object.freeze({
    headYaw: { min: -1.35, max: 1.35, default: 0.0 },
    headPitch: { min: -1.2, max: 1.2, default: 0.0 },
    headRoll: { min: -0.42, max: 0.42, default: 0.0 },
    hipShiftX: { min: -38.0, max: 38.0, default: 0.0 },
    bodyLiftY: { min: -36.0, max: 28.0, default: 0.0 },
    gazeX: { min: -1.15, max: 1.15, default: 0.0 },
    gazeY: { min: -1.15, max: 1.15, default: 0.0 },
    viewZoomMul: { min: 0.88, max: 1.28, default: 1.0 },
    viewOffsetX: { min: -90.0, max: 90.0, default: 0.0 },
    viewOffsetY: { min: -70.0, max: 70.0, default: 0.0 },
    irisScale: { min: 0.72, max: 1.22, default: 1.0 },
    browYL: { min: -7.5, max: 5.0, default: 0.0 },
    browYR: { min: -7.5, max: 5.0, default: 0.0 },
    browX: { min: -3.0, max: 3.5, default: 0.0 },
    browAngL: { min: -0.35, max: 0.35, default: 0.0 },
    browAngR: { min: -0.35, max: 0.35, default: 0.0 },
    browArch: { min: -2.5, max: 3.8, default: 0.0 },
    halfLid: { min: 0.0, max: 1.0, default: 0.0 },
    happyL: { min: 0.0, max: 1.0, default: 0.0 },
    happyR: { min: 0.0, max: 1.0, default: 0.0 },
    calmLid: { min: 0.0, max: 1.0, default: 0.0 },
    blinkOverride: { min: 0.0, max: 1.0, default: 0.0 },
    smileCurve: { min: -2.2, max: 3.0, default: 0.3 },
    blush: { min: 0.0, max: 1.3, default: 0.0 },
    starEyes: { min: 0.0, max: 1.0, default: 0.0 },
    blushLines: { min: 0.0, max: 1.0, default: 0.0 },
    teardrops: { min: 0.0, max: 1.0, default: 0.0 },
    sweatDrop: { min: 0.0, max: 1.0, default: 0.0 },
    musicNote: { min: 0.0, max: 1.0, default: 0.0 },
    exclaimMark: { min: 0.0, max: 1.0, default: 0.0 },
    sleepZzz: { min: 0.0, max: 1.0, default: 0.0 },
    alchemyBulb: { min: 0.0, max: 1.0, default: 0.0 },
  });

  const ENUM_CHANNELS = Object.freeze({
    mouthShape: { values: ["closed", "cat", "o", "pout"], default: "closed" },
    posture: { values: ["idle", "akimbo", "behind", "flask", "staff", "book"], default: "idle" },
    transientGesture: { values: ["none", "greet", "staff_flourish", "swirl_flask"], default: "none" },
  });

  const EXISTING_DECALS = ["blush", "starEyes", "blushLines", "teardrops", "sweatDrop"];
  const SYMBOL_DECALS = ["musicNote", "exclaimMark", "sleepZzz", "alchemyBulb"];
  const ALL_DECALS = new Set(EXISTING_DECALS.concat(SYMBOL_DECALS));

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function smoothstep(edge0, edge1, x) {
    if (edge1 === edge0) return x >= edge1 ? 1.0 : 0.0;
    const t = clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0);
    return t * t * (3.0 - 2.0 * t);
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function bezierCoord(s, p1, p2) {
    const inv = 1.0 - s;
    return 3.0 * inv * inv * s * p1 + 3.0 * inv * s * s * p2 + s * s * s;
  }

  function bezierDeriv(s, p1, p2) {
    const inv = 1.0 - s;
    return 3.0 * inv * inv * p1 + 6.0 * inv * s * (p2 - p1) + 3.0 * s * s * (1.0 - p2);
  }

  function cubicBezierEase(u, x1, y1, x2, y2) {
    if (u <= 0.0) return 0.0;
    if (u >= 1.0) return 1.0;
    if (x1 === y1 && x2 === y2) return u;

    let s = u;
    for (let i = 0; i < 8; i++) {
      const x = bezierCoord(s, x1, x2) - u;
      if (Math.abs(x) < 1e-7) return bezierCoord(s, y1, y2);
      const dx = bezierDeriv(s, x1, x2);
      if (Math.abs(dx) < 1e-7) break;
      s -= x / dx;
      if (s < 0.0 || s > 1.0) break;
    }

    let lo = 0.0;
    let hi = 1.0;
    s = clamp(u, 0.0, 1.0);
    for (let i = 0; i < 40; i++) {
      const x = bezierCoord(s, x1, x2);
      if (Math.abs(x - u) < 1e-7) break;
      if (x < u) lo = s;
      else hi = s;
      s = 0.5 * (lo + hi);
    }
    return bezierCoord(s, y1, y2);
  }

  function applyEase(u, ease) {
    if (ease === "step") return u >= 1.0 ? 1.0 : 0.0;
    if (typeof ease === "string") {
      const p = EASING_PRESETS[ease] || EASING_PRESETS.linear;
      return cubicBezierEase(u, p[0], p[1], p[2], p[3]);
    }
    if (Array.isArray(ease) && ease.length === 4) {
      return cubicBezierEase(u, Number(ease[0]), Number(ease[1]), Number(ease[2]), Number(ease[3]));
    }
    return u;
  }

  function sampleTrack(keyframes, t, isEnum) {
    if (!Array.isArray(keyframes) || keyframes.length === 0) return undefined;
    if (t <= keyframes[0].t) return keyframes[0].v;
    const last = keyframes[keyframes.length - 1];
    if (t >= last.t) return last.v;

    for (let i = 0; i < keyframes.length - 1; i++) {
      const k0 = keyframes[i];
      const k1 = keyframes[i + 1];
      if (t >= k0.t && t <= k1.t) {
        if (isEnum) {
          return t >= k1.t ? k1.v : k0.v;
        }
        const span = k1.t - k0.t;
        if (span <= 0.0) return k1.v;
        const u = (t - k0.t) / span;
        const eased = applyEase(u, k0.ease || "linear");
        return k0.v + (k1.v - k0.v) * eased;
      }
    }
    return last.v;
  }

  function enforceEyelidMutex(values) {
    const checkEye = (happyKey) => {
      const entries = [
        [happyKey, values[happyKey] || 0.0],
        ["calmLid", values.calmLid || 0.0],
        ["blinkOverride", values.blinkOverride || 0.0],
      ];
      if ((values.halfLid || 0.0) > 0.75) {
        entries.push(["halfLid", values.halfLid]);
      }
      const active = entries.filter((e) => e[1] > 0.5);
      if (active.length >= 2) {
        active.sort((a, b) => b[1] - a[1]);
        for (let i = 1; i < active.length; i++) {
          const key = active[i][0];
          values[key] = key === "halfLid" ? 0.45 : 0.0;
        }
      }
    };
    checkEye("happyL");
    checkEye("happyR");
  }

  function evaluateMotionAt(clip, t) {
    const duration = Math.max(0.0, Number(clip && clip.duration) || 0.0);
    let sampleT = Number(t) || 0.0;
    if (duration > 0.0) {
      if (clip.loop === true) {
        sampleT = ((sampleT % duration) + duration) % duration;
      } else {
        sampleT = clamp(sampleT, 0.0, duration);
      }
    } else {
      sampleT = 0.0;
    }

    const tracks = (clip && clip.tracks) || {};
    const values = {};
    const discrete = {};
    const decals = {};
    const extChannels = {};

    for (const key of Object.keys(CHANNEL_LIMITS)) {
      const lim = CHANNEL_LIMITS[key];
      let val = tracks[key] ? sampleTrack(tracks[key], sampleT, false) : lim.default;
      if (typeof val !== "number" || !Number.isFinite(val)) val = lim.default;
      val = clamp(val, lim.min, lim.max);
      if (ALL_DECALS.has(key)) {
        decals[key] = val;
      } else {
        values[key] = val;
      }
    }

    for (const key of Object.keys(ENUM_CHANNELS)) {
      const spec = ENUM_CHANNELS[key];
      const raw = tracks[key] ? sampleTrack(tracks[key], sampleT, true) : spec.default;
      discrete[key] = spec.values.indexOf(raw) >= 0 ? raw : spec.default;
    }

    for (const key of Object.keys(tracks)) {
      if (key.startsWith("ext.")) {
        const val = sampleTrack(tracks[key], sampleT, false);
        if (typeof val === "number" && Number.isFinite(val)) {
          extChannels[key] = val;
        }
      }
    }

    enforceEyelidMutex(values);

    return {
      t: sampleT,
      values,
      discrete,
      decals,
      extChannels,
      lipsyncOverrideMouth: clip.lipsync_override_mouth !== false,
      targetForm: clip.target_form || "both",
      explicitTracks: Object.keys(tracks),
    };
  }

  const BUILTIN_MOTIONS = Object.freeze({
    idle_book_ponder_eureka: {
      motion_id: "idle_book_ponder_eureka",
      version: "1.0",
      target_form: "full",
      duration: 5.0,
      loop: false,
      priority: "idle",
      blend_in: 0.35,
      blend_out: 0.45,
      lipsync_override_mouth: true,
      optional_ext_channels: [],
      tracks: {
        posture: [
          { t: 0.0, v: "book" },
          { t: 5.0, v: "book" },
        ],
        headPitch: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 1.8, v: 0.45, ease: "easeInOut" },
          { t: 2.9, v: 0.42, ease: "easeOut" },
          { t: 3.4, v: -0.22, ease: "easeInOut" },
          { t: 5.0, v: 0.0, ease: "easeInOut" },
        ],
        headRoll: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 1.8, v: 0.14, ease: "easeInOut" },
          { t: 3.2, v: -0.08, ease: "easeInOut" },
          { t: 5.0, v: 0.0, ease: "easeInOut" },
        ],
        irisScale: [
          { t: 0.0, v: 1.0, ease: "easeInOut" },
          { t: 2.8, v: 0.96, ease: "easeOut" },
          { t: 3.3, v: 1.15, ease: "easeInOut" },
          { t: 5.0, v: 1.0, ease: "easeInOut" },
        ],
        starEyes: [
          { t: 0.0, v: 0.0, ease: "linear" },
          { t: 3.0, v: 0.0, ease: "easeOut" },
          { t: 3.35, v: 0.85, ease: "easeInOut" },
          { t: 4.3, v: 0.0, ease: "easeOut" },
          { t: 5.0, v: 0.0, ease: "linear" },
        ],
        alchemyBulb: [
          { t: 0.0, v: 0.0, ease: "linear" },
          { t: 2.9, v: 0.0, ease: "easeOut" },
          { t: 3.25, v: 1.0, ease: "easeInOut" },
          { t: 4.2, v: 0.9, ease: "easeInOut" },
          { t: 5.0, v: 0.0, ease: "easeOut" },
        ],
        smileCurve: [
          { t: 0.0, v: 0.3, ease: "easeInOut" },
          { t: 2.2, v: -0.2, ease: "easeInOut" },
          { t: 3.4, v: 2.1, ease: "easeInOut" },
          { t: 5.0, v: 0.3, ease: "easeInOut" },
        ],
      },
    },
    late_night_drowsy_nod: {
      motion_id: "late_night_drowsy_nod",
      version: "1.0",
      target_form: "both",
      duration: 6.0,
      loop: false,
      priority: "idle",
      blend_in: 0.4,
      blend_out: 0.4,
      lipsync_override_mouth: true,
      optional_ext_channels: [],
      tracks: {
        posture: [
          { t: 0.0, v: "idle" },
          { t: 6.0, v: "idle" },
        ],
        headPitch: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 2.0, v: 0.55, ease: "easeInOut" },
          { t: 3.2, v: 0.72, ease: "easeIn" },
          { t: 3.65, v: -0.15, ease: "easeOut" },
          { t: 4.6, v: 0.05, ease: "easeInOut" },
          { t: 6.0, v: 0.0, ease: "easeInOut" },
        ],
        headYaw: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 3.5, v: 0.0, ease: "easeInOut" },
          { t: 4.1, v: -0.45, ease: "easeInOut" },
          { t: 4.9, v: 0.42, ease: "easeInOut" },
          { t: 6.0, v: 0.0, ease: "easeInOut" },
        ],
        halfLid: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 1.8, v: 0.65, ease: "easeInOut" },
          { t: 3.1, v: 0.7, ease: "easeInOut" },
          { t: 3.45, v: 0.0, ease: "easeOut" },
          { t: 6.0, v: 0.0, ease: "linear" },
        ],
        sleepZzz: [
          { t: 0.0, v: 0.0, ease: "linear" },
          { t: 1.5, v: 0.0, ease: "easeInOut" },
          { t: 2.4, v: 0.9, ease: "easeInOut" },
          { t: 3.2, v: 0.95, ease: "linear" },
          { t: 3.7, v: 0.0, ease: "linear" },
          { t: 6.0, v: 0.0, ease: "linear" },
        ],
        exclaimMark: [
          { t: 0.0, v: 0.0, ease: "linear" },
          { t: 3.3, v: 0.0, ease: "easeOut" },
          { t: 3.55, v: 0.9, ease: "easeInOut" },
          { t: 4.2, v: 0.0, ease: "easeOut" },
          { t: 6.0, v: 0.0, ease: "linear" },
        ],
        bodyLiftY: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 3.2, v: 10.0, ease: "easeInOut" },
          { t: 3.65, v: -6.0, ease: "easeOut" },
          { t: 6.0, v: 0.0, ease: "easeInOut" },
        ],
      },
    },
    cursor_curious_peek: {
      motion_id: "cursor_curious_peek",
      version: "1.0",
      target_form: "both",
      duration: 4.0,
      loop: false,
      priority: "reaction",
      blend_in: 0.35,
      blend_out: 0.45,
      lipsync_override_mouth: true,
      optional_ext_channels: [],
      tracks: {
        viewZoomMul: [
          { t: 0.0, v: 1.0, ease: "easeInOut" },
          { t: 1.6, v: 1.12, ease: "easeInOut" },
          { t: 3.1, v: 1.12, ease: "easeInOut" },
          { t: 4.0, v: 1.0, ease: "easeInOut" },
        ],
        irisScale: [
          { t: 0.0, v: 1.0, ease: "easeOut" },
          { t: 1.4, v: 1.14, ease: "easeInOut" },
          { t: 4.0, v: 1.0, ease: "easeInOut" },
        ],
        headRoll: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 1.4, v: 0.16, ease: "easeInOut" },
          { t: 3.0, v: 0.14, ease: "easeInOut" },
          { t: 4.0, v: 0.0, ease: "easeInOut" },
        ],
        mouthShape: [
          { t: 0.0, v: "closed" },
          { t: 1.0, v: "cat" },
          { t: 3.2, v: "closed" },
        ],
      },
    },
    cursor_rapid_shake_startle: {
      motion_id: "cursor_rapid_shake_startle",
      version: "1.0",
      target_form: "both",
      duration: 2.6,
      loop: false,
      priority: "reaction",
      blend_in: 0.15,
      blend_out: 0.35,
      lipsync_override_mouth: true,
      optional_ext_channels: [],
      tracks: {
        viewZoomMul: [
          { t: 0.0, v: 1.0, ease: "easeOut" },
          { t: 0.35, v: 0.95, ease: "easeInOut" },
          { t: 1.5, v: 0.96, ease: "easeInOut" },
          { t: 2.6, v: 1.0, ease: "easeInOut" },
        ],
        bodyLiftY: [
          { t: 0.0, v: 0.0, ease: "easeOut" },
          { t: 0.25, v: -14.0, ease: "easeInOut" },
          { t: 0.7, v: 4.0, ease: "easeInOut" },
          { t: 2.6, v: 0.0, ease: "easeInOut" },
        ],
        exclaimMark: [
          { t: 0.0, v: 0.0, ease: "linear" },
          { t: 0.18, v: 1.0, ease: "easeOut" },
          { t: 1.15, v: 0.9, ease: "easeInOut" },
          { t: 1.65, v: 0.0, ease: "easeOut" },
          { t: 2.6, v: 0.0, ease: "linear" },
        ],
        irisScale: [
          { t: 0.0, v: 1.0, ease: "easeOut" },
          { t: 0.25, v: 0.86, ease: "easeInOut" },
          { t: 1.4, v: 1.0, ease: "easeInOut" },
          { t: 2.6, v: 1.0, ease: "linear" },
        ],
        mouthShape: [
          { t: 0.0, v: "closed" },
          { t: 0.2, v: "o" },
          { t: 0.9, v: "pout" },
          { t: 2.2, v: "closed" },
        ],
      },
    },
    gentle_beat_sway: {
      motion_id: "gentle_beat_sway",
      version: "1.0",
      target_form: "both",
      duration: 2.0,
      loop: true,
      priority: "ambient",
      blend_in: 0.3,
      blend_out: 0.3,
      lipsync_override_mouth: true,
      optional_ext_channels: [],
      tracks: {
        hipShiftX: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 0.5, v: 14.0, ease: "easeInOut" },
          { t: 1.0, v: 0.0, ease: "easeInOut" },
          { t: 1.5, v: -14.0, ease: "easeInOut" },
          { t: 2.0, v: 0.0, ease: "easeInOut" },
        ],
        headRoll: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 0.5, v: 0.12, ease: "easeInOut" },
          { t: 1.0, v: 0.0, ease: "easeInOut" },
          { t: 1.5, v: -0.12, ease: "easeInOut" },
          { t: 2.0, v: 0.0, ease: "easeInOut" },
        ],
        headPitch: [
          { t: 0.0, v: 0.0, ease: "easeInOut" },
          { t: 0.25, v: 0.18, ease: "easeInOut" },
          { t: 0.5, v: 0.0, ease: "easeInOut" },
          { t: 0.75, v: 0.18, ease: "easeInOut" },
          { t: 1.0, v: 0.0, ease: "easeInOut" },
          { t: 1.25, v: 0.18, ease: "easeInOut" },
          { t: 1.5, v: 0.0, ease: "easeInOut" },
          { t: 1.75, v: 0.18, ease: "easeInOut" },
          { t: 2.0, v: 0.0, ease: "easeInOut" },
        ],
        musicNote: [
          { t: 0.0, v: 0.7, ease: "easeInOut" },
          { t: 1.0, v: 1.0, ease: "easeInOut" },
          { t: 2.0, v: 0.7, ease: "easeInOut" },
        ],
      },
    },
  });

  function renderSymbolDecals(ctx2d, anchorX, anchorY, decals, timeSec) {
    if (!ctx2d || !decals) return;
    const t = Number(timeSec) || 0.0;
    ctx2d.save();
    ctx2d.textAlign = "center";
    ctx2d.textBaseline = "middle";

    if ((decals.musicNote || 0) > 0.02) {
      const a = clamp(decals.musicNote, 0.0, 1.0);
      const dy = Math.sin(t * 4.2) * 8.0;
      ctx2d.globalAlpha = a;
      ctx2d.font = "bold 28px serif";
      ctx2d.fillStyle = "#ffd966";
      ctx2d.strokeStyle = "rgba(92, 56, 12, 0.85)";
      ctx2d.lineWidth = 3;
      ctx2d.strokeText("♪", anchorX + 46, anchorY - 18 + dy);
      ctx2d.fillText("♪", anchorX + 46, anchorY - 18 + dy);
    }

    if ((decals.exclaimMark || 0) > 0.02) {
      const a = clamp(decals.exclaimMark, 0.0, 1.0);
      const pop = 1.0 + Math.sin(t * 14.0) * 0.08;
      ctx2d.save();
      ctx2d.translate(anchorX + 42, anchorY - 36);
      ctx2d.scale(pop, pop);
      ctx2d.globalAlpha = a;
      ctx2d.font = "bold 30px sans-serif";
      ctx2d.strokeStyle = "#ffffff";
      ctx2d.lineWidth = 5;
      ctx2d.strokeText("!?", 0, 0);
      ctx2d.fillStyle = "#e24a4a";
      ctx2d.fillText("!?", 0, 0);
      ctx2d.restore();
    }

    if ((decals.sleepZzz || 0) > 0.02) {
      const a = clamp(decals.sleepZzz, 0.0, 1.0);
      ctx2d.globalAlpha = a * 0.9;
      ctx2d.fillStyle = "#cfe2ff";
      ctx2d.strokeStyle = "rgba(40, 58, 92, 0.75)";
      ctx2d.lineWidth = 3;
      const drift = (t * 18.0) % 28.0;
      ctx2d.font = "italic bold 22px sans-serif";
      ctx2d.strokeText("z", anchorX + 34, anchorY - 8 - drift * 0.6);
      ctx2d.fillText("z", anchorX + 34, anchorY - 8 - drift * 0.6);
      ctx2d.font = "italic bold 16px sans-serif";
      ctx2d.strokeText("z", anchorX + 52, anchorY - 26 - drift * 0.85);
      ctx2d.fillText("z", anchorX + 52, anchorY - 26 - drift * 0.85);
    }

    if ((decals.alchemyBulb || 0) > 0.02) {
      const a = clamp(decals.alchemyBulb, 0.0, 1.0);
      ctx2d.globalAlpha = a;
      const bx = anchorX;
      const by = anchorY - 58 + Math.sin(t * 5.0) * 4.0;
      ctx2d.fillStyle = "rgba(255, 232, 120, 0.35)";
      ctx2d.beginPath();
      ctx2d.arc(bx, by, 22, 0, Math.PI * 2);
      ctx2d.fill();
      ctx2d.fillStyle = "#ffe875";
      ctx2d.strokeStyle = "#b87a14";
      ctx2d.lineWidth = 2;
      ctx2d.beginPath();
      ctx2d.arc(bx, by, 12, 0, Math.PI * 2);
      ctx2d.fill();
      ctx2d.stroke();
      ctx2d.fillStyle = "#c99a2e";
      ctx2d.fillRect(bx - 5, by + 11, 10, 6);
    }

    ctx2d.restore();
  }

  class MotionTrackPlayer {
    constructor(options = {}) {
      this.clips = Object.assign({}, BUILTIN_MOTIONS, options.clips || {});
      this.active = null;
      this.lastPosture = null;
      this.lastGesture = "none";
      this.lastSnapshot = null;
    }

    registerClip(clip) {
      if (clip && clip.motion_id) {
        this.clips[clip.motion_id] = clip;
      }
    }

    async loadMotionFromUrl(url) {
      if (typeof fetch !== "function") {
        throw new Error("fetch is not available in this runtime");
      }
      const res = await fetch(url);
      if (!res.ok) {
        throw new Error("Failed to load motion clip: " + res.status);
      }
      const clip = await res.json();
      this.registerClip(clip);
      return clip;
    }

    getCurrentPriorityRank() {
      if (!this.active) return 0;
      return PRIORITY_RANK[this.active.clip.priority] || 1;
    }

    isPlaying() {
      return this.active !== null;
    }

    getActiveMotionId() {
      return this.active ? this.active.clip.motion_id : null;
    }

    play(clipOrId, options = {}) {
      const clip = typeof clipOrId === "string" ? this.clips[clipOrId] : clipOrId;
      if (!clip) return false;

      const reqRank = PRIORITY_RANK[clip.priority] || 1;
      const isSpeaking = Boolean(options.isSpeaking);
      if (isSpeaking && clip.priority === "idle") {
        return false;
      }

      if (this.active && !this.active.stopping) {
        const curRank = this.getCurrentPriorityRank();
        if (reqRank < curRank) {
          return false;
        }
      }

      this.active = {
        clip,
        elapsed: 0.0,
        weight: 0.0,
        stopping: false,
        stopFadeSec: 0.0,
        stopElapsed: 0.0,
        startWeight: 0.0,
      };
      this.lastPosture = null;
      this.lastGesture = "none";
      return true;
    }

    stop(fadeSec = 0.25) {
      if (!this.active) return;
      if (fadeSec <= 0.0) {
        this.active = null;
        this.lastSnapshot = null;
        return;
      }
      this.active.stopping = true;
      this.active.stopFadeSec = fadeSec;
      this.active.stopElapsed = 0.0;
      this.active.startWeight = this.active.weight;
    }

    _computeWeight(state) {
      const clip = state.clip;
      const dur = Math.max(0.001, Number(clip.duration) || 0.001);
      const blendIn = Math.max(0.0, Number(clip.blend_in) || 0.0);
      const blendOut = Math.max(0.0, Number(clip.blend_out) || 0.0);

      if (state.stopping) {
        const k = clamp(state.stopElapsed / Math.max(0.001, state.stopFadeSec), 0.0, 1.0);
        return state.startWeight * (1.0 - smoothstep(0.0, 1.0, k));
      }

      let w = 1.0;
      if (blendIn > 0.0 && state.elapsed < blendIn) {
        w = Math.min(w, smoothstep(0.0, blendIn, state.elapsed));
      }
      if (!clip.loop && blendOut > 0.0 && state.elapsed > dur - blendOut) {
        w = Math.min(w, 1.0 - smoothstep(dur - blendOut, dur, state.elapsed));
      }
      return clamp(w, 0.0, 1.0);
    }

    _clearEngineResidualState(context = {}) {
      const { fullEngine, chibi } = context;
      if (fullEngine) {
        fullEngine.motionTrackOffsets = null;
        fullEngine.motionTrackRollOffset = 0;
        fullEngine.motionCameraTransform = null;
        fullEngine.motionExpOverrides = null;
        fullEngine.activeSymbolDecals = null;
      }
      if (chibi) {
        chibi.motionTrackOffsets = null;
        chibi.activeSymbolDecals = null;
      }
    }

    update(dt, context = {}) {
      const safeDt = Math.max(0.0, Number(dt) || 0.0);
      if (!this.active) {
        this._clearEngineResidualState(context);
        return null;
      }

      const state = this.active;
      state.elapsed += safeDt;
      if (state.stopping) {
        state.stopElapsed += safeDt;
        state.weight = this._computeWeight(state);
        if (state.stopElapsed >= state.stopFadeSec || state.weight <= 1e-4) {
          this.active = null;
          this.lastSnapshot = null;
          this._clearEngineResidualState(context);
          return null;
        }
      } else {
        if (!state.clip.loop && state.elapsed >= state.clip.duration) {
          this.active = null;
          this.lastSnapshot = null;
          this._clearEngineResidualState(context);
          return null;
        }
        state.weight = this._computeWeight(state);
      }

      const snapshot = evaluateMotionAt(state.clip, state.elapsed);
      this.lastSnapshot = snapshot;

      if (context.fullEngine || context.chibi) {
        this.applyToEngines(snapshot, state.weight, context);
      }
      return {
        motionId: state.clip.motion_id,
        weight: state.weight,
        elapsed: state.elapsed,
        snapshot,
      };
    }

    applyToEngines(snapshot, weight, context = {}) {
      if (!snapshot || weight <= 0.0) {
        this._clearEngineResidualState(context);
        return;
      }
      const { fullEngine, chibi, currentForm = "full", isSpeaking = false } = context;
      const targetForm = snapshot.targetForm || "both";
      const v = snapshot.values;
      const d = snapshot.discrete;
      const decals = snapshot.decals;
      const explicit = new Set(snapshot.explicitTracks || []);

      const applyFull = fullEngine && (targetForm === "full" || targetForm === "both" || currentForm === "full");
      const applyChibi = chibi && (targetForm === "chibi" || targetForm === "both" || currentForm === "chibi");

      if (applyFull) {
        fullEngine.motionTrackOffsets = {
          headYaw: v.headYaw * weight,
          headPitch: v.headPitch * weight,
          headRoll: v.headRoll * weight,
          hipShiftX: v.hipShiftX * weight,
          bodyLiftY: v.bodyLiftY * weight,
        };
        if (fullEngine.headSpring) {
          if (typeof fullEngine.headSpring.tx === "number") fullEngine.headSpring.tx += v.headYaw * weight;
          if (typeof fullEngine.headSpring.ty === "number") fullEngine.headSpring.ty += v.headPitch * weight;
        }
        fullEngine.motionTrackRollOffset = v.headRoll * weight;
        if (fullEngine.hipSpring && typeof fullEngine.hipSpring.tx === "number") {
          fullEngine.hipSpring.tx += v.hipShiftX * weight;
        }
        if (fullEngine.bodyBounceSpring && typeof fullEngine.bodyBounceSpring.ty === "number") {
          fullEngine.bodyBounceSpring.ty += v.bodyLiftY * weight;
        }
        if (explicit.has("gazeX") || explicit.has("gazeY")) {
          if (typeof fullEngine.setGaze === "function") {
            fullEngine.setGaze(v.gazeX * weight, v.gazeY * weight);
          }
        }
        fullEngine.motionCameraTransform = {
          zoomMul: lerp(1.0, v.viewZoomMul, weight),
          offsetX: v.viewOffsetX * weight,
          offsetY: v.viewOffsetY * weight,
        };

        const mouthOpen = Number(fullEngine.smoothedMouthOpen) || 0.0;
        const talking = isSpeaking || mouthOpen > 0.03;
        const allowMouthOverride = explicit.has("mouthShape") && !(snapshot.lipsyncOverrideMouth && talking);
        const expChannels = [
          "irisScale",
          "browYL",
          "browYR",
          "browX",
          "browAngL",
          "browAngR",
          "browArch",
          "halfLid",
          "happyL",
          "happyR",
          "calmLid",
          "blinkOverride",
          "smileCurve",
        ];
        const expOverrides = {
          weight,
          channels: {},
          decals: {},
          mouthShape: allowMouthOverride ? d.mouthShape : null,
        };
        for (const chKey of expChannels) {
          if (explicit.has(chKey) && typeof v[chKey] === "number") {
            expOverrides.channels[chKey] = v[chKey];
          }
        }
        for (const key of EXISTING_DECALS) {
          if (explicit.has(key)) {
            expOverrides.decals[key] = decals[key];
          }
        }
        fullEngine.motionExpOverrides = expOverrides;

        if (fullEngine.expState) {
          for (const chKey of Object.keys(expOverrides.channels)) {
            if (chKey === "blinkOverride") continue;
            const curVal = typeof fullEngine.expState[chKey] === "number" ? fullEngine.expState[chKey] : 0;
            fullEngine.expState[chKey] = lerp(curVal, expOverrides.channels[chKey], weight);
          }
          for (const key of EXISTING_DECALS) {
            if (explicit.has(key)) {
              fullEngine.expState[key] = decals[key] * weight;
            }
          }
          if (allowMouthOverride) {
            fullEngine.expState.mouthShape = d.mouthShape;
            if (fullEngine.mouthWeights && ["closed", "cat", "o", "pout"].includes(d.mouthShape)) {
              for (const mk of ["closed", "cat", "o", "pout"]) {
                const targetW = d.mouthShape === mk ? 1.0 : 0.0;
                fullEngine.mouthWeights[mk] = lerp(fullEngine.mouthWeights[mk] || 0, targetW, weight);
              }
            }
          }
        }
        if (explicit.has("posture") && d.posture !== this.lastPosture) {
          this.lastPosture = d.posture;
          if (typeof fullEngine.setMode === "function") {
            fullEngine.setMode(d.posture);
          } else if (typeof fullEngine.setActionMode === "function") {
            fullEngine.setActionMode(d.posture);
          }
        }
        if (explicit.has("transientGesture") && d.transientGesture !== "none" && d.transientGesture !== this.lastGesture) {
          this.lastGesture = d.transientGesture;
          if (typeof fullEngine.triggerGesture === "function") {
            fullEngine.triggerGesture(d.transientGesture);
          } else if (d.transientGesture === "flask_puff" && typeof fullEngine.triggerFlaskPuff === "function") {
            fullEngine.triggerFlaskPuff();
          } else if (d.transientGesture === "staff_flourish" && typeof fullEngine.triggerStaffFlourish === "function") {
            fullEngine.triggerStaffFlourish();
          } else if (d.transientGesture === "greet" && typeof fullEngine.playMotion === "function") {
            fullEngine.playMotion("greet");
          } else if (d.transientGesture === "teleport" && typeof fullEngine.triggerBlinkTeleport === "function") {
            fullEngine.triggerBlinkTeleport();
          }
        }
        fullEngine.activeSymbolDecals = {};
        for (const key of SYMBOL_DECALS) {
          fullEngine.activeSymbolDecals[key] = (decals[key] || 0.0) * weight;
        }
      }

      if (applyChibi) {
        chibi.motionTrackOffsets = {
          gazeX: v.headYaw * weight * 0.55,
          gazeY: v.headPitch * weight * 0.55,
          tilt: v.headRoll * weight,
        };
        if (typeof chibi.lookX === "number") chibi.lookX += v.headYaw * weight;
        if (typeof chibi.lookY === "number") chibi.lookY += v.headPitch * weight;
        if (chibi.tiltSpring && typeof chibi.tiltSpring.tx === "number") {
          chibi.tiltSpring.tx += v.headRoll * weight;
        }
        chibi.activeSymbolDecals = {};
        for (const key of SYMBOL_DECALS) {
          chibi.activeSymbolDecals[key] = (decals[key] || 0.0) * weight;
        }
      }
    }
  }

  class IdleMicroTheater {
    constructor(player, options = {}) {
      this.player = player;
      this.enabled = options.enabled !== false;
      this.minIntervalSec = typeof options.minIntervalSec === "number" ? options.minIntervalSec : 38.0;
      this.maxIntervalSec = typeof options.maxIntervalSec === "number" ? options.maxIntervalSec : 75.0;
      this.cursorCooldownSec = typeof options.cursorCooldownSec === "number" ? options.cursorCooldownSec : 12.0;
      this.hoverTriggerSec = typeof options.hoverTriggerSec === "number" ? options.hoverTriggerSec : 3.0;
      this.nearRadiusPx = typeof options.nearRadiusPx === "number" ? options.nearRadiusPx : 180.0;
      this.rng = typeof options.rng === "function" ? options.rng : Math.random;

      this.idleTimer = 0.0;
      this.nextTriggerSec = this._pickInterval();
      this.lastCursorTriggerAt = -Infinity;
      this.hoverAccum = 0.0;
      this.lastCursor = null;
      this.shakeHistory = [];
    }

    _pickInterval() {
      return this.minIntervalSec + (this.maxIntervalSec - this.minIntervalSec) * this.rng();
    }

    setEnabled(flag) {
      this.enabled = Boolean(flag);
      if (!this.enabled && this.player && this.player.getCurrentPriorityRank() === PRIORITY_RANK.idle) {
        this.player.stop(0.25);
      }
    }

    _isBusy(state) {
      return Boolean(
        state.isSpeaking ||
        state.isGenerating ||
        state.isDragging ||
        state.hibernated ||
        state.companion_game
      );
    }

    reportCursor(x, y, faceX, faceY, nowSec, state = {}) {
      if (!this.enabled || this._isBusy(state)) {
        this.hoverAccum = 0.0;
        this.shakeHistory = [];
        return null;
      }

      const dx = x - faceX;
      const dy = y - faceY;
      const dist = Math.hypot(dx, dy);
      const t = Number(nowSec) || 0.0;

      if (dist > this.nearRadiusPx) {
        this.hoverAccum = 0.0;
        this.lastCursor = { x, y, t };
        this.shakeHistory = [];
        return null;
      }

      if (this.lastCursor) {
        const dt = Math.max(0.0, t - this.lastCursor.t);
        const vx = dt > 1e-4 ? x - this.lastCursor.x : 0.0;
        const speed = dt > 1e-4 ? Math.hypot(x - this.lastCursor.x, y - this.lastCursor.y) / dt : 0.0;

        if (speed < 45.0) {
          this.hoverAccum += dt;
        } else {
          this.hoverAccum = 0.0;
        }

        if (Math.abs(vx) >= 18.0) {
          const dir = vx > 0 ? 1 : -1;
          const prev = this.shakeHistory[this.shakeHistory.length - 1];
          if (!prev || prev.dir !== dir) {
            this.shakeHistory.push({ dir, t });
          }
          this.shakeHistory = this.shakeHistory.filter((item) => t - item.t <= 0.9);
        }

        if (t - this.lastCursorTriggerAt >= this.cursorCooldownSec) {
          if (this.shakeHistory.length >= 4) {
            this.shakeHistory = [];
            this.hoverAccum = 0.0;
            this.lastCursorTriggerAt = t;
            this.player.play("cursor_rapid_shake_startle", { isSpeaking: false });
            this.lastCursor = { x, y, t };
            return "cursor_rapid_shake_startle";
          }
          if (this.hoverAccum >= this.hoverTriggerSec) {
            this.hoverAccum = 0.0;
            this.lastCursorTriggerAt = t;
            this.player.play("cursor_curious_peek", { isSpeaking: false });
            this.lastCursor = { x, y, t };
            return "cursor_curious_peek";
          }
        }
      }

      this.lastCursor = { x, y, t };
      return null;
    }

    update(dt, state = {}) {
      const safeDt = Math.max(0.0, Number(dt) || 0.0);
      if (!this.enabled) return null;

      if (this._isBusy(state)) {
        this.idleTimer = 0.0;
        if (this.player && this.player.getCurrentPriorityRank() === PRIORITY_RANK.idle) {
          this.player.stop(0.25);
        }
        return null;
      }

      if (this.player && this.player.isPlaying()) {
        return null;
      }

      this.idleTimer += safeDt;
      if (this.idleTimer < this.nextTriggerSec) {
        return null;
      }

      this.idleTimer = 0.0;
      this.nextTriggerSec = this._pickInterval();

      const hour = typeof state.hour === "number" ? state.hour : new Date().getHours();
      const isLateNight = hour >= 23.0 || hour < 5.5;
      const chosen = isLateNight ? "late_night_drowsy_nod" : "idle_book_ponder_eureka";
      this.player.play(chosen, { isSpeaking: false });
      return chosen;
    }
  }

  function computeDayNightAmbient(dateOrHour, options = {}) {
    const enabled = options.enabled !== false;
    if (!enabled) {
      return {
        phase: "day",
        tintRGB: [1.0, 1.0, 1.0],
        propEmissiveGlow: 0.0,
        isNightBubbleTheme: false,
      };
    }

    const nightDimStrength = clamp(
      typeof options.nightDimStrength === "number" ? options.nightDimStrength : 1.0,
      0.0,
      1.5
    );
    const breathPhaseSec = Number(options.breathPhaseSec) || 0.0;

    let h = 12.0;
    if (dateOrHour instanceof Date) {
      h = dateOrHour.getHours() + dateOrHour.getMinutes() / 60.0 + dateOrHour.getSeconds() / 3600.0;
    } else if (typeof dateOrHour === "number" && Number.isFinite(dateOrHour)) {
      h = ((dateOrHour % 24.0) + 24.0) % 24.0;
    }

    const dayRGB = [1.0, 1.0, 1.0];
    const duskRGB = [1.02, 0.955, 0.9];
    const nightBaseRGB = [0.86, 0.89, 0.95];
    const nightRGB = [
      lerp(1.0, nightBaseRGB[0], nightDimStrength),
      lerp(1.0, nightBaseRGB[1], nightDimStrength),
      lerp(1.0, nightBaseRGB[2], nightDimStrength),
    ];

    let phase = "day";
    let tintRGB = dayRGB.slice();
    let baseGlow = 0.0;
    let isNightBubbleTheme = false;

    if (h >= 7.5 && h < 17.0) {
      phase = "day";
      tintRGB = dayRGB.slice();
      baseGlow = 0.0;
    } else if (h >= 17.0 && h < 18.5) {
      phase = "dusk";
      const k = smoothstep(17.0, 18.5, h);
      tintRGB = [lerp(dayRGB[0], duskRGB[0], k), lerp(dayRGB[1], duskRGB[1], k), lerp(dayRGB[2], duskRGB[2], k)];
      baseGlow = lerp(0.0, 0.35, k);
    } else if (h >= 18.5 && h < 22.5) {
      phase = h < 19.5 ? "dusk" : "night";
      const k = smoothstep(18.5, 22.5, h);
      tintRGB = [lerp(duskRGB[0], nightRGB[0], k), lerp(duskRGB[1], nightRGB[1], k), lerp(duskRGB[2], nightRGB[2], k)];
      baseGlow = lerp(0.35, 0.77, k);
      isNightBubbleTheme = h >= 19.5;
    } else if (h >= 22.5 || h < 5.5) {
      phase = "night";
      tintRGB = nightRGB.slice();
      baseGlow = 0.77 + Math.sin(breathPhaseSec * 1.4) * 0.15;
      isNightBubbleTheme = true;
    } else {
      phase = "dawn";
      const k = smoothstep(5.5, 7.5, h);
      tintRGB = [lerp(nightRGB[0], dayRGB[0], k), lerp(nightRGB[1], dayRGB[1], k), lerp(nightRGB[2], dayRGB[2], k)];
      baseGlow = lerp(0.77, 0.0, k);
      isNightBubbleTheme = h < 6.2;
    }

    return {
      phase,
      tintRGB,
      propEmissiveGlow: clamp(baseGlow, 0.0, 1.0),
      isNightBubbleTheme,
    };
  }

  return {
    EASING_PRESETS,
    PRIORITY_RANK,
    CHANNEL_LIMITS,
    BUILTIN_MOTIONS,
    cubicBezierEase,
    evaluateMotionAt,
    MotionTrackPlayer,
    IdleMicroTheater,
    renderSymbolDecals,
    computeDayNightAmbient,
  };
});
