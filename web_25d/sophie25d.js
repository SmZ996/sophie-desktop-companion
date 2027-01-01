/**
 * Sophie Neuenmuller (A17 Full-Body Stage 1A.1 Benchmark) Pure WebGL2 2.5D Engine & AvatarAdapter
 * - Premultiplied-alpha WebGL2 pipeline (zero dark/white halo on transparent windows)
 * - Zero-Discontinuity Continuous Full-Body Kinematic Chain:
 *   Planted Boots -> Cushioning Knees -> Coupled Thighs/Pelvis/Skirt -> Ribcage/Coat -> Flexible Neck -> 4K Head
 * - 5 Seamless Alchemy & Companion Postures:
 *   "idle" | "behind" (Hands Behind Back Lean-In) | "flask" (Swirling Glowing Alchemy Flask) | "staff" (Rigid Winged Staff) | "book" (Reading Recipe Book)
 * - 100% Rigid Euclidean Prop Transform for Staff & Glass Flask (zero spire/bulb stretching or shearing!)
 * - 5-Dimensional Decoupled 12-Expression Rig:
 *   4-DOF Independent Brows + Real-Time Iris Scaling (0.72x~1.22x) + Analog Half-Moon Eyelids + 6 Clean Mouths + Anime Alchemy Decals
 * - Exposes window.sophieAvatar implementing the unified AvatarAdapter contract
 */
