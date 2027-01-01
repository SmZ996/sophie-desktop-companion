"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const motionSys = require("../web_25d/motion_player.js");
const schemaPath = path.resolve(__dirname, "..", "schemas", "sophie_rig_schema.json");
const schema = JSON.parse(fs.readFileSync(schemaPath, "utf8"));

function collectSchemaLimits() {
  const map = {};
  for (const sec of ["kinematic_channels", "expression_channels", "decal_channels"]) {
    const group = schema[sec] || {};
    for (const [k, v] of Object.entries(group)) {
      if (v && typeof v.min === "number" && typeof v.max === "number") {
        map[k] = { min: v.min, max: v.max };
      }
    }
  }
  return map;
}

test("01 cubicBezierEase endpoints, identity, symmetry, and overshoot", () => {
  assert.equal(motionSys.cubicBezierEase(0, 0.42, 0, 0.58, 1), 0);
  assert.equal(motionSys.cubicBezierEase(1, 0.42, 0, 0.58, 1), 1);
  assert.ok(Math.abs(motionSys.cubicBezierEase(0.37, 0, 0, 1, 1) - 0.37) < 1e-5);
  assert.ok(Math.abs(motionSys.cubicBezierEase(0.5, ...motionSys.EASING_PRESETS.easeInOut) - 0.5) < 1e-4);

  let maxVal = 0;
  for (let i = 1; i < 20; i++) {
    const y = motionSys.cubicBezierEase(i / 20, ...motionSys.EASING_PRESETS.easeOutBack);
    if (y > maxVal) maxVal = y;
  }
  assert.ok(maxVal > 1.0, "easeOutBack must overshoot above 1.0");
});

test("02 all 5 BUILTIN_MOTIONS comply with sophie_rig_schema.json at 60Hz", () => {
  const limits = collectSchemaLimits();
  const names = Object.keys(motionSys.BUILTIN_MOTIONS);
  assert.equal(names.length, 5);

  for (const name of names) {
    const clip = motionSys.BUILTIN_MOTIONS[name];
    const steps = Math.ceil(clip.duration * 60);
    for (let i = 0; i <= steps; i++) {
      const t = Math.min(clip.duration, i / 60);
      const snap = motionSys.evaluateMotionAt(clip, t);
      for (const [k, val] of Object.entries(snap.values)) {
        if (limits[k]) {
          assert.ok(val >= limits[k].min - 1e-6 && val <= limits[k].max + 1e-6, `${name}.${k} out of range at t=${t}: ${val}`);
        }
      }
      for (const [k, val] of Object.entries(snap.decals)) {
        if (limits[k]) {
          assert.ok(val >= limits[k].min - 1e-6 && val <= limits[k].max + 1e-6, `${name}.${k} out of range at t=${t}: ${val}`);
        }
      }
      for (const eye of ["happyL", "happyR"]) {
        const states = [];
        if (snap.values[eye] > 0.5) states.push(eye);
        if (snap.values.calmLid > 0.5) states.push("calmLid");
        if (snap.values.blinkOverride > 0.5) states.push("blinkOverride");
        if (snap.values.halfLid > 0.75) states.push("halfLid");
        assert.ok(states.length <= 1, `${name} eyelid mutex conflict at t=${t}: ${states.join(",")}`);
      }
    }

    if (clip.loop) {
      const s0 = motionSys.evaluateMotionAt(clip, 0);
      const s1 = motionSys.evaluateMotionAt(clip, clip.duration - 1e-9);
      for (const k of Object.keys(clip.tracks)) {
        if (k in s0.values) {
          assert.ok(Math.abs(s0.values[k] - s1.values[k]) <= 1e-3, `${name} loop mismatch on ${k}`);
        }
        if (k in s0.decals) {
          assert.ok(Math.abs(s0.decals[k] - s1.decals[k]) <= 1e-3, `${name} loop mismatch on ${k}`);
        }
      }
    }
  }
});

test("03 MotionTrackPlayer smooth blend_in and blend_out weights", () => {
  const player = new motionSys.MotionTrackPlayer();
  assert.equal(player.play("cursor_curious_peek"), true);

  const f0 = player.update(0.0);
  assert.ok(f0 !== null);
  assert.equal(f0.weight, 0.0);

  const fMid = player.update(1.5);
  assert.ok(fMid.weight > 0.99);

  const fTail = player.update(2.45);
  assert.ok(fTail !== null);
  assert.ok(fTail.weight < 0.2, `expected fade-out weight < 0.2, got ${fTail.weight}`);

  const fEnd = player.update(0.2);
  assert.equal(fEnd, null);
});

