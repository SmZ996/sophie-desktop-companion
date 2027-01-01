/**
 * Sophie Neuenmuller (A17 Chibi Stage 1B.1) Pure WebGL2 FBO + Contiguous-Mesh Jelly Renderer & Unified AvatarAdapter
 * - Composites modular Chibi pose + eyes + 3-stage mouth + decals on GPU into a 1024x1024 WebGL2 FBO (with mipmaps),
 *   then draws the character in ONE single contiguous 24x32 shared-vertex gl.TRIANGLES mesh pass!
 *   -> 100% mathematically ZERO horizontal/vertical slice conflation lines at ANY zoom, rotation, or jelly stretch!
 *   -> 100% ZERO eye/mouth ghosting during Full <-> Chibi morph fades or pose cross-dissolves!
 * - Preloads 16 static WebGL2 textures + 5 static 128x128 offscreen alpha hit-masks ONCE at startup
 *   (zero per-frame CPU canvas compositing, zero runtime getImageData stalls, zero GPU/RAM leaks across unlimited morphs)
 */
(function () {
  "use strict";

  const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);
  const lerp = (a, b, t) => a + (b - a) * t;
  const smoothstep = (e0, e1, x) => {
    const t = clamp((x - e0) / (e1 - e0), 0, 1);
    return t * t * (3 - 2 * t);
  };

  const CHIBI_VERT_SRC = `#version 300 es
  precision highp float;
  layout(location = 0) in vec2 aPos;
  layout(location = 1) in vec2 aUV;

  uniform vec2 uTargetSize;
  uniform int uFlipY;
  out vec2 vUV;

  void main() {
    vUV = aUV;
    vec2 ndc = (aPos / uTargetSize) * 2.0 - 1.0;
    gl_Position = vec4(ndc.x, uFlipY == 1 ? -ndc.y : ndc.y, 0.0, 1.0);
  }
  `;

  const CHIBI_FRAG_SRC = `#version 300 es
  precision highp float;
  in vec2 vUV;

  uniform sampler2D uTex;
  uniform float uOpacity;
  uniform float uMorphFlash;
  uniform vec3 uAmbientTint;
  uniform int uMode; // 0 = normal premultiplied texture, 1 = ground radial shadow

  out vec4 fragColor;

  void main() {
    if (uMode == 1) {
      vec2 d = vUV * 2.0 - 1.0;
      float r2 = dot(d, d);
      float a = smoothstep(1.0, 0.05, r2) * uOpacity;
      fragColor = vec4(0.04 * a, 0.05 * a, 0.09 * a, a);
      return;
    }
    vec4 texel = texture(uTex, vUV);
    if (uMorphFlash > 0.001 && texel.a > 0.01) {
      vec3 glow = vec3(1.0, 0.91, 0.63) * texel.a;
      texel.rgb = mix(texel.rgb, glow, clamp(uMorphFlash, 0.0, 0.88));
    }
    texel.rgb = clamp(texel.rgb * uAmbientTint, vec3(0.0), vec3(texel.a));
    fragColor = texel * uOpacity;
  }
  `;

  class Spring1D {
    constructor(stiffness, damping, initial = 0) {
      this.k = stiffness;
      this.c = damping;
      this.x = initial;
      this.v = 0;
      this.tx = initial;
    }
    impulse(dv) {
      this.v += dv;
    }
    step(dt) {
      const a = (this.tx - this.x) * this.k - this.v * this.c;
      this.v += a * dt;
      this.x += this.v * dt;
    }
  }

  const CHIBI_EXPRESSION_MAP = {
    normal: { eyes: "normal", mouth: "closed", blush: 0.0, sweat: 0.0 },
    happy: { eyes: "happy", mouth: "closed", blush: 0.72, sweat: 0.0 },
    wink: { eyes: "happy", mouth: "cat", blush: 0.65, sweat: 0.0 },
    soft: { eyes: "normal", mouth: "closed", blush: 0.55, sweat: 0.0 },
    shy: { eyes: "halfmoon", mouth: "pout", blush: 1.0, sweat: 0.0 },
    excited: { eyes: "starry", mouth: "open_static", blush: 0.85, sweat: 0.0 },
    thinking: { eyes: "halfmoon", mouth: "mid_static", blush: 0.15, sweat: 0.0 },
    surprised: { eyes: "starry", mouth: "mid_static", blush: 0.35, sweat: 0.0 },
    shocked: { eyes: "halfmoon", mouth: "mid_static", blush: 0.18, sweat: 1.0 },
    speechless: { eyes: "halfmoon", mouth: "pout", blush: 0.15, sweat: 1.0 },
    pout: { eyes: "halfmoon", mouth: "pout", blush: 0.75, sweat: 1.0 },
    proud: { eyes: "happy", mouth: "cat", blush: 0.62, sweat: 0.0 },
    calm: { eyes: "blink", mouth: "closed", blush: 0.25, sweat: 0.0 },
  };

  class SophieChibiEngine {
    constructor(canvas, fxHostEngine = null) {
      this.canvas = canvas;
      this.fxHost = fxHostEngine;
      this.gl = canvas.getContext("webgl2", {
        alpha: true,
        premultipliedAlpha: true,
        antialias: true,
        powerPreference: "high-performance",
      });
      if (!this.gl) {
        throw new Error("当前环境不支持 Q 版 WebGL2 渲染");
      }

      this.manifest = null;
      this.layers = new Map();
      this.poseHitMasks = new Map();
      this.hitW = 128;
      this.hitH = 128;
      this.loaded = false;

      this.active = false;
      this.morphOpacity = 0.0;
      this.morphScale = [1.0, 1.0];
      this.morphFlash = 0.0;

      this.posX = 420;
      this.posY = 560;
      this.baseHeightCss = 278;
      this.userScaleMul = 1.0;
      this.isDesktopHost =
        Boolean(window.sophieDesktop && window.sophieDesktop.isDesktopHost) ||
        new URLSearchParams(window.location.search).get("desktop") === "1";

      this.pose = "idle";
      this.poseWeights = { idle: 1, drag: 0, side_peek: 0, perch: 0, sleep: 0 };
      this.sideEdge = "left";
      this.sideHoverNear = false;
      this.perchTargetEl = null;
      this.perchRelX = 0.5;

      this.currentExpression = "normal";
      this.autoBlink = true;
      this.blinkTimer = 2.4;
      this.blinkPhase = -1;
      this.blinkVal = 0;
      this.gazeX = 0;
      this.gazeY = 0;
      this.mouthOpen = 0;

      this.squashSpring = new Spring1D(255, 12.2, 0);
      this.tiltSpring = new Spring1D(195, 13.0, 0);
      this.headShearSpring = new Spring1D(175, 11.5, 0);
      this.peekPopSpring = new Spring1D(185, 15.2, 0);
      this.hopOffsetY = 0;
      this.hopVelY = 0;

      this.isDragging = false;
      this.dragVelX = 0;
      this.dragVelY = 0;
      this.lastPointerX = 0;
      this.lastPointerY = 0;
      this.snapCandidate = null;

      this.zzzSpawnTimer = 0;
      this.time = 0;
      this.physAccum = 0;
      this.dpr = 1;
      this.onPoseChange = null;
      this.ambientTint = [1.0, 1.0, 1.0];
      this.motionTrackOffsets = null;
      this.activeSymbolDecals = null;

      this._initGL();
    }

    _compile(type, src) {
      const gl = this.gl;
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        const msg = gl.getShaderInfoLog(sh);
        gl.deleteShader(sh);
        throw new Error("Chibi shader error: " + msg);
      }
      return sh;
    }

    _initGL() {
      const gl = this.gl;
      const prog = gl.createProgram();
      gl.attachShader(prog, this._compile(gl.VERTEX_SHADER, CHIBI_VERT_SRC));
      gl.attachShader(prog, this._compile(gl.FRAGMENT_SHADER, CHIBI_FRAG_SRC));
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        throw new Error("Chibi program link error: " + gl.getProgramInfoLog(prog));
      }
      this.program = prog;
      this.uniforms = {
        uTargetSize: gl.getUniformLocation(prog, "uTargetSize"),
        uFlipY: gl.getUniformLocation(prog, "uFlipY"),
        uTex: gl.getUniformLocation(prog, "uTex"),
        uOpacity: gl.getUniformLocation(prog, "uOpacity"),
        uMorphFlash: gl.getUniformLocation(prog, "uMorphFlash"),
        uAmbientTint: gl.getUniformLocation(prog, "uAmbientTint"),
        uMode: gl.getUniformLocation(prog, "uMode"),
      };

      // 1. 1024x1024 Offscreen GPU FBO (with trilinear mipmaps for razor-sharp downscaling!)
      this.fboSize = 1024;
      this.fboTex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, this.fboTex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, this.fboSize, this.fboSize, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

      this.fbo = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.fboTex, 0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);

      // 2. Reusable 2x2 Quad VAO (used both for FBO layer compositing and soft ground shadow)
      this.quadVao = gl.createVertexArray();
      this.quadPosBuf = gl.createBuffer();
      const quadUvBuf = gl.createBuffer();
      const quadIdxBuf = gl.createBuffer();
      this.quadPosArr = new Float32Array(8);

      gl.bindVertexArray(this.quadVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quadPosBuf);
      gl.bufferData(gl.ARRAY_BUFFER, this.quadPosArr.byteLength, gl.DYNAMIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

      gl.bindBuffer(gl.ARRAY_BUFFER, quadUvBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 1, 1]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1);
      gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 0, 0);

      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, quadIdxBuf);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint16Array([0, 1, 2, 2, 1, 3]), gl.STATIC_DRAW);
      gl.bindVertexArray(null);

      // 3. Single Contiguous 24x32 Deformable Jelly Grid Mesh (shared vertices -> 0.00% seam lines!)
      const cols = 24;
      const rows = 32;
      const numVerts = (cols + 1) * (rows + 1);
      this.meshBasePos = new Float32Array(numVerts * 2);
      this.meshDynPos = new Float32Array(numVerts * 2);
      const uvs = new Float32Array(numVerts * 2);

      let ptr = 0;
      for (let r = 0; r <= rows; r++) {
        const v = r / rows;
        const wy = v * 1024.0;
        for (let c = 0; c <= cols; c++) {
          const u = c / cols;
          const wx = u * 1024.0;
          this.meshBasePos[ptr] = wx;
          this.meshBasePos[ptr + 1] = wy;
          // Note: FBO rendered with uFlipY=0 puts wy=0 at FBO v=0 and wy=1024 at FBO v=1!
          uvs[ptr] = u;
          uvs[ptr + 1] = v;
          ptr += 2;
        }
      }

      const indices = new Uint16Array(cols * rows * 6);
      let ip = 0;
      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          const i0 = r * (cols + 1) + c;
          const i1 = i0 + 1;
          const i2 = i0 + (cols + 1);
          const i3 = i2 + 1;
          indices[ip++] = i0;
          indices[ip++] = i1;
          indices[ip++] = i2;
          indices[ip++] = i2;
          indices[ip++] = i1;
          indices[ip++] = i3;
        }
      }
      this.meshIndexCount = indices.length;
      this.meshVao = gl.createVertexArray();
      this.meshPosBuf = gl.createBuffer();
      const meshUvBuf = gl.createBuffer();
      const meshIdxBuf = gl.createBuffer();

      gl.bindVertexArray(this.meshVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.meshPosBuf);
      gl.bufferData(gl.ARRAY_BUFFER, this.meshDynPos.byteLength, gl.DYNAMIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

      gl.bindBuffer(gl.ARRAY_BUFFER, meshUvBuf);
      gl.bufferData(gl.ARRAY_BUFFER, uvs, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1);
      gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 0, 0);

      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, meshIdxBuf);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, indices, gl.STATIC_DRAW);
      gl.bindVertexArray(null);
    }

    async loadManifest(url) {
      const cleanBase = String(url || "").split("?")[0];
      if (this.currentManifestBase === cleanBase && this.layers && this.layers.size > 0) {
        return;
      }
      const resp = await fetch(url);
      if (!resp.ok) throw new Error("无法加载 Q 版图层清单: " + resp.status);
      const nextManifest = await resp.json();
      const baseDir = url.substring(0, url.lastIndexOf("/") + 1);
      const cacheQuery = url.includes("?") ? url.substring(url.indexOf("?")) : "";
      const gl = this.gl;

      const hitOff = document.createElement("canvas");
      hitOff.width = this.hitW;
      hitOff.height = this.hitH;
      const hitCtx = hitOff.getContext("2d", { willReadFrequently: true });
      const prevLayers = Array.from(this.layers.values());
      const nextMap = new Map();

      await Promise.all(
        nextManifest.layers.map(
          (meta) =>
            new Promise((resolve, reject) => {
              const img = new Image();
              img.onload = () => {
                const tex = gl.createTexture();
                gl.bindTexture(gl.TEXTURE_2D, tex);
                gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
                gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
                nextMap.set(meta.id, { tex, meta, img });
                resolve();
              };
              img.onerror = () => reject(new Error("Q版图层加载失败: " + meta.file));
              img.src = baseDir + meta.file + cacheQuery;
            })
        )
      );

      this.manifest = nextManifest;
      this.currentManifestBase = cleanBase;
      this.layers.clear();
      for (const [k, v] of nextMap.entries()) {
        this.layers.set(k, v);
      }
      for (const old of prevLayers) {
        if (old && old.tex) gl.deleteTexture(old.tex);
      }

      // Precompute static 128x128 alpha hit masks once at startup (zero runtime getImageData!)
      const poseMap = [
        ["idle", "pose_idle_base"],
        ["perch", "pose_perch_base"],
        ["side_peek", "pose_side_peek_base"],
        ["drag", "pose_drag"],
        ["sleep", "pose_sleep"],
      ];
      for (const [poseKey, layerId] of poseMap) {
        const entry = this.layers.get(layerId);
        if (!entry) continue;
        const [bx, by, bw, bh] = entry.meta.bbox;
        hitCtx.clearRect(0, 0, this.hitW, this.hitH);
        hitCtx.drawImage(
          entry.img,
          (bx / 1024) * this.hitW,
          (by / 1024) * this.hitH,
          (bw / 1024) * this.hitW,
          (bh / 1024) * this.hitH
        );
        const raw = hitCtx.getImageData(0, 0, this.hitW, this.hitH).data;
        const mask = new Uint8Array(this.hitW * this.hitH);
        for (let i = 0; i < this.hitW * this.hitH; i++) {
          mask[i] = raw[i * 4 + 3];
        }
        this.poseHitMasks.set(poseKey, mask);
      }
      for (const entry of this.layers.values()) {
        entry.img = null;
      }

      this.loaded = true;
      this.resize();
      this.resetDefaultPosition();
    }

    resize() {
      this.dpr = Math.min(window.devicePixelRatio || 1, 2);
      const cssW = Math.max(1, window.innerWidth);
      const cssH = Math.max(1, window.innerHeight);
      const pw = Math.floor(cssW * this.dpr);
      const ph = Math.floor(cssH * this.dpr);
      if (this.canvas.width !== pw || this.canvas.height !== ph) {
        this.canvas.width = pw;
        this.canvas.height = ph;
      }
      const panelEl = document.getElementById("controlPanel");
      const panelOpen = panelEl && !panelEl.classList.contains("is-collapsed");
      const stageCssW = this.isDesktopHost
        ? Math.max(240, cssW - (panelOpen ? 396 : 0))
        : cssW;

      if (this.pose === "side_peek") {
        this.posX = this.sideEdge === "left" ? 0 : stageCssW;
        this.posY = clamp(this.posY, 130, cssH - 80);
      } else if (this.pose === "perch" && this.perchTargetEl) {
        this._syncPerchToElement();
      } else if (this.pose === "perch" && this.isDesktopHost) {
        this.posX = Math.round(stageCssW * 0.5);
        this.posY = Math.round(cssH * 0.72);
      } else {
        this.posX = clamp(this.posX, 90, Math.max(95, stageCssW - 90));
        this.posY = clamp(this.posY, 150, cssH - 45);
      }
    }

    resetDefaultPosition() {
      const panelEl = document.getElementById("controlPanel");
      const panelOpen =
        panelEl &&
        !panelEl.classList.contains("is-collapsed") &&
        (this.isDesktopHost || window.innerWidth > 900);
      const stageW = panelOpen ? window.innerWidth - (this.isDesktopHost ? 436 : 392) : window.innerWidth;
      this.posX = Math.round(stageW * 0.5);
      this.posY = Math.round(window.innerHeight * (this.isDesktopHost ? 0.85 : 0.74));
    }

    getRenderScaleCss() {
      const hostScale = this.isDesktopHost ? clamp(window.innerHeight / 810.0, 0.55, 2.2) : 1.0;
      return (this.baseHeightCss * hostScale * this.userScaleMul) / 905.0;
    }

    setExpression(name) {
      if (CHIBI_EXPRESSION_MAP[name]) {
        this.currentExpression = name;
        this.headShearSpring.impulse((Math.random() > 0.5 ? 1 : -1) * 48);
        return true;
      }
      return false;
    }

    setPose(nextPose, opts = {}) {
      const allowed = ["idle", "drag", "side_peek", "perch", "sleep"];
      if (!allowed.includes(nextPose)) return false;
      const prev = this.pose;
      this.pose = nextPose;

      if (nextPose === "side_peek") {
        this.perchTargetEl = null;
        this.sideEdge = opts.edge || (this.posX > window.innerWidth * 0.5 ? "right" : "left");
        this.posX = this.sideEdge === "left" ? 0 : window.innerWidth;
        this.posY = clamp(opts.y !== undefined ? opts.y : this.posY, 175, window.innerHeight - 115);
        this.squashSpring.impulse(-2.2);
        this.peekPopSpring.tx = this.sideHoverNear ? 1 : 0;
      } else if (nextPose === "perch") {
        const targetEl = opts.targetEl || document.getElementById("sandboxWindowCard") || document.getElementById("controlPanel");
        if (targetEl) {
          this.perchTargetEl = targetEl;
          const rect = targetEl.getBoundingClientRect();
          this.perchRelX = opts.relX !== undefined ? clamp(opts.relX, 0.16, 0.84) : 0.5;
          this.posX = rect.left + rect.width * this.perchRelX;
          this.posY = rect.top;
        }
        this.squashSpring.impulse(-2.5);
        this.headShearSpring.impulse(42);
      } else if (nextPose === "sleep") {
        this.perchTargetEl = null;
        if (prev === "side_peek") this.resetDefaultPosition();
        this.squashSpring.impulse(-1.6);
      } else if (nextPose === "idle") {
        this.perchTargetEl = null;
        if (prev === "side_peek") {
          this.posX = this.sideEdge === "left" ? 165 : window.innerWidth - 165;
          this.posY = clamp(this.posY + 75, 230, window.innerHeight - 72);
        } else if (prev === "perch" && !opts.keepPos) {
          this.posY = clamp(this.posY + 75, 230, window.innerHeight - 72);
        }
        if (!opts.silent) this.squashSpring.impulse(-2.3);
      }

      if (this.onPoseChange) this.onPoseChange(this.pose, this.sideEdge);
      return true;
    }

    triggerJellyHop(power = 1.0) {
      if (this.pose === "sleep") {
        this.setPose("idle");
      }
      this.squashSpring.impulse(3.2 * power);
      this.hopVelY = -275 * power;
      this.tiltSpring.impulse((Math.random() > 0.5 ? 1 : -1) * 1.9 * power);
      this.headShearSpring.impulse((Math.random() > 0.5 ? 1 : -1) * 95 * power);
    }

    _syncPerchToElement() {
      if (!this.perchTargetEl) return;
      const rect = this.perchTargetEl.getBoundingClientRect();
      if (rect.width < 30 || rect.height < 20 || rect.top < 20 || rect.top > window.innerHeight - 15) {
        this.perchTargetEl = null;
        this.setPose("idle");
        return;
      }
      this.posX = rect.left + rect.width * this.perchRelX;
      this.posY = rect.top;
    }

    _getTransformMetrics() {
      const s = this.getRenderScaleCss();
      const sq = clamp(this.squashSpring.x, -0.34, 0.36);
      const breathRate = this.pose === "sleep" ? 1.55 : 2.35;
      const breathAmp = this.pose === "sleep" ? 0.018 : 0.012;
      const breath = Math.sin(this.time * breathRate) * breathAmp;

      const jellySY = (1.0 + sq + breath) * this.morphScale[1];
      const jellySX = (1.0 / Math.max(0.68, 1.0 + sq * 0.88 + breath * 0.6)) * this.morphScale[0];

      let pivotX = 511;
      let pivotY = 990;
      let screenX = this.posX;
      let screenY = this.posY + this.hopOffsetY;
      let mirrorX = 1;
      let baseRot = this.tiltSpring.x;

      if (this.pose === "drag") {
        pivotX = 508;
        pivotY = 452;
      } else if (this.pose === "perch") {
        pivotX = 511;
        pivotY = 738;
      } else if (this.pose === "sleep") {
        pivotX = 511;
        pivotY = 922;
      } else if (this.pose === "side_peek") {
        pivotX = 335;
        pivotY = 640;
        mirrorX = this.sideEdge === "right" ? -1 : 1;
        const pop = this.peekPopSpring.x;
        const hostScale = this.isDesktopHost ? clamp(window.innerHeight / 680.0, 0.55, 2.2) : 1.0;
        const tuckCss = lerp(-56, 20, pop) * this.userScaleMul * hostScale;
        const panelEl = document.getElementById("controlPanel");
        const panelOpen = panelEl && !panelEl.classList.contains("is-collapsed");
        const rightEdgeX = this.isDesktopHost && panelOpen ? window.innerWidth - 396 : window.innerWidth;
        screenX = this.sideEdge === "left" ? tuckCss : rightEdgeX - tuckCss;
        baseRot += mirrorX * lerp(0.22, 0.30, pop);
      }

      return { s, jellySX, jellySY, pivotX, pivotY, screenX, screenY, mirrorX, rot: baseRot };
    }

    _evalLocalDeformed(wx, wy, legSwing, peekWave, headShear) {
      const headWeight = smoothstep(520.0, 140.0, wy);
      let dx = headShear * headWeight;

      if (wx < 365.0 && wy >= 255.0 && wy <= 485.0) {
        const ponyW = smoothstep(365.0, 210.0, wx);
        return [wx + dx, wy + headShear * 0.22 * ponyW];
      }

      if (wy > 730.0) {
        const legW = smoothstep(730.0, 960.0, wy);
        dx += legSwing * legW;
      }

      if (this.poseWeights.side_peek > 0.05 && wx > 580.0 && wy >= 290.0 && wy <= 525.0) {
        const armW = smoothstep(580.0, 760.0, wx) * Math.sin(clamp((wy - 290.0) / 235.0, 0, 1) * Math.PI);
        dx += peekWave * armW * this.poseWeights.side_peek;
      }

      return [wx + dx, wy];
    }

    screenToChibiLocal(clientX, clientY) {
      const m = this._getTransformMetrics();
      const dx = clientX - m.screenX;
      const dy = clientY - m.screenY;
      const cosR = Math.cos(-m.rot);
      const sinR = Math.sin(-m.rot);
      const rx = dx * cosR - dy * sinR;
      const ry = dx * sinR + dy * cosR;
      const lx = rx / (m.s * m.jellySX * m.mirrorX) + m.pivotX;
      const ly = ry / (m.s * m.jellySY) + m.pivotY;
      return [lx, ly];
    }

    chibiLocalToScreen(lx, ly) {
      const m = this._getTransformMetrics();
      const dx = (lx - m.pivotX) * m.s * m.jellySX * m.mirrorX;
      const dy = (ly - m.pivotY) * m.s * m.jellySY;
      const cosR = Math.cos(m.rot);
      const sinR = Math.sin(m.rot);
      return [m.screenX + dx * cosR - dy * sinR, m.screenY + dx * sinR + dy * cosR];
    }

    hitTest(clientX, clientY) {
      if (!this.loaded || !this.active) return { hit: false, alpha: 0, zone: null, form: "chibi" };
      const [lx, ly] = this.screenToChibiLocal(clientX, clientY);
      if (lx < 0 || lx >= 1024 || ly < 0 || ly >= 1024) {
        return { hit: false, alpha: 0, zone: null, form: "chibi" };
      }
      const mask = this.poseHitMasks.get(this.pose) || this.poseHitMasks.get("idle");
      if (!mask) return { hit: false, alpha: 0, zone: null, form: "chibi" };
      const hx = clamp(Math.floor((lx / 1024) * this.hitW), 0, this.hitW - 1);
      const hy = clamp(Math.floor((ly / 1024) * this.hitH), 0, this.hitH - 1);
      const alpha = mask[hy * this.hitW + hx];
      if (alpha < 24) {
        return { hit: false, alpha, zone: null, form: "chibi" };
      }

      if (this.pose === "sleep" && lx >= 430 && lx <= 730 && ly >= 430 && ly <= 735) {
        return { hit: true, alpha, zone: "book", label: "普拉芙妲配方书（轻拍唤醒）", form: "chibi" };
      }

      if (this.manifest && this.manifest.hitZones) {
        for (const z of this.manifest.hitZones) {
          const [cx, cy, rx, ry] = z.ellipse;
          const d = ((lx - cx) / rx) ** 2 + ((ly - cy) / ry) ** 2;
          if (d <= 1.0) {
            return { hit: true, alpha, zone: z.id, label: z.label, form: "chibi" };
          }
        }
      }
      return { hit: true, alpha, zone: "belly", label: "Q版青蓝炼金外套（果冻轻戳）", form: "chibi" };
    }

    update(dt, sharedMouthOpen = 0) {
      if (!this.loaded) return;
      const safeDt = Math.min(dt, 0.05);
      this.time += safeDt;
      this.mouthOpen = sharedMouthOpen;

      if (this.pose === "perch" && !this.isDragging) {
        this._syncPerchToElement();
      }

      const pLerp = 1 - Math.exp(-safeDt * 15.0);
      for (const k of Object.keys(this.poseWeights)) {
        this.poseWeights[k] = lerp(this.poseWeights[k], this.pose === k ? 1 : 0, pLerp);
      }

      if (this.blinkPhase >= 0) {
        this.blinkPhase += safeDt;
        if (this.blinkPhase < 0.07) this.blinkVal = smoothstep(0, 0.07, this.blinkPhase);
        else if (this.blinkPhase < 0.12) this.blinkVal = 1.0;
        else if (this.blinkPhase < 0.25) this.blinkVal = 1.0 - smoothstep(0.12, 0.25, this.blinkPhase);
        else {
          this.blinkVal = 0;
          this.blinkPhase = -1;
          this.blinkTimer = Math.random() < 0.2 ? 0.16 : 2.3 + Math.random() * 3.4;
        }
      } else if (this.autoBlink && this.pose !== "sleep" && this.pose !== "drag") {
        this.blinkTimer -= safeDt;
        if (this.blinkTimer <= 0) this.blinkPhase = 0;
      } else {
        this.blinkVal = 0;
      }

      this.peekPopSpring.tx = this.sideHoverNear ? 1.0 : 0.0;

      if (this.isDragging) {
        this.tiltSpring.tx = clamp(-this.dragVelX * 0.00055, -0.42, 0.42);
        this.squashSpring.tx = clamp(Math.hypot(this.dragVelX, this.dragVelY) * 0.00018, -0.1, 0.20);
        this.headShearSpring.tx = clamp(-this.dragVelX * 0.025, -24, 24);
        this.dragVelX *= Math.pow(0.06, safeDt);
        this.dragVelY *= Math.pow(0.06, safeDt);
      } else {
        const mtTilt = this.motionTrackOffsets ? (this.motionTrackOffsets.tilt || 0) * 0.14 : 0;
        const mtGazeX = this.motionTrackOffsets ? (this.motionTrackOffsets.gazeX || 0) * 9.0 : 0;
        const gentleSway =
          this.pose === "idle" || this.pose === "perch"
            ? Math.sin(this.time * 1.45) * 0.022 + this.gazeX * 0.055 + mtTilt
            : mtTilt * 0.5;
        this.tiltSpring.tx = gentleSway;
        this.squashSpring.tx = 0;
        this.headShearSpring.tx = this.gazeX * 11.0 + mtGazeX + Math.sin(this.time * 1.45 + 0.6) * 3.2;
      }

      const step = 1 / 120;
      this.physAccum += safeDt;
      while (this.physAccum >= step) {
        this.squashSpring.step(step);
        this.tiltSpring.step(step);
        this.headShearSpring.step(step);
        this.peekPopSpring.step(step);

        if (this.hopOffsetY < 0 || this.hopVelY !== 0) {
          this.hopVelY += 980 * step;
          this.hopOffsetY += this.hopVelY * step;
          if (this.hopOffsetY >= 0) {
            const impact = Math.min(1.6, Math.abs(this.hopVelY) / 260);
            this.hopOffsetY = 0;
            this.hopVelY = 0;
            if (impact > 0.12) {
              this.squashSpring.impulse(-2.8 * impact);
            }
          }
        }
        this.physAccum -= step;
      }

      if (this.pose === "sleep" && this.morphOpacity > 0.3 && this.fxHost && this.fxHost.fxParticles) {
        this.zzzSpawnTimer -= safeDt;
        if (this.zzzSpawnTimer <= 0) {
          this.zzzSpawnTimer = 1.15;
          const [hx, hy] = this.chibiLocalToScreen(615, 225);
          this.fxHost.fxParticles.push({
            kind: "zzz",
            x: hx,
            y: hy,
            vx: (Math.random() - 0.35) * 14,
            vy: -20 - Math.random() * 10,
            size: 14,
            color: "#ffe49c",
            glyph: Math.random() > 0.45 ? "Zzz" : "z",
            life: 0,
            maxLife: 2.5,
          });
        }
      }
    }

    _buildFboCommands() {
      const cmds = [];
      const pw = this.poseWeights;
      const mo = this.mouthOpen;
      const wSpeakAll = smoothstep(0.03, 0.14, mo);
      const wOpen = smoothstep(0.42, 0.68, mo);
      const wMid = wSpeakAll * (1.0 - wOpen);
      const wStatic = 1.0 - wSpeakAll;
      const preset = CHIBI_EXPRESSION_MAP[this.currentExpression] || CHIBI_EXPRESSION_MAP.normal;

      const pushLayer = (id, alpha) => {
        const a = clamp(alpha, 0, 1);
        if (a > 0.004) cmds.push({ id, alpha: a });
      };

      const appendModularPose = (baseId, weight, isSidePeek = false) => {
        if (weight <= 0.004) return;
        pushLayer(baseId, weight);

        let eyeType = preset.eyes;
        let staticMouth = preset.mouth;
        let blushOp = preset.blush;
        let sweatOp = preset.sweat;

        if (isSidePeek) {
          const pop = smoothstep(0.25, 0.78, this.peekPopSpring.x);
          if (pop > 0.5) {
            eyeType = "happy";
            staticMouth = "open_static";
            blushOp = Math.max(blushOp, 0.72);
          } else {
            eyeType = this.blinkVal > 0.5 ? "blink" : "normal";
            staticMouth = "cat";
            blushOp = Math.max(blushOp, 0.45);
          }
        }

        if (eyeType === "happy") {
          pushLayer("eyes_happy", weight);
        } else if (eyeType === "starry") {
          pushLayer("eyes_starry", weight * (1 - this.blinkVal));
          pushLayer("eyes_blink", weight * this.blinkVal);
        } else if (eyeType === "halfmoon") {
          pushLayer("eyes_halfmoon", weight * (1 - this.blinkVal));
          pushLayer("eyes_blink", weight * this.blinkVal);
        } else if (eyeType === "blink") {
          pushLayer("eyes_blink", weight);
        } else if (this.blinkVal > 0.02) {
          pushLayer("eyes_blink", weight * smoothstep(0.15, 0.75, this.blinkVal));
        }

        if (wStatic > 0.005) {
          if (staticMouth === "cat") pushLayer("mouth_cat", weight * wStatic);
          else if (staticMouth === "pout") pushLayer("mouth_pout", weight * wStatic);
          else if (staticMouth === "open_static") pushLayer("mouth_open", weight * wStatic);
          else if (staticMouth === "mid_static") pushLayer("mouth_mid", weight * wStatic);
          else pushLayer("mouth_closed", weight * wStatic);
        }
        if (wMid > 0.005) pushLayer("mouth_mid", weight * wMid);
        if (wOpen > 0.005) pushLayer("mouth_open", weight * wOpen);

        if (blushOp > 0.01) pushLayer("decal_blush_lines", weight * blushOp);
        if (sweatOp > 0.01) pushLayer("decal_sweatdrop", weight * sweatOp);
      };

      appendModularPose("pose_idle_base", pw.idle, false);
      appendModularPose("pose_perch_base", pw.perch, false);
      appendModularPose("pose_side_peek_base", pw.side_peek, true);
      pushLayer("pose_drag", pw.drag);
      pushLayer("pose_sleep", pw.sleep);
      return cmds;
    }

    render() {
      const gl = this.gl;
      if (!this.loaded || this.morphOpacity <= 0.002) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, this.canvas.width, this.canvas.height);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        return;
      }

      const cmds = this._buildFboCommands();
      if (cmds.length === 0) return;

      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      gl.useProgram(this.program);
      gl.uniform1i(this.uniforms.uTex, 0);
      gl.activeTexture(gl.TEXTURE0);

      // PASS 1: Composite modular Chibi layers into 1024x1024 Offscreen GPU FBO (zero eye ghosting!)
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo);
      gl.viewport(0, 0, this.fboSize, this.fboSize);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);

      gl.uniform2f(this.uniforms.uTargetSize, this.fboSize, this.fboSize);
      gl.uniform1i(this.uniforms.uFlipY, 0);
      gl.uniform1i(this.uniforms.uMode, 0);
      gl.uniform1f(this.uniforms.uMorphFlash, 0.0);
      gl.uniform3f(this.uniforms.uAmbientTint, 1.0, 1.0, 1.0);
      gl.bindVertexArray(this.quadVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quadPosBuf);

      const qp = this.quadPosArr;
      for (const cmd of cmds) {
        const entry = this.layers.get(cmd.id);
        if (!entry) continue;
        const [bx, by, bw, bh] = entry.meta.bbox;
        qp[0] = bx; qp[1] = by;
        qp[2] = bx + bw; qp[3] = by;
        qp[4] = bx; qp[5] = by + bh;
        qp[6] = bx + bw; qp[7] = by + bh;
        gl.bufferSubData(gl.ARRAY_BUFFER, 0, qp);
        gl.bindTexture(gl.TEXTURE_2D, entry.tex);
        gl.uniform1f(this.uniforms.uOpacity, cmd.alpha);
        gl.drawElements(gl.TRIANGLES, 6, gl.UNSIGNED_SHORT, 0);
      }

      gl.bindTexture(gl.TEXTURE_2D, this.fboTex);
      gl.generateMipmap(gl.TEXTURE_2D);

      // PASS 2: Draw onto Screen Framebuffer via ONE Single Contiguous 24x32 Deformable Mesh (0% seam lines!)
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, this.canvas.width, this.canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);

      gl.uniform2f(this.uniforms.uTargetSize, this.canvas.width, this.canvas.height);
      gl.uniform1i(this.uniforms.uFlipY, 1);

      const m = this._getTransformMetrics();
      const dpr = this.dpr;
      const cosR = Math.cos(m.rot);
      const sinR = Math.sin(m.rot);
      const scaleX = m.s * m.jellySX * m.mirrorX;
      const scaleY = m.s * m.jellySY;

      // 2a. Soft Ground Contact Shadow
      if ((this.pose === "idle" || this.pose === "sleep") && !this.isDragging) {
        const shadowAlpha = 0.25 * this.morphOpacity * clamp(1 - Math.abs(this.hopOffsetY) / 90, 0.3, 1);
        const rx = 74 * this.userScaleMul * m.jellySX * dpr;
        const ry = 18 * this.userScaleMul * dpr;
        const cx = m.screenX * dpr;
        const cy = (this.posY + 4) * dpr;
        qp[0] = cx - rx; qp[1] = cy - ry;
        qp[2] = cx + rx; qp[3] = cy - ry;
        qp[4] = cx - rx; qp[5] = cy + ry;
        qp[6] = cx + rx; qp[7] = cy + ry;

        gl.uniform1i(this.uniforms.uMode, 1);
        gl.uniform1f(this.uniforms.uOpacity, shadowAlpha);
        gl.bindVertexArray(this.quadVao);
        gl.bindBuffer(gl.ARRAY_BUFFER, this.quadPosBuf);
        gl.bufferSubData(gl.ARRAY_BUFFER, 0, qp);
        gl.drawElements(gl.TRIANGLES, 6, gl.UNSIGNED_SHORT, 0);
      }

      // 2b. Contiguous Deformed Chibi Mesh
      const headShear = this.headShearSpring.x;
      const legSwing =
        this.pose === "perch"
          ? Math.sin(this.time * 3.4) * 11.5
          : this.pose === "drag"
          ? Math.sin(this.time * 11.5) * 13.0
          : 0;
      const peekWave =
        this.pose === "side_peek" && this.peekPopSpring.x > 0.35
          ? Math.sin(this.time * 9.2) * 11.0 * this.peekPopSpring.x
          : 0;

      const base = this.meshBasePos;
      const dyn = this.meshDynPos;
      for (let i = 0; i < base.length; i += 2) {
        const [lx, ly] = this._evalLocalDeformed(base[i], base[i + 1], legSwing, peekWave, headShear);
        const dx = (lx - m.pivotX) * scaleX;
        const dy = (ly - m.pivotY) * scaleY;
        dyn[i] = (m.screenX + dx * cosR - dy * sinR) * dpr;
        dyn[i + 1] = (m.screenY + dx * sinR + dy * cosR) * dpr;
      }

      gl.uniform1i(this.uniforms.uMode, 0);
      gl.uniform1f(this.uniforms.uOpacity, clamp(this.morphOpacity, 0, 1));
      gl.uniform1f(this.uniforms.uMorphFlash, this.morphFlash);
      gl.uniform3f(
        this.uniforms.uAmbientTint,
        this.ambientTint[0],
        this.ambientTint[1],
        this.ambientTint[2]
      );
      gl.bindTexture(gl.TEXTURE_2D, this.fboTex);
      gl.bindVertexArray(this.meshVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.meshPosBuf);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, dyn);
      gl.drawElements(gl.TRIANGLES, this.meshIndexCount, gl.UNSIGNED_SHORT, 0);

      gl.bindVertexArray(null);
    }
  }

  // ===========================================================================
  // Unified Dual-Form AvatarAdapter & Stage 1B/1C Desktop Companion Wiring
  // ===========================================================================
  window.addEventListener("sophie:full-ready", async (ev) => {
    const {
      engine: fullEngine,
      showBubble,
      syncModeChips,
      syncExpChips,
      syncBubblePosition,
      triggerFullBodyZoneReaction,
    } = ev.detail;
    const isDesktopHost = fullEngine.isDesktopHost;
    const chibiCanvas = document.getElementById("chibiCanvas");
    const hudModeLabel = document.getElementById("hudModeLabel");
    const hudHitZone = document.getElementById("hudHitZone");
    const snapHintPill = document.getElementById("snapHintPill");
    const sandboxWindowCard = document.getElementById("sandboxWindowCard");
    const hoverPillBar = document.getElementById("hoverPillBar");
    const pillToggleForm = document.getElementById("pillToggleForm");
    const btnFormFull = document.getElementById("btnFormFull");
    const btnFormChibi = document.getElementById("btnFormChibi");
    const formMorphBadge = document.getElementById("formMorphBadge");
    const chibiControlBox = document.getElementById("chibiControlBox");
    const fullPostureBox = document.getElementById("fullPostureBox");

    const chibi = new SophieChibiEngine(chibiCanvas, fullEngine);
    await chibi.loadManifest("assets/skins/sophie_a17_chibi/manifest.json?v=24");

    const chibiPoseLabels = {
      idle: "Q版 · 待机果冻态",
      drag: "Q版 · 拎起扑腾态",
      side_peek: "Q版 · 考拉扒边探头",
      perch: "Q版 · 坐窗口顶边晃腿",
      sleep: "Q版 · 抱配方书打盹",
    };

    let currentForm = "full";
    let morphAnim = null;
    let morphCount = 0;
    let pillHideTimer = null;

    const syncChibiPoseChips = () => {
      document.querySelectorAll("#chibiPoseGroup .chip[data-cpose]").forEach((btn) => {
        const p = btn.dataset.cpose;
        const edge = btn.dataset.edge || "";
        const active =
          p === "side_peek"
            ? chibi.pose === "side_peek" && chibi.sideEdge === edge
            : chibi.pose === p;
        btn.classList.toggle("is-active", active);
      });
      if (currentForm === "chibi" && hudModeLabel) {
        hudModeLabel.textContent = `状态：${chibiPoseLabels[chibi.pose] || chibi.pose}`;
      }
    };
    chibi.onPoseChange = () => syncChibiPoseChips();

    const syncFormUI = (form) => {
      const isChibi = form === "chibi";
      if (btnFormFull) btnFormFull.classList.toggle("is-active", !isChibi);
      if (btnFormChibi) btnFormChibi.classList.toggle("is-active", isChibi);
      if (pillToggleForm) {
        pillToggleForm.textContent = isChibi ? "✦ 变回全身" : "✦ 变身 Q 版";
      }
      if (chibiControlBox) chibiControlBox.hidden = !isChibi;
      if (fullPostureBox) fullPostureBox.hidden = isChibi;
      if (sandboxWindowCard) sandboxWindowCard.hidden = isDesktopHost ? true : !isChibi;
      chibiCanvas.style.pointerEvents = isChibi ? "auto" : "none";
      if (isChibi) {
        syncChibiPoseChips();
      } else {
        syncModeChips(fullEngine.actionMode);
      }
      if (formMorphBadge) {
        formMorphBadge.textContent = isChibi ? `Q版二头身 (变身${morphCount}次)` : `等比全身 (变身${morphCount}次)`;
      }
    };

    const getActiveAnchorCss = () => {
      if (currentForm === "chibi") {
        const [hx, hy] = chibi.chibiLocalToScreen(511, 165);
        const [fx, fy] = chibi.chibiLocalToScreen(511, chibi.pose === "perch" ? 950 : 990);
        return { headX: hx, headY: hy, footX: fx, footY: fy };
      }
      const dpr = fullEngine.canvas.width / Math.max(1, fullEngine.canvas.clientWidth);
      const [hx, hy] = fullEngine.worldToScreen(863, 210);
      const [fx, fy] = fullEngine.worldToScreen(864, 2235);
      return { headX: hx / dpr, headY: hy / dpr, footX: fx / dpr, footY: fy / dpr };
    };

    const getStageWidthCss = () => {
      const panelEl = document.getElementById("controlPanel");
      const panelOpen = panelEl && !panelEl.classList.contains("is-collapsed");
      if (isDesktopHost) {
        return Math.max(240, window.innerWidth - (panelOpen ? 436 : 0));
      }
      return window.innerWidth;
    };

    const updateFloatingOverlays = () => {
      const anch = getActiveAnchorCss();
      const stageW = getStageWidthCss();
      if (currentForm === "chibi") {
        const speechBubble = document.getElementById("speechBubble");
        if (speechBubble) {
          const bW = speechBubble.offsetWidth || (isDesktopHost ? 276 : 316);
          const bH = speechBubble.offsetHeight || 92;
          const minY = isDesktopHost ? 8 : 52;
          let bx = isDesktopHost
            ? clamp(anch.headX - bW * 0.5, 10, Math.max(12, stageW - bW - 10))
            : clamp(anch.headX + 62, 16, Math.max(24, stageW - bW - 16));
          let by = isDesktopHost ? anch.headY - bH - 14 : clamp(anch.headY - 36, minY, Math.max(60, window.innerHeight - bH - 20));
          if (isDesktopHost && by < minY) {
            by = minY;
            if (stageW - (anch.headX + 66) >= bW + 8) {
              bx = anch.headX + 66;
            } else if (anch.headX - 66 >= bW + 8) {
              bx = anch.headX - 66 - bW;
            }
          }
          speechBubble.style.left = `${Math.round(bx)}px`;
          speechBubble.style.top = `${Math.round(by)}px`;
        }
      } else {
        syncBubblePosition();
      }

      if (hoverPillBar) {
        let px = anch.footX;
        let py = Math.min(window.innerHeight - (isDesktopHost ? 42 : 54), anch.footY + (currentForm === "full" ? (isDesktopHost ? 4 : -28) : 6));
        if (currentForm === "chibi" && chibi.pose === "side_peek") {
          px = chibi.sideEdge === "left" ? Math.min(205, stageW * 0.46) : Math.max(stageW - 205, stageW * 0.54);
          py = clamp(chibi.posY + 86, 90, window.innerHeight - 54);
        }
        const halfPill = Math.min(200, Math.round(stageW * 0.46));
        px = clamp(px, halfPill, Math.max(halfPill, stageW - halfPill));
        hoverPillBar.style.left = `${Math.round(px)}px`;
        hoverPillBar.style.top = `${Math.round(py)}px`;
      }
    };

    const revealHoverPill = () => {
      if (!hoverPillBar) return;
      updateFloatingOverlays();
      hoverPillBar.classList.add("is-visible");
      if (pillHideTimer) clearTimeout(pillHideTimer);
      pillHideTimer = setTimeout(() => {
        if (!hoverPillBar.matches(":hover")) {
          hoverPillBar.classList.remove("is-visible");
        }
      }, 2600);
    };

    const setForm = (targetForm, opts = {}) => {
      if (targetForm !== "full" && targetForm !== "chibi") return false;
      const desired = targetForm;
      fullEngine.wakeFramePacing(2.8);

      if (opts.instant) {
        morphAnim = null;
        currentForm = desired;
        const isChibi = desired === "chibi";
        fullEngine.fullFormActive = !isChibi;
        fullEngine.morphOpacity = isChibi ? 0 : 1;
        fullEngine.morphScale = [1, 1];
        fullEngine.morphFlash = 0;
        chibi.active = isChibi;
        chibi.morphOpacity = isChibi ? 1 : 0;
        chibi.morphScale = [1, 1];
        chibi.morphFlash = 0;
        if (isChibi) {
          chibi.resetDefaultPosition();
        }
        syncFormUI(currentForm);
        updateFloatingOverlays();
        return true;
      }

      if (!morphAnim && currentForm === desired) return true;
      if (morphAnim && morphAnim.to === desired) return true;

      fullEngine._ensureAudioCtx();
      morphCount++;
      if (isDesktopHost && window.sophieDesktop) {
        window.sophieDesktop.syncRendererState({ form: desired });
      }

      if (desired === "chibi" && chibi.pose !== "side_peek" && chibi.pose !== "perch") {
        const stageW = getStageWidthCss();
        if (isDesktopHost) {
          chibi.posX = Math.round(stageW * 0.5);
          chibi.posY = Math.round(window.innerHeight * 0.85);
        } else {
          const dpr = fullEngine.canvas.width / Math.max(1, fullEngine.canvas.clientWidth);
          const [fx] = fullEngine.worldToScreen(864, 1350);
          chibi.posX = clamp(Math.round(fx / dpr), 130, stageW - 130);
          chibi.posY = clamp(Math.round(window.innerHeight * 0.76), 230, window.innerHeight - 68);
        }
      }

      const anch = getActiveAnchorCss();
      const burstY = currentForm === "full" ? window.innerHeight * 0.56 : anch.headY + 95;
      fullEngine.spawnAlchemyMorphBurst(anch.footX, burstY, desired === "chibi" ? 0.92 : 1.12);

      morphAnim = {
        from: currentForm,
        to: desired,
        t: 0,
        dur: 0.52,
        swapped: false,
      };
      return true;
    };

    const toggleForm = () => {
      const next = morphAnim ? (morphAnim.to === "full" ? "chibi" : "full") : currentForm === "full" ? "chibi" : "full";
      return setForm(next);
    };

    fullEngine.onFrameTick = (dt) => {
      if (morphAnim) {
        morphAnim.t += dt;
        const p = clamp(morphAnim.t / morphAnim.dur, 0, 1);

        if (p < 0.46) {
          const k = smoothstep(0, 0.46, p);
          if (morphAnim.from === "full") {
            fullEngine.morphOpacity = 1.0 - smoothstep(0.22, 0.46, p);
            fullEngine.morphScale = [lerp(1.0, 0.36, k), lerp(1.0, 0.32, k)];
            fullEngine.morphFlash = k * 0.95;
            chibi.morphOpacity = 0;
          } else {
            chibi.morphOpacity = 1.0 - smoothstep(0.20, 0.46, p);
            chibi.morphScale = [lerp(1.0, 1.35, k), lerp(1.0, 1.48, k)];
            chibi.morphFlash = k * 0.95;
            fullEngine.morphOpacity = 0;
          }
        } else {
          if (!morphAnim.swapped) {
            morphAnim.swapped = true;
            currentForm = morphAnim.to;
            const isChibi = currentForm === "chibi";
            fullEngine.fullFormActive = !isChibi;
            chibi.active = isChibi;
            if (isChibi) {
              chibi.setExpression(fullEngine.currentExpression);
              chibi.squashSpring.impulse(-3.1);
              chibi.hopVelY = -145;
            } else {
              fullEngine.bodyBounceSpring.impulse(0, -175);
              fullEngine.coatSpring.impulse(95, -90);
              fullEngine.skirtSpring.impulse(65, -80);
            }
            syncFormUI(currentForm);
          }
          const k = smoothstep(0.46, 1.0, p);
          const overshoot = 1.0 + Math.sin(k * Math.PI) * 0.08 * (1 - k);
          if (morphAnim.to === "chibi") {
            fullEngine.morphOpacity = 0;
            fullEngine.morphScale = [1, 1];
            fullEngine.morphFlash = 0;
            chibi.morphOpacity = smoothstep(0.46, 0.68, p);
            chibi.morphScale = [lerp(0.42, 1.0, k) * overshoot, lerp(0.42, 1.0, k) * overshoot];
            chibi.morphFlash = (1 - k) * 0.85;
          } else {
            chibi.morphOpacity = 0;
            chibi.morphScale = [1, 1];
            chibi.morphFlash = 0;
            fullEngine.morphOpacity = smoothstep(0.46, 0.70, p);
            fullEngine.morphScale = [lerp(0.48, 1.0, k) * overshoot, lerp(0.48, 1.0, k) * overshoot];
            fullEngine.morphFlash = (1 - k) * 0.85;
          }
        }

        if (p >= 1) {
          const doneTo = morphAnim.to;
          morphAnim = null;
          fullEngine.morphOpacity = doneTo === "full" ? 1 : 0;
          fullEngine.morphScale = [1, 1];
          fullEngine.morphFlash = 0;
          chibi.morphOpacity = doneTo === "chibi" ? 1 : 0;
          chibi.morphScale = [1, 1];
          chibi.morphFlash = 0;
        }
      }

      chibi.update(dt, fullEngine.smoothedMouthOpen);
      chibi.render();
      if (currentForm === "chibi" && chibi.activeSymbolDecals) {
        fullEngine.externalSymbolDecals = chibi.activeSymbolDecals;
        fullEngine.externalSymbolAnchor = chibi.chibiLocalToScreen(512, 165);
      } else {
        fullEngine.externalSymbolDecals = null;
        fullEngine.externalSymbolAnchor = null;
      }
      if (currentForm === "chibi" && fullEngine.autoRoam && chibi.pose === "idle" && !chibi.isDragging && isDesktopHost && window.sophieDesktop) {
        fullEngine.autoRoamMoveTimer -= dt;
        if (fullEngine.autoRoamMoveTimer <= 0) {
          fullEngine.autoRoamMoveTimer = Math.max(60, fullEngine.roamIntervalSec || 600);
          chibi.triggerJellyHop(1.1);
          void window.sophieDesktop.teleportAcrossDesktop(null);
        }
      }
      if (currentForm === "chibi" || (hoverPillBar && hoverPillBar.classList.contains("is-visible"))) {
        updateFloatingOverlays();
      }
    };

    // =========================================================================
    // Chibi Dragging, Snap Candidate Detection & 6-Zone Touch Interactions
    // =========================================================================
    let pointerDownInfo = null;

    const evaluateSnapCandidate = (clientX, clientY) => {
      if (clientX < 88) {
        return {
          kind: "side_peek",
          edge: "left",
          pillX: 112,
          pillY: clamp(clientY - 56, 56, window.innerHeight - 60),
          y: clientY + 45,
          label: "✦ 松手吸附左侧边缘 · 考拉探头",
        };
      }
      if (clientX > window.innerWidth - 88) {
        return {
          kind: "side_peek",
          edge: "right",
          pillX: window.innerWidth - 112,
          pillY: clamp(clientY - 56, 56, window.innerHeight - 60),
          y: clientY + 45,
          label: "✦ 松手吸附右侧边缘 · 考拉探头",
        };
      }

      const ledgeTargets = [
        { el: sandboxWindowCard, name: "窗口顶框" },
        { el: document.getElementById("controlPanel"), name: "手账面板顶框" },
      ];
      for (const item of ledgeTargets) {
        if (!item.el || item.el.hidden || item.el.classList.contains("is-collapsed")) continue;
        const r = item.el.getBoundingClientRect();
        if (r.width < 80) continue;
        const seatEstY = clientY + 72 * chibi.userScaleMul;
        if (clientX >= r.left + 24 && clientX <= r.right - 24 && Math.abs(seatEstY - r.top) < 54) {
          const relX = clamp((clientX - r.left) / r.width, 0.16, 0.84);
          return {
            kind: "perch",
            targetEl: item.el,
            relX,
            pillX: clamp(clientX, r.left + 90, r.right - 90),
            pillY: Math.max(46, r.top - 36),
            label: `✦ 松手吸附${item.name}`,
          };
        }
      }
      return null;
    };

    const updateSnapPillUI = (cand) => {
      if (!snapHintPill) return;
      if (!cand) {
        snapHintPill.hidden = true;
        return;
      }
      snapHintPill.textContent = cand.label;
      snapHintPill.style.left = `${Math.round(cand.pillX)}px`;
      snapHintPill.style.top = `${Math.round(cand.pillY)}px`;
      snapHintPill.hidden = false;
    };

    chibiCanvas.addEventListener("pointerdown", (e) => {
      if (currentForm !== "chibi" || e.button !== 0) return;
      if (isDesktopHost && window.sophieDesktop) return;
      fullEngine._ensureAudioCtx();
      const hit = chibi.hitTest(e.clientX, e.clientY);
      if (!hit.hit) return;

      chibiCanvas.setPointerCapture(e.pointerId);
      pointerDownInfo = {
        pointerId: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        zone: hit.zone,
        moved: false,
      };
      chibi.lastPointerX = e.clientX;
      chibi.lastPointerY = e.clientY;
    });

    window.addEventListener("pointermove", (e) => {
      if (!chibi.isDragging) {
        const hit =
          currentForm === "chibi" ? chibi.hitTest(e.clientX, e.clientY) : fullEngine.hitTest(e.clientX, e.clientY);
        if (hit.hit) revealHoverPill();
      }

      if (currentForm !== "chibi") return;

      if (chibi.pose === "side_peek" && !chibi.isDragging) {
        const edgeX = chibi.sideEdge === "left" ? 0 : window.innerWidth;
        const dist = Math.hypot(e.clientX - edgeX, e.clientY - chibi.posY);
        chibi.sideHoverNear = dist < 235;
      }

      const [hx, hy] = chibi.chibiLocalToScreen(511, 340);
      chibi.gazeX = clamp((e.clientX - hx) / (window.innerWidth * 0.35), -1, 1);
      chibi.gazeY = clamp((e.clientY - hy) / (window.innerHeight * 0.35), -1, 1);

      if (pointerDownInfo && e.pointerId === pointerDownInfo.pointerId) {
        const dist = Math.hypot(e.clientX - pointerDownInfo.startX, e.clientY - pointerDownInfo.startY);
        if (!pointerDownInfo.moved && dist >= 7) {
          pointerDownInfo.moved = true;
          chibi.isDragging = true;
          if (chibi.pose === "side_peek") {
            chibi.squashSpring.impulse(2.6);
          }
          chibi.setPose("drag");
          showBubble("呀啊～被拎起来啦！手脚扑腾扑腾～", 2200);
        }

        if (chibi.isDragging) {
          const vx = (e.clientX - chibi.lastPointerX) / (1 / 60);
          const vy = (e.clientY - chibi.lastPointerY) / (1 / 60);
          chibi.dragVelX = lerp(chibi.dragVelX, vx, 0.35);
          chibi.dragVelY = lerp(chibi.dragVelY, vy, 0.35);
          chibi.lastPointerX = e.clientX;
          chibi.lastPointerY = e.clientY;

          chibi.posX = clamp(e.clientX, 18, window.innerWidth - 18);
          chibi.posY = clamp(e.clientY, 36, window.innerHeight - 36);

          chibi.snapCandidate = evaluateSnapCandidate(e.clientX, e.clientY);
          updateSnapPillUI(chibi.snapCandidate);
          return;
        }
      }

      const hit = chibi.hitTest(e.clientX, e.clientY);
      if (hudHitZone) {
        hudHitZone.textContent = hit.hit ? `悬停部位：${hit.label}` : "悬停部位：透明穿透区";
      }
    });

    const triggerChibiZoneReaction = (z) => {
      fullEngine._ensureAudioCtx();
      fullEngine.wakeFramePacing(2.4);
      if (chibi.pose === "sleep") {
        chibi.setPose("idle", { keepPos: true });
      }
      if (typeof window.__sophieCompanionHandleTouch === "function") {
        if (window.__sophieCompanionHandleTouch(z, "chibi")) {
          return;
        }
      }
      if (chibi.pose === "sleep") {
        chibi.setPose("idle", { keepPos: true });
        chibi.setExpression("soft");
        syncExpChips("soft");
        showBubble("唔嗯……揉揉眼睛醒来啦，刚刚抱着普拉芙妲做梦呢～", 2800);
        return;
      }

      if (z === "headtop") {
        chibi.setExpression("happy");
        chibi.squashSpring.impulse(-2.8);
        chibi.tiltSpring.impulse(1.2);
        showBubble("呜哇～摸头顶好舒服，像果冻一样压扁扁啦！", 2600);
      } else if (z === "face") {
        chibi.setExpression("shy");
        chibi.squashSpring.impulse(-1.9);
        chibi.headShearSpring.impulse(85);
        showBubble("诶嘿嘿……别戳Q版的小圆脸嘛，会害羞脸红的！", 2600);
      } else if (z === "ponytail") {
        chibi.setExpression("wink");
        chibi.headShearSpring.impulse(-115);
        chibi.tiltSpring.impulse(-1.4);
        showBubble("哼哼～侧边小马尾弹弹的，很精神吧！", 2500);
      } else if (z === "pouch") {
        chibi.setExpression("excited");
        const [px, py] = chibi.chibiLocalToScreen(511, 710);
        fullEngine.spawnAlchemyMorphBurst(px, py, 0.58);
        chibi.triggerJellyHop(0.75);
        showBubble("锵锵！炼金小口袋里蹦出亮晶晶的星屑啦！", 2700);
      } else if (z === "chest") {
        chibi.setExpression("shy");
        chibi.squashSpring.impulse(-2.2);
        chibi.headShearSpring.impulse(-90);
        showBubble("咿呀？！Q版也不能突然戳胸口啦！", 2600);
      } else if (z === "thighs") {
        chibi.setExpression("shy");
        chibi.triggerJellyHop(0.85);
        showBubble("呀啊～裙摆下面好痒呀！", 2500);
      } else if (z === "feet" || z === "boots") {
        chibi.setExpression("happy");
        chibi.triggerJellyHop(1.02);
        showBubble("嘿嘿～小短靴踩得稳稳的哦！", 2500);
      } else {
        chibi.setExpression("proud");
        chibi.triggerJellyHop(0.82);
        showBubble("噗哈哈！戳小肚子好痒呀～", 2500);
      }
      syncExpChips(chibi.currentExpression);
    };

    let chibiBrowserTapStreak = { count: 0, lastAt: 0, x: 0, y: 0 };

    const finishChibiPointer = (e) => {
      if (!pointerDownInfo || e.pointerId !== pointerDownInfo.pointerId) return;
      const info = pointerDownInfo;
      pointerDownInfo = null;

      if (chibi.isDragging) {
        chibiBrowserTapStreak.count = 0;
        chibi.isDragging = false;
        const cand = chibi.snapCandidate;
        chibi.snapCandidate = null;
        updateSnapPillUI(null);

        if (cand && cand.kind === "side_peek") {
          chibi.sideHoverNear = true;
          chibi.setPose("side_peek", { edge: cand.edge, y: cand.y });
          showBubble("嘿嘿～扒在屏幕边缘陪你，鼠标移开我会缩回去偷偷看哦！", 3000);
        } else if (cand && cand.kind === "perch") {
          chibi.setPose("perch", { targetEl: cand.targetEl, relX: cand.relX });
          chibi.setExpression("happy");
          showBubble("稳稳坐到窗口顶边啦！晃着小短腿陪你干活～", 3000);
        } else {
          const s = chibi.getRenderScaleCss();
          chibi.posY = clamp(e.clientY + (990 - 452) * s, 210, window.innerHeight - 48);
          chibi.posX = clamp(e.clientX, 95, window.innerWidth - 95);
          chibi.setPose("idle", { silent: true });
          chibi.squashSpring.impulse(-3.6);
          chibi.tiltSpring.impulse(clamp(-chibi.dragVelX * 0.002, -1.8, 1.8));
          showBubble("噗叽！软乎乎安全落地～", 2200);
        }
        return;
      }

      const now = Date.now();
      const nearPrev =
        now - chibiBrowserTapStreak.lastAt <= 380 &&
        Math.hypot(e.clientX - chibiBrowserTapStreak.x, e.clientY - chibiBrowserTapStreak.y) <= 36;
      chibiBrowserTapStreak = {
        count: nearPrev ? chibiBrowserTapStreak.count + 1 : 1,
        lastAt: now,
        x: e.clientX,
        y: e.clientY,
      };
      if (chibiBrowserTapStreak.count >= 2) {
        triggerChibiZoneReaction(info.zone);
      }
    };

    chibiCanvas.addEventListener("pointerup", finishChibiPointer);
    chibiCanvas.addEventListener("pointercancel", finishChibiPointer);
    chibiCanvas.addEventListener(
      "wheel",
      (e) => {
        if (currentForm !== "chibi") return;
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.07 : 0.935;
        if (isDesktopHost && window.sophieDesktop) {
          window.sophieDesktop.scaleByWheel(factor);
          return;
        }
        chibi.userScaleMul = clamp(chibi.userScaleMul * factor, 0.55, 2.55);
        updateFloatingOverlays();
      },
      { passive: false }
    );

    window.addEventListener("resize", () => {
      chibi.resize();
      updateFloatingOverlays();
    });

    if (btnFormFull) btnFormFull.addEventListener("click", () => setForm("full"));
    if (btnFormChibi) btnFormChibi.addEventListener("click", () => setForm("chibi"));
    if (pillToggleForm) pillToggleForm.addEventListener("click", () => toggleForm());
    const btnChibiBackToFull = document.getElementById("btnChibiBackToFull");
    if (btnChibiBackToFull) btnChibiBackToFull.addEventListener("click", () => setForm("full"));

    const chibiPoseGroup = document.getElementById("chibiPoseGroup");
    if (chibiPoseGroup) {
      chibiPoseGroup.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-cpose]");
        if (!btn) return;
        if (currentForm !== "chibi") setForm("chibi");
        const p = btn.dataset.cpose;
        if (p === "side_peek") {
          if (isDesktopHost && window.sophieDesktop) {
            void window.sophieDesktop.requestQuickDock(btn.dataset.edge === "right" ? "side_right" : "side_left");
          } else {
            chibi.sideHoverNear = true;
            chibi.setPose("side_peek", { edge: btn.dataset.edge || "left" });
            showBubble("扒到屏幕边边啦！把鼠标移远一点看我缩回去偷看～", 2900);
          }
        } else if (p === "perch") {
          if (isDesktopHost && window.sophieDesktop) {
            void window.sophieDesktop.requestQuickDock("perch_top_window");
          } else {
            chibi.setPose("perch", { targetEl: sandboxWindowCard });
            showBubble("坐到模拟窗口顶框上晃小短腿咯！你也可以直接用鼠标拽我过去吸附～", 3000);
          }
        } else if (p === "sleep") {
          if (isDesktopHost && window.sophieDesktop && chibi.pose !== "idle") {
            void window.sophieDesktop.requestQuickDock("free");
          }
          chibi.setPose("sleep");
          showBubble("呼……抱着普拉芙妲小睡一会儿……Zzz", 2800);
        } else if (p === "drag") {
          chibi.setPose("drag");
          chibi.squashSpring.impulse(2.4);
          showBubble("悬空手脚扑腾预览！平时直接用鼠标左键按住拎我就可以拖着走哦～", 3000);
        } else {
          if (isDesktopHost && window.sophieDesktop) {
            void window.sophieDesktop.requestQuickDock("free");
          }
          chibi.setPose("idle");
          showBubble("回到元气满满的 Q 版标准待机态啦！", 2400);
        }
      });
    }

    const btnChibiJellyBounce = document.getElementById("btnChibiJellyBounce");
    if (btnChibiJellyBounce) {
      btnChibiJellyBounce.addEventListener("click", () => {
        if (currentForm !== "chibi") setForm("chibi");
        chibi.setExpression("excited");
        chibi.triggerJellyHop(1.18);
        syncExpChips("excited");
        showBubble("噗哟～二阶果冻弹簧拉伸+落地压扁回弹测试！", 2600);
      });
    }

    document.getElementById("expressionGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-exp]");
      if (!btn) return;
      chibi.setExpression(btn.dataset.exp);
    });

    const pillCyclePose = document.getElementById("pillCyclePose");
    if (pillCyclePose) {
      pillCyclePose.addEventListener("click", () => {
        if (currentForm === "full") {
          const modes = ["idle", "akimbo", "behind", "flask", "staff", "book"];
          const next = modes[(modes.indexOf(fullEngine.actionMode) + 1) % modes.length];
          fullEngine.setActionMode(next);
          syncModeChips(next);
        } else if (isDesktopHost && window.sophieDesktop) {
          const dSeq = ["free", "perch_top_window", "side_left", "side_right"];
          const curMode =
            chibi.pose === "perch"
              ? "perch_top_window"
              : chibi.pose === "side_peek"
              ? chibi.sideEdge === "left"
                ? "side_left"
                : "side_right"
              : "free";
          const nxt = dSeq[(dSeq.indexOf(curMode) + 1) % dSeq.length];
          void window.sophieDesktop.requestQuickDock(nxt);
        } else {
          const seq = [
            { p: "idle" },
            { p: "perch", targetEl: sandboxWindowCard },
            { p: "side_peek", edge: "left" },
            { p: "side_peek", edge: "right" },
          ];
          const curIdx = seq.findIndex((s) => s.p === chibi.pose && (!s.edge || s.edge === chibi.sideEdge));
          const nxt = seq[(curIdx + 1) % seq.length];
          if (nxt.p === "side_peek") chibi.sideHoverNear = true;
          chibi.setPose(nxt.p, nxt);
        }
      });
    }

    const pillCycleExp = document.getElementById("pillCycleExp");
    if (pillCycleExp) {
      const expOrder = [
        "normal",
        "happy",
        "wink",
        "soft",
        "shy",
        "excited",
        "thinking",
        "surprised",
        "shocked",
        "speechless",
        "pout",
        "proud",
      ];
      pillCycleExp.addEventListener("click", () => {
        const cur = fullEngine.currentExpression || "normal";
        const nxt = expOrder[(expOrder.indexOf(cur) + 1) % expOrder.length];
        fullEngine.manualPupilScale = null;
        fullEngine.setExpression(nxt);
        chibi.setExpression(nxt);
        syncExpChips(nxt);
      });
    }

    const pillAutoRoam = document.getElementById("pillAutoRoam");
    const syncAutoRoamUI = (enabled) => {
      fullEngine.autoRoam = Boolean(enabled);
      const chk = document.getElementById("chkAutoRoam");
      if (chk) chk.checked = fullEngine.autoRoam;
      if (pillAutoRoam) {
        pillAutoRoam.textContent = fullEngine.autoRoam ? "✦ 巡游:开" : "巡游:关";
        pillAutoRoam.classList.toggle("is-on", fullEngine.autoRoam);
      }
    };
    if (pillAutoRoam) {
      pillAutoRoam.addEventListener("click", () => {
        syncAutoRoamUI(!fullEngine.autoRoam);
        fullEngine.autoRoamMoveTimer = Math.max(60, fullEngine.roamIntervalSec || 600);
        if (isDesktopHost && window.sophieDesktop) {
          window.sophieDesktop.syncRendererState({ autoRoam: fullEngine.autoRoam });
        }
        const mins = Math.round((fullEngine.roamIntervalSec || 600) / 60);
        showBubble(
          fullEngine.autoRoam
            ? `开启自动巡游啦！我每隔约 ${mins} 分钟会在屏幕上换个位置陪你，觉得挡路随时拽我走就行～`
            : "已关闭自动巡游，我就乖乖待在原地陪你！",
          3200
        );
      });
    }

    const pillActionSpark = document.getElementById("pillActionSpark");
    if (pillActionSpark) {
      pillActionSpark.addEventListener("click", () => {
        if (currentForm === "full") {
          fullEngine.triggerBlinkTeleport();
          showBubble("咻——炼金星光闪现换位！", 2400);
        } else {
          chibi.triggerJellyHop(1.12);
          const [px, py] = chibi.chibiLocalToScreen(511, 560);
          fullEngine.spawnAlchemyMorphBurst(px, py, 0.62);
          showBubble("噗叽～星光果冻大蹦跳！", 2400);
        }
      });
    }

    const pillSpeak = document.getElementById("pillSpeak");
    if (pillSpeak) {
      pillSpeak.addEventListener("click", () => {
        document.getElementById("btnSpeakDemo").click();
      });
    }

    const pillSleep = document.getElementById("pillSleep");
    if (pillSleep) {
      pillSleep.addEventListener("click", () => {
        if (currentForm === "full") {
          setForm("chibi");
          setTimeout(() => {
            chibi.setPose("sleep");
            showBubble("变身小小只，抱着配方书安静打个盹……Zzz", 2800);
          }, 280);
        } else if (chibi.pose === "sleep") {
          chibi.setPose("idle", { keepPos: true });
          showBubble("睡饱啦！精神百倍继续陪你！", 2400);
        } else {
          chibi.setPose("sleep");
          showBubble("呼……抱着配方书安静打盹陪你……Zzz", 2800);
        }
      });
    }

    const unifiedAdapter = new Proxy(fullEngine, {
      get(target, prop) {
        if (prop === "getForm") return () => currentForm;
        if (prop === "setForm") return setForm;
        if (prop === "toggleForm") return toggleForm;
        if (prop === "getMorphCount") return () => morphCount;
        if (prop === "chibiEngine") return chibi;
        if (prop === "fullEngine") return fullEngine;
        if (prop === "setChibiPose") return (pose, opts) => chibi.setPose(pose, opts);
        if (prop === "triggerJellyHop") return (p) => chibi.triggerJellyHop(p);
        if (prop === "setExpression") {
          return (expName) => {
            chibi.setExpression(expName);
            return target.setExpression(expName);
          };
        }
        if (prop === "setGaze") {
          return (nx, ny) => {
            chibi.gazeX = clamp(nx, -1, 1);
            chibi.gazeY = clamp(ny, -1, 1);
            return target.setGaze(nx, ny);
          };
        }
        if (prop === "hitTest") {
          return (cx, cy) => (currentForm === "chibi" ? chibi.hitTest(cx, cy) : target.hitTest(cx, cy));
        }
        const val = target[prop];
        return typeof val === "function" ? val.bind(target) : val;
      },
      set(target, prop, value) {
        target[prop] = value;
        return true;
      },
    });

    window.sophieAvatar = unifiedAdapter;
    syncFormUI("full");
    updateFloatingOverlays();

    // =========================================================================
    // Stage 1C Electron Desktop Host Bridge (Click-Through, Real Window Perch & Roam)
    // =========================================================================
    if (isDesktopHost && window.sophieDesktop) {
      let lastNativeDomClickAt = 0;
      window.addEventListener(
        "click",
        () => {
          lastNativeDomClickAt = Date.now();
        },
        true
      );

      const controlPanelEl = document.getElementById("controlPanel");

      const rectContains = (r, x, y, pad = 0) =>
        x >= r.left - pad && x <= r.right + pad && y >= r.top - pad && y <= r.bottom + pad;

      window.__sophieDesktopHitTest = (localX, localY) => {
        const overlaySelectors = [
          "#controlPanel:not(.is-collapsed)",
          "#hoverPillBar.is-visible",
          "#floatingChatBar:not([hidden])",
          "#firstRunWizard:not([hidden])",
          "#dirtyConfirmModal:not([hidden])",
          "#gameConfirmCard:not([hidden])",
          "#speechBubble:not([hidden])",
        ];
        for (const sel of overlaySelectors) {
          const el = document.querySelector(sel);
          if (el && rectContains(el.getBoundingClientRect(), localX, localY, sel.includes("hoverPillBar") ? 12 : 4)) {
            return {
              ignore: false,
              overCharacter: false,
              overOverlayControl: true,
              zone: null,
              localX,
              localY,
            };
          }
        }

        const hit = unifiedAdapter.hitTest(localX, localY);
        if (hit && hit.hit) {
          return {
            ignore: false,
            overCharacter: true,
            overOverlayControl: false,
            zone: hit.zone || null,
            localX,
            localY,
          };
        }

        return {
          ignore: true,
          overCharacter: false,
          overOverlayControl: false,
          zone: null,
          localX,
          localY,
        };
      };

      window.sophieDesktop.onCursorUpdate((cur) => {
        if (!cur) return;
        const { localX, localY, insideWindow } = cur;

        // Global whole-desktop cursor gaze tracking (works smoothly even when window is click-through!)
        if (currentForm === "full") {
          const dpr = fullEngine.canvas.width / Math.max(1, fullEngine.canvas.clientWidth);
          const [fx, fy] = fullEngine.worldToScreen(863.0, 415.0);
          const faceX = fx / dpr;
          const faceY = fy / dpr;
          const nx = clamp((localX - faceX) / 560.0, -1, 1);
          const ny = clamp((localY - faceY) / 430.0, -1, 1);
          if (Math.hypot(nx - fullEngine.targetGazeX, ny - fullEngine.targetGazeY) > 0.03) {
            fullEngine.wakeFramePacing(0.7);
          }
          fullEngine.setGaze(nx, ny);
        } else {
          const [hx, hy] = chibi.chibiLocalToScreen(511, 340);
          const nx = clamp((localX - hx) / 520.0, -1, 1);
          const ny = clamp((localY - hy) / 420.0, -1, 1);
          chibi.gazeX = nx;
          chibi.gazeY = ny;

          if (chibi.pose === "side_peek" && !chibi.isDragging) {
            const stageW = getStageWidthCss();
            const edgeX = chibi.sideEdge === "left" ? 0 : stageW;
            const dist = Math.hypot(localX - edgeX, localY - chibi.posY);
            const near = dist < 235;
            if (near !== chibi.sideHoverNear) {
              chibi.sideHoverNear = near;
              fullEngine.wakeFramePacing(1.8);
            }
          }
        }

        if (!insideWindow) {
          fullEngine.isHoveredOrDragging = Boolean(chibi.isDragging);
          window.sophieDesktop.reportHoverHit({
            ignore: true,
            overCharacter: false,
            overOverlayControl: false,
            zone: null,
            localX,
            localY,
          });
          return;
        }

        const report = window.__sophieDesktopHitTest(localX, localY);
        fullEngine.isHoveredOrDragging = !report.ignore || Boolean(chibi.isDragging);
        if (report.overCharacter || report.overOverlayControl) {
          fullEngine.wakeFramePacing(1.5);
          revealHoverPill();
        }
        window.sophieDesktop.reportHoverHit(report);
      });

      window.sophieDesktop.onDragState((drag) => {
        if (!drag) return;
        fullEngine.wakeFramePacing(2.4);

        if (drag.form === "full") {
          fullEngine.isHoveredOrDragging = Boolean(drag.active);
          if (drag.active && typeof drag.vx === "number") {
            const swayX = clamp(-drag.vx * 0.055, -75, 75);
            const swayY = clamp(-drag.vy * 0.035, -45, 45);
            fullEngine.coatSpring.impulse(swayX * 0.28, swayY * 0.22);
            fullEngine.skirtSpring.impulse(swayX * 0.22, 0);
            fullEngine.backHairSpring.impulse(swayX * 0.26, swayY * 0.18);
          }
          return;
        }

        if (drag.form === "chibi") {
          if (drag.active) {
            chibi.isDragging = true;
            fullEngine.isHoveredOrDragging = true;
            if (drag.firstStart) {
              if (chibi.pose === "side_peek" || chibi.pose === "perch") {
                chibi.squashSpring.impulse(2.6);
              }
              chibi.perchTargetEl = null;
              chibi.setPose("drag");
              showBubble("呀啊～被拎起来啦！拖到屏幕边缘或任意窗口顶框上松手试试看～", 2600);
            }
            if (typeof drag.posX === "number") chibi.posX = drag.posX;
            if (typeof drag.posY === "number") chibi.posY = drag.posY;
            if (typeof drag.vx === "number") {
              chibi.dragVelX = lerp(chibi.dragVelX, drag.vx, 0.38);
              chibi.dragVelY = lerp(chibi.dragVelY, drag.vy, 0.38);
            }
            if (drag.snapLabel) {
              const stageW = getStageWidthCss();
              const hostScale = clamp(window.innerHeight / 680.0, 0.55, 2.2);
              updateSnapPillUI({
                label: drag.snapLabel,
                pillX: clamp(chibi.posX, 130, Math.max(135, stageW - 130)),
                pillY: Math.max(26, chibi.posY - 148 * hostScale),
              });
            } else {
              updateSnapPillUI(null);
            }
          } else {
            chibi.isDragging = false;
            fullEngine.isHoveredOrDragging = false;
            updateSnapPillUI(null);
            if (drag.landedFree) {
              if (typeof drag.posX === "number") chibi.posX = drag.posX;
              if (typeof drag.posY === "number") chibi.posY = drag.posY;
              chibi.perchTargetEl = null;
              chibi.pose = "idle";
              syncChibiPoseChips();
              chibi.squashSpring.impulse(-3.6);
              chibi.tiltSpring.impulse(clamp(-chibi.dragVelX * 0.002, -1.8, 1.8));
              showBubble("噗叽！软乎乎落在桌面上啦～", 2200);
            }
          }
        }
      });

      window.sophieDesktop.onHostCommand((msg) => {
        if (!msg || !msg.cmd) return;
        fullEngine.wakeFramePacing(2.6);

        if (msg.cmd === "reveal_pill_only") {
          revealHoverPill();
          return;
        }
        if (msg.cmd === "character_tap") {
          revealHoverPill();
          if (currentForm === "full") {
            const hit = fullEngine.hitTest(msg.localX, msg.localY);
            triggerFullBodyZoneReaction((hit && hit.zone) || msg.zone || "body");
          } else {
            const hit = chibi.hitTest(msg.localX, msg.localY);
            triggerChibiZoneReaction((hit && hit.zone) || msg.zone || "belly");
          }
        } else if (msg.cmd === "overlay_click_fallback") {
          // Only trigger fallback if native Chromium focusless DOM click didn't fire within 180ms
          setTimeout(() => {
            if (Date.now() - lastNativeDomClickAt > 180) {
              const el = document.elementFromPoint(msg.localX, msg.localY);
              const focusableInput = el && el.closest("textarea, input[type='text'], input[type='password'], input[type='number'], select");
              if (focusableInput && window.sophieDesktop.setKeyboardFocus) {
                window.sophieDesktop.setKeyboardFocus(true);
                setTimeout(() => focusableInput.focus(), 20);
                return;
              }
              const clickable = el && el.closest("button, input, label, summary, [data-tab]");
              if (clickable) clickable.click();
            }
          }, 35);
        } else if (msg.cmd === "apply_chibi_dock") {
          if (currentForm !== "chibi") {
            setForm("chibi", { instant: Boolean(msg.instant) });
          }
          chibi.isDragging = false;
          chibi.perchTargetEl = null;
          updateSnapPillUI(null);
          if (typeof msg.posX === "number") chibi.posX = msg.posX;
          if (typeof msg.posY === "number") chibi.posY = msg.posY;

          if (msg.dockMode === "side_peek") {
            chibi.sideEdge = msg.edge === "left" ? "left" : "right";
            chibi.sideHoverNear = true;
            chibi.pose = "side_peek";
            chibi.squashSpring.impulse(-2.4);
            syncChibiPoseChips();
            if (!msg.silent) {
              showBubble("嘿嘿～扒在屏幕边边陪你，鼠标移开我会缩回去偷看哦！", 3000);
            }
          } else if (msg.dockMode === "perch") {
            chibi.pose = "perch";
            chibi.setExpression("happy");
            syncExpChips("happy");
            chibi.squashSpring.impulse(-2.6);
            chibi.headShearSpring.impulse(42);
            syncChibiPoseChips();
            if (!msg.silent) {
              showBubble(`稳稳坐到「${msg.title || "桌面窗口"}」顶边啦！晃着小短腿陪你干活～`, 3200);
            }
          } else {
            if (chibi.pose !== "sleep") chibi.pose = "idle";
            syncChibiPoseChips();
          }
          updateFloatingOverlays();
        } else if (msg.cmd === "summon_center") {
          updateSnapPillUI(null);
          chibi.isDragging = false;
          chibi.perchTargetEl = null;
          if (typeof msg.posX === "number") chibi.posX = msg.posX;
          if (typeof msg.posY === "number") chibi.posY = msg.posY;
          if (currentForm === "chibi") {
            chibi.pose = "idle";
            syncChibiPoseChips();
            chibi.triggerJellyHop(1.0);
          } else {
            fullEngine.setExpression("happy");
            fullEngine.playMotion("greet");
          }
          updateFloatingOverlays();
          showBubble("我回来啦！稳稳回到屏幕正中央陪你咯！", 2800);
        } else if (msg.cmd === "set_form") {
          setForm(msg.form);
        } else if (msg.cmd === "set_auto_roam") {
          syncAutoRoamUI(Boolean(msg.autoRoam));
        } else if (msg.cmd === "trigger_teleport") {
          if (currentForm !== "full") setForm("full");
          fullEngine.triggerBlinkTeleport();
          showBubble("咻——炼金星光闪现换位！", 2400);
        } else if (msg.cmd === "sleep_pose") {
          if (currentForm !== "chibi") {
            setForm("chibi");
            setTimeout(() => {
              chibi.setPose("sleep");
              showBubble("变身小小只，抱着配方书安静打个盹……Zzz", 2800);
            }, 280);
          } else {
            chibi.setPose("sleep");
            showBubble("呼……抱着普拉芙妲安静打盹陪你……Zzz", 2800);
          }
        } else if (msg.cmd === "set_drawer") {
          if (controlPanelEl) {
            controlPanelEl.classList.toggle("is-collapsed", !msg.open);
          }
          fullEngine.resize();
          chibi.resize();
          updateFloatingOverlays();
        } else {
          window.dispatchEvent(new CustomEvent("sophie:host-extra-cmd", { detail: msg }));
        }
      });

      window.sophieDesktop.onPerchDetached((info) => {
        if (!info) return;
        fullEngine.wakeFramePacing(2.8);
        chibi.isDragging = false;
        chibi.perchTargetEl = null;
        updateSnapPillUI(null);
        if (typeof info.posX === "number") chibi.posX = info.posX;
        if (typeof info.posY === "number") chibi.posY = info.posY;
        chibi.pose = "idle";
        chibi.setExpression("surprised");
        syncExpChips("surprised");
        syncChibiPoseChips();
        fullEngine.spawnAlchemyMorphBurst(chibi.posX, chibi.posY - 90, 0.78);
        chibi.squashSpring.impulse(-3.0);
        chibi.hopVelY = -145;
        updateFloatingOverlays();
        showBubble(`咦，「${info.title || "窗口"}」收起来啦～咻地闪现回桌面安全区陪你！`, 3200);
      });

      window.sophieDesktop.onStateUpdated((st) => {
        if (!st) return;
        fullEngine.fpsMode = st.fpsMode || "adaptive";
        fullEngine.hibernated = Boolean(st.hibernated);
        syncAutoRoamUI(Boolean(st.autoRoam));
      });

      // Hydrate persisted pet_state.json on startup
      try {
        const initSt = await window.sophieDesktop.getState();
        if (initSt) {
          fullEngine.fpsMode = initSt.fpsMode || "adaptive";
          fullEngine.hibernated = Boolean(initSt.hibernated);
          syncAutoRoamUI(Boolean(initSt.autoRoam));
          if (initSt.form === "chibi") {
            setForm("chibi", { instant: true });
            if (initSt.dockMode === "side_peek") {
              const stageW = getStageWidthCss();
              chibi.sideEdge = initSt.sideEdge === "left" ? "left" : "right";
              chibi.posX = chibi.sideEdge === "left" ? 0 : stageW;
              chibi.posY = initSt.chibiAnchors ? initSt.chibiAnchors.sideY : Math.round(window.innerHeight * 0.54);
              chibi.pose = "side_peek";
              chibi.poseWeights = { idle: 0, drag: 0, side_peek: 1, perch: 0, sleep: 0 };
              syncChibiPoseChips();
            } else if (initSt.chibiAnchors) {
              chibi.posX = initSt.chibiAnchors.freeX;
              chibi.posY = initSt.chibiAnchors.freeY;
            }
          }
          updateFloatingOverlays();

          // Automated E2E Smoke Verification Hook (--smoke-test)
          if (initSt.isSmokeTest) {
            setTimeout(async () => {
              try {
                setForm("full", { instant: true });
                await new Promise((r) => setTimeout(r, 120));
                const bodyBg = getComputedStyle(document.body).backgroundColor;
                const cornerHit = window.__sophieDesktopHitTest(8, 8);
                const [fChestX, fChestY] = fullEngine.worldToScreen(863, 710);
                const dpr = fullEngine.canvas.width / Math.max(1, fullEngine.canvas.clientWidth);
                const centerFullHit = window.__sophieDesktopHitTest(
                  Math.round(fChestX / dpr),
                  Math.round(fChestY / dpr)
                );
                setForm("chibi");
                await new Promise((r) => setTimeout(r, 650));
                const [cChestX, cChestY] = chibi.chibiLocalToScreen(511, 518);
                const centerChibiHit = window.__sophieDesktopHitTest(
                  Math.round(cChestX),
                  Math.round(cChestY)
                );
                setForm("full");
                await new Promise((r) => setTimeout(r, 650));

                const companionUiReady =
                  Boolean(document.getElementById("floatingChatBar")) &&
                  Boolean(document.getElementById("firstRunWizard")) &&
                  Boolean(document.getElementById("dirtyConfirmModal")) &&
                  Boolean(document.getElementById("tabPaneHandbook")) &&
                  typeof window.__sophieShowSmartBubble === "function";

                const stage4Ready =
                  Boolean(window.SophieSTTAudio) &&
                  Boolean(window.SophieMotionSystem) &&
                  Boolean(window.SophieStage4Panels) &&
                  Boolean(document.getElementById("sophieSttMicBtn")) &&
                  Boolean(document.getElementById("sophieSttCapsule")) &&
                  Boolean(document.querySelector(".s4-handbook-root")) &&
                  Boolean(document.querySelector(".s4-settings-root"));

                window.sophieDesktop.sendSmokeReport({
                  ok:
                    Boolean(fullEngine.gl) &&
                    Boolean(chibi.gl) &&
                    fullEngine.drawOrder.length === 58 &&
                    chibi.layers.size === 16 &&
                    bodyBg === "rgba(0, 0, 0, 0)" &&
                    cornerHit.ignore === true &&
                    centerFullHit.overCharacter === true &&
                    centerChibiHit.overCharacter === true &&
                    companionUiReady &&
                    stage4Ready,
                  bodyBg,
                  fullLayers: fullEngine.drawOrder.length,
                  chibiLayers: chibi.layers.size,
                  companionUiReady,
                  stage4Ready,
                  cornerClickThroughIgnore: cornerHit.ignore,
                  centerFullHit,
                  centerChibiHit,
                  finalForm: unifiedAdapter.getForm(),
                  morphCount: unifiedAdapter.getMorphCount(),
                });
              } catch (err) {
                window.sophieDesktop.sendSmokeReport({
                  ok: false,
                  error: String(err && err.stack ? err.stack : err),
                });
              }
            }, 450);
          }
        }
      } catch (err) {
        console.error("Desktop state hydration failed:", err);
      }
    }
    window.dispatchEvent(
      new CustomEvent("sophie:chibi-ready", {
        detail: {
          fullEngine,
          chibi,
          unifiedAdapter,
          showBubble,
          updateFloatingOverlays,
          syncExpChips,
          syncModeChips,
          isDesktopHost,
        },
      })
    );
  });
})();
