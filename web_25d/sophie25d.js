/**
 * Sophie Neuenmuller (A17 Full-Body Stage 1A) Pure WebGL2 2.5D Engine & AvatarAdapter
 * - Premultiplied-alpha WebGL2 pipeline (zero dark/white halo on transparent windows)
 * - Continuous 6-Joint Full-Body Kinematic Chain:
 *   Planted Boots -> Cushioning Knees -> Swaying Pelvis/Skirt -> Breathing Ribcage/Coat -> Flexible Neck -> 2.5D Head
 * - 3 Seamless Alchemy Pose Modes: "idle" (High A-Pose) | "staff" (Winged Alchemy Staff) | "book" (Reading Recipe Book)
 * - Alchemy Starlight Blink-Teleport VFX (rotating magic circle + particle trail + landing spring inertia)
 * - KYS 5 Live-Eye Micro-Acting Laws + AI Full-Body Grayscale Depth-Map Relief + 3-Stage LipSync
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
  uniform vec4 uEyeMaskRect;
  uniform float uEyeClipSquash;
  uniform float uBlushBoost;
  uniform vec2 uCheekLeft;
  uniform vec2 uCheekRight;
  uniform vec2 uHeadShift;
  uniform float uTeleportFlash;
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
      vec2 maskUV = (vWorldPos - uEyeMaskRect.xy) / uEyeMaskRect.zw;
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
      float dL = length((vWorldPos - cL) / vec2(42.0, 27.0));
      float dR = length((vWorldPos - cR) / vec2(42.0, 27.0));
      float glow = max(smoothstep(1.0, 0.05, dL), smoothstep(1.0, 0.05, dR)) * uBlushBoost;
      vec3 targetRose = vec3(0.96, 0.50, 0.57) * texel.a;
      texel.rgb = mix(texel.rgb, targetRose, glow * 0.36);
    }

    // Golden-cyan alchemical starlight shimmer during blink-teleport dematerialization/arrival
    if (uTeleportFlash > 0.001 && texel.a > 0.01) {
      vec3 alchemyGlow = vec3(1.0, 0.91, 0.62) * texel.a;
      texel.rgb = mix(texel.rgb, alchemyGlow, clamp(uTeleportFlash, 0.0, 0.92));
    }

    fragColor = texel * (uOpacity * maskAlpha);
  }
  `;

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

      // View & horizontal roam slot (-1 = Left, 0 = Center, +1 = Right)
      this.viewScale = 0.42;
      this.viewOffset = [0, 0];
      this.panUserOffset = [0, 0];
      this.closeupMode = false;
      this.roamSlot = 0; // -1 | 0 | 1
      this.roamNormX = 0; // smooth or teleported horizontal stage offset (-1..1)

      // Alchemy Action Mode: "idle" | "staff" | "book"
      this.actionMode = "idle";
      this.modeWeights = { idle: 1, staff: 0, book: 0 };
      this.staffWavePhase = 0;
      this.staffFlourishTimer = 0;
      this.bookReadTimer = 0;
      this._liveOrbWorld = [1306, 314];

      // Alchemy Blink-Teleport state machine & VFX particles
      this.teleportState = null; // { t, dur, fromSlot, toSlot, jumped, prevMode }
      this.blinkScale = [1, 1];
      this.teleportFlash = 0;
      this.teleportOpacity = 1;
      this.fxParticles = [];
      this.fxRings = [];
      this._fxVisible = false;
      this.autoRoam = false;
      this.autoRoamTimer = 4.2;
      this.onStateChange = null;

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

      // 120Hz normalized damped springs (head, hair, coat flaps, pleated skirt, knee/body bounce, pendant)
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

      // Blink state machine
      this.blinkTimer = 2.3;
      this.blinkPhase = -1;
      this.blinkValue = 0;

      // Expressions: normal | happy | wink | calm | shy
      this.currentExpression = "normal";
      this.expWeights = { normal: 1, happy: 0, wink: 0, calm: 0, shy: 0 };

      // One-shot motion state
      this.activeMotion = null;

      // Top-layer 3-Stage Mouth LipSync Override
      this.manualMouthOpen = 0;
      this.audioMouthOpen = 0;
      this.smoothedMouthOpen = 0;
      this.mouthForm = 0.2;

      // Timing & FPS
      this.time = 0;
      this.physAccum = 0;
      this.lastRafTs = 0;
      this.deterministicMode = false;
      this.fpsFrames = 0;
      this.fpsAccum = 0;
      this.currentFps = 60;

      // Audio lip-sync state
      this.audioCtx = null;
      this.analyser = null;
      this.audioSource = null;
      this.audioTimeData = null;
      this.demoSpeakingTimer = null;
      this.isDemoSpeaking = false;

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
        uEyeMaskRect: gl.getUniformLocation(prog, "uEyeMaskRect"),
        uEyeClipSquash: gl.getUniformLocation(prog, "uEyeClipSquash"),
        uBlushBoost: gl.getUniformLocation(prog, "uBlushBoost"),
        uCheekLeft: gl.getUniformLocation(prog, "uCheekLeft"),
        uCheekRight: gl.getUniformLocation(prog, "uCheekRight"),
        uHeadShift: gl.getUniformLocation(prog, "uHeadShift"),
        uTeleportFlash: gl.getUniformLocation(prog, "uTeleportFlash"),
        uWireframe: gl.getUniformLocation(prog, "uWireframe"),
      };
    }

    async loadManifest(url) {
      const resp = await fetch(url);
      if (!resp.ok) throw new Error("无法加载图层清单: " + resp.status);
      this.manifest = await resp.json();
      this.worldW = this.manifest.canvasWidth || 1728;
      this.worldH = this.manifest.canvasHeight || 2304;

      const loadPromises = this.manifest.layers.map((meta) => this._loadLayer(meta));
      const loaded = await Promise.all(loadPromises);
      loaded.sort((a, b) => a.meta.zIndex - b.meta.zIndex);
      this.drawOrder = loaded;
      this.layers.clear();
      for (const item of loaded) {
        this.layers.set(item.meta.id, item);
      }

      const depthUrl = (this.manifest.depthMap || "assets/skins/sophie_a17_full/depth_map.png") + "?v=4";
      await this._loadDepthMap(depthUrl);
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

    _loadLayer(meta) {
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

          let cols = 12;
          let rows = 12;
          if (meta.id === "torso_inner") {
            cols = 40;
            rows = 36;
          } else if (meta.id === "legs_and_boots") {
            cols = 28;
            rows = 42;
          } else if (meta.id === "coat_front_left" || meta.id === "coat_front_right") {
            cols = 26;
            rows = 36;
          } else if (meta.id === "skirt_red" || meta.id === "coat_shadow_inner") {
            cols = 28;
            rows = 24;
          } else if (meta.id === "arm_staff_right") {
            cols = 26;
            rows = 40;
          } else if (meta.id.startsWith("arm_") || meta.id === "arms_reading_book" || meta.id === "coat_back_hem") {
            cols = 22;
            rows = 24;
          } else if (meta.id === "head_base") {
            cols = 36;
            rows = 36;
          } else if (meta.id === "front_bangs" || meta.id === "bangs_shadow" || meta.id === "back_hair_left") {
            cols = 20;
            rows = 20;
          } else if (meta.id === "upper_lash_left" || meta.id === "upper_lash_right") {
            cols = 18;
            rows = 8;
          } else if (meta.id.startsWith("mouth_")) {
            cols = 10;
            rows = 8;
          } else {
            cols = 8;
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
        img.src = meta.file + "?v=4";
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
      // Keep 2D VFX overlay at 1x CSS resolution and hidden when idle for zero compositor overhead!
      this._fxDprScale = 1 / dpr;
      if (this.fxCanvas && (this.fxCanvas.width !== cssW || this.fxCanvas.height !== cssH)) {
        this.fxCanvas.width = cssW;
        this.fxCanvas.height = cssH;
      }

      const panelEl = document.getElementById("controlPanel");
      const isNarrow = window.innerWidth <= 780;
      const panelOpen = panelEl && !panelEl.classList.contains("is-collapsed");
      const availH = isNarrow && panelOpen ? h * 0.56 : h;
      const panelW = window.innerWidth > 900 && panelOpen ? 374 * dpr : 0;
      const stageW = Math.max(300, w - panelW);

      if (this.closeupMode) {
        // Upper-body 4K closeup framing (shows head down to alchemy book / skirt top)
        const fitScale = (availH * 0.92) / 1080.0;
        this.viewScale = fitScale;
        const roamSpan = stageW * 0.23;
        this.viewOffset = [
          stageW * 0.5 + this.roamNormX * roamSpan + this.panUserOffset[0] * dpr,
          availH * 0.54 + (this.worldH * 0.5 - 615.0) * fitScale + this.panUserOffset[1] * dpr,
        ];
      } else {
        // Full-body head-to-boots framing (leaves headroom for winged alchemy staff y=65..2255)
        const fitScale = (availH * 0.93) / 2240.0;
        this.viewScale = fitScale;
        const roamSpan = stageW * 0.26;
        this.viewOffset = [
          stageW * 0.5 + this.roamNormX * roamSpan + this.panUserOffset[0] * dpr,
          availH * 0.505 + this.panUserOffset[1] * dpr,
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
    // Unified AvatarAdapter Public API + Alchemy Action & Teleport Extensions
    // =========================================================================
    setExpression(name) {
      if (!Object.prototype.hasOwnProperty.call(this.expWeights, name)) return false;
      this.currentExpression = name;
      return true;
    }

    setActionMode(mode) {
      if (!["idle", "staff", "book"].includes(mode)) return false;
      if (this.actionMode !== mode) {
        this.actionMode = mode;
        // Inject gentle cloth/arm spring impulse when switching posture
        this.coatSpring.impulse(mode === "staff" ? 55 : -35, -25);
        this.bangsSpring.impulse(mode === "book" ? 0 : 28, mode === "book" ? 32 : -18);
        if (mode === "staff") {
          this.staffFlourishTimer = 1.45;
          this._spawnOrbSparkles(12);
        } else if (mode === "book") {
          this.bookReadTimer = 0;
        }
        if (this.onStateChange) this.onStateChange(this.actionMode, this.roamSlot);
      }
      return true;
    }

    triggerStaffFlourish() {
      this.setActionMode("staff");
      this.staffFlourishTimer = 1.55;
      this.coatSpring.impulse(65, -35);
      this.backHairSpring.impulse(-75, -30);
      this._spawnOrbSparkles(20);
      this._playAlchemyChime("flourish");
    }

    /**
     * Alchemy Starlight Blink-Teleport across horizontal desktop stage (-1 Left | 0 Center | +1 Right)
     */
    triggerBlinkTeleport(targetSlot = null) {
      if (this.teleportState) return false;
      let nextSlot = targetSlot;
      if (nextSlot === null || nextSlot === undefined || nextSlot === this.roamSlot) {
        const choices = [-1, 0, 1].filter((s) => s !== this.roamSlot);
        nextSlot = choices[Math.floor(Math.random() * choices.length)];
      }
      const prevMode = this.actionMode;
      this.setActionMode("staff");
      this.staffFlourishTimer = 1.3;
      this.setExpression("wink");

      this.teleportState = {
        t: 0,
        dur: 1.12,
        fromSlot: this.roamSlot,
        toSlot: nextSlot,
        jumped: false,
        prevMode,
      };

      // Spawn departure magic circle at feet & chest (scaled to 1x CSS fxCanvas space)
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
      const durations = {
        greet: 1.35,
        nod: 0.95,
        tilt: 1.45,
        bounce: 1.15,
        headpat: 1.6,
        wave_staff: 1.55,
        read_book: 2.4,
        blink_teleport: 1.15,
      };
      if (name === "wave_staff") {
        this.triggerStaffFlourish();
        return true;
      }
      if (name === "read_book") {
        this.setActionMode("book");
        return true;
      }
      if (name === "blink_teleport") {
        return this.triggerBlinkTeleport();
      }
      const dur = durations[name] || 1.2;
      this.activeMotion = { name, t: 0, dur };
      if (name === "bounce") {
        this.bodyBounceSpring.impulse(0, -210);
        this.skirtSpring.impulse(0, -145);
        this.coatSpring.impulse(85, -135);
        this.bangsSpring.impulse(0, -110);
        this.backHairSpring.impulse(-80, -95);
      } else if (name === "headpat") {
        this.headSpring.impulse(32, 42);
        this.bangsSpring.impulse(55, 22);
      } else if (name === "tilt") {
        this.bangsSpring.impulse(72, 0);
        this.backHairSpring.impulse(-65, 0);
        this.coatSpring.impulse(42, 0);
      } else if (name === "greet" || name === "nod") {
        this.headSpring.impulse(0, 58);
        this.bangsSpring.impulse(0, 48);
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

    /**
     * Pixel-accurate hitTest across full-body & active prop layers
     */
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
        "arms_reading_book",
        "front_bangs",
        "head_base",
        "back_hair_left",
        "coat_front_left",
        "coat_front_right",
        "arm_staff_right",
        "arm_staff_left",
        "arm_idle_left",
        "arm_idle_right",
        "whale_pendant",
        "torso_inner",
        "skirt_red",
        "legs_and_boots",
      ];

      for (const id of checkIds) {
        if (id === "arms_reading_book" && this.modeWeights.book < 0.35) continue;
        if ((id === "arm_staff_right" || id === "arm_staff_left") && this.modeWeights.staff < 0.35) continue;
        if ((id === "arm_idle_left" || id === "arm_idle_right") && this.modeWeights.idle < 0.35) continue;

        const lay = this.layers.get(id);
        if (!lay) continue;
        const { meta, hitW, hitH, alphaGrid } = lay;
        const isHeadPart = id === "head_base" || id === "front_bangs" || id === "back_hair_left";
        const lx = wx - (meta.x + (isHeadPart ? this._lastHeadShiftX || 0 : 0));
        const ly = wy - (meta.y + (isHeadPart ? this._lastHeadShiftY || 0 : 0));
        if (lx >= 0 && lx < meta.w && ly >= 0 && ly < meta.h) {
          const gx = Math.min(hitW - 1, Math.floor((lx / meta.w) * hitW));
          const gy = Math.min(hitH - 1, Math.floor((ly / meta.h) * hitH));
          const a = alphaGrid[gy * hitW + gx];
          if (a > 24) {
            let zone = "body";
            if (id === "arms_reading_book") {
              zone = "book";
            } else if (id === "arm_staff_right" && wx > 1180) {
              zone = "staff";
            } else if (id.startsWith("arm_")) {
              zone = "hand";
            } else if (isHeadPart) {
              zone = wy < 310 ? "headtop" : "face";
            } else if (id === "whale_pendant" || (wy > 530 && wy < 635 && wx > 800 && wx < 930)) {
              zone = "pendant";
            } else if (id === "skirt_red") {
              zone = "skirt";
            } else if (id === "legs_and_boots") {
              zone = wy > 1820 ? "boots" : "legs";
            }
            return { hit: true, alpha: a / 255, zone, worldX: wx, worldY: wy };
          }
        }
      }
      return { hit: false, alpha: 0, zone: null };
    }

    // =========================================================================
    // Alchemy Starlight VFX Helpers (2D Overlay Canvas)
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
        const spd = (38 + Math.random() * 145) * vMul;
        this.fxParticles.push({
          x: ox + (Math.random() - 0.5) * 22,
          y: oy + (Math.random() - 0.5) * 22,
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd - 20,
          size: (2.8 + Math.random() * 4.5) * clamp(vMul, 0.65, 1.35),
          color: colors[i % colors.length],
          life: 0,
          maxLife: 0.45 + Math.random() * 0.48,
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

    _updateAndDrawFx(dt) {
      if (!this.fxCtx || !this.fxCanvas) return;

      // Ambient sparkles off the alchemy staff orb while staff mode is active
      if (this.modeWeights.staff > 0.55 && Math.random() < dt * (this.staffFlourishTimer > 0 ? 24 : 4.5)) {
        this._spawnOrbSparkles(1);
      }

      const hasActiveFx = this.fxRings.length > 0 || this.fxParticles.length > 0;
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

      // 1. Draw rotating Alchemical Magic Circles (zero slow software shadowBlur!)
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
        if (rg.kind === "ground") {
          ctx.scale(1.0, 0.36);
        }
        ctx.rotate(rg.rot);

        // Soft outer glow stroke (replaces expensive Gaussian shadowBlur)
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

      // 2. Draw 4-point starlight particles (fast dual-pass glow, zero shadowBlur)
      for (let i = this.fxParticles.length - 1; i >= 0; i--) {
        const pt = this.fxParticles[i];
        pt.life += dt;
        if (pt.life >= pt.maxLife) {
          this.fxParticles.splice(i, 1);
          continue;
        }
        pt.x += pt.vx * dt;
        pt.y += pt.vy * dt;
        pt.vx *= Math.pow(0.25, dt);
        pt.vy = pt.vy * Math.pow(0.35, dt) - 18 * dt;

        const p = pt.life / pt.maxLife;
        const alpha = Math.sin((1 - p) * Math.PI * 0.5);
        const s = pt.size * (1 - p * 0.45);

        ctx.save();
        ctx.translate(pt.x, pt.y);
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
        ctx.restore();
      }
    }

    _playAlchemyChime(kind) {
      if (!this.audioCtx || this.audioCtx.state !== "running") return;
      const now = this.audioCtx.currentTime;
      const freqs = kind === "teleport" ? [587.33, 783.99, 1046.5, 1318.5] : [659.25, 880.0, 1174.66];
      freqs.forEach((f, idx) => {
        const osc = this.audioCtx.createOscillator();
        const gain = this.audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(f, now + idx * 0.045);
        gain.gain.setValueAtTime(0.0008, now + idx * 0.045);
        gain.gain.exponentialRampToValueAtTime(0.025, now + idx * 0.045 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0006, now + idx * 0.045 + 0.26);
        osc.connect(gain);
        gain.connect(this.audioCtx.destination);
        osc.start(now + idx * 0.045);
        osc.stop(now + idx * 0.045 + 0.28);
      });
    }

    // =========================================================================
    // Physics & Three-Layer Full-Body Animation Update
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

      // 0. Autonomous Desktop Roaming Demo State Machine (Read Book -> Wave Staff -> Blink Teleport!)
      if (this.autoRoam && !this.teleportState && !this.isDemoSpeaking) {
        this.autoRoamTimer -= safeDt;
        if (this.autoRoamTimer <= 0) {
          const roll = Math.random();
          if (roll < 0.44) {
            this.triggerBlinkTeleport();
            this.autoRoamTimer = 6.2 + Math.random() * 2.5;
          } else if (this.actionMode !== "book" && roll < 0.78) {
            this.setActionMode("book");
            this.setExpression("normal");
            this.autoRoamTimer = 5.5 + Math.random() * 2.0;
          } else {
            this.setActionMode("idle");
            this.setExpression("happy");
            this.playMotion("greet");
            this.autoRoamTimer = 4.5 + Math.random() * 2.0;
          }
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
          // Wind-up: wave staff & charge golden glow
          const charge = smoothstep(0.08, 0.38, p);
          this.teleportFlash = charge * 0.55;
        } else if (p < 0.54) {
          // Dematerialize pinch into vertical starlight beam!
          const pinch = smoothstep(0.38, 0.52, p);
          this.blinkScale = [lerp(1.0, 0.12, pinch), lerp(1.0, 1.14, pinch)];
          this.teleportFlash = lerp(0.55, 1.0, pinch);
          this.teleportOpacity = 1.0 - smoothstep(0.46, 0.54, p);
        } else {
          if (!ts.jumped) {
            ts.jumped = true;
            const [oldX, midY] = this.worldToScreen(864, 1080);
            const [, feetY] = this.worldToScreen(864, 2195);
            this.roamSlot = ts.toSlot;
            this.roamNormX = ts.toSlot;
            this.resize();
            const [newX] = this.worldToScreen(864, 1080);
            this._spawnTeleportBurst(oldX, newX, midY, feetY);

            // Arrival landing spring cushion!
            this.bodyBounceSpring.y = -28;
            this.bodyBounceSpring.impulse(0, 225);
            this.skirtSpring.impulse((ts.fromSlot - ts.toSlot) * 95, 145);
            this.coatSpring.impulse(135, 120);
            this.backHairSpring.impulse((ts.fromSlot - ts.toSlot) * 110, 75);
            this.bangsSpring.impulse((ts.fromSlot - ts.toSlot) * 65, 55);
            this.setExpression("happy");
            if (this.onStateChange) this.onStateChange(this.actionMode, this.roamSlot);
          }
          // Rematerialize out of starlight!
          const appear = smoothstep(0.54, 0.72, p);
          this.blinkScale = [lerp(0.16, 1.0, appear), lerp(1.12, 1.0, appear)];
          this.teleportFlash = (1.0 - smoothstep(0.54, 0.85, p)) * 0.9;
          this.teleportOpacity = smoothstep(0.54, 0.64, p);
        }

        if (p >= 1) {
          const restore = ts.prevMode === "book" ? "idle" : ts.prevMode;
          this.teleportState = null;
          if (!this.autoRoam && restore === "idle") {
            this.setActionMode("idle");
          }
          setTimeout(() => {
            if (this.currentExpression === "happy") this.setExpression("normal");
          }, 900);
        }
      }

      // Smoothly transition actionMode weights ("idle" | "staff" | "book")
      const modeLerp = 1 - Math.exp(-safeDt * 10.5);
      for (const k of ["idle", "staff", "book"]) {
        this.modeWeights[k] = lerp(this.modeWeights[k], k === this.actionMode ? 1 : 0, modeLerp);
      }
      if (this.staffFlourishTimer > 0) {
        this.staffFlourishTimer = Math.max(0, this.staffFlourishTimer - safeDt);
      }
      this.staffWavePhase += safeDt * (this.staffFlourishTimer > 0 ? 7.2 : 2.1);

      // 1. Base Layer: Organic breathing & subtle weight shift
      const breath = Math.sin(t * 1.95) * 0.78 + Math.sin(t * 3.9) * 0.22;
      let idleDriftX = Math.sin(t * 0.85) * 0.11 + Math.sin(t * 1.73) * 0.05;
      let idleDriftY = Math.cos(t * 1.12) * 0.07;

      // Book-reading autonomous gaze & head pitch micro-acting!
      let bookPitch = 0;
      let bookRoll = 0;
      if (this.modeWeights.book > 0.05) {
        this.bookReadTimer += safeDt;
        const bw = this.modeWeights.book;
        // Eyes scan left-to-right across the parchment pages, then carriage-return to next line!
        const lineCycle = (this.bookReadTimer * 0.42) % 1.0;
        const scanX = lineCycle < 0.82 ? lerp(-0.32, 0.32, lineCycle / 0.82) : lerp(0.32, -0.32, (lineCycle - 0.82) / 0.18);
        idleDriftX = lerp(idleDriftX, scanX, bw * 0.85);
        idleDriftY = lerp(idleDriftY, 0.56, bw * 0.9);
        bookPitch = 0.34 * bw + Math.sin(this.bookReadTimer * 1.8) * 0.05 * bw;
        bookRoll = Math.sin(this.bookReadTimer * 0.95) * 0.18 * bw;
      }

      // 2. Middle Layer: One-shot motions & expression weights
      let motionYaw = 0;
      let motionPitch = bookPitch;
      let motionRoll = bookRoll;
      let motionLiftY = 0;
      let motionHeadpatSquish = 0;

      if (this.activeMotion) {
        this.activeMotion.t += safeDt;
        const p = clamp(this.activeMotion.t / this.activeMotion.dur, 0, 1);
        const env = Math.sin(p * Math.PI);
        const name = this.activeMotion.name;
        if (name === "greet" || name === "nod") {
          motionPitch += Math.sin(p * Math.PI * 2.0) * 0.62 * (1 - p * 0.35);
          motionRoll += env * 0.15;
        } else if (name === "tilt") {
          motionRoll += Math.sin(p * Math.PI) * 0.85;
          motionYaw += Math.sin(p * Math.PI) * 0.32;
        } else if (name === "bounce") {
          motionLiftY = -Math.abs(Math.sin(p * Math.PI * 2.0)) * 22.0 * (1 - p * 0.4);
        } else if (name === "headpat") {
          motionHeadpatSquish = env;
          motionPitch += env * 0.36;
          motionRoll += Math.sin(p * Math.PI * 3.0) * 0.30 * env;
        }
        if (p >= 1) {
          this.activeMotion = null;
        }
      }

      const expSpeed = 1 - Math.exp(-safeDt * 11.0);
      for (const key of Object.keys(this.expWeights)) {
        this.expWeights[key] = lerp(this.expWeights[key], key === this.currentExpression ? 1 : 0, expSpeed);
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

      // 3. Fixed 120Hz Physics Sub-Stepping
      const userGazeMul = 1.0 - this.modeWeights.book * 0.65;
      const targetGX = clamp((this.autoGaze ? this.targetGazeX * userGazeMul : 0) + idleDriftX, -1.15, 1.15);
      const targetGY = clamp((this.autoGaze ? this.targetGazeY * userGazeMul : 0) + idleDriftY, -1.15, 1.15);
      const gazeLerp = 1 - Math.exp(-safeDt * 16.0);
      const prevCurGX = this.curGazeX;
      const prevCurGY = this.curGazeY;
      this.curGazeX = lerp(this.curGazeX, targetGX, gazeLerp);
      this.curGazeY = lerp(this.curGazeY, targetGY, gazeLerp);

      // KYS Law 2 & Law 5 triggers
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
        const prevBy = this.bodyBounceSpring.y;

        this.headSpring.step(fixedStep);
        this.bodyBounceSpring.step(fixedStep);
        this.pupilSpring.step(fixedStep);
        this.catchlightSpring.step(fixedStep);
        this.lashFlutterSpring.step(fixedStep);

        const headVelX = (this.headSpring.x - prevHx) / fixedStep;
        const headVelY = (this.headSpring.y - prevHy) / fixedStep;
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

        // Coat front panels & pleated skirt react to wind, torso lean & vertical landing velocity!
        this.coatSpring.tx = (windWave * 1.35 - headVelX * 2.4 + Math.abs(bodyVelY) * 0.025) * this.physicsStrength;
        this.coatSpring.ty = (-bodyVelY * 0.045 + breath * 2.2) * this.physicsStrength;
        this.coatSpring.step(fixedStep);

        this.skirtSpring.tx = (windWave * 1.05 - headVelX * 1.8 - this.headSpring.x * 3.2) * this.physicsStrength;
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

      this._deformAllMeshes(breath, motionRoll, motionHeadpatSquish);
      this._updateAndDrawFx(safeDt);
    }

    _deformAllMeshes(breath, motionRoll, headpatSquish) {
      const gl = this.gl;
      const hx = this.headSpring.x;
      const hy = this.headSpring.y;
      const bounceY = this.bodyBounceSpring.y;
      const mouthOpen = this.smoothedMouthOpen;

      // =======================================================================
      // 6-Joint Continuous Full-Body Chain (1728x2304 space):
      // Boots (y=2248, planted 0 slip) -> Knees (y=1625, flex cushion) ->
      // Pelvis/Waist (y=925) -> Ribcage/Shoulders -> Flexible Neck (y=556) -> Head
      // =======================================================================
      const feetY = 2248.0;
      const waistRestX = 864.0;
      const waistRestY = 925.0;
      const neckRestX = 863.0;
      const neckRestY = 556.0;

      // Upward jump lifts boots slightly; downward landing cushions into knees while boots stay planted at feetY!
      const airJumpLiftY = Math.min(0, bounceY * 0.55);
      const kneeCushionY = Math.max(0, bounceY * 0.85) + (1 - breath) * 1.4;
      const hipSwayX = Math.sin(this.time * 0.92) * 3.2 + hx * 4.6;

      // 1. Legs & Pelvis kinematic evaluator (wy: 925..2255)
      const evalLowerBody = (wx, wy) => {
        const legUp = smoothstep(feetY, 1020.0, wy); // 0 at boot soles -> 1 at pelvis/waist
        const kneeArc = Math.sin(clamp((feetY - wy) / (feetY - 1020.0), 0, 1) * Math.PI);
        // Subtle 2.5D leg depth relief
        let legDepth = 0;
        if (this.kysDepthMode && this.depthGrid) {
          const d = this._sampleDepth(wx, wy);
          if (d !== null) legDepth = d * 2.2 * legUp;
        }
        const tx = wx + hipSwayX * legUp + hx * legDepth;
        // When knees cushion downward, knees push slightly outward/forward while ankles stay planted!
        const ty = wy + airJumpLiftY + kneeCushionY * (legUp * 0.82 + kneeArc * 0.25);
        return [tx, ty];
      };

      const [liveWaistX, liveWaistY] = evalLowerBody(waistRestX, waistRestY);
      const torsoRoll = hx * 0.022 + motionRoll * 0.036 - this.expWeights.wink * 0.012;
      const cosT = Math.cos(torsoRoll);
      const sinT = Math.sin(torsoRoll);

      // 2. Upper Torso & Ribcage evaluator (anchored seamlessly to liveWaist!)
      const evalTorsoPoint = (wx, wy) => {
        const upW = smoothstep(1060.0, 560.0, wy);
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

        tx += (hx * 5.6 + hx * 3.2 * depthChest) * upW + ((wx - 864.0) / 220.0) * breath * 2.4 * chestBand;
        ty += (hy * 2.8 + hy * 1.4 * depthChest - breath * 4.2 + bounceY * 0.45) * upW;
        return [tx, ty];
      };

      // 3. Cervical Neck Joint rides directly on top of moving torso
      const [neckJointX, neckJointY] = evalTorsoPoint(neckRestX, neckRestY);
      const headRollRad = torsoRoll + hx * 0.045 + motionRoll * 0.072 - this.expWeights.wink * 0.024;
      const cosH = Math.cos(headRollRad);
      const sinH = Math.sin(headRollRad);

      const evalHeadSkeleton = (wx, wy) => {
        const neckArm = clamp((neckRestY - wy) / 195.0, -0.15, 1.85);
        const leanX = hx * 3.8 * clamp(neckArm, 0, 1.35);
        const pitchY = hy * 4.0 * clamp(neckArm, 0, 1.35) - breath * 0.9 + bounceY * 0.16 + headpatSquish * 4.2;
        const squishY = headpatSquish * clamp((500.0 - wy) / 330.0, 0, 1) * 6.2;

        const rx = wx - neckRestX;
        const ry = wy + squishY - neckRestY;
        return [
          rx * cosH - ry * sinH + neckJointX + leanX,
          rx * sinH + ry * cosH + neckJointY + pitchY,
        ];
      };

      const [liveFaceX, liveFaceY] = evalHeadSkeleton(863.0, 420.0);
      this._lastHeadShiftX = liveFaceX - 863.0;
      this._lastHeadShiftY = liveFaceY - 420.0;

      // 4. KYS Law 1 Eye-Muscle Contraction (scaled to 1728x2304 face: Left=(796,411), Right=(928,411))
      const closeL = this._effectiveLidClose(true);
      const closeR = this._effectiveLidClose(false);
      const squeezeBoost = 1.0 + 0.30 * this.expWeights.happy;

      const applyKysEyeMuscle = (wx, wy) => {
        if (!this.kysEyeMode) return [0, 0];
        let mdx = 0;
        let mdy = 0;
        if (closeL > 0.01) {
          const browWL = smoothstep(1.0, 0.08, Math.hypot((wx - 796.0) / 56.0, (wy - 352.0) / 48.0));
          const cheekWL = smoothstep(1.0, 0.10, Math.hypot((wx - 796.0) / 54.0, (wy - 446.0) / 40.0));
          mdy += (browWL * 3.1 - cheekWL * 2.7) * closeL * squeezeBoost;
          mdx += browWL * 0.9 * closeL;
        }
        if (closeR > 0.01) {
          const browWR = smoothstep(1.0, 0.08, Math.hypot((wx - 928.0) / 56.0, (wy - 352.0) / 48.0));
          const cheekWR = smoothstep(1.0, 0.10, Math.hypot((wx - 928.0) / 54.0, (wy - 446.0) / 40.0));
          mdy += (browWR * 3.1 - cheekWR * 2.7) * closeR * squeezeBoost;
          mdx -= browWR * 0.9 * closeR;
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
        const perspY = zFront * hy * 4.4 - ny * Math.abs(hy) * 1.4 * neckAttachTaper + jawDropWeight * mouthOpen * 4.2 + musY;
        return evalHeadSkeleton(wx + perspX, wy + perspY);
      };

      const coatSwX = clamp(this.coatSpring.x, -26, 26);
      const coatSwY = clamp(this.coatSpring.y, -14, 14);
      const skirtSwX = clamp(this.skirtSpring.x, -22, 22);
      const skirtSwY = clamp(this.skirtSpring.y, -12, 12);

      // Shoulder joints in live deformed torso coordinates for seamless arm attachment!
      const [shLX, shLY] = evalTorsoPoint(702.0, 608.0);
      const [shRX, shRY] = evalTorsoPoint(1026.0, 608.0);

      for (const lay of this.drawOrder) {
        const id = lay.meta.id;
        // Skip vertex deformation & WebGL buffer upload for inactive mode/expression layers!
        if ((id === "arm_idle_left" || id === "arm_idle_right") && this.modeWeights.idle <= 0.004) continue;
        if ((id === "arm_staff_left" || id === "arm_staff_right") && this.modeWeights.staff <= 0.004) continue;
        if (id === "arms_reading_book" && this.modeWeights.book <= 0.004) continue;
        if ((id === "blink_left" || id === "happy_eye_left") && closeL <= 0.01) continue;
        if ((id === "blink_right" || id === "happy_eye_right") && closeR <= 0.01) continue;
        if ((id === "mouth_mid" || id === "mouth_open") && mouthOpen <= 0.02) continue;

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
          const swMul = isShadow ? 0.52 : 1.0;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const [tx, ty] = evalTorsoPoint(wx, wy);
            const hemW = Math.pow(clamp((wy - 920.0) / 455.0, 0, 1), 1.45);
            const flareX = ((wx - 864.0) / 310.0) * (breath * 2.5 + Math.abs(coatSwY) * 0.35) * hemW;
            dyn[i] = tx + (skirtSwX * hemW + flareX) * swMul;
            dyn[i + 1] = ty + skirtSwY * 0.45 * hemW * swMul;
          }
        } else if (id === "torso_inner") {
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const [txT, tyT] = evalTorsoPoint(wx, wy);
            if (wy < 595.0) {
              // Continuous Flexible Neck + Burgundy Choker bending zone (0% at collarbone y=590 -> 95% at chin y=495)
              const radialNeck = smoothstep(105.0, 48.0, Math.abs(wx - 863.0));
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

            // Stand-up teal coat collar follows ~46% of head/neck bend so collar frames neck cleanly
            if (!isBack && !isShadow && wy < 595.0) {
              const colFollow = smoothstep(592.0, 504.0, wy) * smoothstep(180.0, 75.0, Math.abs(wx - 863.0)) * 0.46;
              const [txH, tyH] = evalHeadSkeleton(wx, wy);
              tx = lerp(tx, txH, colFollow);
              ty = lerp(ty, tyH, colFollow);
            }

            // Lower flared coat skirt & mint-bow pouches billow & sway dynamically below y=760!
            const capeW = Math.pow(clamp((wy - 740.0) / 880.0, 0, 1), 1.45);
            if (isBack) {
              tx += -coatSwX * 0.45 * capeW + skirtSwX * 0.35 * capeW;
              ty += coatSwY * 0.3 * capeW;
            } else if (isShadow) {
              tx += coatSwX * 0.55 * capeW;
            } else {
              const billowOut = sideSign * (breath * 3.4 + Math.max(0, coatSwY) * 0.65) * capeW;
              tx += coatSwX * capeW + billowOut;
              ty += coatSwY * 0.5 * capeW;
            }
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "arm_idle_left" || id === "arm_idle_right" || id === "arm_staff_left") {
          const isLeft = id.endsWith("left");
          const pivRestX = isLeft ? 702.0 : 1026.0;
          const pivRestY = 608.0;
          const pivLiveX = isLeft ? shLX : shRX;
          const pivLiveY = isLeft ? shLY : shRY;
          // Gentle organic breathing arm relaxation + greet wave on right hand!
          const greetWave =
            !isLeft && this.activeMotion && this.activeMotion.name === "greet"
              ? Math.sin(this.activeMotion.t * 11.0) * 0.08
              : 0;
          const armAng =
            torsoRoll * 0.85 +
            (isLeft ? 1 : -1) * (breath * 0.026 + clamp(coatSwY, -10, 10) * 0.003) +
            greetWave;
          const ca = Math.cos(armAng);
          const sa = Math.sin(armAng);
          for (let i = 0; i < n; i += 2) {
            const dx = base[i] - pivRestX;
            const dy = base[i + 1] - pivRestY;
            dyn[i] = dx * ca - dy * sa + pivLiveX;
            dyn[i + 1] = dx * sa + dy * ca + pivLiveY;
          }
        } else if (id === "arm_staff_right") {
          // Raised right arm + Winged Rainbow-Crystal Alchemy Staff with dual Shoulder + Wrist wave articulation!
          const pivRestX = 1026.0;
          const pivRestY = 612.0;
          const flourishBoost = this.staffFlourishTimer > 0 ? 1.0 + 1.85 * clamp(this.staffFlourishTimer, 0, 1) : 1.0;
          const shoulderWave = Math.sin(this.staffWavePhase) * 0.055 * flourishBoost - breath * 0.022;
          const wristWhip = Math.cos(this.staffWavePhase - 0.55) * 0.075 * flourishBoost;

          const ang1 = torsoRoll * 0.85 + shoulderWave;
          const c1 = Math.cos(ang1);
          const s1 = Math.sin(ang1);
          const c2 = Math.cos(wristWhip);
          const s2 = Math.sin(wristWhip);

          const wristRestX = 1352.0;
          const wristRestY = 736.0;
          const wdx0 = wristRestX - pivRestX;
          const wdy0 = wristRestY - pivRestY;
          const wristLiveX = wdx0 * c1 - wdy0 * s1 + shRX;
          const wristLiveY = wdx0 * s1 + wdy0 * c1 + shRY;

          // Track exact live position of the staff's rainbow crystal orb (1306, 314) for particle emission!
          const odx0 = 1306.0 - pivRestX;
          const ody0 = 314.0 - pivRestY;
          const oMidX = odx0 * c1 - ody0 * s1 + shRX;
          const oMidY = odx0 * s1 + ody0 * c1 + shRY;
          const owx = oMidX - wristLiveX;
          const owy = oMidY - wristLiveY;
          this._liveOrbWorld = [owx * c2 - owy * s2 + wristLiveX, owx * s2 + owy * c2 + wristLiveY];

          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const dx = wx - pivRestX;
            const dy = wy - pivRestY;
            let tx = dx * c1 - dy * s1 + shRX;
            let ty = dx * s1 + dy * c1 + shRY;

            // Smooth progressive wrist-whip weight along the staff shaft & winged orb (x > 1230)!
            const staffW = smoothstep(1215.0, 1345.0, wx);
            if (staffW > 0.001) {
              const rwx = tx - wristLiveX;
              const rwy = ty - wristLiveY;
              const wtx = rwx * c2 - rwy * s2 + wristLiveX;
              const wty = rwx * s2 + rwy * c2 + wristLiveY;
              tx = lerp(tx, wtx, staffW);
              ty = lerp(ty, wty, staffW);
            }
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "arms_reading_book") {
          // Bent forearms + open Mysterious Alchemy Recipe Book breathing & tilting gently with chest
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
            const chinDist = Math.hypot((wx - 863.0) / 60.0, (wy - 498.0) / 34.0);
            const jawW = smoothstep(1.0, 0.1, chinDist);
            let [tx, ty] = transformHeadPoint(wx, wy, 1.0, jawW, true);

            // Soft spring sway on lower cheek hair locks (outside face skin x<758 or x>968, below y=385)
            if (wy > 385.0 && (wx < 758.0 || wx > 968.0)) {
              const lockW = Math.pow(clamp((wy - 385.0) / 150.0, 0, 1), 1.65);
              tx += sideSwX * 0.68 * lockW;
              ty += Math.abs(sideSwX) * 0.12 * lockW;
            }

            // Gentle cloth flutter on outer headscarf wing corners (left wing x<712, right wing x>1012)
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
            // Strictly 0.0 sway above crown root (y <= 236) so crown hairline never separates!
            const tipW = Math.pow(clamp((wy - 236.0) / 156.0, 0, 1), 1.65);
            const [tx, ty] = transformHeadPoint(wx, wy, isShadow ? 1.04 : 1.15, 0, true);
            dyn[i] = tx + bSwX * tipW + hx * 2.0 * tipW * mul;
            dyn[i + 1] = ty + bSwY * 0.52 * tipW;
          }
        } else if (id === "iris_left" || id === "iris_right" || id === "highlight_left" || id === "highlight_right") {
          const isHighlight = id.startsWith("highlight");
          const gazeMul = isHighlight ? 0.66 : 1.0;
          const srcGX = this.kysEyeMode ? (isHighlight ? this.catchlightSpring.x : this.pupilSpring.x) : this.curGazeX;
          const srcGY = this.kysEyeMode ? (isHighlight ? this.catchlightSpring.y : this.pupilSpring.y) : this.curGazeY;
          const bellDropY = this.kysEyeMode ? -5.0 * Math.pow(this.bellRollCharge, 1.35) : 0;

          const sparkleX = isHighlight ? Math.sin(this.time * 5.2) * 0.42 : 0;
          const sparkleY = isHighlight ? Math.cos(this.time * 4.4) * 0.42 : 0;
          const gx = srcGX * 7.8 * gazeMul + sparkleX;
          const gy = srcGY * 5.2 * gazeMul + bellDropY * gazeMul + sparkleY;
          for (let i = 0; i < n; i += 2) {
            const [tx, ty] = transformHeadPoint(base[i] + gx, base[i + 1] + gy, 1.03, 0);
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
          const smileCurve = this.expWeights.happy * 2.2 + this.expWeights.wink * 1.8 - this.expWeights.shy * 1.2;
          for (let i = 0; i < n; i += 2) {
            const wx = base[i];
            const wy = base[i + 1];
            const cornerFactor = Math.pow((wx - 863.0) / 30.0, 2);
            const [tx, ty] = transformHeadPoint(wx, wy - smileCurve * cornerFactor, 1.05, 0.35);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "mouth_mid") {
          const upperLipY = 470.0;
          const mouthCenterX = 863.0;
          const scaleY = 0.55 + 0.65 * clamp(mouthOpen / 0.55, 0, 1.2);
          const scaleX = 0.90 + 0.14 * clamp(mouthOpen, 0, 1);
          for (let i = 0; i < n; i += 2) {
            const wx = mouthCenterX + (base[i] - mouthCenterX) * scaleX;
            const wy = upperLipY + (base[i + 1] - upperLipY) * scaleY;
            const [tx, ty] = transformHeadPoint(wx, wy, 1.05, 0.45);
            dyn[i] = tx;
            dyn[i + 1] = ty;
          }
        } else if (id === "mouth_open") {
          const upperLipY = 469.0;
          const mouthCenterX = 863.0;
          const scaleY = 0.52 + 0.56 * Math.pow(clamp(mouthOpen, 0, 1), 0.85);
          const scaleX = 0.88 + 0.14 * clamp(mouthOpen, 0, 1) + this.expWeights.happy * 0.04;
          for (let i = 0; i < n; i += 2) {
            const wx = mouthCenterX + (base[i] - mouthCenterX) * scaleX;
            const wy = upperLipY + (base[i + 1] - upperLipY) * scaleY;
            const [tx, ty] = transformHeadPoint(wx, wy, 1.05, 0.52);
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
      const w = this.expWeights;
      const calmClose = w.calm;
      const happyClose = w.happy + (isLeft ? 0 : w.wink);
      return clamp(Math.max(this.blinkValue, calmClose, happyClose), 0, 1);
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

      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

      gl.useProgram(this.program);
      gl.uniform2f(this.uniforms.uCanvasSize, this.canvas.width, this.canvas.height);
      gl.uniform2f(this.uniforms.uWorldCenter, this.worldW * 0.5, this.worldH * 0.5);
      gl.uniform2f(this.uniforms.uViewOffset, this.viewOffset[0], this.viewOffset[1]);
      gl.uniform1f(this.uniforms.uViewScale, this.viewScale);
      gl.uniform2f(this.uniforms.uBlinkScale, this.blinkScale[0], this.blinkScale[1]);
      gl.uniform2f(this.uniforms.uBlinkPivot, 864.0, 1180.0);
      gl.uniform2f(this.uniforms.uCheekLeft, 792.0, 444.0);
      gl.uniform2f(this.uniforms.uCheekRight, 932.0, 444.0);
      gl.uniform2f(this.uniforms.uHeadShift, this._lastHeadShiftX || 0, this._lastHeadShiftY || 0);
      gl.uniform1f(this.uniforms.uTeleportFlash, this.teleportFlash);

      const eyeMaskLayer = this.layers.get("eye_clip_mask");
      if (eyeMaskLayer) {
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D, eyeMaskLayer.tex);
        gl.uniform1i(this.uniforms.uEyeMaskTex, 1);
        const d = eyeMaskLayer.dynPositions;
        let minX = 1e9, minY = 1e9, maxX = -1e9, maxY = -1e9;
        for (let i = 0; i < d.length; i += 2) {
          if (d[i] < minX) minX = d[i];
          if (d[i] > maxX) maxX = d[i];
          if (d[i + 1] < minY) minY = d[i + 1];
          if (d[i + 1] > maxY) maxY = d[i + 1];
        }
        gl.uniform4f(this.uniforms.uEyeMaskRect, minX, minY, Math.max(1, maxX - minX), Math.max(1, maxY - minY));
      }

      const w = this.expWeights;
      const mw = this.modeWeights;
      const mouthOpen = this.smoothedMouthOpen;

      const happyL = clamp(w.happy, 0, 1);
      const happyR = clamp(w.happy + w.wink, 0, 1);
      const calmL = clamp(Math.max(w.calm, this.blinkValue * (1 - happyL)), 0, 1);
      const calmR = clamp(Math.max(w.calm * (1 - w.wink), this.blinkValue * (1 - happyR)), 0, 1);

      const blinkCoverL = smoothstep(0.32, 0.72, calmL);
      const blinkCoverR = smoothstep(0.32, 0.72, calmR);
      const happyCoverL = smoothstep(0.18, 0.65, happyL);
      const happyCoverR = smoothstep(0.18, 0.65, happyR);

      const openVisL = clamp(1.0 - Math.max(blinkCoverL, happyCoverL), 0, 1);
      const openVisR = clamp(1.0 - Math.max(blinkCoverR, happyCoverR), 0, 1);
      const blushBoost = clamp(w.happy * 0.65 + w.shy * 1.15 + w.wink * 0.45, 0, 1.3);
      const gazeDownHood = this.kysEyeMode ? clamp(this.pupilSpring.y * 0.36, -0.06, 0.38) : 0;

      // 3-Stage Mouth Blending: closed (0..0.14) -> mid oval (0.06..0.62) -> cheerful wide open (0.44..1.0)
      const wMouthClosed = 1.0 - smoothstep(0.04, 0.16, mouthOpen);
      const wMouthOpen = smoothstep(0.44, 0.68, mouthOpen);
      const wMouthMid = smoothstep(0.04, 0.16, mouthOpen) * (1.0 - wMouthOpen);

      gl.activeTexture(gl.TEXTURE0);
      gl.uniform1i(this.uniforms.uTex, 0);

      for (const lay of this.drawOrder) {
        const id = lay.meta.id;
        if (id === "eye_clip_mask") continue;

        let opacity = 1.0;
        let useEyeClip = 0;
        let eyeSquash = 0.0;
        let blush = 0.0;

        // Action Mode Arm/Prop Opacities
        if (id === "arm_idle_left" || id === "arm_idle_right") {
          opacity = mw.idle;
        } else if (id === "arm_staff_left" || id === "arm_staff_right") {
          opacity = mw.staff;
        } else if (id === "arms_reading_book") {
          opacity = mw.book;
        } else if (id === "head_base") {
          blush = blushBoost;
        } else if (id === "iris_left" || id === "highlight_left") {
          opacity = openVisL;
          useEyeClip = 1;
          eyeSquash = clamp(Math.max(calmL, happyL) + gazeDownHood, 0, 0.95);
        } else if (id === "iris_right" || id === "highlight_right") {
          opacity = openVisR;
          useEyeClip = 1;
          eyeSquash = clamp(Math.max(calmR, happyR) + gazeDownHood, 0, 0.95);
        } else if (id === "upper_lash_left") {
          opacity = openVisL;
        } else if (id === "upper_lash_right") {
          opacity = openVisR;
        } else if (id === "blink_left") {
          opacity = blinkCoverL * (1 - happyCoverL);
        } else if (id === "blink_right") {
          opacity = blinkCoverR * (1 - happyCoverR);
        } else if (id === "happy_eye_left") {
          opacity = happyCoverL;
        } else if (id === "happy_eye_right") {
          opacity = happyCoverR;
        } else if (id === "mouth_closed") {
          opacity = wMouthClosed;
        } else if (id === "mouth_mid") {
          opacity = wMouthMid;
        } else if (id === "mouth_open") {
          opacity = wMouthOpen;
        }

        opacity *= this.teleportOpacity;
        if (this.partOpacityOverrides.has(id)) {
          opacity *= this.partOpacityOverrides.get(id);
        }
        if (opacity <= 0.004) continue;

        gl.bindTexture(gl.TEXTURE_2D, lay.tex);
        gl.uniform1f(this.uniforms.uOpacity, opacity);
        gl.uniform1i(this.uniforms.uUseEyeClip, useEyeClip);
        gl.uniform1f(this.uniforms.uEyeClipSquash, eyeSquash);
        gl.uniform1f(this.uniforms.uBlushBoost, blush);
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
          const dt = this.lastRafTs ? (ts - this.lastRafTs) / 1000 : 1 / 60;
          this.lastRafTs = ts;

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
          exp: "normal",
          mode: "book",
          motion: "nod",
          text: "唔……奶奶留下的配方书上写着，要把星辰粉末和清澈泉水按三比一调合……",
          syllables: [0.35, 0.25, 0, 0.45, 0.55, 0.38, 0.62, 0.42, 0.72, 0.35, 0.58, 0.46, 0, 0.52, 0.78, 0.44, 0.66, 0.48, 0.54, 0.32],
        },
        {
          exp: "wink",
          mode: "staff",
          motion: "wave_staff",
          text: "看我的炼金手杖！只要轻轻一挥，就能闪现到桌面的另一边去咯！",
          syllables: [0.76, 0.52, 0.4, 0.85, 0.62, 0.45, 0, 0.58, 0.48, 0.72, 0.92, 0, 0.64, 0.52, 0.88, 0.46, 0.74, 0.55, 0.82, 0.35],
        },
        {
          exp: "happy",
          mode: "idle",
          motion: "bounce",
          text: "嘿嘿，全身都能活动的感觉太棒啦！接下来要在桌面上好好陪着你哦！",
          syllables: [0.62, 0.55, 0, 0.78, 0.52, 0.86, 0.48, 0.72, 0.65, 0.95, 0.75, 0, 0.62, 0.54, 0.82, 0.48, 0.76, 0.88, 0.64, 0.25],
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
    const speechBubble = document.getElementById("speechBubble");
    const speechText = document.getElementById("speechText");
    const controlPanel = document.getElementById("controlPanel");
    const panelToggle = document.getElementById("panelToggle");

    const engine = new Sophie25DEngine(canvas, fxCanvas);
    window.sophieAvatar = engine;

    const modeLabels = {
      idle: "常态站立",
      staff: "挥舞魔法杖",
      book: "翻阅配方书",
    };
    const slotLabels = {
      "-1": "桌面左侧",
      "0": "桌面中央",
      "1": "桌面右侧",
    };

    const syncModeChips = (mode) => {
      document.querySelectorAll("#actionModeGroup .chip").forEach((btn) => {
        btn.classList.toggle("is-active", btn.dataset.mode === mode);
      });
      if (hudModeLabel) hudModeLabel.textContent = `状态：${modeLabels[mode] || mode}`;
    };

    const syncBubblePosition = () => {
      const dpr = canvas.width / Math.max(1, canvas.clientWidth);
      const [headScreenX, headScreenY] = engine.worldToScreen(863.0, 220.0);
      const cssX = clamp(headScreenX / dpr + 55, 18, Math.max(24, window.innerWidth - 360));
      const cssY = clamp(headScreenY / dpr + 10, 52, Math.max(60, window.innerHeight - 160));
      speechBubble.style.left = `${Math.round(cssX)}px`;
      speechBubble.style.top = `${Math.round(cssY)}px`;
    };

    engine.onStateChange = (mode, slot) => {
      syncModeChips(mode);
      if (roamSlotBadge) roamSlotBadge.textContent = `位置：${slotLabels[String(slot)] || "中央"}`;
      syncBubblePosition();
    };

    try {
      await engine.loadManifest("assets/skins/sophie_a17_full/manifest.json?v=5");
      engine.start();
      syncBubblePosition();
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

    const syncExpChips = (expName) => {
      document.querySelectorAll("#expressionGroup .chip").forEach((btn) => {
        btn.classList.toggle("is-active", btn.dataset.exp === expName);
      });
    };

    const zoneNames = {
      headtop: "头顶头巾（点击摸头）",
      face: "脸庞（点击俏皮眨眼）",
      pendant: "飞鱼吊坠（点击轻跳）",
      staff: "炼金魔法杖（点击挥杖星屑）",
      book: "炼金配方古书（点击领悟新配方）",
      hand: "手部袖口（点击招手）",
      skirt: "红褶裙摆（点击轻跳摆动）",
      legs: "腿部",
      boots: "炼金短靴（点击闪现换位）",
      body: "青蓝炼金外套",
    };

    let bubbleHideTimer = null;
    const showBubble = (text, durationMs = 3200) => {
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

    canvas.addEventListener("pointerdown", (e) => {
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

      if (hit.zone === "headtop") {
        engine.setExpression("shy");
        syncExpChips("shy");
        engine.playMotion("headpat");
        showBubble("诶嘿嘿……突然摸头的话，头巾都要歪掉啦！");
      } else if (hit.zone === "face") {
        engine.setExpression("wink");
        syncExpChips("wink");
        engine.playMotion("tilt");
        showBubble("怎么啦？难道我脸上又沾到炼金釜的煤灰了吗？");
      } else if (hit.zone === "staff") {
        engine.setExpression("happy");
        syncExpChips("happy");
        engine.triggerStaffFlourish();
        showBubble("看招——星光闪耀的炼金手杖！");
      } else if (hit.zone === "book") {
        engine.setExpression("happy");
        syncExpChips("happy");
        engine.playMotion("bounce");
        showBubble("啊！突然想到一个超厉害的新调合配方了！");
      } else if (hit.zone === "boots") {
        engine.triggerBlinkTeleport();
        showBubble("咻——用炼金术闪现换个地方站站！");
      } else if (hit.zone === "hand") {
        engine.setExpression("normal");
        syncExpChips("normal");
        engine.playMotion("greet");
        showBubble("素材袋都整理好啦，今天也要加油哦！");
      } else {
        engine.setExpression("happy");
        syncExpChips("happy");
        engine.playMotion("bounce");
        showBubble("这身衣服活动起来超轻便的！");
      }
    });

    window.addEventListener("pointerup", () => {
      isPanning = false;
    });
    canvas.addEventListener("contextmenu", (e) => e.preventDefault());

    canvas.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.07 : 0.935;
        engine.viewScale = clamp(engine.viewScale * factor, 0.18, 1.95);
        syncBubblePosition();
      },
      { passive: false }
    );

    // Alchemy Action Mode Chips
    document.getElementById("actionModeGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-mode]");
      if (!btn) return;
      engine._ensureAudioCtx();
      const mode = btn.dataset.mode;
      engine.setActionMode(mode);
      syncModeChips(mode);
      if (mode === "book") {
        showBubble("让我翻翻普拉芙妲上面有没有记这个配方……", 3000);
      } else if (mode === "staff") {
        showBubble("法杖准备就绪！随时可以施展闪现哦！", 2800);
      }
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
      engine.autoRoamTimer = 1.6;
      if (engine.autoRoam) {
        showBubble("那我就在桌面上自己溜达看书咯！", 2800);
      }
    });

    // Expression chips
    document.getElementById("expressionGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-exp]");
      if (!btn) return;
      const exp = btn.dataset.exp;
      engine.setExpression(exp);
      syncExpChips(exp);
    });

    // Motion chips
    document.getElementById("motionGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-motion]");
      if (btn) engine.playMotion(btn.dataset.motion);
    });
    document.getElementById("btnForceBlink").addEventListener("click", () => engine.triggerBlink());
    document.getElementById("btnResetCamera").addEventListener("click", () => {
      engine.panUserOffset = [0, 0];
      engine.closeupMode = false;
      const chkCloseup = document.getElementById("chkCloseup");
      if (chkCloseup) chkCloseup.checked = false;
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
        btnSpeakDemo.textContent = "试讲炼金台词（含音色与口型）";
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
          btnSpeakDemo.textContent = "试讲炼金台词（含音色与口型）";
          syncExpChips("normal");
          showBubble("三段口型和全身动作联动测试完毕啦！", 2600);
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
            btnSpeakDemo.textContent = "试讲炼金台词（含音色与口型）";
            speechBubble.hidden = true;
          }
        );
      } catch (err) {
        btnSpeakDemo.classList.remove("is-speaking");
        btnSpeakDemo.textContent = "试讲炼金台词（含音色与口型）";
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
    document.getElementById("chkCloseup").addEventListener("change", (e) => {
      engine.closeupMode = e.target.checked;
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
  });
})();