(function () {
  "use strict";

  const VERT_SRC = `#version 300 es
  precision highp float;
  layout(location = 0) in vec2 aPos;
  layout(location = 1) in vec2 aUV;

  uniform vec2 uCanvasSize;
  uniform vec2 uWorldCenter;
  uniform vec2 uViewOffset;
  uniform float uViewScale;
  uniform vec2 uBlinkScale;
  uniform vec2 uBlinkPivot;

  out vec2 vUV;
  out vec2 vWorldPos;

  void main() {
    vUV = aUV;
    vWorldPos = aPos;
    vec2 warped = (aPos - uBlinkPivot) * uBlinkScale + uBlinkPivot;
    vec2 screenPos = (warped - uWorldCenter) * uViewScale + uViewOffset;
    vec2 ndc = (screenPos / uCanvasSize) * 2.0 - 1.0;
    gl_Position = vec4(ndc.x, -ndc.y, 0.0, 1.0);
  }
  `;

  const FRAG_SRC = `#version 300 es
  precision highp float;
  in vec2 vUV;
  in vec2 vWorldPos;

  uniform sampler2D uTex;
  uniform sampler2D uEyeMaskTex;
  uniform float uOpacity;
  uniform int uUseEyeClip;
  uniform vec2 uEyeOrigin;
  uniform vec2 uEyeAxisU;
  uniform vec2 uEyeAxisV;
  uniform float uEyeClipSquash;
  uniform float uBlushBoost;
  uniform vec2 uCheekLeft;
  uniform vec2 uCheekRight;
  uniform vec2 uHeadShift;
  uniform float uTeleportFlash;
  uniform vec3 uAmbientTint;
  uniform float uPropEmissiveGlow;
  uniform int uWireframe;

  out vec4 fragColor;

  void main() {
    if (uWireframe == 1) {
      fragColor = vec4(0.25, 0.95, 0.72, 0.52);
      return;
    }

    vec4 texel = texture(uTex, vUV);
    float maskAlpha = 1.0;

    if (uUseEyeClip == 1) {
      vec2 relEye = vWorldPos - uEyeOrigin;
      float uLen2 = max(1.0, dot(uEyeAxisU, uEyeAxisU));
      float vLen2 = max(1.0, dot(uEyeAxisV, uEyeAxisV));
      vec2 maskUV = vec2(dot(relEye, uEyeAxisU) / uLen2, dot(relEye, uEyeAxisV) / vLen2);
      maskUV.y = (maskUV.y - 0.55) / max(0.22, 1.0 - uEyeClipSquash * 0.68) + 0.55;
      if (maskUV.x < 0.0 || maskUV.x > 1.0 || maskUV.y < 0.0 || maskUV.y > 1.0) {
        maskAlpha = 0.0;
      } else {
        maskAlpha = texture(uEyeMaskTex, maskUV).a;
      }
    }

    // Soft watercolor rose blush glow on head_base cheeks
    if (uBlushBoost > 0.001 && texel.a > 0.05) {
      vec2 cL = uCheekLeft + uHeadShift;
      vec2 cR = uCheekRight + uHeadShift;
      float dL = length((vWorldPos - cL) / vec2(43.0, 27.0));
      float dR = length((vWorldPos - cR) / vec2(43.0, 27.0));
      float glow = max(smoothstep(1.0, 0.05, dL), smoothstep(1.0, 0.05, dR)) * uBlushBoost;
      vec3 targetRose = vec3(0.96, 0.49, 0.56) * texel.a;
      texel.rgb = mix(texel.rgb, targetRose, glow * 0.36);
    }

    // Golden-cyan alchemical starlight shimmer during blink-teleport
    if (uTeleportFlash > 0.001 && texel.a > 0.01) {
      vec3 alchemyGlow = vec3(1.0, 0.91, 0.62) * texel.a;
      texel.rgb = mix(texel.rgb, alchemyGlow, clamp(uTeleportFlash, 0.0, 0.92));
    }

    // Premultiplied-alpha-safe Day/Night ambient tint & nighttime prop emissive breathing glow
    texel.rgb = clamp(texel.rgb * uAmbientTint, vec3(0.0), vec3(texel.a));
    if (uPropEmissiveGlow > 0.001 && texel.a > 0.01) {
      vec3 propGlow = vec3(1.0, 0.90, 0.62) * texel.a;
      texel.rgb = clamp(texel.rgb + propGlow * (uPropEmissiveGlow * 0.24), vec3(0.0), vec3(texel.a));
    }

    fragColor = texel * (uOpacity * maskAlpha);
  }
  `;

  // ===========================================================================
  // 5-Dimensional Decoupled 12-Expression Parameter Table (Exceeding Kurisu 04)
  // ===========================================================================
  const EXPRESSION_PRESETS = {
    normal: {
      irisScale: 1.00,
      browYL: 0.0, browYR: 0.0, browX: 0.0, browAngL: 0.0, browAngR: 0.0, browArch: 0.0,
      halfLid: 0.0, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "closed", smileCurve: 0.3,
      blush: 0.0, starEyes: 0.0, blushLines: 0.0, teardrops: 0.0, sweatDrop: 0.0,
    },
    happy: {
      irisScale: 1.06,
      browYL: -2.8, browYR: -2.8, browX: 0.0, browAngL: -0.06, browAngR: -0.06, browArch: 2.2,
      halfLid: 0.0, happyL: 1.0, happyR: 1.0, calmLid: 0.0,
      mouth: "closed", smileCurve: 2.4,
      blush: 0.68, starEyes: 0.0, blushLines: 0.25, teardrops: 0.0, sweatDrop: 0.0,
    },
    wink: {
      irisScale: 1.06,
      browYL: -2.4, browYR: 1.2, browX: 0.0, browAngL: 0.04, browAngR: -0.08, browArch: 1.6,
      halfLid: 0.0, happyL: 0.0, happyR: 1.0, calmLid: 0.0,
      mouth: "cat", smileCurve: 1.8,
      blush: 0.55, starEyes: 0.25, blushLines: 0.0, teardrops: 0.0, sweatDrop: 0.0,
    },
    soft: {
      irisScale: 1.07,
      browYL: 0.6, browYR: 0.6, browX: -1.0, browAngL: -0.13, browAngR: -0.13, browArch: 0.8,
      halfLid: 0.52, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "closed", smileCurve: 1.6,
      blush: 0.62, starEyes: 0.0, blushLines: 0.0, teardrops: 0.0, sweatDrop: 0.0,
    },
    shy: {
      irisScale: 1.09,
      browYL: 1.6, browYR: 1.6, browX: 1.8, browAngL: -0.22, browAngR: -0.22, browArch: -0.6,
      halfLid: 0.24, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "pout", smileCurve: -1.0,
      blush: 1.22, starEyes: 0.0, blushLines: 1.0, teardrops: 0.0, sweatDrop: 0.0,
    },
    excited: {
      irisScale: 1.18,
      browYL: -5.6, browYR: -5.6, browX: 0.0, browAngL: 0.04, browAngR: 0.04, browArch: 3.0,
      halfLid: 0.0, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "o", smileCurve: 1.5,
      blush: 0.82, starEyes: 1.0, blushLines: 0.72, teardrops: 0.0, sweatDrop: 0.0,
    },
    thinking: {
      irisScale: 0.96,
      browYL: -4.4, browYR: 2.6, browX: 1.6, browAngL: -0.06, browAngR: 0.18, browArch: 1.0,
      halfLid: 0.34, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "o", smileCurve: -0.4,
      blush: 0.10, starEyes: 0.0, blushLines: 0.0, teardrops: 0.0, sweatDrop: 0.0,
    },
    surprised: {
      irisScale: 1.14,
      browYL: -6.4, browYR: -6.4, browX: -1.2, browAngL: -0.08, browAngR: -0.08, browArch: 3.2,
      halfLid: 0.0, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "o", smileCurve: 0.0,
      blush: 0.25, starEyes: 0.35, blushLines: 0.0, teardrops: 0.0, sweatDrop: 0.0,
    },
    shocked: {
      irisScale: 0.74,
      browYL: -3.2, browYR: -3.2, browX: 2.2, browAngL: -0.24, browAngR: -0.24, browArch: 1.2,
      halfLid: 0.0, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "o", smileCurve: -1.4,
      blush: 0.12, starEyes: 0.0, blushLines: 0.0, teardrops: 0.0, sweatDrop: 1.0,
    },
    speechless: {
      irisScale: 0.79,
      browYL: 3.4, browYR: 3.4, browX: 2.4, browAngL: 0.08, browAngR: 0.08, browArch: -1.6,
      halfLid: 1.0, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "pout", smileCurve: -1.2,
      blush: 0.15, starEyes: 0.0, blushLines: 0.0, teardrops: 0.0, sweatDrop: 1.0,
    },
    pout: {
      irisScale: 0.92,
      browYL: 2.2, browYR: 2.2, browX: 2.6, browAngL: -0.26, browAngR: -0.26, browArch: -1.0,
      halfLid: 0.18, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "pout", smileCurve: -1.8,
      blush: 0.78, starEyes: 0.0, blushLines: 0.45, teardrops: 1.0, sweatDrop: 0.0,
    },
    proud: {
      irisScale: 1.04,
      browYL: -2.4, browYR: -1.2, browX: 1.2, browAngL: 0.15, browAngR: 0.12, browArch: 1.5,
      halfLid: 0.48, happyL: 0.0, happyR: 0.0, calmLid: 0.0,
      mouth: "cat", smileCurve: 2.0,
      blush: 0.48, starEyes: 0.0, blushLines: 0.0, teardrops: 0.0, sweatDrop: 0.0,
    },
    calm: {
      irisScale: 1.00,
      browYL: 1.0, browYR: 1.0, browX: 0.0, browAngL: -0.06, browAngR: -0.06, browArch: 0.0,
      halfLid: 0.0, happyL: 0.0, happyR: 0.0, calmLid: 1.0,
      mouth: "closed", smileCurve: 0.8,
      blush: 0.25, starEyes: 0.0, blushLines: 0.0, teardrops: 0.0, sweatDrop: 0.0,
    },
  };

  const ACTION_MODES = ["idle", "akimbo", "behind", "flask", "staff", "book"];

  class DampedSpring2D {
    constructor(stiffness, damping) {
      this.k = stiffness;
      this.c = damping;
      this.x = 0;
      this.y = 0;
      this.vx = 0;
      this.vy = 0;
      this.tx = 0;
      this.ty = 0;
    }
    step(dt) {
      const ax = (this.tx - this.x) * this.k - this.vx * this.c;
      const ay = (this.ty - this.y) * this.k - this.vy * this.c;
      this.vx += ax * dt;
      this.vy += ay * dt;
      this.x += this.vx * dt;
      this.y += this.vy * dt;
    }
    impulse(ix, iy) {
      this.vx += ix;
      this.vy += iy;
    }
  }

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function smoothstep(e0, e1, x) {
    const t = clamp((x - e0) / (e1 - e0), 0, 1);
    return t * t * (3 - 2 * t);
  }

  class Sophie25DEngine {
    constructor(canvas, fxCanvas) {
      this.canvas = canvas;
      this.fxCanvas = fxCanvas || null;
      this.fxCtx = fxCanvas ? fxCanvas.getContext("2d") : null;

      const gl = canvas.getContext("webgl2", {
        alpha: true,
        premultipliedAlpha: true,
        antialias: true,
        powerPreference: "high-performance",
      });
      if (!gl) {
        throw new Error("当前浏览器环境未开启 WebGL2 支持");
      }
      this.gl = gl;
      this.manifest = null;
      this.worldW = 1728;
      this.worldH = 2304;
      this.layers = new Map();
      this.drawOrder = [];
      this.partOpacityOverrides = new Map();

      // View, Zoom Modes & Horizontal Roam Slot (-1 = Left, 0 = Center, +1 = Right)
      this.baseViewScale = 0.42;
      this.viewScale = 0.42;
      this.dynamicZoomMul = 1.0;
      this.viewOffset = [0, 0];
      this.panUserOffset = [0, 0];
      this.closeupMode = false;
      this.legZoomMode = false;
      this.roamSlot = 0;
      this.roamNormX = 0;

      // 6 Persistent Action Posture Modes + Transient Raised-Hand Greet Wave Overlay
      this.actionMode = "idle";
      this.modeWeights = { idle: 1, akimbo: 0, behind: 0, flask: 0, staff: 0, book: 0 };
      this.greetWeight = 0;
      this.greetWavePhase = 0;
      this.staffFloatPhase = 0;
      this.staffFlourishTimer = 0;
      this.staffFlourishDur = 1.45;
      this.flaskSwirlPhase = 0;
      this.flaskPuffTimer = 0;
      this.bookReadTimer = 0;
      this._liveOrbWorld = [1306, 314];
      this._liveFlaskBulbWorld = [1332, 698];
      this._liveFlaskMouthWorld = [1296, 556];

      // Alchemy Blink-Teleport state machine & VFX particles
      this.teleportState = null;
      this.blinkScale = [1, 1];
      this.teleportFlash = 0;
      this.teleportOpacity = 1;
      this.fxParticles = [];
      this.fxRings = [];
      this._fxVisible = false;
      this.autoRoam = false;
      this.roamIntervalSec = 600;
      this.autoRoamMoveTimer = 600;
      this.autoPostureTimer = 24.0;
      this.onStateChange = null;
      this.onExpressionChange = null;

      // Tuning sliders
      this.parallaxStrength = 1.0;
      this.physicsStrength = 1.0;
      this.windStrength = 0.35;
      this.autoGaze = true;
      this.autoBlink = true;
      this.wireframe = false;

      // KYS Lab Toggles
      this.kysEyeMode = true;
      this.kysDepthMode = true;
      this.timeScale = 1.0;
      this.depthGrid = null;
      this.depthGridW = 288;
      this.depthGridH = 384;

      // Normalized target gaze (-1..1)
      this.targetGazeX = 0;
      this.targetGazeY = 0;
      this.curGazeX = 0;
      this.curGazeY = 0;

      // 120Hz normalized damped springs (including full-body hip/pelvis spring!)
      this.hipSpring = new DampedSpring2D(36.0, 9.5);
      this.headSpring = new DampedSpring2D(46.0, 11.5);
      this.bangsSpring = new DampedSpring2D(70.0, 8.2);
      this.backHairSpring = new DampedSpring2D(38.0, 5.8);
      this.sideLocksSpring = new DampedSpring2D(80.0, 7.2);
      this.coatSpring = new DampedSpring2D(40.0, 6.2);
      this.skirtSpring = new DampedSpring2D(52.0, 7.2);
      this.pendantSpring = new DampedSpring2D(95.0, 8.0);
      this.bodyBounceSpring = new DampedSpring2D(68.0, 9.2);

      // KYS Eye Law 4 & Law 5 micro-springs
      this.pupilSpring = new DampedSpring2D(340.0, 17.0);
      this.catchlightSpring = new DampedSpring2D(430.0, 14.2);
      this.lashFlutterSpring = new DampedSpring2D(460.0, 13.5);
      this.bellRollCharge = 0;
      this._prevLidClosedState = false;

      // Natural Blink State Machine
      this.blinkTimer = 2.4;
      this.blinkPhase = -1;
      this.blinkValue = 0;

      // 5-Dimensional Interpolated Live Expression State + Optional Manual Pupil Scale Override
      this.currentExpression = "normal";
      this.manualPupilScale = null; // null = auto driven by expression preset
      this.expState = {
        irisScale: 1.0,
        browYL: 0.0,
        browYR: 0.0,
        browX: 0.0,
        browAngL: 0.0,
        browAngR: 0.0,
        browArch: 0.0,
        halfLid: 0.0,
        happyL: 0.0,
        happyR: 0.0,
        calmLid: 0.0,
        smileCurve: 0.3,
        blush: 0.0,
        starEyes: 0.0,
        blushLines: 0.0,
        teardrops: 0.0,
        sweatDrop: 0.0,
      };
      this.mouthWeights = { closed: 1, cat: 0, o: 0, pout: 0 };

      // One-shot full-body motion state + subtle autonomous idle habit timer
      this.activeMotion = null;
      this.idleHabitTimer = 5.5;
      this.leanSideSign = 1;

      // Top-layer 3-Stage Mouth LipSync Override
      this.manualMouthOpen = 0;
      this.audioMouthOpen = 0;
      this.smoothedMouthOpen = 0;
      this.mouthForm = 0.2;

      // Timing, Adaptive Dual-Frequency Pacing (120Hz active / 30Hz quiet idle) & FPS
      this.time = 0;
      this.physAccum = 0;
      this.lastRafTs = 0;
      this.lastRenderTs = 0;
      this.deterministicMode = false;
      this.fpsFrames = 0;
      this.fpsAccum = 0;
      this.currentFps = 60;
      this.isDesktopHost =
        Boolean(window.sophieDesktop && window.sophieDesktop.isDesktopHost) ||
        new URLSearchParams(window.location.search).get("desktop") === "1";
      this.fpsMode = "adaptive"; // "adaptive" | "high" | "low"
      this.hibernated = false;
      this.isHoveredOrDragging = false;
      this.activeBoostTimer = 3.0;
      this.onDesktopTeleportJump = null;

      // Audio lip-sync state
      this.audioCtx = null;
      this.analyser = null;
      this.audioSource = null;
      this.audioTimeData = null;
      this.demoSpeakingTimer = null;
      this.isDemoSpeaking = false;

      // Stage 1B Dual-Form Morph & Chibi Co-Scheduling Hooks
      this.fullFormActive = true;
      this.morphOpacity = 1.0;
      this.morphScale = [1.0, 1.0];
      this.morphFlash = 0.0;
      this.onPreUpdateTick = null;
      this.onFrameTick = null;

      // Stage 4 Declarative Motion Track & Day/Night Ambient Shader State
      this.ambientTint = [1.0, 1.0, 1.0];
      this.propEmissiveGlow = 0.0;
      this.motionTrackOffsets = null;
      this.motionTrackRollOffset = 0.0;
      this.motionCameraTransform = null;
      this.motionExpOverrides = null;
      this.activeSymbolDecals = null;
      this.externalSymbolDecals = null;
      this.externalSymbolAnchor = null;

      this._initShaders();
    }

    _compileShader(type, src) {
      const gl = this.gl;
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        const log = gl.getShaderInfoLog(sh);
        gl.deleteShader(sh);
        throw new Error("Shader compile error: " + log);
      }
      return sh;
    }

    _initShaders() {
      const gl = this.gl;
      const vs = this._compileShader(gl.VERTEX_SHADER, VERT_SRC);
      const fs = this._compileShader(gl.FRAGMENT_SHADER, FRAG_SRC);
      const prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        throw new Error("Program link error: " + gl.getProgramInfoLog(prog));
      }
      this.program = prog;
      this.uniforms = {
        uCanvasSize: gl.getUniformLocation(prog, "uCanvasSize"),
        uWorldCenter: gl.getUniformLocation(prog, "uWorldCenter"),
        uViewOffset: gl.getUniformLocation(prog, "uViewOffset"),
        uViewScale: gl.getUniformLocation(prog, "uViewScale"),
        uBlinkScale: gl.getUniformLocation(prog, "uBlinkScale"),
        uBlinkPivot: gl.getUniformLocation(prog, "uBlinkPivot"),
        uTex: gl.getUniformLocation(prog, "uTex"),
        uEyeMaskTex: gl.getUniformLocation(prog, "uEyeMaskTex"),
        uOpacity: gl.getUniformLocation(prog, "uOpacity"),
        uUseEyeClip: gl.getUniformLocation(prog, "uUseEyeClip"),
        uEyeOrigin: gl.getUniformLocation(prog, "uEyeOrigin"),
        uEyeAxisU: gl.getUniformLocation(prog, "uEyeAxisU"),
        uEyeAxisV: gl.getUniformLocation(prog, "uEyeAxisV"),
        uEyeClipSquash: gl.getUniformLocation(prog, "uEyeClipSquash"),
        uBlushBoost: gl.getUniformLocation(prog, "uBlushBoost"),
        uCheekLeft: gl.getUniformLocation(prog, "uCheekLeft"),
        uCheekRight: gl.getUniformLocation(prog, "uCheekRight"),
        uHeadShift: gl.getUniformLocation(prog, "uHeadShift"),
        uTeleportFlash: gl.getUniformLocation(prog, "uTeleportFlash"),
        uAmbientTint: gl.getUniformLocation(prog, "uAmbientTint"),
        uPropEmissiveGlow: gl.getUniformLocation(prog, "uPropEmissiveGlow"),
        uWireframe: gl.getUniformLocation(prog, "uWireframe"),
      };
    }

    _disposeLayerList(list) {
      const gl = this.gl;
      if (!gl || !Array.isArray(list)) return;
      for (const item of list) {
        if (!item) continue;
        if (item.tex) gl.deleteTexture(item.tex);
        if (item.vao) gl.deleteVertexArray(item.vao);
        if (item.lineVao) gl.deleteVertexArray(item.lineVao);
        if (item.posBuf) gl.deleteBuffer(item.posBuf);
        if (item.uvBuf) gl.deleteBuffer(item.uvBuf);
        if (item.ebo) gl.deleteBuffer(item.ebo);
        if (item.lineEbo) gl.deleteBuffer(item.lineEbo);
      }
    }

    async loadManifest(url) {
      const rawUrl = String(url || "assets/skins/sophie_a17_full/manifest.json?v=24");
      const cleanBase = rawUrl.split("?")[0];
      const cacheQuery = rawUrl.includes("?") ? rawUrl.substring(rawUrl.indexOf("?")) : "?v=24";
      if (this.currentManifestBase === cleanBase && this.drawOrder && this.drawOrder.length > 0) {
        return;
      }

      const resp = await fetch(rawUrl);
      if (!resp.ok) throw new Error("无法加载图层清单: " + resp.status);
      const nextManifest = await resp.json();

      // Load all new GPU textures/meshes & depth map in background BEFORE swapping drawOrder -> 0-frame flicker!
      const loadPromises = nextManifest.layers.map((meta) => this._loadLayer(meta, cacheQuery));
      const loaded = await Promise.all(loadPromises);
      loaded.sort((a, b) => a.meta.zIndex - b.meta.zIndex);

      const depthUrl = (nextManifest.depthMap || "assets/skins/sophie_a17_full/depth_map.png") + cacheQuery;
      await this._loadDepthMap(depthUrl);

      const prevOrder = this.drawOrder ? this.drawOrder.slice() : [];
      this.manifest = nextManifest;
      this.currentManifestBase = cleanBase;
      this.worldW = this.manifest.canvasWidth || 1728;
      this.worldH = this.manifest.canvasHeight || 2304;
      this.drawOrder = loaded;
      this.layers.clear();
      for (const item of loaded) {
        this.layers.set(item.meta.id, item);
      }
      this._disposeLayerList(prevOrder);
      this._deformAllMeshes(0);
      this.resize();
    }

    _loadDepthMap(url) {
      return new Promise((resolve) => {
        const img = new Image();
        img.onload = () => {
          const gw = this.depthGridW;
          const gh = this.depthGridH;
          const off = document.createElement("canvas");
          off.width = gw;
          off.height = gh;
          const ctx = off.getContext("2d", { willReadFrequently: true });
          ctx.drawImage(img, 0, 0, gw, gh);
          const data = ctx.getImageData(0, 0, gw, gh).data;
          const grid = new Float32Array(gw * gh);
          for (let i = 0; i < gw * gh; i++) {
            const lum = data[i * 4] / 255.0;
            grid[i] = -0.42 + lum * 1.60;
          }
          this.depthGrid = grid;
          resolve(true);
        };
        img.onerror = () => {
          this.depthGrid = null;
          resolve(false);
        };
        img.src = url;
      });
    }

    _sampleDepth(wx, wy) {
      if (!this.depthGrid) return null;
      const gw = this.depthGridW;
      const gh = this.depthGridH;
      const fx = clamp((wx / this.worldW) * (gw - 1), 0, gw - 1.001);
      const fy = clamp((wy / this.worldH) * (gh - 1), 0, gh - 1.001);
      const x0 = Math.floor(fx);
      const y0 = Math.floor(fy);
      const tx = fx - x0;
      const ty = fy - y0;
      const r0 = y0 * gw;
      const r1 = (y0 + 1) * gw;
      return lerp(
        lerp(this.depthGrid[r0 + x0], this.depthGrid[r0 + x0 + 1], tx),
        lerp(this.depthGrid[r1 + x0], this.depthGrid[r1 + x0 + 1], tx),
        ty
      );
    }

    _loadLayer(meta, cacheQuery = "?v=24") {
      return new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => {
          const gl = this.gl;
          const tex = gl.createTexture();
          gl.bindTexture(gl.TEXTURE_2D, tex);
          gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
          gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
          gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
          gl.generateMipmap(gl.TEXTURE_2D);

          const hitW = Math.max(4, Math.round(meta.w / 4));
          const hitH = Math.max(4, Math.round(meta.h / 4));
          const off = document.createElement("canvas");
          off.width = hitW;
          off.height = hitH;
          const octx = off.getContext("2d", { willReadFrequently: true });
          octx.drawImage(img, 0, 0, hitW, hitH);
          const imgData = octx.getImageData(0, 0, hitW, hitH).data;
          const alphaGrid = new Uint8Array(hitW * hitH);
          for (let i = 0; i < hitW * hitH; i++) {
            alphaGrid[i] = imgData[i * 4 + 3];
          }

          let cols = 8;
          let rows = 8;
          if (meta.rigid) {
            // Benchmark Guardrail: Rigid alchemy props (staff, glass flask) use minimal 2x2 rigid quad!
            cols = 2;
            rows = 2;
          } else if (meta.id === "torso_inner") {
            cols = 40;
            rows = 36;
          } else if (meta.id === "legs_and_boots") {
            cols = 30;
            rows = 44;
          } else if (meta.id === "coat_front_left" || meta.id === "coat_front_right") {
            cols = 26;
            rows = 36;
          } else if (meta.id === "skirt_red" || meta.id === "coat_shadow_inner") {
            cols = 28;
            rows = 24;
          } else if (meta.id.startsWith("arm_") || meta.id === "arms_reading_book" || meta.id === "coat_back_hem") {
            cols = 20;
            rows = 22;
          } else if (meta.id === "head_base") {
            cols = 36;
            rows = 36;
          } else if (meta.id === "front_bangs" || meta.id === "bangs_shadow" || meta.id === "back_hair_left") {
            cols = 20;
            rows = 20;
          } else if (meta.id === "upper_lash_left" || meta.id === "upper_lash_right" || meta.id.startsWith("brow_")) {
            cols = 18;
            rows = 6;
          } else if (meta.id.startsWith("mouth_") || meta.id.startsWith("half_lid_")) {
            cols = 12;
            rows = 8;
          }

          const mesh = this._createGridMesh(meta, cols, rows);
          resolve({
            meta,
            tex,
            cols,
            rows,
            hitW,
            hitH,
            alphaGrid,
            ...mesh,
          });
        };
        img.onerror = () => reject(new Error("图层加载失败: " + meta.file));
        img.src = meta.file + (cacheQuery || "?v=24");
      });
    }

    _createGridMesh(meta, cols, rows) {
      const gl = this.gl;
      const vCount = (cols + 1) * (rows + 1);
      const basePositions = new Float32Array(vCount * 2);
      const dynPositions = new Float32Array(vCount * 2);
      const uvs = new Float32Array(vCount * 2);

      let ptr = 0;
      for (let r = 0; r <= rows; r++) {
        const v = r / rows;
        const wy = meta.y + v * meta.h;
        for (let c = 0; c <= cols; c++) {
          const u = c / cols;
          const wx = meta.x + u * meta.w;
          basePositions[ptr] = wx;
          basePositions[ptr + 1] = wy;
          dynPositions[ptr] = wx;
          dynPositions[ptr + 1] = wy;
          uvs[ptr] = u;
          uvs[ptr + 1] = v;
          ptr += 2;
        }
      }

      const indices = [];
      const lineIndices = [];
      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          const i0 = r * (cols + 1) + c;
          const i1 = i0 + 1;
          const i2 = i0 + (cols + 1);
          const i3 = i2 + 1;
          indices.push(i0, i2, i1, i1, i2, i3);
          lineIndices.push(i0, i1, i0, i2);
        }
      }
      const idxArr = new Uint16Array(indices);
      const lineIdxArr = new Uint16Array(lineIndices);

      const vao = gl.createVertexArray();
      gl.bindVertexArray(vao);

      const posBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
      gl.bufferData(gl.ARRAY_BUFFER, dynPositions, gl.DYNAMIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

      const uvBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, uvBuf);
      gl.bufferData(gl.ARRAY_BUFFER, uvs, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1);
      gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 0, 0);

      const ebo = gl.createBuffer();
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ebo);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, idxArr, gl.STATIC_DRAW);

      const lineVao = gl.createVertexArray();
      gl.bindVertexArray(lineVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, uvBuf);
      gl.enableVertexAttribArray(1);
      gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 0, 0);
      const lineEbo = gl.createBuffer();
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, lineEbo);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, lineIdxArr, gl.STATIC_DRAW);

      gl.bindVertexArray(null);

      return {
        vao,
        lineVao,
        posBuf,
        uvBuf,
        ebo,
        lineEbo,
        basePositions,
        dynPositions,
        indexCount: idxArr.length,
        lineIndexCount: lineIdxArr.length,
      };
    }

    resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const cssW = Math.max(1, Math.floor(this.canvas.clientWidth));
      const cssH = Math.max(1, Math.floor(this.canvas.clientHeight));
      const w = Math.max(1, Math.floor(cssW * dpr));
      const h = Math.max(1, Math.floor(cssH * dpr));
      if (this.canvas.width !== w || this.canvas.height !== h) {
        this.canvas.width = w;
        this.canvas.height = h;
      }
      this._fxDprScale = 1 / dpr;
      if (this.fxCanvas && (this.fxCanvas.width !== cssW || this.fxCanvas.height !== cssH)) {
        this.fxCanvas.width = cssW;
        this.fxCanvas.height = cssH;
      }

      const panelEl = document.getElementById("controlPanel");
      const panelOpen = panelEl && !panelEl.classList.contains("is-collapsed");

      if (this.isDesktopHost) {
        const drawerW = panelOpen ? 396 * dpr : 0;
        const stageW = Math.max(240, w - drawerW);
        if (this.closeupMode) {
          const fitScale = (h * 0.88) / 960.0;
          this.baseViewScale = fitScale;
          this.viewScale = fitScale * this.dynamicZoomMul;
          this.viewOffset = [
            stageW * 0.5 + this.panUserOffset[0] * dpr,
            h * 0.52 + (this.worldH * 0.5 - 535.0) * this.viewScale + this.panUserOffset[1] * dpr,
          ];
        } else {
          const fitScale = (h * 0.825) / 2240.0;
          this.baseViewScale = fitScale;
          this.viewScale = fitScale * this.dynamicZoomMul;
          this.viewOffset = [
            stageW * 0.5 + this.panUserOffset[0] * dpr,
            h * 0.468 + this.panUserOffset[1] * dpr,
          ];
        }
        return;
      }

      const isNarrow = window.innerWidth <= 780;
      const availH = isNarrow && panelOpen ? h * 0.54 : h;
      const panelW = window.innerWidth > 900 && panelOpen ? 392 * dpr : 0;
      const stageW = Math.max(300, w - panelW);

      if (this.closeupMode) {
        // 4K Upper-body & face closeup framing
        const fitScale = (availH * 0.92) / 960.0;
        this.baseViewScale = fitScale;
        this.viewScale = fitScale * this.dynamicZoomMul;
        const roamSpan = stageW * 0.22;
        this.viewOffset = [
          stageW * 0.5 + this.roamNormX * roamSpan + this.panUserOffset[0] * dpr,
          availH * 0.53 + (this.worldH * 0.5 - 535.0) * this.viewScale + this.panUserOffset[1] * dpr,
        ];
      } else if (this.legZoomMode) {
        // Skirt hem, thighs & coat hem seam inspection zoom framing!
        const fitScale = (availH * 0.92) / 980.0;
        this.baseViewScale = fitScale;
        this.viewScale = fitScale * this.dynamicZoomMul;
        const roamSpan = stageW * 0.22;
        this.viewOffset = [
          stageW * 0.5 + this.roamNormX * roamSpan + this.panUserOffset[0] * dpr,
          availH * 0.50 + (this.worldH * 0.5 - 1345.0) * this.viewScale + this.panUserOffset[1] * dpr,
        ];
      } else {
        // Full-body head-to-boots framing (in desktop host 810px tall stage, reserve ~188px top transparent headroom for overhead speech bubbles!)
        const heightRatio = this.isDesktopHost ? 0.775 : 0.93;
        const centerYRatio = this.isDesktopHost ? 0.578 : 0.505;
        const fitScale = (availH * heightRatio) / 2240.0;
        this.baseViewScale = fitScale;
        this.viewScale = fitScale * this.dynamicZoomMul;
        const roamSpan = stageW * 0.26;
        this.viewOffset = [
          stageW * 0.5 + this.roamNormX * roamSpan + this.panUserOffset[0] * dpr,
          availH * centerYRatio + this.panUserOffset[1] * dpr,
        ];
      }
    }

    worldToScreen(wx, wy) {
      const cx = this.worldW * 0.5;
      const cy = this.worldH * 0.5;
      return [
        (wx - cx) * this.viewScale + this.viewOffset[0],
        (wy - cy) * this.viewScale + this.viewOffset[1],
      ];
    }

    // =========================================================================
    // Unified AvatarAdapter Public API + 5 Postures, 12 Expressions & Pupil Zoom
    // =========================================================================
    wakeFramePacing(seconds = 2.4) {
      this.activeBoostTimer = Math.max(this.activeBoostTimer, seconds);
    }

    setExpression(name) {
      if (!Object.prototype.hasOwnProperty.call(EXPRESSION_PRESETS, name)) return false;
      this.currentExpression = name;
      this.wakeFramePacing(2.0);
      if (this.onExpressionChange) {
        this.onExpressionChange(name, this.getEffectivePupilScale());
      }
      return true;
    }

    setPupilScale(scaleOrNull) {
      if (scaleOrNull === null || scaleOrNull === undefined || Number.isNaN(Number(scaleOrNull))) {
        this.manualPupilScale = null;
      } else {
        this.manualPupilScale = clamp(Number(scaleOrNull), 0.70, 1.25);
      }
    }

    getEffectivePupilScale() {
      if (this.manualPupilScale !== null) return this.manualPupilScale;
      return this.expState.irisScale;
    }

    setActionMode(mode) {
      if (!ACTION_MODES.includes(mode)) return false;
      this.wakeFramePacing(2.4);
      if (this.actionMode !== mode) {
        this.actionMode = mode;
        this.coatSpring.impulse(mode === "staff" || mode === "flask" ? 42 : -28, -22);
        this.bangsSpring.impulse(mode === "book" ? 0 : 24, mode === "book" || mode === "behind" ? 26 : -14);
        if (mode === "staff") {
          this.staffFlourishTimer = this.staffFlourishDur;
          this._spawnOrbSparkles(12);
        } else if (mode === "flask") {
          this._spawnFlaskBubbles(8);
        } else if (mode === "behind" || mode === "akimbo") {
          this.hipSpring.impulse(38 * this.leanSideSign, 0);
        } else if (mode === "book") {
          this.bookReadTimer = 0;
        }
        if (this.onStateChange) this.onStateChange(this.actionMode, this.roamSlot);
      }
      return true;
    }

    triggerStaffFlourish() {
      this.setActionMode("staff");
      this.staffFlourishTimer = this.staffFlourishDur;
      this.coatSpring.impulse(48, -26);
      this.backHairSpring.impulse(-58, -22);
      this._spawnOrbSparkles(18);
      this._playAlchemyChime("flourish");
    }

    /**
     * Cute Alchemy Flask Mini-Puff Surprise Easter Egg!
     */
    triggerFlaskPuff() {
      this.setActionMode("flask");
      this.flaskPuffTimer = 1.65;
      this._spawnFlaskPuffCloud();
      this.setExpression("shocked");
      this.playMotion("startle");
      this._playAlchemyChime("puff");
      setTimeout(() => {
        if (this.currentExpression === "shocked" && !this.isDemoSpeaking) {
          this.setExpression("shy");
        }
      }, 1500);
    }

    triggerBlinkTeleport(targetSlot = null) {
      if (this.teleportState) return false;
      this.wakeFramePacing(2.8);
      let nextSlot = targetSlot;
      if (nextSlot === null || nextSlot === undefined || nextSlot === this.roamSlot) {
        const choices = [-1, 0, 1].filter((s) => s !== this.roamSlot);
        nextSlot = choices[Math.floor(Math.random() * choices.length)];
      }
      const prevMode = this.actionMode;
      this.setActionMode("staff");
      this.staffFlourishTimer = this.staffFlourishDur;
      this.setExpression("wink");

      this.teleportState = {
        t: 0,
        dur: 1.12,
        fromSlot: this.roamSlot,
        toSlot: nextSlot,
        jumped: false,
        prevMode,
      };

      const sScale = this._fxDprScale || 1;
      const vMul = this.viewScale * 2.2 * sScale;
      const [fx, fy] = this.worldToScreen(864, 2195);
      const [cx, cy] = this.worldToScreen(864, 1080);
      this.fxRings.push({ x: fx * sScale, y: fy * sScale, r: 16, maxR: 155 * vMul, life: 0, maxLife: 0.62, rot: 0, kind: "ground" });
      this.fxRings.push({ x: cx * sScale, y: cy * sScale, r: 12, maxR: 185 * vMul, life: 0, maxLife: 0.56, rot: 0.5, kind: "aura" });
      this._spawnOrbSparkles(22);
      this._playAlchemyChime("teleport");
      return true;
    }

    playMotion(name) {
      this.wakeFramePacing(2.6);
      const durations = {
        greet: 1.78,
        nod: 0.95,
        tilt: 1.45,
        bounce: 1.15,
        headpat: 1.6,
        lean_sway: 2.35,
        curious_lean: 2.45,
        humming: 2.75,
        sigh: 1.95,
        startle: 0.92,
        wave_staff: 1.5,
        swirl_flask: 1.8,
        read_book: 2.4,
        blink_teleport: 1.15,
      };
      if (name === "wave_staff") {
        this.triggerStaffFlourish();
        return true;
      }
      if (name === "swirl_flask") {
        this.setActionMode("flask");
        this._spawnFlaskBubbles(12);
        return true;
      }
      if (name === "read_book") {
        this.setActionMode("book");
        return true;
      }
      if (name === "blink_teleport") {
        return this.triggerBlinkTeleport();
      }
      const dur = durations[name] || 1.3;
      this.leanSideSign = -this.leanSideSign;
      this.activeMotion = { name, t: 0, dur, side: this.leanSideSign };

      if (name === "bounce") {
        this.bodyBounceSpring.impulse(0, -210);
        this.skirtSpring.impulse(0, -140);
        this.coatSpring.impulse(78, -130);
        this.bangsSpring.impulse(0, -105);
        this.backHairSpring.impulse(-75, -90);
      } else if (name === "startle") {
        this.bodyBounceSpring.impulse(0, -185);
        this.hipSpring.impulse(-45 * this.leanSideSign, 0);
        this.coatSpring.impulse(95, -110);
        this.bangsSpring.impulse(42, -95);
      } else if (name === "lean_sway") {
        this.hipSpring.impulse(75 * this.leanSideSign, 0);
        this.skirtSpring.impulse(55 * this.leanSideSign, 0);
        this.coatSpring.impulse(-48 * this.leanSideSign, 0);
      } else if (name === "curious_lean") {
        this.headSpring.impulse(0, 32);
        this.bangsSpring.impulse(28, 35);
      } else if (name === "sigh") {
        this.bodyBounceSpring.impulse(0, 85);
        this.coatSpring.impulse(-25, 45);
      } else if (name === "headpat") {
        this.headSpring.impulse(32, 42);
        this.bangsSpring.impulse(55, 22);
      } else if (name === "tilt") {
        this.bangsSpring.impulse(68, 0);
        this.backHairSpring.impulse(-60, 0);
      } else if (name === "greet") {
        this.greetWavePhase = 0;
        this.headSpring.impulse(0, 52);
        this.bangsSpring.impulse(22, 42);
        this.coatSpring.impulse(32, -18);
      } else if (name === "nod") {
        this.headSpring.impulse(0, 56);
        this.bangsSpring.impulse(0, 46);
      }
      return true;
    }

    setMouthOpen(value, form = 0.2) {
      this.manualMouthOpen = clamp(Number(value) || 0, 0, 1);
      this.mouthForm = clamp(Number(form) || 0, -1, 1);
    }

    setGaze(nx, ny) {
      this.targetGazeX = clamp(nx, -1, 1);
      this.targetGazeY = clamp(ny, -1, 1);
    }

    setPartOpacity(partId, opacity) {
      this.partOpacityOverrides.set(partId, clamp(opacity, 0, 1));
    }

    triggerBlink() {
      if (this.blinkPhase < 0) {
        this.blinkPhase = 0;
      }
    }

    hitTest(clientX, clientY) {
      if (!this.manifest || this.drawOrder.length === 0) {
        return { hit: false, alpha: 0, zone: null };
      }
      const rect = this.canvas.getBoundingClientRect();
      const dpr = this.canvas.width / Math.max(1, rect.width);
      const sx = (clientX - rect.left) * dpr;
      const sy = (clientY - rect.top) * dpr;

      const wx = (sx - this.viewOffset[0]) / this.viewScale + this.worldW * 0.5;
      const wy = (sy - this.viewOffset[1]) / this.viewScale + this.worldH * 0.5;
      if (wx < 0 || wx >= this.worldW || wy < 0 || wy >= this.worldH) {
        return { hit: false, alpha: 0, zone: null };
      }

      const checkIds = [
        "arm_greet_hand_right",
        "arm_greet_sleeve_right",
        "prop_alchemy_flask",
        "prop_alchemy_staff",
        "arms_reading_book",
        "arm_akimbo_forearm_left",
        "arm_akimbo_forearm_right",
        "front_bangs",
        "head_base",
        "back_hair_left",
        "coat_front_left",
        "coat_front_right",
        "arm_akimbo_upper_left",
        "arm_akimbo_upper_right",
        "arm_flask_sleeve_right",
        "arm_flask_left",
        "arm_staff_sleeve_right",
        "arm_staff_left",
        "arm_behind_left",
        "arm_behind_right",
        "arm_idle_left",
        "arm_idle_right",
        "whale_pendant",
        "torso_inner",
        "skirt_red",
        "legs_and_boots",
      ];

      for (const id of checkIds) {
        if ((id === "arm_greet_hand_right" || id === "arm_greet_sleeve_right") && this.greetWeight < 0.35) continue;
        if (id === "arms_reading_book" && this.modeWeights.book < 0.35) continue;
        if ((id === "prop_alchemy_staff" || id === "arm_staff_sleeve_right" || id === "arm_staff_left") && this.modeWeights.staff < 0.35) continue;
        if ((id === "prop_alchemy_flask" || id === "arm_flask_sleeve_right" || id === "arm_flask_left") && this.modeWeights.flask < 0.35) continue;
        if ((id === "arm_behind_left" || id === "arm_behind_right") && this.modeWeights.behind < 0.35) continue;
        if (id.startsWith("arm_akimbo_") && this.modeWeights.akimbo < 0.35) continue;
        if ((id === "arm_idle_left" || id === "arm_idle_right") && this.modeWeights.idle < 0.35) continue;

        const lay = this.layers.get(id);
        if (!lay) continue;
        const { meta, hitW, hitH, alphaGrid } = lay;
        const isHeadPart = id === "head_base" || id === "front_bangs" || id === "back_hair_left";
        const shiftX = isHeadPart ? (this._lastHeadShiftX || 0) : (this._lastHipShiftX || 0) * 0.7;
        const shiftY = isHeadPart ? (this._lastHeadShiftY || 0) : 0;
        const lx = wx - (meta.x + shiftX);
        const ly = wy - (meta.y + shiftY);
        if (lx >= 0 && lx < meta.w && ly >= 0 && ly < meta.h) {
          const gx = Math.min(hitW - 1, Math.floor((lx / meta.w) * hitW));
          const gy = Math.min(hitH - 1, Math.floor((ly / meta.h) * hitH));
          const a = alphaGrid[gy * hitW + gx];
          if (a > 24) {
            let zone = "body";
            if (id === "arms_reading_book") {
              zone = "book";
            } else if (id === "prop_alchemy_staff") {
              zone = "staff";
            } else if (id === "prop_alchemy_flask") {
              zone = "flask";
            } else if (id.startsWith("arm_")) {
              zone = "hand";
            } else if (isHeadPart) {
              zone = wy < 310 ? "headtop" : "face";
            } else if (id === "whale_pendant" || (wy > 530 && wy < 628 && wx > 800 && wx < 930)) {
              zone = "pendant";
            } else if (
              (id === "torso_inner" || id === "coat_front_left" || id === "coat_front_right") &&
              wy >= 628 &&
              wy <= 808 &&
              wx >= 706 &&
              wx <= 1022
            ) {
              zone = "chest";
            } else if (id === "skirt_red") {
              zone = "skirt";
            } else if (id === "legs_and_boots") {
              zone = wy >= 1790 ? "feet" : "thighs";
            }
            return { hit: true, alpha: a / 255, zone, worldX: wx, worldY: wy };
          }
        }
      }
      return { hit: false, alpha: 0, zone: null };
    }

    // =========================================================================
    // Alchemy Starlight & Glowing Potion Bubbles VFX (1x CSS Overlay Canvas)
    // =========================================================================
    _spawnOrbSparkles(count = 8) {
      if (!this.fxCanvas) return;
      const sScale = this._fxDprScale || 1;
      const [oxRaw, oyRaw] = this.worldToScreen(this._liveOrbWorld[0], this._liveOrbWorld[1]);
      const ox = oxRaw * sScale;
      const oy = oyRaw * sScale;
      const vMul = this.viewScale * 2.1 * sScale;
      const colors = ["#ffe694", "#9ef3ff", "#ffb8d9", "#fff9e2"];
      for (let i = 0; i < count; i++) {
        const ang = Math.random() * Math.PI * 2;
        const spd = (35 + Math.random() * 135) * vMul;
        this.fxParticles.push({
          kind: "star",
          x: ox + (Math.random() - 0.5) * 20,
          y: oy + (Math.random() - 0.5) * 20,
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd - 18,
          size: (2.8 + Math.random() * 4.4) * clamp(vMul, 0.65, 1.35),
          color: colors[i % colors.length],
          life: 0,
          maxLife: 0.45 + Math.random() * 0.48,
        });
      }
    }

    _spawnFlaskBubbles(count = 3) {
      if (!this.fxCanvas) return;
      const sScale = this._fxDprScale || 1;
      const [bxRaw, byRaw] = this.worldToScreen(this._liveFlaskBulbWorld[0], this._liveFlaskBulbWorld[1]);
      const bx = bxRaw * sScale;
      const by = byRaw * sScale;
      const vMul = this.viewScale * 2.1 * sScale;
      const colors = ["#7ef4ff", "#ffe184", "#b8fbff", "#ffd195"];
      for (let i = 0; i < count; i++) {
        this.fxParticles.push({
          kind: "bubble",
          x: bx + (Math.random() - 0.5) * 26 * clamp(vMul, 0.6, 1.4),
          y: by + (Math.random() - 0.5) * 18 * clamp(vMul, 0.6, 1.4),
          vx: (Math.random() - 0.5) * 26 * vMul,
          vy: -(32 + Math.random() * 58) * vMul,
          size: (2.6 + Math.random() * 4.2) * clamp(vMul, 0.65, 1.35),
          color: colors[i % colors.length],
          life: 0,
          maxLife: 0.65 + Math.random() * 0.65,
        });
      }
    }

    _spawnFlaskPuffCloud() {
      if (!this.fxCanvas) return;
      const sScale = this._fxDprScale || 1;
      const [mxRaw, myRaw] = this.worldToScreen(this._liveFlaskMouthWorld[0], this._liveFlaskMouthWorld[1]);
      const mx = mxRaw * sScale;
      const my = myRaw * sScale;
      const vMul = this.viewScale * 2.2 * sScale;
      const puffColors = ["#f5e6ff", "#ffd6ea", "#c9f5ff", "#fff3d1"];
      for (let i = 0; i < 18; i++) {
        const ang = -Math.PI * 0.5 + (Math.random() - 0.5) * 1.9;
        const spd = (45 + Math.random() * 115) * vMul;
        this.fxParticles.push({
          kind: "puff",
          x: mx + (Math.random() - 0.5) * 14,
          y: my + (Math.random() - 0.5) * 10,
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd - 20,
          size: (8.0 + Math.random() * 12.0) * clamp(vMul, 0.7, 1.45),
          color: puffColors[i % puffColors.length],
          life: 0,
          maxLife: 0.55 + Math.random() * 0.55,
        });
      }
    }

    _spawnTeleportBurst(fromXRaw, toXRaw, midYRaw, feetYRaw) {
      if (!this.fxCanvas) return;
      const sScale = this._fxDprScale || 1;
      const fromX = fromXRaw * sScale;
      const toX = toXRaw * sScale;
      const midY = midYRaw * sScale;
      const feetY = feetYRaw * sScale;
      const vMul = this.viewScale * 2.0 * sScale;
      const colors = ["#ffe28a", "#7cf2ff", "#ffc2e2", "#ffffff"];
      for (let i = 0; i < 34; i++) {
        const u = i / 33;
        const arcY = midY - Math.sin(u * Math.PI) * (95 * vMul);
        const px = lerp(fromX, toX, u) + (Math.random() - 0.5) * 24;
        const py = arcY + (Math.random() - 0.5) * 135 * vMul;
        this.fxParticles.push({
          kind: "star",
          x: px,
          y: py,
          vx: (toX - fromX) * 0.35 + (Math.random() - 0.5) * 80,
          vy: -26 + (Math.random() - 0.5) * 85,
          size: (3.2 + Math.random() * 5.6) * clamp(vMul, 0.7, 1.45),
          color: colors[i % colors.length],
          life: 0,
          maxLife: 0.42 + Math.random() * 0.45,
        });
      }
      this.fxRings.push({ x: toX, y: feetY, r: 18, maxR: 165 * vMul, life: 0, maxLife: 0.65, rot: 0.3, kind: "ground" });
      this.fxRings.push({ x: toX, y: midY, r: 14, maxR: 185 * vMul, life: 0, maxLife: 0.55, rot: -0.4, kind: "aura" });
    }

    spawnAlchemyMorphBurst(cssX, cssY, radiusMul = 1.0) {
      if (!this.fxCanvas) return;
      const rMul = clamp(radiusMul, 0.55, 1.6);
      const puffColors = ["rgba(255, 240, 198, 0.95)", "rgba(174, 246, 255, 0.9)", "rgba(255, 198, 224, 0.9)", "rgba(255, 255, 255, 0.95)"];
      const starColors = ["#ffe28a", "#7cf2ff", "#ffc2e2", "#ffffff"];
      for (let i = 0; i < 20; i++) {
        const ang = (i / 20) * Math.PI * 2 + Math.random() * 0.25;
        const spd = (42 + Math.random() * 115) * rMul;
        this.fxParticles.push({
          kind: "puff",
          x: cssX + (Math.random() - 0.5) * 34 * rMul,
          y: cssY + (Math.random() - 0.5) * 44 * rMul,
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd - 18,
          size: (16 + Math.random() * 20) * rMul,
          color: puffColors[i % puffColors.length],
          life: 0,
          maxLife: 0.42 + Math.random() * 0.32,
        });
      }
      for (let i = 0; i < 26; i++) {
        const ang = Math.random() * Math.PI * 2;
        const spd = (65 + Math.random() * 165) * rMul;
        this.fxParticles.push({
          kind: "star",
          x: cssX + (Math.random() - 0.5) * 28 * rMul,
          y: cssY + (Math.random() - 0.5) * 42 * rMul,
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd - 24,
          size: (3.8 + Math.random() * 5.4) * rMul,
          color: starColors[i % starColors.length],
          life: 0,
          maxLife: 0.38 + Math.random() * 0.40,
        });
      }
      this.fxRings.push({ x: cssX, y: cssY, r: 16, maxR: 155 * rMul, life: 0, maxLife: 0.54, rot: -0.35, kind: "aura" });
      this.fxRings.push({ x: cssX, y: cssY + 68 * rMul, r: 14, maxR: 135 * rMul, life: 0, maxLife: 0.58, rot: 0.4, kind: "ground" });
      this._playAlchemyChime("teleport");
    }

    _updateAndDrawFx(dt) {
      if (!this.fxCtx || !this.fxCanvas) return;

      if (this.modeWeights.staff > 0.55 && Math.random() < dt * (this.staffFlourishTimer > 0 ? 18 : 3.8)) {
        this._spawnOrbSparkles(1);
      }
      if (this.modeWeights.flask > 0.55 && Math.random() < dt * (this.flaskPuffTimer > 0 ? 16 : 5.2)) {
        this._spawnFlaskBubbles(1);
      }

      const fullDecals = this.morphOpacity > 0.25 ? this.activeSymbolDecals : null;
      const extDecals = this.externalSymbolDecals;
      const hasSymbolDecals = Boolean(
        (fullDecals && Object.values(fullDecals).some((v) => Number(v) > 0.02)) ||
        (extDecals && Object.values(extDecals).some((v) => Number(v) > 0.02))
      );
      const hasActiveFx = this.fxRings.length > 0 || this.fxParticles.length > 0 || hasSymbolDecals;
      if (!hasActiveFx) {
        if (this._fxVisible) {
          this.fxCtx.clearRect(0, 0, this.fxCanvas.width, this.fxCanvas.height);
          this.fxCanvas.style.visibility = "hidden";
          this._fxVisible = false;
        }
        return;
      }
      if (!this._fxVisible) {
        this.fxCanvas.style.visibility = "visible";
        this._fxVisible = true;
      }

      const ctx = this.fxCtx;
      ctx.clearRect(0, 0, this.fxCanvas.width, this.fxCanvas.height);

      for (let i = this.fxRings.length - 1; i >= 0; i--) {
        const rg = this.fxRings[i];
        rg.life += dt;
        if (rg.life >= rg.maxLife) {
          this.fxRings.splice(i, 1);
          continue;
        }
        const p = rg.life / rg.maxLife;
        const ease = 1 - Math.pow(1 - p, 3);
        const curR = lerp(rg.r, rg.maxR, ease);
        const alpha = (1 - p) * 0.85;
        rg.rot += dt * (rg.kind === "ground" ? 2.8 : -2.2);

        ctx.save();
        ctx.translate(rg.x, rg.y);
        if (rg.kind === "ground") ctx.scale(1.0, 0.36);
        ctx.rotate(rg.rot);

        ctx.strokeStyle = `rgba(124, 242, 255, ${(alpha * 0.28).toFixed(3)})`;
        ctx.lineWidth = 6.0;
        ctx.beginPath();
        ctx.arc(0, 0, curR, 0, Math.PI * 2);
        ctx.stroke();

        ctx.strokeStyle = `rgba(255, 226, 138, ${alpha.toFixed(3)})`;
        ctx.lineWidth = 2.0;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(0, 0, curR * 0.76, 0, Math.PI * 2);
        ctx.strokeStyle = `rgba(136, 242, 255, ${(alpha * 0.85).toFixed(3)})`;
        ctx.lineWidth = 1.4;
        ctx.stroke();

        for (let tri = 0; tri < 2; tri++) {
          ctx.beginPath();
          for (let k = 0; k < 3; k++) {
            const a = tri * (Math.PI / 3) + (k * Math.PI * 2) / 3;
            const px = Math.cos(a) * curR * 0.76;
            const py = Math.sin(a) * curR * 0.76;
            if (k === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
          }
          ctx.closePath();
          ctx.stroke();
        }
        ctx.restore();
      }

      for (let i = this.fxParticles.length - 1; i >= 0; i--) {
        const pt = this.fxParticles[i];
        pt.life += dt;
        if (pt.life >= pt.maxLife) {
          this.fxParticles.splice(i, 1);
          continue;
        }
        pt.x += pt.vx * dt;
        pt.y += pt.vy * dt;
        pt.vx *= Math.pow(0.28, dt);
        pt.vy = pt.vy * Math.pow(0.45, dt) - (pt.kind === "bubble" ? 28 : 16) * dt;

        const p = pt.life / pt.maxLife;
        const alpha = Math.sin((1 - p) * Math.PI * 0.5);

        ctx.save();
        ctx.translate(pt.x, pt.y);
        if (pt.kind === "bubble") {
          const r = pt.size * (0.85 + p * 0.35);
          ctx.globalAlpha = alpha * 0.72;
          ctx.strokeStyle = pt.color;
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.arc(0, 0, r, 0, Math.PI * 2);
          ctx.stroke();
          ctx.fillStyle = "#ffffff";
          ctx.globalAlpha = alpha * 0.85;
          ctx.beginPath();
          ctx.arc(-r * 0.32, -r * 0.32, Math.max(0.8, r * 0.25), 0, Math.PI * 2);
          ctx.fill();
        } else if (pt.kind === "zzz") {
          const sc = 0.82 + p * 0.45;
          ctx.scale(sc, sc);
          ctx.globalAlpha = Math.sin(p * Math.PI) * 0.92;
          ctx.font = "700 15px 'Microsoft YaHei UI', sans-serif";
          ctx.fillStyle = pt.color || "#ffe49c";
          ctx.shadowColor = "rgba(124, 242, 255, 0.78)";
          ctx.shadowBlur = 8;
          ctx.fillText(pt.glyph || "Zzz", 0, 0);
        } else if (pt.kind === "puff") {
          const r = pt.size * (0.7 + p * 0.9);
          ctx.fillStyle = pt.color;
          ctx.globalAlpha = alpha * 0.38;
          ctx.beginPath();
          ctx.arc(0, 0, r, 0, Math.PI * 2);
          ctx.fill();
        } else {
          const s = pt.size * (1 - p * 0.45);
          ctx.fillStyle = pt.color;
          ctx.globalAlpha = alpha * 0.26;
          ctx.beginPath();
          ctx.arc(0, 0, s * 1.55, 0, Math.PI * 2);
          ctx.fill();

          ctx.globalAlpha = alpha;
          ctx.beginPath();
          ctx.moveTo(0, -s * 1.4);
          ctx.quadraticCurveTo(s * 0.22, -s * 0.22, s * 1.4, 0);
          ctx.quadraticCurveTo(s * 0.22, s * 0.22, 0, s * 1.4);
          ctx.quadraticCurveTo(-s * 0.22, s * 0.22, -s * 1.4, 0);
          ctx.quadraticCurveTo(-s * 0.22, -s * 0.22, 0, -s * 1.4);
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();
      }

      if (
        hasSymbolDecals &&
        typeof window !== "undefined" &&
        window.SophieMotionSystem &&
        typeof window.SophieMotionSystem.renderSymbolDecals === "function"
      ) {
        const fxScale = this._fxDprScale || 1;
        if (fullDecals && Object.values(fullDecals).some((v) => Number(v) > 0.02)) {
          const [hx, hy] = this.worldToScreen(864 + (this._lastHeadShiftX || 0), 215 + (this._lastHeadShiftY || 0));
          window.SophieMotionSystem.renderSymbolDecals(ctx, fullDecals, hx * fxScale, hy * fxScale, this.time);
        } else if (extDecals && this.externalSymbolAnchor) {
          window.SophieMotionSystem.renderSymbolDecals(
            ctx,
            extDecals,
            this.externalSymbolAnchor[0],
            this.externalSymbolAnchor[1],
            this.time
          );
        }
      }
    }

    _playAlchemyChime(kind) {
      if (!this.audioCtx || this.audioCtx.state !== "running") return;
      const now = this.audioCtx.currentTime;
      const freqs =
        kind === "teleport"
          ? [587.33, 783.99, 1046.5, 1318.5]
          : kind === "puff"
          ? [440.0, 349.23, 293.66]
          : [659.25, 880.0, 1174.66];
      freqs.forEach((f, idx) => {
        const osc = this.audioCtx.createOscillator();
        const gain = this.audioCtx.createGain();
        osc.type = kind === "puff" ? "triangle" : "sine";
        osc.frequency.setValueAtTime(f, now + idx * 0.045);
        gain.gain.setValueAtTime(0.0008, now + idx * 0.045);
        gain.gain.exponentialRampToValueAtTime(0.024, now + idx * 0.045 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0006, now + idx * 0.045 + 0.26);
        osc.connect(gain);
        gain.connect(this.audioCtx.destination);
        osc.start(now + idx * 0.045);
        osc.stop(now + idx * 0.045 + 0.28);
      });
    }

    // =========================================================================
    // Physics & Full-Body Continuous Animation Update
    // =========================================================================
    _sampleAudioLipSync() {
      if (!this.analyser || !this.audioTimeData) return 0;
      this.analyser.getFloatTimeDomainData(this.audioTimeData);
      let sumSq = 0;
      for (let i = 0; i < this.audioTimeData.length; i++) {
        const s = this.audioTimeData[i];
        sumSq += s * s;
      }
      const rms = Math.sqrt(sumSq / this.audioTimeData.length);
      const gated = Math.max(0, rms - 0.012);
      return clamp(Math.pow(gated * 7.2, 0.78), 0, 1);
    }

    update(dt) {
      const safeDt = Math.min(dt, 0.05) * this.timeScale;
      this.time += safeDt;
      const t = this.time;
      if (this.onPreUpdateTick) {
        this.onPreUpdateTick(safeDt);
      }

      // 0. Low-Frequency Autonomous Desktop Roaming (default 10 min screen move + gentle in-place posture variety)
      if (this.fullFormActive && this.autoRoam && !this.teleportState && !this.isDemoSpeaking) {
        this.autoRoamMoveTimer -= safeDt;
        if (this.autoRoamMoveTimer <= 0) {
          this.triggerBlinkTeleport();
          this.autoRoamMoveTimer = Math.max(60, this.roamIntervalSec || 600);
        }
        this.autoPostureTimer -= safeDt;
        if (this.autoPostureTimer <= 0) {
          const roll = Math.random();
          if (roll < 0.25 && this.actionMode !== "akimbo") {
            this.setActionMode("akimbo");
            this.playMotion("lean_sway");
          } else if (roll < 0.50 && this.actionMode !== "behind") {
            this.setActionMode("behind");
            this.playMotion("curious_lean");
          } else if (roll < 0.72 && this.actionMode !== "flask") {
            this.setActionMode("flask");
          } else if (roll < 0.88 && this.actionMode !== "book") {
            this.setActionMode("book");
          } else {
            this.setActionMode("idle");
          }
          this.autoPostureTimer = 24.0 + Math.random() * 14.0;
        }
      } else if (this.fullFormActive && !this.activeMotion && !this.teleportState && !this.isDemoSpeaking) {
        // Gentle autonomous living-companion micro-habit every ~8-12s so she never freezes like a statue!
        this.idleHabitTimer -= safeDt;
        if (this.idleHabitTimer <= 0) {
          const habits = ["lean_sway", "humming", "tilt"];
          this.playMotion(habits[Math.floor(Math.random() * habits.length)]);
          this.idleHabitTimer = 8.5 + Math.random() * 4.5;
        }
      }

      // 0.5 Alchemy Blink-Teleport Timeline
      this.blinkScale = [1, 1];
      this.teleportFlash = 0;
      this.teleportOpacity = 1;

      if (this.teleportState) {
        const ts = this.teleportState;
        ts.t += safeDt;
        const p = clamp(ts.t / ts.dur, 0, 1);

        if (p < 0.38) {
          const charge = smoothstep(0.08, 0.38, p);
          this.teleportFlash = charge * 0.55;
        } else if (p < 0.54) {
          const pinch = smoothstep(0.38, 0.52, p);
          this.blinkScale = [lerp(1.0, 0.12, pinch), lerp(1.0, 1.14, pinch)];
          this.teleportFlash = lerp(0.55, 1.0, pinch);
          this.teleportOpacity = 1.0 - smoothstep(0.46, 0.54, p);
        } else {
          if (!ts.jumped) {
            ts.jumped = true;
            const [oldX, midY] = this.worldToScreen(864, 1080);
            const [, feetY] = this.worldToScreen(864, 2195);
            let jumpDir = ts.fromSlot - ts.toSlot;
            if (this.isDesktopHost && window.sophieDesktop) {
              this.roamSlot = ts.toSlot;
              this.roamNormX = 0;
              this.resize();
              const [newX] = this.worldToScreen(864, 1080);
              this._spawnTeleportBurst(newX, newX, midY, feetY);
              window.sophieDesktop.teleportAcrossDesktop(null).then((res) => {
                if (res && res.ok && this.onDesktopTeleportJump) {
                  this.onDesktopTeleportJump(res);
                }
              });
              jumpDir = Math.random() > 0.5 ? 1.2 : -1.2;
            } else {
              this.roamSlot = ts.toSlot;
              this.roamNormX = ts.toSlot;
              this.resize();
              const [newX] = this.worldToScreen(864, 1080);
              this._spawnTeleportBurst(oldX, newX, midY, feetY);
            }

            this.bodyBounceSpring.y = -26;
            this.bodyBounceSpring.impulse(0, 215);
            this.hipSpring.impulse(jumpDir * 85, 0);
            this.skirtSpring.impulse(jumpDir * 95, 140);
            this.coatSpring.impulse(125, 115);
            this.backHairSpring.impulse(jumpDir * 105, 72);
            this.bangsSpring.impulse(jumpDir * 62, 52);
            this.setExpression("happy");
            if (this.onStateChange) this.onStateChange(this.actionMode, this.roamSlot);
          }
          const appear = smoothstep(0.54, 0.72, p);
          this.blinkScale = [lerp(0.16, 1.0, appear), lerp(1.12, 1.0, appear)];
          this.teleportFlash = (1.0 - smoothstep(0.54, 0.85, p)) * 0.9;
          this.teleportOpacity = smoothstep(0.54, 0.64, p);
        }

        if (p >= 1) {
          const restore = ts.prevMode === "book" ? "idle" : ts.prevMode;
          this.teleportState = null;
          if (!this.autoRoam && restore !== "staff") {
            this.setActionMode(restore);
          }
          setTimeout(() => {
            if (this.currentExpression === "happy" && !this.isDemoSpeaking) this.setExpression("normal");
          }, 900);
        }
      }

      // Smoothly transition 6 persistent actionMode weights + transient greet wave overlay
      const modeLerp = 1 - Math.exp(-safeDt * 10.5);
      for (const k of ACTION_MODES) {
        this.modeWeights[k] = lerp(this.modeWeights[k], k === this.actionMode ? 1 : 0, modeLerp);
      }
      let greetTarget = 0;
      if (this.activeMotion && this.activeMotion.name === "greet") {
        const gp = clamp(this.activeMotion.t / this.activeMotion.dur, 0, 1);
        greetTarget = gp < 0.78 ? smoothstep(0.0, 0.16, gp) : 1.0 - smoothstep(0.78, 1.0, gp);
        this.greetWavePhase += safeDt * 13.5;
      }
      this.greetWeight = lerp(this.greetWeight, greetTarget, 1 - Math.exp(-safeDt * 16.0));
      if (this.staffFlourishTimer > 0) {
        this.staffFlourishTimer = Math.max(0, this.staffFlourishTimer - safeDt);
      }
      if (this.flaskPuffTimer > 0) {
        this.flaskPuffTimer = Math.max(0, this.flaskPuffTimer - safeDt);
      }
      // Dignified Live2D floating rhythm (NO fast rubbery whipping!)
      this.staffFloatPhase += safeDt * 1.85;
      this.flaskSwirlPhase += safeDt * (this.flaskPuffTimer > 0 ? 5.2 : 2.65);

      // 1. Base Layer: Organic breathing & continuous full-body weight drift
      const breath = Math.sin(t * 1.95) * 0.78 + Math.sin(t * 3.9) * 0.22;
      let idleDriftX = Math.sin(t * 0.82) * 0.11 + Math.sin(t * 1.71) * 0.05;
      let idleDriftY = Math.cos(t * 1.1) * 0.07;

      // Posture-specific subtle acting
      let posturePitch = 0;
      let postureRoll = 0;
      let targetZoomMul = 1.0;

      if (this.modeWeights.book > 0.02) {
        this.bookReadTimer += safeDt;
        const bw = this.modeWeights.book;
        const lineCycle = (this.bookReadTimer * 0.42) % 1.0;
        const scanX = lineCycle < 0.82 ? lerp(-0.32, 0.32, lineCycle / 0.82) : lerp(0.32, -0.32, (lineCycle - 0.82) / 0.18);
        idleDriftX = lerp(idleDriftX, scanX, bw * 0.85);
        idleDriftY = lerp(idleDriftY, 0.56, bw * 0.9);
        posturePitch += (0.34 + Math.sin(this.bookReadTimer * 1.8) * 0.05) * bw;
        postureRoll += Math.sin(this.bookReadTimer * 0.95) * 0.18 * bw;
      }

      if (this.modeWeights.behind > 0.02) {
        // Hands behind back: playful slight forward lean-in toward screen + gentle side tilt!
        const bhw = this.modeWeights.behind;
        targetZoomMul += 0.048 * bhw;
        posturePitch += 0.16 * bhw;
        postureRoll += Math.sin(t * 1.15) * 0.22 * bhw;
      }

      if (this.modeWeights.akimbo > 0.02) {
        // Hands on hips (akimbo): energetic proud posture lift + subtle confident rhythm!
        const akw = this.modeWeights.akimbo;
        posturePitch -= 0.08 * akw;
        postureRoll += Math.sin(t * 1.25) * 0.16 * akw;
      }

      if (this.modeWeights.flask > 0.02) {
        // Swirling alchemy flask: curious glance toward the glowing flask on viewer-right!
        const flw = this.modeWeights.flask;
        idleDriftX = lerp(idleDriftX, 0.28 + Math.sin(this.flaskSwirlPhase) * 0.08, flw * 0.42);
        postureRoll += -0.10 * flw;
      }

      // 2. Middle Layer: Full-Body Micro-Habit Motions
      let motionYaw = 0;
      let motionPitch = posturePitch;
      let motionRoll = postureRoll;
      let motionLiftY = 0;
      let motionHipX = 0;
      let motionHeadpatSquish = 0;

      if (this.activeMotion) {
        this.activeMotion.t += safeDt;
        const p = clamp(this.activeMotion.t / this.activeMotion.dur, 0, 1);
        const env = Math.sin(p * Math.PI);
        const side = this.activeMotion.side || 1;
        const name = this.activeMotion.name;

        if (name === "greet" || name === "nod") {
          motionPitch += Math.sin(p * Math.PI * 2.0) * 0.60 * (1 - p * 0.35);
          motionRoll += env * 0.15;
        } else if (name === "tilt") {
          motionRoll += env * 0.82 * side;
          motionYaw += env * 0.28 * side;
          motionHipX -= env * 11.0 * side;
        } else if (name === "lean_sway") {
          // Natural full-body contrapposto weight shift: hips shift one way, shoulders/head counterbalance!
          motionHipX += env * 22.0 * side;
          motionRoll -= env * 0.46 * side;
          motionYaw += env * 0.22 * side;
          motionLiftY += env * 4.5;
        } else if (name === "curious_lean") {
          // Leans closer to screen to inspect user!
          targetZoomMul += env * 0.065;
          motionPitch += env * 0.32;
          motionRoll += Math.sin(p * Math.PI * 1.5) * 0.28 * env;
          motionLiftY += env * 5.0;
        } else if (name === "humming") {
          const sway = Math.sin(p * Math.PI * 4.0) * env;
          motionHipX += sway * 15.0;
          motionRoll += sway * 0.48;
          motionLiftY += -Math.abs(Math.cos(p * Math.PI * 4.0)) * 5.5 * env;
        } else if (name === "sigh") {
          const riseFall = p < 0.35 ? smoothstep(0, 0.35, p) : 1.0 - smoothstep(0.35, 1.0, p) * 1.45;
          motionLiftY += -riseFall * 8.5;
          motionPitch += smoothstep(0.3, 0.85, p) * (1 - p * 0.4) * 0.42;
        } else if (name === "startle") {
          motionLiftY = -Math.sin(clamp(p * 2.2, 0, 1) * Math.PI) * 18.0;
          motionPitch -= env * 0.25;
        } else if (name === "bounce") {
          motionLiftY = -Math.abs(Math.sin(p * Math.PI * 2.0)) * 21.0 * (1 - p * 0.4);
        } else if (name === "headpat") {
          motionHeadpatSquish = env;
          motionPitch += env * 0.36;
          motionRoll += Math.sin(p * Math.PI * 3.0) * 0.30 * env;
        }
        if (p >= 1) {
          this.activeMotion = null;
        }
      }

      // Layer Stage 4 Declarative MotionTrackPlayer offsets & zoom smoothly onto kinematic targets
      if (this.motionTrackOffsets) {
        motionYaw += this.motionTrackOffsets.headYaw || 0;
        motionPitch += this.motionTrackOffsets.headPitch || 0;
        motionRoll += this.motionTrackOffsets.headRoll || 0;
        motionHipX += this.motionTrackOffsets.hipShiftX || 0;
        motionLiftY += this.motionTrackOffsets.bodyLiftY || 0;
      }
      if (this.motionCameraTransform && typeof this.motionCameraTransform.zoomMul === "number") {
        targetZoomMul *= this.motionCameraTransform.zoomMul;
      }

      // Smooth dynamic zoom (lean-in effect)
      const prevZoom = this.dynamicZoomMul;
      this.dynamicZoomMul = lerp(this.dynamicZoomMul, targetZoomMul, 1 - Math.exp(-safeDt * 8.5));
      if (Math.abs(this.dynamicZoomMul - prevZoom) > 0.0004) {
        this.viewScale = this.baseViewScale * this.dynamicZoomMul;
      }

      // 2.5 Smooth 5-Dimensional Expression Parameter Interpolation
      const targetPreset = EXPRESSION_PRESETS[this.currentExpression] || EXPRESSION_PRESETS.normal;
      const expLerp = 1 - Math.exp(-safeDt * 10.5);
      for (const k of Object.keys(this.expState)) {
        this.expState[k] = lerp(this.expState[k], targetPreset[k], expLerp);
      }
      for (const mk of ["closed", "cat", "o", "pout"]) {
        this.mouthWeights[mk] = lerp(this.mouthWeights[mk], targetPreset.mouth === mk ? 1 : 0, expLerp);
      }
      if (this.motionExpOverrides && this.motionExpOverrides.weight > 0.001) {
        const ovW = clamp(this.motionExpOverrides.weight, 0, 1);
        const ovCh = this.motionExpOverrides.channels || {};
        for (const ck of Object.keys(ovCh)) {
          if (ck === "blinkOverride") continue;
          if (typeof this.expState[ck] === "number") {
            this.expState[ck] = lerp(this.expState[ck], ovCh[ck], ovW);
          }
        }
        const ovDec = this.motionExpOverrides.decals || {};
        for (const dk of Object.keys(ovDec)) {
          if (typeof this.expState[dk] === "number") {
            this.expState[dk] = lerp(this.expState[dk], ovDec[dk], ovW);
          }
        }
        if (
          this.motionExpOverrides.mouthShape &&
          ["closed", "cat", "o", "pout"].includes(this.motionExpOverrides.mouthShape)
        ) {
          for (const mk of ["closed", "cat", "o", "pout"]) {
            this.mouthWeights[mk] = lerp(
              this.mouthWeights[mk],
              this.motionExpOverrides.mouthShape === mk ? 1 : 0,
              ovW
            );
          }
        }
      }

      // Natural Blink State Machine
      if (this.blinkPhase >= 0) {
        this.blinkPhase += safeDt;
        if (this.blinkPhase < 0.075) {
          this.blinkValue = smoothstep(0, 0.075, this.blinkPhase);
        } else if (this.blinkPhase < 0.115) {
          this.blinkValue = 1.0;
        } else if (this.blinkPhase < 0.265) {
          this.blinkValue = 1.0 - smoothstep(0.115, 0.265, this.blinkPhase);
        } else {
          this.blinkValue = 0;
          this.blinkPhase = -1;
          this.blinkTimer = Math.random() < 0.18 ? 0.14 : 2.2 + Math.random() * 3.5;
        }
      } else if (this.autoBlink) {
        this.blinkTimer -= safeDt;
        if (this.blinkTimer <= 0) this.blinkPhase = 0;
      } else {
        this.blinkValue = 0;
      }
      if (
        this.motionExpOverrides &&
        this.motionExpOverrides.weight > 0.001 &&
        this.motionExpOverrides.channels &&
        typeof this.motionExpOverrides.channels.blinkOverride === "number"
      ) {
        this.blinkValue = Math.max(
          this.blinkValue,
          clamp(this.motionExpOverrides.channels.blinkOverride * this.motionExpOverrides.weight, 0, 1)
        );
      }

      // 3. Fixed 120Hz Physics Sub-Stepping
      const userGazeMul = 1.0 - this.modeWeights.book * 0.65;
      const targetGX = clamp((this.autoGaze ? this.targetGazeX * userGazeMul : 0) + idleDriftX, -1.15, 1.15);
      const targetGY = clamp((this.autoGaze ? this.targetGazeY * userGazeMul : 0) + idleDriftY, -1.15, 1.15);
      const gazeLerp = 1 - Math.exp(-safeDt * 16.0);
      const prevCurGX = this.curGazeX;
      const prevCurGY = this.curGazeY;
      this.curGazeX = lerp(this.curGazeX, targetGX, gazeLerp);
      this.curGazeY = lerp(this.curGazeY, targetGY, gazeLerp);

      const avgLidClosed = 0.5 * (this._effectiveLidClose(true) + this._effectiveLidClose(false));
      const isNowClosed = avgLidClosed > 0.62;
      if (isNowClosed) {
        this.bellRollCharge = lerp(this.bellRollCharge, 1.0, 1 - Math.exp(-safeDt * 22.0));
      } else {
        if (this._prevLidClosedState && this.kysEyeMode) {
          this.lashFlutterSpring.impulse(16.0, -85.0);
        }
        this.bellRollCharge = lerp(this.bellRollCharge, 0.0, 1 - Math.exp(-safeDt * 13.5));
      }
      this._prevLidClosedState = isNowClosed;

      const gazeJump = Math.hypot(this.curGazeX - prevCurGX, this.curGazeY - prevCurGY) / Math.max(0.001, safeDt);
      if (this.kysEyeMode && gazeJump > 3.2) {
        this.lashFlutterSpring.impulse((this.curGazeX - prevCurGX) * 32.0, (this.curGazeY - prevCurGY) * 50.0);
      }

      this.headSpring.tx = (this.curGazeX * 0.85 + motionYaw) * this.parallaxStrength;
      this.headSpring.ty = (this.curGazeY * 0.78 + motionPitch) * this.parallaxStrength;
      // Full-body hip/pelvis target follows natural weight shift + motionHipX + coupled upper-body turn!
      this.hipSpring.tx =
        Math.sin(t * 0.74) * 4.8 +
        Math.sin(t * 1.48) * 1.8 * this.modeWeights.behind +
        motionHipX +
        this.headSpring.tx * 7.8;
      this.hipSpring.ty = 0;

      this.bodyBounceSpring.tx = 0;
      this.bodyBounceSpring.ty = motionLiftY;

      this.pupilSpring.tx = targetGX;
      this.pupilSpring.ty = targetGY;
      this.catchlightSpring.tx = targetGX;
      this.catchlightSpring.ty = targetGY;
      this.lashFlutterSpring.tx = 0;
      this.lashFlutterSpring.ty = 0;

      const fixedStep = 1 / 120;
      this.physAccum += safeDt;
      while (this.physAccum >= fixedStep) {
        const prevHx = this.headSpring.x;
        const prevHy = this.headSpring.y;
        const prevHipX = this.hipSpring.x;
        const prevBy = this.bodyBounceSpring.y;

        this.hipSpring.step(fixedStep);
        this.headSpring.step(fixedStep);
        this.bodyBounceSpring.step(fixedStep);
        this.pupilSpring.step(fixedStep);
        this.catchlightSpring.step(fixedStep);
        this.lashFlutterSpring.step(fixedStep);

        const headVelX = (this.headSpring.x - prevHx) / fixedStep;
        const headVelY = (this.headSpring.y - prevHy) / fixedStep;
        const hipVelX = (this.hipSpring.x - prevHipX) / fixedStep;
        const bodyVelY = (this.bodyBounceSpring.y - prevBy) / fixedStep;

        const windWave =
          (Math.sin(this.time * 2.15) * 0.6 + Math.sin(this.time * 3.85 + 1.1) * 0.4 + 0.32) *
          this.windStrength *
          11.0;

        this.bangsSpring.tx = (-headVelX * 2.2 + windWave * 0.55 - this.headSpring.x * 2.8) * this.physicsStrength;
        this.bangsSpring.ty = (-headVelY * 1.4 + Math.abs(windWave) * 0.12) * this.physicsStrength;
        this.bangsSpring.step(fixedStep);

        this.backHairSpring.tx = (-headVelX * 3.8 - windWave * 1.15 - this.headSpring.x * 5.0) * this.physicsStrength;
        this.backHairSpring.ty = (-headVelY * 2.2 + Math.sin(this.time * 2.6) * 2.8 * this.windStrength) * this.physicsStrength;
        this.backHairSpring.step(fixedStep);

        this.sideLocksSpring.tx = (-headVelX * 2.8 + windWave * 0.9) * this.physicsStrength;
        this.sideLocksSpring.ty = (-headVelY * 1.6 + Math.cos(this.time * 3.3) * 2.0 * this.windStrength) * this.physicsStrength;
        this.sideLocksSpring.step(fixedStep);

        this.coatSpring.tx = (windWave * 1.35 - headVelX * 2.0 - hipVelX * 0.08 + Math.abs(bodyVelY) * 0.025) * this.physicsStrength;
        this.coatSpring.ty = (-bodyVelY * 0.045 + breath * 2.2) * this.physicsStrength;
        this.coatSpring.step(fixedStep);

        this.skirtSpring.tx = (windWave * 1.0 - hipVelX * 0.11 - headVelX * 1.4 - this.headSpring.x * 2.4) * this.physicsStrength;
        this.skirtSpring.ty = (-bodyVelY * 0.038 + breath * 1.4) * this.physicsStrength;
        this.skirtSpring.step(fixedStep);

        this.pendantSpring.tx = (-headVelX * 1.9 - this.headSpring.x * 2.5 + windWave * 0.35) * this.physicsStrength;
        this.pendantSpring.ty = (-bodyVelY * 0.025) * this.physicsStrength;
        this.pendantSpring.step(fixedStep);

        this.physAccum -= fixedStep;
      }

      // 4. Top Override Layer: Asymmetric Attack/Release LipSync
      let liveAudioTarget = this.audioMouthOpen;
      if (this.analyser && !this.isDemoSpeaking) {
        liveAudioTarget = this._sampleAudioLipSync();
      }
      const rawMouthTarget = Math.max(this.manualMouthOpen, liveAudioTarget);
      const alphaSmooth = rawMouthTarget > this.smoothedMouthOpen ? 0.40 : 0.18;
      const dtFactor = 1 - Math.pow(1 - alphaSmooth, safeDt * 60);
      this.smoothedMouthOpen = lerp(this.smoothedMouthOpen, rawMouthTarget, dtFactor);

      if (this.morphOpacity > 0.002) {
        this._deformAllMeshes(breath, motionRoll, motionHeadpatSquish);
      }
      if (this.onFrameTick) {
        this.onFrameTick(safeDt);
      }
      this._updateAndDrawFx(safeDt);
    }

    _deformAllMeshes(breath, motionRoll, headpatSquish) {
      const gl = this.gl;
      const hx = this.headSpring.x;
      const hy = this.headSpring.y;
      const hipX = clamp(this.hipSpring.x, -38, 38);
      const bounceY = this.bodyBounceSpring.y;
      const mouthOpen = this.smoothedMouthOpen;
      const es = this.expState;
      const livePupilScale = this.getEffectivePupilScale();

      this._lastHipShiftX = hipX;

      // =======================================================================
      // Zero-Discontinuity Continuous Full-Body Chain (1728x2304 space):
      // Boots (y=2248, planted 0 slip) -> Smooth S-Curve through Calves/Knees/Thighs ->
      // Coupled Pelvis/Waist (y=925) -> Ribcage/Shoulders -> Flexible Neck -> 4K Head
      // =======================================================================
      const anc = (this.manifest && this.manifest.anchors) || {};
      const mInfo = (this.manifest && this.manifest.mouth) || {};
      const feetY = anc.feetY || 2248.0;
      const waistRestX = anc.waistX || 864.0;
      const waistRestY = anc.waistY || 925.0;
      const neckRestX = anc.neckJointX || 863.0;
      const neckRestY = anc.neckJointY || 556.0;
      const faceCenterX = anc.faceCenterX || 863.0;
      const faceCenterY = anc.faceCenterY || 420.0;
      const chinAnchorX = anc.chinX || 863.0;
      const chinAnchorY = anc.chinY || 508.0;
      const bangsCrownY = anc.bangsCrownY || 230.0;
      const irisL = anc.irisLeft || [805.0, 412.5];
      const irisR = anc.irisRight || [922.0, 412.5];
      const browL = anc.browLeft || [792.0, 351.0];
      const browR = anc.browRight || [935.0, 351.0];
      const mouthCenterX = mInfo.cx || 863.0;
      const mouthCenterY = mInfo.cy || 476.0;
      const mouthUpperLipY = mInfo.upperLipY || 466.0;

      const airJumpLiftY = Math.min(0, bounceY * 0.55);
      const kneeCushionY = Math.max(0, bounceY * 0.85) + (1 - breath) * 1.4 + Math.abs(hipX) * 0.08;

      // 1. Continuous Unbroken Lower Body Evaluator (wy: 925..2255)
      // Notice: smoothstep(2248, 925, wy) reaches 1.0 smoothly at waistRestY=925 with C^1 zero-kink derivative!
      const evalLowerBody = (wx, wy) => {
        const legUp = smoothstep(feetY, waistRestY, wy); // 0 at boot soles -> ~0.70 at upper thighs -> 1.0 at waist
        const kneeArc = Math.sin(clamp((feetY - wy) / (feetY - waistRestY), 0, 1) * Math.PI);
        let legDepth = 0;
        if (this.kysDepthMode && this.depthGrid) {
          const d = this._sampleDepth(wx, wy);
          if (d !== null) legDepth = d * 2.4 * legUp;
        }
        // Subtle natural contrapposto knee follow when hips shift left/right!
        const tx = wx + hipX * legUp + hx * legDepth;
        const ty = wy + airJumpLiftY + kneeCushionY * (legUp * 0.84 + kneeArc * 0.22);
        return [tx, ty];
      };

      const [liveWaistX, liveWaistY] = evalLowerBody(waistRestX, waistRestY);
      const torsoRoll = hx * 0.018 + motionRoll * 0.036 - hipX * 0.0008;
      const cosT = Math.cos(torsoRoll);
      const sinT = Math.sin(torsoRoll);

      // 2. Upper Torso & Ribcage Evaluator (seamlessly C^1 continuous with evalLowerBody across pelvis/hips!)
      const evalTorsoPoint = (wx, wy) => {
        const upW = smoothstep(1120.0, 620.0, wy);
        const chestBand = Math.sin(clamp((980.0 - wy) / 430.0, 0, 1) * Math.PI);

        const [lx, ly] = evalLowerBody(wx, wy);
        const dxW = wx - waistRestX;
        const dyW = wy - waistRestY;
        const rotX = dxW * cosT - dyW * sinT + liveWaistX;
        const rotY = dxW * sinT + dyW * cosT + liveWaistY;

        let tx = lerp(lx, rotX, upW);
        let ty = lerp(ly, rotY, upW);

        let depthChest = clamp(1.0 - Math.abs(wx - 864.0) / 220.0, -0.25, 1.0);
        if (this.kysDepthMode && this.depthGrid) {
          const aiD = this._sampleDepth(wx, wy);
          if (aiD !== null) depthChest = lerp(depthChest, aiD, 0.68);
        }

        tx += (hx * 3.8 + hx * 2.8 * depthChest) * upW + ((wx - 864.0) / 220.0) * breath * 2.4 * chestBand;
        ty += (hy * 2.6 + hy * 1.3 * depthChest - breath * 4.0 + bounceY * 0.42) * upW;
        return [tx, ty];
      };

      // 3. Cervical Neck Joint rides directly on top of moving torso
      const [neckJointX, neckJointY] = evalTorsoPoint(neckRestX, neckRestY);
      const headRollRad = torsoRoll + hx * 0.044 + motionRoll * 0.072;
      const cosH = Math.cos(headRollRad);
      const sinH = Math.sin(headRollRad);

      const evalHeadSkeleton = (wx, wy) => {
        const neckArm = clamp((neckRestY - wy) / 195.0, -0.15, 1.85);
        const leanX = hx * 3.6 * clamp(neckArm, 0, 1.35);
        const pitchY = hy * 3.9 * clamp(neckArm, 0, 1.35) - breath * 0.9 + bounceY * 0.16 + headpatSquish * 4.2;
        const squishY = headpatSquish * clamp((500.0 - wy) / 330.0, 0, 1) * 6.2;

        const rx = wx - neckRestX;
        const ry = wy + squishY - neckRestY;
        return [
          rx * cosH - ry * sinH + neckJointX + leanX,
          rx * sinH + ry * cosH + neckJointY + pitchY,
        ];
      };

      const [liveFaceX, liveFaceY] = evalHeadSkeleton(faceCenterX, faceCenterY);
      this._lastHeadShiftX = liveFaceX - faceCenterX;
      this._lastHeadShiftY = liveFaceY - faceCenterY;

      // 4. KYS Law 1 Eye-Muscle Contraction
      const closeL = this._effectiveLidClose(true);
      const closeR = this._effectiveLidClose(false);
      const squeezeBoost = 1.0 + 0.28 * es.happyL;

      const applyKysEyeMuscle = (wx, wy) => {
        if (!this.kysEyeMode) return [0, 0];
        let mdx = 0;
        let mdy = 0;
        if (closeL > 0.01) {
          const browWL = smoothstep(1.0, 0.08, Math.hypot((wx - browL[0]) / 56.0, (wy - browL[1]) / 48.0));
          const cheekWL = smoothstep(1.0, 0.10, Math.hypot((wx - irisL[0]) / 54.0, (wy - (irisL[1] + 34.0)) / 40.0));
          mdy += (browWL * 2.8 - cheekWL * 2.5) * closeL * squeezeBoost;
          mdx += browWL * 0.8 * closeL;
        }
        if (closeR > 0.01) {
          const browWR = smoothstep(1.0, 0.08, Math.hypot((wx - browR[0]) / 56.0, (wy - browR[1]) / 48.0));
          const cheekWR = smoothstep(1.0, 0.10, Math.hypot((wx - irisR[0]) / 54.0, (wy - (irisR[1] + 34.0)) / 40.0));
          mdy += (browWR * 2.8 - cheekWR * 2.5) * closeR * squeezeBoost;
          mdx -= browWR * 0.8 * closeR;
        }
        return [mdx, mdy];
      };

      const transformHeadPoint = (wx, wy, depthScale = 1.0, jawDropWeight = 0.0, useMuscle = false) => {
        const nx = (wx - 863.0) / 185.0;
        const ny = (wy - 390.0) / 210.0;
        const r2 = nx * nx + ny * ny;
        const neckAttachTaper = lerp(0.26, 1.0, smoothstep(525.0, 445.0, wy));
        let rawZ = 1.0 - clamp(r2, 0, 1.45) * 0.92;
        if (this.kysDepthMode && this.depthGrid) {
          const aiD = this._sampleDepth(wx, wy);
          if (aiD !== null) rawZ = lerp(rawZ, aiD, 0.58);
        }
        const zFront = rawZ * depthScale * neckAttachTaper;
        const [musX, musY] = useMuscle ? applyKysEyeMuscle(wx, wy) : [0, 0];
        const perspX = zFront * hx * 6.4 - nx * Math.abs(hx) * 2.0 * neckAttachTaper + musX;
        const perspY = zFront * hy * 4.4 - ny * Math.abs(hy) * 1.4 * neckAttachTaper + jawDropWeight * mouthOpen * 4.0 + musY;
        return evalHeadSkeleton(wx + perspX, wy + perspY);
      };

      const coatSwX = clamp(this.coatSpring.x, -24, 24);
      const coatSwY = clamp(this.coatSpring.y, -14, 14);
      // Clamp skirt secondary sway moderately so scalloped lace glides naturally over thighs!
      const skirtSwX = clamp(this.skirtSpring.x, -15, 15);
      const skirtSwY = clamp(this.skirtSpring.y, -9, 9);

      // Live shoulder joints
      const [shLX, shLY] = evalTorsoPoint(702.0, 608.0);
      const [shRX, shRY] = evalTorsoPoint(1026.0, 608.0);

      // Precompute 100% Rigid Staff & Rigid Flask Euclidean transforms!
      let staffShoulderAng = torsoRoll * 0.85 + Math.sin(this.staffFloatPhase) * 0.020 - breath * 0.012;
      let staffRigidWristAdd = Math.cos(this.staffFloatPhase - 0.6) * 0.024;
      if (this.staffFlourishTimer > 0) {
        const fp = 1.0 - clamp(this.staffFlourishTimer / this.staffFlourishDur, 0, 1);
        const gentleBell = Math.sin(fp * Math.PI);
        // Smooth slow-in/slow-out dignified Live2D lift (~5.5 deg total, zero rubbery whip!)
        staffShoulderAng -= gentleBell * 0.065;
        staffRigidWristAdd -= gentleBell * 0.055;
      }
      const cStArm = Math.cos(staffShoulderAng);
      const sStArm = Math.sin(staffShoulderAng);
      const staffWristRestX = 1335.0;
      const staffWristRestY = 752.0;
      const stWdx = staffWristRestX - 1026.0;
      const stWdy = staffWristRestY - 612.0;
      const staffWristLiveX = stWdx * cStArm - stWdy * sStArm + shRX;
      const staffWristLiveY = stWdx * sStArm + stWdy * cStArm + shRY;
      const staffTotalRigidAng = staffShoulderAng + staffRigidWristAdd;
      const cStRigid = Math.cos(staffTotalRigidAng);
      const sStRigid = Math.sin(staffTotalRigidAng);

      // Exact live rainbow crystal orb position under rigid transform
      this._liveOrbWorld = [
        (1306.0 - staffWristRestX) * cStRigid - (314.0 - staffWristRestY) * sStRigid + staffWristLiveX,
        (1306.0 - staffWristRestX) * sStRigid + (314.0 - staffWristRestY) * cStRigid + staffWristLiveY,
      ];

      // Precompute 100% Rigid Alchemy Flask transform (gentle swirling wrist rotation around (1265, 725)!)
      const flaskPuffShake = this.flaskPuffTimer > 0 ? Math.sin(this.time * 24.0) * 0.04 * clamp(this.flaskPuffTimer, 0, 1) : 0;
      const flaskShoulderAng = torsoRoll * 0.85 + Math.sin(this.flaskSwirlPhase * 0.5) * 0.022 - breath * 0.015;
      const flaskWristSwirl = Math.sin(this.flaskSwirlPhase) * 0.082 + flaskPuffShake;
      const cFlArm = Math.cos(flaskShoulderAng);
      const sFlArm = Math.sin(flaskShoulderAng);
      const flaskWristRestX = 1265.0;
      const flaskWristRestY = 725.0;
      const flWdx = flaskWristRestX - 1026.0;
      const flWdy = flaskWristRestY - 610.0;
      const flaskWristLiveX = flWdx * cFlArm - flWdy * sFlArm + shRX;
      const flaskWristLiveY = flWdx * sFlArm + flWdy * cFlArm + shRY;
      const flaskTotalRigidAng = flaskShoulderAng + flaskWristSwirl;
      const cFlRigid = Math.cos(flaskTotalRigidAng);
      const sFlRigid = Math.sin(flaskTotalRigidAng);

      this._liveFlaskBulbWorld = [
        (1332.0 - flaskWristRestX) * cFlRigid - (698.0 - flaskWristRestY) * sFlRigid + flaskWristLiveX,
        (1332.0 - flaskWristRestX) * sFlRigid + (698.0 - flaskWristRestY) * cFlRigid + flaskWristLiveY,
      ];
      this._liveFlaskMouthWorld = [
        (1296.0 - flaskWristRestX) * cFlRigid - (556.0 - flaskWristRestY) * sFlRigid + flaskWristLiveX,
        (1296.0 - flaskWristRestX) * sFlRigid + (556.0 - flaskWristRestY) * cFlRigid + flaskWristLiveY,
      ];

      // Precompute 3D-Cuff Vertical Hand-Wave (greet) transform: raised sleeve + 100% crisp rigid waving palm!
      const greetShoulderAng = torsoRoll * 0.85 - breath * 0.014 + Math.sin(this.greetWavePhase) * 0.036;
      const cGrArm = Math.cos(greetShoulderAng);
      const sGrArm = Math.sin(greetShoulderAng);
      const greetWristRestX = 1192.0;
      const greetWristRestY = 706.0;
      const grWdx = greetWristRestX - 1026.0;
      const grWdy = greetWristRestY - 610.0;
      const greetWristLiveX = grWdx * cGrArm - grWdy * sGrArm + shRX;
      const greetWristLiveY = grWdx * sGrArm + grWdy * cGrArm + shRY;
      const greetHandTotalAng = greetShoulderAng + Math.sin(this.greetWavePhase - 0.32) * 0.185;
      const cGrHand = Math.cos(greetHandTotalAng);
      const sGrHand = Math.sin(greetHandTotalAng);

      const speakingOverride = smoothstep(0.03, 0.14, mouthOpen);
      const gw = clamp(this.greetWeight, 0, 1);

      for (const lay of this.drawOrder) {
        const id = lay.meta.id;
        // Skip inactive posture & expression layers for maximum FPS!
        if ((id === "arm_idle_left" || id === "arm_idle_right") && this.modeWeights.idle <= 0.004) continue;
        if ((id === "arm_behind_left" || id === "arm_behind_right") && this.modeWeights.behind * (1 - gw) <= 0.004) continue;
        if (id.startsWith("arm_akimbo_") && this.modeWeights.akimbo * (1 - gw) <= 0.004) continue;
        if ((id === "arm_greet_left" || id === "arm_greet_sleeve_right" || id === "arm_greet_hand_right" || id === "arm_greet_cuff_lip") && gw <= 0.004) continue;
        if ((id === "arm_staff_left" || id === "arm_staff_sleeve_right" || id === "prop_alchemy_staff") && this.modeWeights.staff <= 0.004) continue;
        if ((id === "arm_flask_left" || id === "arm_flask_sleeve_right" || id === "prop_alchemy_flask") && this.modeWeights.flask <= 0.004) continue;
        if (id === "arms_reading_book" && this.modeWeights.book * (1 - gw) <= 0.004) continue;
        if ((id === "blink_left" || id === "happy_eye_left") && closeL <= 0.01) continue;
        if ((id === "blink_right" || id === "happy_eye_right") && closeR <= 0.01) continue;
        if ((id === "half_lid_left" || id === "half_lid_right") && es.halfLid <= 0.01) continue;
        if ((id === "mouth_mid" || id === "mouth_open") && mouthOpen <= 0.02) continue;
        if (id === "mouth_cat" && this.mouthWeights.cat * (1 - speakingOverride) <= 0.005) continue;
        if (id === "mouth_o" && this.mouthWeights.o * (1 - speakingOverride) <= 0.005) continue;
        if (id === "mouth_pout" && this.mouthWeights.pout * (1 - speakingOverride) <= 0.005) continue;
        if ((id === "fx_star_left" || id === "fx_star_right") && es.starEyes <= 0.005) continue;
        if (id === "fx_blush_lines" && es.blushLines <= 0.005) continue;
        if (id === "fx_teardrops" && es.teardrops <= 0.005) continue;
        if (id === "fx_sweat_drop" && es.sweatDrop <= 0.005) continue;

        const base = lay.basePositions;
        const dyn = lay.dynPositions;
        const n = base.length;

        if (id === "legs_and_boots") {
          for (let i = 0; i < n; i += 2) {
            const [tx, ty] = evalLowerBody(base[i], base[i + 1]);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "skirt_red" || id === "skirt_cast_shadow") {
          const isShadow = id === "skirt_cast_shadow";
          const swMul = isShadow ? 0.48 : 1.0;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const [tx, ty] = evalTorsoPoint(wx, wy);
            const hemW = Math.pow(clamp((wy - 925.0) / 435.0, 0, 1), 1.45);
            const flareX = ((wx - 864.0) / 310.0) * (breath * 2.2 + Math.abs(coatSwY) * 0.32) * hemW;
            dyn[i] = tx + (skirtSwX * hemW + flareX) * swMul;
            dyn[i + 1] = ty + skirtSwY * 0.42 * hemW * swMul;
          }
        } else if (id === "torso_inner") {
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const [txT, tyT] = evalTorsoPoint(wx, wy);
            if (wy < 595.0) {
              const radialNeck = smoothstep(115.0, 48.0, Math.abs(wx - 863.0));
              const vertNeck = smoothstep(590.0, 498.0, wy);
              const neckFollow = clamp(radialNeck * vertNeck * 0.95, 0, 0.95);
              const [txH, tyH] = evalHeadSkeleton(wx, wy);
              const underChin3DX = hx * 1.6 * radialNeck * smoothstep(535.0, 495.0, wy);
              dyn[i] = lerp(txT, txH, neckFollow) + underChin3DX;
              dyn[i + 1] = lerp(tyT, tyH, neckFollow);
            } else {
              dyn[i] = txT;
              dyn[i + 1] = tyT;
            }
          }
        } else if (id === "whale_pendant") {
          const pSwX = clamp(this.pendantSpring.x, -8, 8);
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const [txT, tyT] = evalTorsoPoint(wx, wy);
            const dropW = clamp((wy - 542.0) / 76.0, 0, 1);
            dyn[i] = txT + pSwX * dropW;
            dyn[i + 1] = tyT + Math.abs(pSwX) * 0.12 * dropW;
          }
        } else if (id === "coat_front_left" || id === "coat_front_right" || id === "coat_shadow_inner" || id === "coat_back_hem") {
          const isBack = id === "coat_back_hem";
          const isShadow = id === "coat_shadow_inner";
          const sideSign = id === "coat_front_left" ? -1 : id === "coat_front_right" ? 1 : 0;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            let [tx, ty] = evalTorsoPoint(wx, wy);

            if (!isBack && !isShadow && wy < 595.0) {
              const colFollow = smoothstep(592.0, 504.0, wy) * smoothstep(180.0, 75.0, Math.abs(wx - 863.0)) * 0.46;
              const [txH, tyH] = evalHeadSkeleton(wx, wy);
              tx = lerp(tx, txH, colFollow);
              ty = lerp(ty, tyH, colFollow);
            }

            const capeW = Math.pow(clamp((wy - 740.0) / 880.0, 0, 1), 1.45);
            if (isBack) {
              tx += -coatSwX * 0.38 * capeW + skirtSwX * 0.35 * capeW;
              ty += coatSwY * 0.25 * capeW;
            } else if (isShadow) {
              tx += coatSwX * 0.52 * capeW;
            } else {
              const billowOut = sideSign * (breath * 3.2 + Math.max(0, coatSwY) * 0.6) * capeW;
              tx += coatSwX * capeW + billowOut;
              ty += coatSwY * 0.48 * capeW;
            }
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "arm_behind_left" || id === "arm_behind_right") {
          // Tucked behind-back sleeves move naturally with torso & shoulders
          for (let i = 0; i < n; i += 2) {
            const [tx, ty] = evalTorsoPoint(base[i], base[i + 1]);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id.startsWith("arm_akimbo_")) {
          // Hands-on-hips (akimbo): hands stay 100% locked onto moving waist/hips while bent outer elbows breathe naturally!
          const isL = id.endsWith("left");
          const sideSign = isL ? -1 : 1;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const [tx, ty] = evalTorsoPoint(wx, wy);
            const elbowOutW = smoothstep(190.0, 320.0, Math.abs(wx - 864.0));
            dyn[i] = tx + sideSign * breath * 1.9 * elbowOutW;
            dyn[i + 1] = ty - breath * 0.9 * elbowOutW;
          }
        } else if (id === "arm_greet_sleeve_right" || id === "arm_greet_cuff_lip") {
          for (let i = 0; i < n; i += 2) {
            const dx = base[i] - 1026.0;
            const dy = base[i + 1] - 610.0;
            dyn[i] = dx * cGrArm - dy * sGrArm + shRX;
            dyn[i + 1] = dx * sGrArm + dy * cGrArm + shRY;
          }
        } else if (id === "arm_greet_hand_right") {
          // 100% Crisp Rigid Upright Hand Wave around wrist (1192, 706) tucked inside 3D white cuff lip!
          for (let i = 0; i < n; i += 2) {
            const rx = base[i] - greetWristRestX;
            const ry = base[i + 1] - greetWristRestY;
            dyn[i] = rx * cGrHand - ry * sGrHand + greetWristLiveX;
            dyn[i + 1] = rx * sGrHand + ry * cGrHand + greetWristLiveY;
          }
        } else if (id === "arm_idle_left" || id === "arm_idle_right" || id === "arm_staff_left" || id === "arm_flask_left" || id === "arm_greet_left") {
          const isLeft = id.endsWith("left");
          const pivRestX = isLeft ? 702.0 : 1026.0;
          const pivRestY = 608.0;
          const pivLiveX = isLeft ? shLX : shRX;
          const pivLiveY = isLeft ? shLY : shRY;
          const armAng =
            torsoRoll * 0.85 +
            (isLeft ? 1 : -1) * (breath * 0.025 + clamp(coatSwY, -10, 10) * 0.003);
          const ca = Math.cos(armAng);
          const sa = Math.sin(armAng);
          for (let i = 0; i < n; i += 2) {
            const dx = base[i] - pivRestX;
            const dy = base[i + 1] - pivRestY;
            dyn[i] = dx * ca - dy * sa + pivLiveX;
            dyn[i + 1] = dx * sa + dy * ca + pivLiveY;
          }
        } else if (id === "arm_staff_sleeve_right") {
          for (let i = 0; i < n; i += 2) {
            const dx = base[i] - 1026.0;
            const dy = base[i + 1] - 612.0;
            dyn[i] = dx * cStArm - dy * sStArm + shRX;
            dyn[i + 1] = dx * sStArm + dy * cStArm + shRY;
          }
        } else if (id === "prop_alchemy_staff") {
          // 100.00% RIGID EUCLIDEAN TRANSFORM around wrist grip (1335, 752) -> ZERO spire/orb/wing warp!
          for (let i = 0; i < n; i += 2) {
            const rx = base[i] - staffWristRestX;
            const ry = base[i + 1] - staffWristRestY;
            dyn[i] = rx * cStRigid - ry * sStRigid + staffWristLiveX;
            dyn[i + 1] = rx * sStRigid + ry * cStRigid + staffWristLiveY;
          }
        } else if (id === "arm_flask_sleeve_right") {
          for (let i = 0; i < n; i += 2) {
            const dx = base[i] - 1026.0;
            const dy = base[i + 1] - 610.0;
            dyn[i] = dx * cFlArm - dy * sFlArm + shRX;
            dyn[i + 1] = dx * sFlArm + dy * cFlArm + shRY;
          }
        } else if (id === "prop_alchemy_flask") {
          // 100.00% RIGID EUCLIDEAN TRANSFORM around wrist (1265, 725) -> glass bulb stays perfectly round while swirling!
          for (let i = 0; i < n; i += 2) {
            const rx = base[i] - flaskWristRestX;
            const ry = base[i + 1] - flaskWristRestY;
            dyn[i] = rx * cFlRigid - ry * sFlRigid + flaskWristLiveX;
            dyn[i + 1] = rx * sFlRigid + ry * cFlRigid + flaskWristLiveY;
          }
        } else if (id === "arms_reading_book") {
          const pageTilt = Math.sin(this.bookReadTimer * 2.1) * 2.2;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const [tx, ty] = evalTorsoPoint(wx, wy);
            const bookCenterW = smoothstep(260.0, 40.0, Math.abs(wx - 864.0)) * smoothstep(660.0, 760.0, wy);
            dyn[i] = tx + hx * 2.2 * bookCenterW;
            dyn[i + 1] = ty - breath * 2.0 * bookCenterW + pageTilt * bookCenterW;
          }
        } else if (id === "back_hair_left") {
          const swX = clamp(this.backHairSpring.x, -22, 22);
          const swY = clamp(this.backHairSpring.y, -15, 15);
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const distFromRoot = clamp((730.0 - wx) / 165.0, 0, 1);
            const downTip = clamp((wy - 330.0) / 175.0, 0, 1);
            const w = Math.pow(clamp(distFromRoot * 0.78 + downTip * 0.32, 0, 1), 1.5);
            const [hxPt, hyPt] = transformHeadPoint(wx, wy, 0.45, 0);
            dyn[i] = hxPt + swX * w - hx * 4.5 * distFromRoot;
            dyn[i + 1] = hyPt + swY * w + swX * 0.2 * w;
          }
        } else if (id === "head_base") {
          const sideSwX = clamp(this.sideLocksSpring.x, -14, 14);
          const scarfSwY = clamp(this.backHairSpring.y, -10, 10);
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const chinDist = Math.hypot((wx - chinAnchorX) / 62.0, (wy - chinAnchorY) / 34.0);
            const jawW = smoothstep(1.0, 0.1, chinDist);
            let [tx, ty] = transformHeadPoint(wx, wy, 1.0, jawW, true);

            if (wy > 335.0 && (wx < 758.0 || wx > 968.0)) {
              const lockW = Math.pow(clamp((wy - 335.0) / 175.0, 0, 1), 1.6);
              tx += sideSwX * 0.68 * lockW;
              ty += Math.abs(sideSwX) * 0.12 * lockW;
            }
            if (wy < 362.0 && (wx < 712.0 || wx > 1012.0)) {
              const wingW =
                wx < 712.0
                  ? Math.pow(clamp((712.0 - wx) / 68.0, 0, 1), 1.45)
                  : Math.pow(clamp((wx - 1012.0) / 68.0, 0, 1), 1.45);
              ty += scarfSwY * 0.52 * wingW;
              tx += sideSwX * 0.25 * wingW;
            }
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "front_bangs" || id === "bangs_shadow") {
          const isShadow = id === "bangs_shadow";
          const mul = isShadow ? 0.68 : 1.0;
          const bSwX = clamp(this.bangsSpring.x, -13, 13) * mul;
          const bSwY = clamp(this.bangsSpring.y, -7, 7) * mul;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const tipW = Math.pow(clamp((wy - bangsCrownY) / 162.0, 0, 1), 1.65);
            const [tx, ty] = transformHeadPoint(wx, wy, isShadow ? 1.04 : 1.15, 0, true);
            dyn[i] = tx + bSwX * tipW + hx * 2.0 * tipW * mul;
            dyn[i + 1] = ty + bSwY * 0.52 * tipW;
          }
        } else if (id === "brow_left" || id === "brow_right") {
          // 4-DOF Independent Eyebrow Deformation (Y, X-Furrow, Angle Tilt, Center Arch)!
          const isL = id === "brow_left";
          const pivX = isL ? browL[0] : browR[0];
          const pivY = isL ? browL[1] : browR[1];
          const dyOff = isL ? es.browYL : es.browYR;
          const dxOff = isL ? es.browX : -es.browX;
          // Positive browAng = inner brow down (angry/serious); Negative browAng = outer brow down (八字委屈/害羞)
          const ang = isL ? es.browAngL : -es.browAngR;
          const cb = Math.cos(ang);
          const sb = Math.sin(ang);
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const normSpan = clamp((wx - pivX) / 36.0, -1.2, 1.2);
            const archLift = -es.browArch * Math.max(0, 1.0 - normSpan * normSpan);
            const rx = wx - pivX;
            const ry = wy + archLift - pivY;
            const bx = rx * cb - ry * sb + pivX + dxOff;
            const by = rx * sb + ry * cb + pivY + dyOff;
            const [tx, ty] = transformHeadPoint(bx, by, 1.12, 0, true);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (
          id === "iris_left" ||
          id === "iris_right" ||
          id === "highlight_left" ||
          id === "highlight_right" ||
          id === "fx_star_left" ||
          id === "fx_star_right"
        ) {
          // Real-Time Pupil Scaling (0.72x ~ 1.22x) around each eye's exact true iris center (807.5 / 918.0)!
          const isLeftEye = id.endsWith("left");
          const isHighlight = id.startsWith("highlight") || id.startsWith("fx_star");
          const eyeCX = isLeftEye ? irisL[0] : irisR[0];
          const eyeCY = isLeftEye ? irisL[1] : irisR[1];
          const gazeMul = id.startsWith("highlight") ? 0.66 : id.startsWith("fx_star") ? 0.82 : 1.0;
          const srcGX = this.kysEyeMode ? (isHighlight ? this.catchlightSpring.x : this.pupilSpring.x) : this.curGazeX;
          const srcGY = this.kysEyeMode ? (isHighlight ? this.catchlightSpring.y : this.pupilSpring.y) : this.curGazeY;
          const bellDropY = this.kysEyeMode ? -5.0 * Math.pow(this.bellRollCharge, 1.35) : 0;

          const sparklePulse = id.startsWith("fx_star") ? 1.0 + Math.sin(this.time * 7.5) * 0.08 : 1.0;
          const pScale = (isHighlight ? lerp(1.0, livePupilScale, 0.65) : livePupilScale) * sparklePulse;
          const shockTremorX = livePupilScale < 0.78 ? Math.sin(this.time * 34.0) * 0.55 : 0;
          const shockTremorY = livePupilScale < 0.78 ? Math.cos(this.time * 29.0) * 0.45 : 0;

          const sparkleX = isHighlight ? Math.sin(this.time * 5.2) * 0.42 : 0;
          const sparkleY = isHighlight ? Math.cos(this.time * 4.4) * 0.42 : 0;
          const gx = clamp(srcGX * 7.2 * gazeMul, -8.4, 8.4) + sparkleX + shockTremorX;
          const gy = clamp(srcGY * 4.8 * gazeMul + bellDropY * gazeMul, -5.8, 5.8) + sparkleY + shockTremorY;

          for (let i = 0; i < n; i += 2) {
            const sx = eyeCX + (base[i] - eyeCX) * pScale + gx;
            const sy = eyeCY + (base[i + 1] - eyeCY) * pScale + gy;
            const [tx, ty] = transformHeadPoint(sx, sy, 1.03, 0);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "half_lid_left" || id === "half_lid_right") {
          // Analog sliding half-moon upper eyelid: slides smoothly down from -8px (open) -> +2px (full 半月眼)!
          const slideDownY = lerp(-8.5, 1.5, clamp(es.halfLid, 0, 1));
          for (let i = 0; i < n; i += 2) {
            const [tx, ty] = transformHeadPoint(base[i], base[i + 1] + slideDownY, 1.05, 0, true);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "upper_lash_left" || id === "upper_lash_right") {
          const isLeftLash = id.endsWith("left");
          const partialDip = clamp(this._effectiveLidClose(isLeftLash) * 1.25, 0, 1) * 12.0;
          const liveGY = this.kysEyeMode ? this.pupilSpring.y : this.curGazeY;
          const gazeLidFollowY = this.kysEyeMode ? (liveGY > 0 ? liveGY * 5.0 : liveGY * 1.9) : 0;
          const lashMinX = lay.meta.x;
          const lashW = Math.max(1, lay.meta.w);

          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            let tuftDx = 0;
            let tuftDy = 0;
            if (this.kysEyeMode) {
              const u = clamp((wx - lashMinX) / lashW, 0, 1);
              const outerSpan = isLeftLash ? 1.0 - u : u;
              const tuftCluster = 0.68 + 0.32 * Math.sin(outerSpan * Math.PI * 4.5);
              const flutterAmp = Math.pow(outerSpan, 0.82) * tuftCluster;
              tuftDy = clamp(this.lashFlutterSpring.y, -7.0, 7.0) * flutterAmp * 0.48;
              tuftDx = clamp(this.lashFlutterSpring.x, -5.0, 5.0) * Math.pow(outerSpan, 1.2) * (isLeftLash ? -0.32 : 0.32);
            }
            const [tx, ty] = transformHeadPoint(wx + tuftDx, wy + partialDip + gazeLidFollowY + tuftDy, 1.05, 0, true);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "mouth_closed") {
          const smileCurve = es.smileCurve;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const cornerFactor = Math.pow((wx - mouthCenterX) / 30.0, 2);
            const [tx, ty] = transformHeadPoint(wx, wy - smileCurve * cornerFactor, 1.05, 0.35);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "mouth_cat" || id === "mouth_pout" || id === "mouth_o") {
          const breathPulse = id === "mouth_o" ? 1.0 + Math.sin(this.time * 3.2) * 0.04 : 1.0;
          for (let i = 0; i < n; i += 2) {
            const wx = mouthCenterX + (base[i] - mouthCenterX) * breathPulse;
            const wy = mouthCenterY + (base[i + 1] - mouthCenterY) * breathPulse;
            const [tx, ty] = transformHeadPoint(wx, wy, 1.05, 0.38);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "mouth_mid") {
          const upperLipY = mouthUpperLipY;
          const scaleY = 0.58 + 0.60 * clamp(mouthOpen / 0.55, 0, 1.18);
          const scaleX = 0.91 + 0.13 * clamp(mouthOpen, 0, 1);
          for (let i = 0; i < n; i += 2) {
            const wx = mouthCenterX + (base[i] - mouthCenterX) * scaleX;
            const wy = upperLipY + (base[i + 1] - upperLipY) * scaleY;
            const [tx, ty] = transformHeadPoint(wx, wy, 1.05, 0.45);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "mouth_open") {
          const upperLipY = mouthUpperLipY - 1.0;
          const scaleY = 0.55 + 0.54 * Math.pow(clamp(mouthOpen, 0, 1), 0.85);
          const scaleX = 0.90 + 0.13 * clamp(mouthOpen, 0, 1) + es.happyL * 0.04;
          for (let i = 0; i < n; i += 2) {
            const wx = mouthCenterX + (base[i] - mouthCenterX) * scaleX;
            const wy = upperLipY + (base[i + 1] - upperLipY) * scaleY;
            const [tx, ty] = transformHeadPoint(wx, wy, 1.05, 0.50);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "fx_sweat_drop") {
          const bobY = Math.sin(this.time * 3.6) * 2.2;
          for (let i = 0; i < n; i += 2) {
            const [tx, ty] = transformHeadPoint(base[i], base[i + 1] + bobY, 1.14, 0);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else {
          for (let i = 0; i < n; i += 2) {
            const [tx, ty] = transformHeadPoint(base[i], base[i + 1], 1.04, 0);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        }

        gl.bindBuffer(gl.ARRAY_BUFFER, lay.posBuf);
        gl.bufferSubData(gl.ARRAY_BUFFER, 0, dyn);
      }
    }

    _effectiveLidClose(isLeft) {
      const es = this.expState;
      const happyClose = isLeft ? es.happyL : es.happyR;
      return clamp(Math.max(this.blinkValue, es.calmLid, happyClose), 0, 1);
    }

    // =========================================================================
    // WebGL2 Render Pass
    // =========================================================================
    render() {
      if (!this.manifest || this.drawOrder.length === 0) return;
      const gl = this.gl;

      gl.viewport(0, 0, this.canvas.width, this.canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      if (this.morphOpacity <= 0.002) return;

      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

      gl.useProgram(this.program);
      gl.uniform2f(this.uniforms.uCanvasSize, this.canvas.width, this.canvas.height);
      gl.uniform2f(this.uniforms.uWorldCenter, this.worldW * 0.5, this.worldH * 0.5);
      const camDpr = this._fxDprScale ? 1 / this._fxDprScale : 1;
      const camOffX =
        this.motionCameraTransform && typeof this.motionCameraTransform.offsetX === "number"
          ? this.motionCameraTransform.offsetX * camDpr
          : 0;
      const camOffY =
        this.motionCameraTransform && typeof this.motionCameraTransform.offsetY === "number"
          ? this.motionCameraTransform.offsetY * camDpr
          : 0;
      gl.uniform2f(this.uniforms.uViewOffset, this.viewOffset[0] + camOffX, this.viewOffset[1] + camOffY);
      gl.uniform1f(this.uniforms.uViewScale, this.viewScale);
      gl.uniform3f(
        this.uniforms.uAmbientTint,
        this.ambientTint[0],
        this.ambientTint[1],
        this.ambientTint[2]
      );
      gl.uniform2f(
        this.uniforms.uBlinkScale,
        this.blinkScale[0] * this.morphScale[0],
        this.blinkScale[1] * this.morphScale[1]
      );
      const rAnc = (this.manifest && this.manifest.anchors) || {};
      const cL = rAnc.cheekLeft || [788.0, 444.0];
      const cR = rAnc.cheekRight || [938.0, 444.0];
      gl.uniform2f(this.uniforms.uBlinkPivot, 864.0, 1180.0);
      gl.uniform2f(this.uniforms.uCheekLeft, cL[0], cL[1]);
      gl.uniform2f(this.uniforms.uCheekRight, cR[0], cR[1]);
      gl.uniform2f(this.uniforms.uHeadShift, this._lastHeadShiftX || 0, this._lastHeadShiftY || 0);
      gl.uniform1f(this.uniforms.uTeleportFlash, Math.max(this.teleportFlash, this.morphFlash));

      const eyeMaskLayer = this.layers.get("eye_clip_mask");
      if (eyeMaskLayer) {
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D, eyeMaskLayer.tex);
        gl.uniform1i(this.uniforms.uEyeMaskTex, 1);
        const d = eyeMaskLayer.dynPositions;
        const i10 = eyeMaskLayer.cols * 2;
        const i01 = eyeMaskLayer.rows * (eyeMaskLayer.cols + 1) * 2;
        const ox = d[0];
        const oy = d[1];
        gl.uniform2f(this.uniforms.uEyeOrigin, ox, oy);
        gl.uniform2f(this.uniforms.uEyeAxisU, d[i10] - ox, d[i10 + 1] - oy);
        gl.uniform2f(this.uniforms.uEyeAxisV, d[i01] - ox, d[i01 + 1] - oy);
      }

      const es = this.expState;
      const mw = this.modeWeights;
      const gw = clamp(this.greetWeight, 0, 1);
      const coupledTwoArmW = clamp(mw.akimbo + mw.behind + mw.book, 0, 1);
      const mouthOpen = this.smoothedMouthOpen;

      const happyL = clamp(es.happyL, 0, 1);
      const happyR = clamp(es.happyR, 0, 1);
      const calmL = clamp(Math.max(es.calmLid, this.blinkValue * (1 - happyL)), 0, 1);
      const calmR = clamp(Math.max(es.calmLid, this.blinkValue * (1 - happyR)), 0, 1);

      const blinkCoverL = smoothstep(0.32, 0.72, calmL);
      const blinkCoverR = smoothstep(0.32, 0.72, calmR);
      const happyCoverL = smoothstep(0.18, 0.65, happyL);
      const happyCoverR = smoothstep(0.18, 0.65, happyR);

      const openVisL = clamp(1.0 - Math.max(blinkCoverL, happyCoverL), 0, 1);
      const openVisR = clamp(1.0 - Math.max(blinkCoverR, happyCoverR), 0, 1);
      const halfLidOpL = clamp(smoothstep(0.06, 0.45, es.halfLid) * openVisL, 0, 1);
      const halfLidOpR = clamp(smoothstep(0.06, 0.45, es.halfLid) * openVisR, 0, 1);
      const gazeDownHood = this.kysEyeMode ? clamp(this.pupilSpring.y * 0.34, -0.06, 0.36) : 0;

      // Static emotion mouths yield seamlessly to 3-Stage speaking lip-sync whenever mouthOpen > 0.04!
      const wStaticAll = 1.0 - smoothstep(0.03, 0.15, mouthOpen);
      const wMouthOpen = smoothstep(0.44, 0.68, mouthOpen);
      const wMouthMid = smoothstep(0.03, 0.15, mouthOpen) * (1.0 - wMouthOpen);

      gl.activeTexture(gl.TEXTURE0);
      gl.uniform1i(this.uniforms.uTex, 0);

      for (const lay of this.drawOrder) {
        const id = lay.meta.id;
        if (id === "eye_clip_mask") continue;

        let opacity = 1.0;
        let useEyeClip = 0;
        let eyeSquash = 0.0;
        let blush = 0.0;

        if (id === "arm_idle_left") {
          opacity = mw.idle;
        } else if (id === "arm_idle_right") {
          opacity = mw.idle * (1 - gw);
        } else if (id === "arm_behind_left" || id === "arm_behind_right") {
          opacity = mw.behind * (1 - gw);
        } else if (id.startsWith("arm_akimbo_")) {
          opacity = mw.akimbo * (1 - gw);
        } else if (id === "arm_staff_left") {
          opacity = mw.staff;
        } else if (id === "arm_staff_sleeve_right" || id === "prop_alchemy_staff") {
          opacity = mw.staff * (1 - gw);
        } else if (id === "arm_flask_left") {
          opacity = mw.flask;
        } else if (id === "arm_flask_sleeve_right" || id === "prop_alchemy_flask") {
          opacity = mw.flask * (1 - gw);
        } else if (id === "arms_reading_book") {
          opacity = mw.book * (1 - gw);
        } else if (id === "arm_greet_left") {
          opacity = gw * coupledTwoArmW;
        } else if (id === "arm_greet_sleeve_right" || id === "arm_greet_hand_right" || id === "arm_greet_cuff_lip") {
          opacity = gw;
        } else if (id === "head_base") {
          blush = clamp(es.blush, 0, 1.35);
        } else if (id === "fx_blush_lines") {
          opacity = clamp(es.blushLines, 0, 1);
        } else if (id === "iris_left" || id === "highlight_left") {
          opacity = openVisL * (id === "highlight_left" && this.getEffectivePupilScale() < 0.82 ? 0.35 : 1.0);
          useEyeClip = 1;
          eyeSquash = clamp(Math.max(calmL, happyL) + gazeDownHood, 0, 0.95);
        } else if (id === "iris_right" || id === "highlight_right") {
          opacity = openVisR * (id === "highlight_right" && this.getEffectivePupilScale() < 0.82 ? 0.35 : 1.0);
          useEyeClip = 1;
          eyeSquash = clamp(Math.max(calmR, happyR) + gazeDownHood, 0, 0.95);
        } else if (id === "fx_star_left") {
          opacity = openVisL * clamp(es.starEyes, 0, 1);
          useEyeClip = 1;
        } else if (id === "fx_star_right") {
          opacity = openVisR * clamp(es.starEyes, 0, 1);
          useEyeClip = 1;
        } else if (id === "upper_lash_left") {
          opacity = openVisL * (1.0 - smoothstep(0.25, 0.78, es.halfLid));
        } else if (id === "upper_lash_right") {
          opacity = openVisR * (1.0 - smoothstep(0.25, 0.78, es.halfLid));
        } else if (id === "half_lid_left") {
          opacity = halfLidOpL;
        } else if (id === "half_lid_right") {
          opacity = halfLidOpR;
        } else if (id === "fx_teardrops") {
          opacity = clamp(es.teardrops, 0, 1) * Math.min(openVisL, openVisR);
        } else if (id === "fx_sweat_drop") {
          opacity = clamp(es.sweatDrop, 0, 1);
        } else if (id === "blink_left") {
          opacity = blinkCoverL * (1 - happyCoverL);
        } else if (id === "blink_right") {
          opacity = blinkCoverR * (1 - happyCoverR);
        } else if (id === "happy_eye_left") {
          opacity = happyCoverL;
        } else if (id === "happy_eye_right") {
          opacity = happyCoverR;
        } else if (id === "mouth_closed") {
          opacity = wStaticAll * this.mouthWeights.closed;
        } else if (id === "mouth_cat") {
          opacity = wStaticAll * this.mouthWeights.cat;
        } else if (id === "mouth_o") {
          opacity = wStaticAll * this.mouthWeights.o;
        } else if (id === "mouth_pout") {
          opacity = wStaticAll * this.mouthWeights.pout;
        } else if (id === "mouth_mid") {
          opacity = wMouthMid;
        } else if (id === "mouth_open") {
          opacity = wMouthOpen;
        }

        opacity *= this.teleportOpacity * this.morphOpacity;
        if (this.partOpacityOverrides.has(id)) {
          opacity *= this.partOpacityOverrides.get(id);
        }
        if (opacity <= 0.004) continue;

        const isEmissiveProp = id === "prop_alchemy_flask" || id === "prop_alchemy_staff";
        gl.bindTexture(gl.TEXTURE_2D, lay.tex);
        gl.uniform1f(this.uniforms.uOpacity, opacity);
        gl.uniform1i(this.uniforms.uUseEyeClip, useEyeClip);
        gl.uniform1f(this.uniforms.uEyeClipSquash, eyeSquash);
        gl.uniform1f(this.uniforms.uBlushBoost, blush);
        gl.uniform1f(this.uniforms.uPropEmissiveGlow, isEmissiveProp ? this.propEmissiveGlow : 0.0);
        gl.uniform1i(this.uniforms.uWireframe, 0);

        gl.bindVertexArray(lay.vao);
        gl.drawElements(gl.TRIANGLES, lay.indexCount, gl.UNSIGNED_SHORT, 0);

        if (this.wireframe) {
          gl.uniform1i(this.uniforms.uWireframe, 1);
          gl.bindVertexArray(lay.lineVao);
          gl.drawElements(gl.LINES, lay.lineIndexCount, gl.UNSIGNED_SHORT, 0);
        }
      }

      gl.bindVertexArray(null);
    }

    renderFrame(frameIdx, fixedDt = 1 / 60) {
      this.deterministicMode = true;
      if (frameIdx === 0) this.time = 0;
      this.update(fixedDt);
      this.render();
    }

    start() {
      const tick = (ts) => {
        if (!this.deterministicMode) {
          if (this.hibernated) {
            this.lastRenderTs = ts;
            requestAnimationFrame(tick);
            return;
          }

          const isHighFreqNeeded =
            !this.isDesktopHost ||
            this.fpsMode === "high" ||
            (this.fpsMode === "adaptive" &&
              (this.isHoveredOrDragging ||
                this.activeBoostTimer > 0 ||
                Boolean(this.activeMotion) ||
                Boolean(this.teleportState) ||
                this.isDemoSpeaking ||
                this.smoothedMouthOpen > 0.015 ||
                this.fxRings.length > 0 ||
                this.fxParticles.length > 0));

          if (!isHighFreqNeeded && this.lastRenderTs && ts - this.lastRenderTs < 31.5) {
            requestAnimationFrame(tick);
            return;
          }

          const dt = this.lastRenderTs ? (ts - this.lastRenderTs) / 1000 : 1 / 60;
          this.lastRenderTs = ts;
          if (this.activeBoostTimer > 0) {
            this.activeBoostTimer = Math.max(0, this.activeBoostTimer - Math.min(dt, 0.05));
          }

          this.fpsFrames++;
          this.fpsAccum += dt;
          if (this.fpsAccum >= 0.5) {
            this.currentFps = Math.round(this.fpsFrames / this.fpsAccum);
            this.fpsFrames = 0;
            this.fpsAccum = 0;
            const el = document.getElementById("hudFps");
            if (el) el.textContent = `${this.currentFps} FPS`;
          }

          this.update(dt);
          this.render();
        }
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    }

    // =========================================================================
    // Audio Lip-Sync Helpers
    // =========================================================================
    _ensureAudioCtx() {
      if (!this.audioCtx) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        this.audioCtx = new Ctx();
        this.analyser = this.audioCtx.createAnalyser();
        this.analyser.fftSize = 512;
        this.audioTimeData = new Float32Array(this.analyser.fftSize);
      }
      if (this.audioCtx.state === "suspended") {
        this.audioCtx.resume();
      }
    }

    playAlchemyDemoSpeech(onStartLine, onFinish) {
      if (this.isDemoSpeaking) {
        this.stopAudioSpeech();
        if (onFinish) onFinish();
        return;
      }
      this._ensureAudioCtx();
      this.isDemoSpeaking = true;

      const lines = [
        {
          exp: "thinking",
          mode: "book",
          motion: "nod",
          text: "唔……奶奶留下的配方书上写着，要把星辰粉末和清澈泉水按三比一调合……",
          syllables: [0.35, 0.25, 0, 0.45, 0.55, 0.38, 0.62, 0.42, 0.72, 0.35, 0.58, 0.46, 0, 0.52, 0.78, 0.44, 0.66, 0.48, 0.54, 0.32],
        },
        {
          exp: "excited",
          mode: "flask",
          motion: "swirl_flask",
          text: "哇！你看瓶子里的药水发光啦！这次的炼金调合一定大成功！",
          syllables: [0.85, 0.55, 0, 0.62, 0.48, 0.74, 0.52, 0.68, 0.88, 0.44, 0, 0.58, 0.76, 0.52, 0.64, 0.82, 0.46, 0.78, 0.92, 0.35],
        },
        {
          exp: "soft",
          mode: "behind",
          motion: "curious_lean",
          text: "嘿嘿，把双手背在身后凑近看你——今天累不累呀？我一直都在桌面上陪着你哦！",
          syllables: [0.58, 0.48, 0, 0.65, 0.52, 0.72, 0.45, 0.68, 0.55, 0.82, 0, 0.54, 0.62, 0.76, 0.48, 0.66, 0.52, 0.84, 0.62, 0.25],
        },
      ];

      let lineIdx = 0;
      let sylIdx = 0;

      const playSoftChimeSyllable = (amp) => {
        if (!this.audioCtx || amp <= 0.05) return;
        const now = this.audioCtx.currentTime;
        const osc = this.audioCtx.createOscillator();
        const gain = this.audioCtx.createGain();
        const notes = [523.25, 587.33, 659.25, 698.46, 783.99, 880.0];
        osc.type = "triangle";
        osc.frequency.setValueAtTime(notes[(sylIdx + lineIdx * 2) % notes.length], now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.exponentialRampToValueAtTime(0.035 * amp, now + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0008, now + 0.13);
        osc.connect(gain);
        gain.connect(this.audioCtx.destination);
        osc.start(now);
        osc.stop(now + 0.14);
      };

      const stepSyllable = () => {
        if (!this.isDemoSpeaking) return;
        const line = lines[lineIdx];
        if (sylIdx === 0) {
          this.setExpression(line.exp);
          this.setActionMode(line.mode);
          this.playMotion(line.motion);
          if (onStartLine) onStartLine(line.text, line.exp, line.mode);
        }
        if (sylIdx < line.syllables.length) {
          const amp = line.syllables[sylIdx];
          this.audioMouthOpen = amp;
          playSoftChimeSyllable(amp);
          sylIdx++;
          this.demoSpeakingTimer = setTimeout(stepSyllable, 135);
        } else {
          this.audioMouthOpen = 0;
          lineIdx++;
          sylIdx = 0;
          if (lineIdx < lines.length) {
            this.demoSpeakingTimer = setTimeout(stepSyllable, 540);
          } else {
            this.isDemoSpeaking = false;
            this.setExpression("normal");
            if (onFinish) onFinish();
          }
        }
      };

      stepSyllable();
    }

    async playLocalAudioFile(file, onStart, onFinish) {
      this.stopAudioSpeech();
      this._ensureAudioCtx();
      const buf = await file.arrayBuffer();
      const audioBuffer = await this.audioCtx.decodeAudioData(buf);
      const src = this.audioCtx.createBufferSource();
      src.buffer = audioBuffer;
      src.connect(this.analyser);
      this.analyser.connect(this.audioCtx.destination);
      this.audioSource = src;
      if (onStart) onStart(file.name);
      src.onended = () => {
        if (this.audioSource === src) {
          this.audioSource = null;
          this.audioMouthOpen = 0;
          if (onFinish) onFinish();
        }
      };
      src.start(0);
    }

    stopAudioSpeech() {
      this.isDemoSpeaking = false;
      if (this.demoSpeakingTimer) {
        clearTimeout(this.demoSpeakingTimer);
        this.demoSpeakingTimer = null;
      }
      if (this.audioSource) {
        try {
          this.audioSource.stop();
        } catch (_e) {}
        this.audioSource = null;
      }
      this.audioMouthOpen = 0;
    }
  }

  // ===========================================================================
  // Bootstrap UI & Interaction Wiring
  // ===========================================================================
  window.addEventListener("DOMContentLoaded", async () => {
    const canvas = document.getElementById("glCanvas");
    const fxCanvas = document.getElementById("fxCanvas");
    const hudHitZone = document.getElementById("hudHitZone");
    const hudModeLabel = document.getElementById("hudModeLabel");
    const roamSlotBadge = document.getElementById("roamSlotBadge");
    const pupilValLabel = document.getElementById("pupilValLabel");
    const sliderPupil = document.getElementById("sliderPupil");
    const speechBubble = document.getElementById("speechBubble");
    const speechText = document.getElementById("speechText");
    const controlPanel = document.getElementById("controlPanel");
    const panelToggle = document.getElementById("panelToggle");

    const isDesktopHost =
      Boolean(window.sophieDesktop && window.sophieDesktop.isDesktopHost) ||
      new URLSearchParams(window.location.search).get("desktop") === "1";
    if (isDesktopHost) {
      document.documentElement.classList.add("is-desktop-host");
      document.body.classList.add("is-desktop-host");
      if (controlPanel) controlPanel.classList.add("is-collapsed");
    }

    const engine = new Sophie25DEngine(canvas, fxCanvas);
    window.__sophieFullEngine = engine;
    window.sophieAvatar = engine;

    const modeLabels = {
      idle: "常态站姿",
      akimbo: "双手叉腰·元气自信",
      behind: "双手背后·俏皮前倾",
      flask: "摇晃发光炼金瓶",
      staff: "优雅持握魔法杖",
      book: "翻阅配方书",
    };
    const slotLabels = {
      "-1": "桌面左侧",
      "0": "桌面中央",
      "1": "桌面右侧",
    };

    const syncModeChips = (mode) => {
      document.querySelectorAll("#actionModeGroup .chip[data-mode]").forEach((btn) => {
        btn.classList.toggle("is-active", btn.dataset.mode === mode);
      });
      if (hudModeLabel) hudModeLabel.textContent = `状态：${modeLabels[mode] || mode}`;
    };

    const syncPupilLabel = () => {
      if (!pupilValLabel) return;
      if (engine.manualPupilScale !== null) {
        pupilValLabel.textContent = `${engine.manualPupilScale.toFixed(2)}x (手动)`;
      } else {
        const targetS = (EXPRESSION_PRESETS[engine.currentExpression] || EXPRESSION_PRESETS.normal).irisScale;
        if (sliderPupil) sliderPupil.value = targetS.toFixed(2);
        pupilValLabel.textContent = `${targetS.toFixed(2)}x (随表情)`;
      }
    };

    const syncExpChips = (expName) => {
      document.querySelectorAll("#expressionGroup .chip").forEach((btn) => {
        btn.classList.toggle("is-active", btn.dataset.exp === expName);
      });
      syncPupilLabel();
    };

    const syncBubblePosition = () => {
      const dpr = canvas.width / Math.max(1, canvas.clientWidth);
      const [crownScreenX, crownScreenY] = engine.worldToScreen(863.0, 155.0);
      const crownX = crownScreenX / dpr;
      const crownY = crownScreenY / dpr;
      const bW = speechBubble.offsetWidth || (engine.isDesktopHost ? 292 : 324);
      const bH = speechBubble.offsetHeight || 96;

      if (engine.isDesktopHost) {
        const panelOpen = controlPanel && !controlPanel.classList.contains("is-collapsed");
        const stageCssW = Math.max(240, window.innerWidth - (panelOpen ? 436 : 0));
        let cssX = clamp(crownX - bW * 0.5, 10, Math.max(12, stageCssW - bW - 10));
        let cssY = crownY - bH - 12;
        // If an extra-long expanded bubble exceeds top headroom, slide horizontally beside her head so her face stays visible!
        if (cssY < 8) {
          cssY = 8;
          if (stageCssW - (crownX + 68) >= bW + 8) {
            cssX = crownX + 68;
          } else if (crownX - 68 >= bW + 8) {
            cssX = crownX - 68 - bW;
          }
        }
        speechBubble.style.left = `${Math.round(cssX)}px`;
        speechBubble.style.top = `${Math.round(cssY)}px`;
        return;
      }
      const cssX = clamp(crownX + 78, 18, Math.max(24, window.innerWidth - bW - 24));
      const cssY = clamp(crownY - 12, 52, Math.max(60, window.innerHeight - bH - 24));
      speechBubble.style.left = `${Math.round(cssX)}px`;
      speechBubble.style.top = `${Math.round(cssY)}px`;
    };

    engine.onDesktopTeleportJump = (res) => {
      if (roamSlotBadge && res && res.slotLabel) {
        roamSlotBadge.textContent = `位置：${res.slotLabel}`;
      }
    };

    engine.onStateChange = (mode, slot) => {
      syncModeChips(mode);
      if (roamSlotBadge) roamSlotBadge.textContent = `位置：${slotLabels[String(slot)] || "桌面中央"}`;
      syncBubblePosition();
    };

    engine.onExpressionChange = (expName) => {
      syncExpChips(expName);
    };

    try {
      await engine.loadManifest("assets/skins/sophie_a17_full/manifest.json?v=24");
      engine.start();
      syncBubblePosition();
      syncPupilLabel();
    } catch (err) {
      console.error(err);
      hudHitZone.textContent = "加载异常：" + err.message;
      return;
    }

    window.addEventListener("resize", () => {
      engine.resize();
      syncBubblePosition();
    });

    panelToggle.addEventListener("click", () => {
      const collapsed = controlPanel.classList.toggle("is-collapsed");
      panelToggle.setAttribute("aria-expanded", String(!collapsed));
      panelToggle.textContent = collapsed ? "展开控制台" : "收起控制台";
      engine.resize();
      syncBubblePosition();
    });

    const zoneNames = {
      headtop: "头顶头巾（摸头好感度差分）",
      face: "脸庞（戳脸好感度差分）",
      pendant: "飞鱼吊坠（轻触互动）",
      chest: "胸口束衣（胸部好感度差分）",
      staff: "刚体炼金法杖（轻扬星屑）",
      flask: "发光炼金烧瓶（调合冒烟彩蛋）",
      book: "炼金配方古书（灵感星星眼）",
      hand: "手部袖口（击掌招手）",
      skirt: "红褶蕾丝裙摆（好感度差分）",
      thighs: "裙下大腿（大腿好感度差分）",
      feet: "炼金短靴（足部好感度差分）",
      body: "青蓝炼金外套（怕痒轻戳）",
    };

    let bubbleHideTimer = null;
    const showBubble = (text, durationMs = 3200, meta = null) => {
      if (typeof window.__sophieShowSmartBubble === "function") {
        window.__sophieShowSmartBubble(text, durationMs, meta);
        return;
      }
      syncBubblePosition();
      speechText.textContent = text;
      speechBubble.hidden = false;
      if (bubbleHideTimer) clearTimeout(bubbleHideTimer);
      if (durationMs > 0) {
        bubbleHideTimer = setTimeout(() => {
          speechBubble.hidden = true;
        }, durationMs);
      }
    };

    let isPanning = false;
    let panStart = [0, 0];

    window.addEventListener("pointermove", (e) => {
      if (!engine.fullFormActive) return;
      if (isPanning) {
        engine.panUserOffset[0] += e.clientX - panStart[0];
        engine.panUserOffset[1] += e.clientY - panStart[1];
        panStart = [e.clientX, e.clientY];
        engine.resize();
        syncBubblePosition();
        return;
      }

      const rect = canvas.getBoundingClientRect();
      const dpr = canvas.width / Math.max(1, rect.width);
      const [fx, fy] = engine.worldToScreen(863.0, 415.0);
      const faceScreenX = fx / dpr + rect.left;
      const faceScreenY = fy / dpr + rect.top;
      const nx = clamp((e.clientX - faceScreenX) / (window.innerWidth * 0.36), -1, 1);
      const ny = clamp((e.clientY - faceScreenY) / (window.innerHeight * 0.36), -1, 1);
      engine.setGaze(nx, ny);

      const hit = engine.hitTest(e.clientX, e.clientY);
      hudHitZone.textContent = hit.hit ? `悬停部位：${zoneNames[hit.zone] || hit.zone}` : "悬停部位：透明穿透区";
    });

    const triggerFullBodyZoneReaction = (zone) => {
      engine._ensureAudioCtx();
      if (typeof window.__sophieCompanionHandleTouch === "function") {
        if (window.__sophieCompanionHandleTouch(zone, "full")) {
          return;
        }
      }
      if (zone === "headtop") {
        engine.setExpression("shy");
        engine.playMotion("headpat");
        showBubble("诶嘿嘿……突然摸头的话，头巾都要歪掉啦！");
      } else if (zone === "face") {
        engine.setExpression("proud");
        engine.playMotion("tilt");
        showBubble("哼哼～今天的炼金术士苏菲可是状态满分哦！");
      } else if (zone === "staff") {
        engine.setExpression("happy");
        engine.triggerStaffFlourish();
        showBubble("轻轻一扬——看，宝珠一点也不会变形，星屑飘出来啦！");
      } else if (zone === "flask") {
        engine.triggerFlaskPuff();
        showBubble("呀啊？！摇太快冒烟了……幸好没炸锅！");
      } else if (zone === "book") {
        engine.setExpression("excited");
        engine.playMotion("bounce");
        showBubble("好耶！突然想到一个超厉害的新调合配方了！");
      } else if (zone === "chest") {
        engine.setExpression("shy");
        engine.playMotion("startle");
        showBubble("咿呀？！隔着玻璃板也不能突然碰胸口啦！");
      } else if (zone === "thighs") {
        engine.setExpression("shy");
        engine.playMotion("lean_sway");
        showBubble("呀啊？！大腿那边很怕痒的啦！");
      } else if (zone === "feet" || zone === "boots") {
        engine.setExpression("happy");
        engine.playMotion("humming");
        showBubble("嘿嘿，这双棕色炼金短靴站多久都很稳当哦！");
      } else if (zone === "skirt") {
        engine.setExpression("wink");
        engine.playMotion("humming");
        showBubble("裙边这圈白蕾丝晃起来像不像花瓣呀？");
      } else if (zone === "hand") {
        engine.playMotion("greet");
        showBubble("嗨嗨～把手竖起来跟你招手啦！今天也要元气满满哦！");
      } else {
        engine.setExpression("soft");
        engine.playMotion("curious_lean");
        showBubble("凑近看看你……工作别太累了哦！");
      }
    };

    let fullTapStreak = { count: 0, lastAt: 0, x: 0, y: 0 };

    canvas.addEventListener("pointerdown", (e) => {
      if (!engine.fullFormActive) return;
      // In desktop host mode, left-button drag & double-click tap are driven by Win32 non-focus-stealing bridge
      if (engine.isDesktopHost && window.sophieDesktop && e.button === 0) return;
      engine._ensureAudioCtx();
      if (e.button === 2 || e.button === 1) {
        isPanning = true;
        panStart = [e.clientX, e.clientY];
        e.preventDefault();
        return;
      }
      if (e.button !== 0) return;

      const hit = engine.hitTest(e.clientX, e.clientY);
      if (!hit.hit) return;
      const now = Date.now();
      const nearPrev =
        now - fullTapStreak.lastAt <= 380 &&
        Math.hypot(e.clientX - fullTapStreak.x, e.clientY - fullTapStreak.y) <= 36;
      fullTapStreak = {
        count: nearPrev ? fullTapStreak.count + 1 : 1,
        lastAt: now,
        x: e.clientX,
        y: e.clientY,
      };
      if (fullTapStreak.count >= 2) {
        triggerFullBodyZoneReaction(hit.zone);
      }
    });

    window.addEventListener("pointerup", () => {
      isPanning = false;
    });
    canvas.addEventListener("contextmenu", (e) => e.preventDefault());

    canvas.addEventListener(
      "wheel",
      (e) => {
        if (!engine.fullFormActive) return;
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.07 : 0.935;
        if (engine.isDesktopHost && window.sophieDesktop) {
          window.sophieDesktop.scaleByWheel(factor);
          return;
        }
        engine.baseViewScale = clamp(engine.baseViewScale * factor, 0.18, 1.95);
        engine.viewScale = engine.baseViewScale * engine.dynamicZoomMul;
        syncBubblePosition();
      },
      { passive: false }
    );

    // 5 Action Posture Chips
    document.getElementById("actionModeGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-mode]");
      if (!btn) return;
      engine._ensureAudioCtx();
      const mode = btn.dataset.mode;
      engine.setActionMode(mode);
      syncModeChips(mode);
      if (mode === "akimbo") {
        engine.setExpression("proud");
        engine.playMotion("lean_sway");
        showBubble("哼哼～叉起腰来，是不是很有炼金术士的干劲呀！", 2800);
      } else if (mode === "behind") {
        engine.setExpression("soft");
        engine.playMotion("curious_lean");
        showBubble("嘿嘿，双手背在后面悄悄凑近看你～", 2800);
      } else if (mode === "flask") {
        engine.setExpression("excited");
        showBubble("你看这瓶发光药水，轻轻摇晃会冒微光气泡哦！", 3000);
      } else if (mode === "book") {
        engine.setExpression("thinking");
        showBubble("让我翻翻普拉芙妲上面有没有记这个配方……", 3000);
      } else if (mode === "staff") {
        engine.setExpression("normal");
        showBubble("法杖准备就绪！现在整根法杖都是刚体，不会再扯变形啦！", 2800);
      }
    });

    document.getElementById("btnFlaskPuff").addEventListener("click", () => {
      engine._ensureAudioCtx();
      engine.triggerFlaskPuff();
      showBubble("呀啊？！药水冒小烟了……瞳孔地震！", 2800);
    });

    document.getElementById("btnBlinkTeleport").addEventListener("click", () => {
      engine._ensureAudioCtx();
      engine.triggerBlinkTeleport();
      showBubble("炼金跃迁——闪现过来了哦！", 2600);
    });

    document.getElementById("btnWaveFlourish").addEventListener("click", () => {
      engine._ensureAudioCtx();
      engine.triggerStaffFlourish();
    });

    document.getElementById("chkAutoRoam").addEventListener("change", (e) => {
      engine.autoRoam = e.target.checked;
      engine.autoRoamMoveTimer = Math.max(60, engine.roamIntervalSec || 600);
      const pillAutoRoam = document.getElementById("pillAutoRoam");
      if (pillAutoRoam) {
        pillAutoRoam.textContent = engine.autoRoam ? "✦ 巡游:开" : "巡游:关";
        pillAutoRoam.classList.toggle("is-on", engine.autoRoam);
      }
      if (engine.isDesktopHost && window.sophieDesktop) {
        window.sophieDesktop.syncRendererState({ autoRoam: engine.autoRoam });
      }
      if (engine.autoRoam) {
        const mins = Math.round((engine.roamIntervalSec || 600) / 60);
        showBubble(`开启自动巡游啦！我每隔约 ${mins} 分钟会在屏幕上换个角落陪你，随时可以把我拽回你顺眼的位置哦～`, 3600);
      }
    });

    // 12 Expression Chips
    document.getElementById("expressionGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-exp]");
      if (!btn) return;
      engine.manualPupilScale = null; // Follow preset pupil scale automatically when clicking expression chip
      engine.setExpression(btn.dataset.exp);
    });

    // Real-time Pupil Scale Slider + Auto Reset
    sliderPupil.addEventListener("input", () => {
      const val = parseFloat(sliderPupil.value);
      engine.setPupilScale(val);
      syncPupilLabel();
    });
    document.getElementById("btnPupilAuto").addEventListener("click", () => {
      engine.setPupilScale(null);
      syncPupilLabel();
    });

    // Full-Body Micro-Habit Motion Chips
    document.getElementById("motionGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-motion]");
      if (btn) engine.playMotion(btn.dataset.motion);
    });

    const chkCloseup = document.getElementById("chkCloseup");
    const chkLegZoom = document.getElementById("chkLegZoom");

    document.getElementById("btnResetCamera").addEventListener("click", () => {
      engine.panUserOffset = [0, 0];
      engine.closeupMode = false;
      engine.legZoomMode = false;
      if (chkCloseup) chkCloseup.checked = false;
      if (chkLegZoom) chkLegZoom.checked = false;
      engine.resize();
      syncBubblePosition();
    });

    // Mouth open slider
    const sliderMouth = document.getElementById("sliderMouth");
    const mouthValLabel = document.getElementById("mouthValLabel");
    sliderMouth.addEventListener("input", () => {
      const v = parseFloat(sliderMouth.value);
      mouthValLabel.textContent = v.toFixed(2);
      engine.setMouthOpen(v);
    });

    // Demo speech button
    const btnSpeakDemo = document.getElementById("btnSpeakDemo");
    btnSpeakDemo.addEventListener("click", () => {
      if (engine.isDemoSpeaking) {
        engine.stopAudioSpeech();
        btnSpeakDemo.classList.remove("is-speaking");
        btnSpeakDemo.textContent = "试讲炼金台词（多表情+动作）";
        speechBubble.hidden = true;
        syncExpChips("normal");
        return;
      }
      btnSpeakDemo.classList.add("is-speaking");
      btnSpeakDemo.textContent = "停止试讲";
      engine.playAlchemyDemoSpeech(
        (lineText, exp, mode) => {
          syncExpChips(exp);
          syncModeChips(mode);
          showBubble(lineText, 0);
        },
        () => {
          btnSpeakDemo.classList.remove("is-speaking");
          btnSpeakDemo.textContent = "试讲炼金台词（多表情+动作）";
          syncExpChips("normal");
          showBubble("无黑边三段口型、扩缩瞳表情与新动作联动测试完毕啦！", 2800);
        }
      );
    });

    // Local audio file lip-sync
    document.getElementById("audioFileInput").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      btnSpeakDemo.classList.add("is-speaking");
      btnSpeakDemo.textContent = "停止音频";
      try {
        await engine.playLocalAudioFile(
          file,
          (fname) => showBubble(`正在同步音频口型：${fname}`, 0),
          () => {
            btnSpeakDemo.classList.remove("is-speaking");
            btnSpeakDemo.textContent = "试讲炼金台词（多表情+动作）";
            speechBubble.hidden = true;
          }
        );
      } catch (err) {
        btnSpeakDemo.classList.remove("is-speaking");
        btnSpeakDemo.textContent = "试讲炼金台词（多表情+动作）";
        showBubble("音频解码失败：" + err.message, 3500);
      }
      e.target.value = "";
    });

    // Physics & parallax sliders
    document.getElementById("sliderParallax").addEventListener("input", (e) => {
      engine.parallaxStrength = parseFloat(e.target.value);
    });
    document.getElementById("sliderPhysics").addEventListener("input", (e) => {
      engine.physicsStrength = parseFloat(e.target.value);
    });
    document.getElementById("sliderWind").addEventListener("input", (e) => {
      engine.windStrength = parseFloat(e.target.value);
    });

    document.getElementById("chkAutoGaze").addEventListener("change", (e) => {
      engine.autoGaze = e.target.checked;
    });
    document.getElementById("chkAutoBlink").addEventListener("change", (e) => {
      engine.autoBlink = e.target.checked;
    });
    chkCloseup.addEventListener("change", (e) => {
      engine.closeupMode = e.target.checked;
      if (engine.closeupMode && chkLegZoom) {
        engine.legZoomMode = false;
        chkLegZoom.checked = false;
      }
      engine.panUserOffset = [0, 0];
      engine.resize();
      syncBubblePosition();
    });
    chkLegZoom.addEventListener("change", (e) => {
      engine.legZoomMode = e.target.checked;
      if (engine.legZoomMode && chkCloseup) {
        engine.closeupMode = false;
        chkCloseup.checked = false;
      }
      engine.panUserOffset = [0, 0];
      engine.resize();
      syncBubblePosition();
    });
    document.getElementById("chkWireframe").addEventListener("change", (e) => {
      engine.wireframe = e.target.checked;
    });

    // KYS Lab live comparison controls
    const chkKysEye = document.getElementById("chkKysEye");
    const chkKysDepth = document.getElementById("chkKysDepth");
    const chkSlowMo = document.getElementById("chkSlowMo");
    const kysBadge = document.getElementById("kysBadge");
    const updateKysBadge = () => {
      if (!kysBadge) return;
      const count = (engine.kysEyeMode ? 1 : 0) + (engine.kysDepthMode ? 1 : 0);
      kysBadge.textContent = count === 2 ? "全开" : count === 1 ? "半开" : "原版对照";
    };
    chkKysEye.addEventListener("change", (e) => {
      engine.kysEyeMode = e.target.checked;
      updateKysBadge();
    });
    chkKysDepth.addEventListener("change", (e) => {
      engine.kysDepthMode = e.target.checked;
      updateKysBadge();
    });
    chkSlowMo.addEventListener("change", (e) => {
      engine.timeScale = e.target.checked ? 0.35 : 1.0;
    });

    // Background switcher
    document.getElementById("bgGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-bg]");
      if (!btn) return;
      document.body.dataset.bg = btn.dataset.bg;
      document.querySelectorAll("#bgGroup .chip").forEach((b) => {
        b.classList.toggle("is-active", b === btn);
      });
    });

    // Notify Stage 1B/1C Dual-Form Chibi & Desktop Companion module after all DOM helpers are initialized
    window.dispatchEvent(
      new CustomEvent("sophie:full-ready", {
        detail: {
          engine,
          showBubble,
          syncModeChips,
          syncExpChips,
          syncBubblePosition,
          triggerFullBodyZoneReaction,
        },
      })
    );
  });
})();