test("04 priority preemption and yielding", () => {
  const player = new motionSys.MotionTrackPlayer();
  assert.equal(player.play("cursor_curious_peek"), true); // reaction
  assert.equal(player.play("idle_book_ponder_eureka"), false); // idle yields to reaction
  assert.equal(player.getActiveMotionId(), "cursor_curious_peek");

  const overrideClip = Object.assign({}, motionSys.BUILTIN_MOTIONS.gentle_beat_sway, {
    motion_id: "test_override",
    priority: "override",
  });
  assert.equal(player.play(overrideClip), true);
  assert.equal(player.getActiveMotionId(), "test_override");
});

test("05 lipsync_override_mouth yields mouthShape while speaking", () => {
  const player = new motionSys.MotionTrackPlayer();
  const mockEngine = {
    headSpring: { tx: 0, ty: 0 },
    hipSpring: { tx: 0 },
    bodyBounceSpring: { ty: 0 },
    smoothedMouthOpen: 0.45,
    expState: { mouthShape: "closed" },
  };
  player.play("cursor_curious_peek");
  player.update(1.5, { fullEngine: mockEngine, currentForm: "full", isSpeaking: true });
  assert.equal(mockEngine.expState.mouthShape, "closed");

  mockEngine.smoothedMouthOpen = 0.0;
  player.update(0.1, { fullEngine: mockEngine, currentForm: "full", isSpeaking: false });
  assert.equal(mockEngine.expState.mouthShape, "cat");
});

test("06 ext.* channels backward-compatibility on legacy mock engine", () => {
  const clip = {
    motion_id: "ext_test",
    version: "1.0",
    target_form: "full",
    duration: 2.0,
    loop: false,
    priority: "ambient",
    blend_in: 0.1,
    blend_out: 0.1,
    lipsync_override_mouth: true,
    optional_ext_channels: ["ext.part.earring.rot", "ext.prop.teacup.opacity"],
    tracks: {
      "ext.part.earring.rot": [
        { t: 0.0, v: 0.0, ease: "linear" },
        { t: 2.0, v: 0.4, ease: "linear" },
      ],
      "ext.prop.teacup.opacity": [
        { t: 0.0, v: 0.0, ease: "linear" },
        { t: 2.0, v: 1.0, ease: "linear" },
      ],
    },
  };
  const mockEngine = { headSpring: { tx: 0, ty: 0 }, expState: {} };
  const player = new motionSys.MotionTrackPlayer();
  assert.equal(player.play(clip), true);
  const frame = player.update(1.0, { fullEngine: mockEngine, currentForm: "full" });
  assert.ok(Math.abs(frame.snapshot.extChannels["ext.part.earring.rot"] - 0.2) < 1e-4);
  assert.ok(Math.abs(frame.snapshot.extChannels["ext.prop.teacup.opacity"] - 0.5) < 1e-4);
});

test("07 IdleMicroTheater cursor hover triggers peek and respects cooldown", () => {
  const player = new motionSys.MotionTrackPlayer();
  const theater = new motionSys.IdleMicroTheater(player, { hoverTriggerSec: 3.0, cursorCooldownSec: 12.0 });

  assert.equal(theater.reportCursor(100, 100, 150, 120, 0.0), null);
  assert.equal(theater.reportCursor(102, 100, 150, 120, 1.5), null);
  const triggered = theater.reportCursor(103, 101, 150, 120, 3.2);
  assert.equal(triggered, "cursor_curious_peek");

  // Inside cooldown: must not re-trigger
  assert.equal(theater.reportCursor(104, 101, 150, 120, 7.0), null);
});

test("08 IdleMicroTheater rapid cursor shake triggers startle with exclaimMark", () => {
  const player = new motionSys.MotionTrackPlayer();
  const theater = new motionSys.IdleMicroTheater(player, { cursorCooldownSec: 12.0 });

  theater.reportCursor(100, 100, 120, 120, 0.0);
  theater.reportCursor(150, 100, 120, 120, 0.1);
  theater.reportCursor(90, 100, 120, 120, 0.2);
  theater.reportCursor(160, 100, 120, 120, 0.3);
  const res = theater.reportCursor(85, 100, 120, 120, 0.4);
  assert.equal(res, "cursor_rapid_shake_startle");

  const f = player.update(0.25);
  assert.ok(f.snapshot.decals.exclaimMark > 0.5);
});

test("09 IdleMicroTheater busy guard suppresses idle and stops active idle", () => {
  const player = new motionSys.MotionTrackPlayer();
  const theater = new motionSys.IdleMicroTheater(player, { minIntervalSec: 1.0, maxIntervalSec: 1.0 });

  assert.equal(theater.update(5.0, { isSpeaking: true, hour: 14 }), null);
  assert.equal(theater.update(5.0, { companion_game: true, hour: 14 }), null);
  assert.equal(theater.update(5.0, { hibernated: true, hour: 14 }), null);

  assert.equal(theater.update(2.0, { hour: 14 }), "idle_book_ponder_eureka");
  assert.equal(player.isPlaying(), true);

  // Speaking interrupts active idle smoothly
  theater.update(0.1, { isSpeaking: true, hour: 14 });
  assert.equal(player.active.stopping, true);
});

test("10 computeDayNightAmbient 24h continuity and disabled fallback", () => {
  const noon = motionSys.computeDayNightAmbient(12.0);
  assert.equal(noon.phase, "day");
  assert.deepEqual(noon.tintRGB, [1, 1, 1]);
  assert.equal(noon.propEmissiveGlow, 0);
  assert.equal(noon.isNightBubbleTheme, false);

  const dusk = motionSys.computeDayNightAmbient(18.5);
  assert.ok(dusk.tintRGB[0] > dusk.tintRGB[2], "dusk should be warm-tinted");

  const night = motionSys.computeDayNightAmbient(2.0, { breathPhaseSec: 1.0 });
  assert.equal(night.phase, "night");
  assert.ok(night.propEmissiveGlow > 0.6);
  assert.equal(night.isNightBubbleTheme, true);

  const off = motionSys.computeDayNightAmbient(2.0, { enabled: false });
  assert.equal(off.phase, "day");
  assert.deepEqual(off.tintRGB, [1, 1, 1]);
  assert.equal(off.propEmissiveGlow, 0);
  assert.equal(off.isNightBubbleTheme, false);

  // Per-minute continuity check over 24 hours
  let prev = motionSys.computeDayNightAmbient(0.0);
  for (let m = 1; m < 1440; m++) {
    const cur = motionSys.computeDayNightAmbient(m / 60.0);
    for (let c = 0; c < 3; c++) {
      assert.ok(Math.abs(cur.tintRGB[c] - prev.tintRGB[c]) < 0.02, `step jump at minute ${m} ch ${c}`);
    }
    prev = cur;
  }
});

test("11. Real Sophie25DEngine setActionMode / mouthWeights mapping & clean residual reset on clip completion", () => {
  const player = new motionSys.MotionTrackPlayer();
  let lastActionMode = null;
  const realShapeEngine = {
    headSpring: { tx: 0, ty: 0 },
    hipSpring: { tx: 0 },
    bodyBounceSpring: { ty: 0 },
    smoothedMouthOpen: 0,
    expState: { irisScale: 1.0, halfLid: 0.0, starEyes: 0.0 },
    mouthWeights: { closed: 1.0, cat: 0.0, o: 0.0, pout: 0.0 },
    setActionMode(m) {
      lastActionMode = m;
    },
    setGaze() {},
  };

  assert.equal(player.play("idle_book_ponder_eureka"), true);
  player.update(3.3, { fullEngine: realShapeEngine, currentForm: "full", isSpeaking: false });
  assert.equal(lastActionMode, "book");
  assert.ok(realShapeEngine.activeSymbolDecals.alchemyBulb > 0.5);

  // Higher-priority reaction clip preempts idle and maps mouthShape -> mouthWeights.cat + irisScale + zoom
  assert.equal(player.play("cursor_curious_peek"), true);
  player.update(1.4, { fullEngine: realShapeEngine, currentForm: "full", isSpeaking: false });
  assert.ok(realShapeEngine.expState.irisScale > 1.04);
  assert.ok(realShapeEngine.mouthWeights.cat > 0.5);
  assert.ok(realShapeEngine.motionTrackOffsets !== null);
  assert.ok(realShapeEngine.motionCameraTransform.zoomMul > 1.02);

  // Advance past duration (4.0s) -> residual offsets, camera transform, and symbol decals reset cleanly
  player.update(3.0, { fullEngine: realShapeEngine, currentForm: "full", isSpeaking: false });
  assert.equal(player.isPlaying(), false);
  assert.equal(realShapeEngine.motionTrackOffsets, null);
  assert.equal(realShapeEngine.motionCameraTransform, null);
  assert.equal(realShapeEngine.activeSymbolDecals, null);
});
