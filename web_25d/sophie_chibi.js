/**
 * Sophie Neuenmuller (A17 Chibi Stage 1B) 2-Head-Tall Jelly Physics Renderer & Unified Dual-Form AvatarAdapter
 * - Preloads 16 zero-halo A17 Chibi layers ONCE (strictly 0 texture/RAM leaks across unlimited Full <-> Chibi morphs)
 * - 5 Chibi Poses:
 *   "idle" (Live blink + 3-stage lip-sync + 6 expressions)
 *   "drag" (Picked-up dangling & flailing + velocity pendulum swing)
 *   "side_peek" (Left/Right screen-edge koala hug: half-hidden cat-mouth peek <-> hover pop-out happy wave)
 *   "perch" (Window top-edge sitting with dangling swinging legs + live blink/expressions/lip-sync)
 *   "sleep" (Cozy sleeping hugging Plachta's alchemy book + animated floating Zzz bubbles)
 * - 2nd-Order Volume-Preserving Jelly Spring Physics (Squash & Stretch + 20-Slice Continuous Secondary Wave)
 * - 6 Pixel-Accurate Touch Hit-Zones (128x128 offscreen alpha buffer) + Hover Translucent Bottom Pill Toolbar
 * - Unified window.sophieAvatar implementing the full AvatarAdapter contract across "full" & "chibi"
 */
(function () {
  "use strict";

  const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);
  const lerp = (a, b, t) => a + (b - a) * t;
  const smoothstep = (e0, e1, x) => {
    const t = clamp((x - e0) / (e1 - e0), 0, 1);
    return t * t * (3 - 2 * t);
  };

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

  // Maps all 12 unified Sophie expressions onto Chibi modular eye/mouth/decal layers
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
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.manifest = null;
      this.layers = new Map();
      this.loaded = false;

      // Offscreen 1024x1024 pose+face compositor (reused every frame, zero GC churn)
      this.compCanvas = document.createElement("canvas");
      this.compCanvas.width = 1024;
      this.compCanvas.height = 1024;
      this.compCtx = this.compCanvas.getContext("2d");

      // Low-res 128x128 offscreen alpha hit-test cache (Hakimi low-res collision grid technique)
      this.hitW = 128;
      this.hitH = 128;
      this.hitCanvas = document.createElement("canvas");
      this.hitCanvas.width = this.hitW;
      this.hitCanvas.height = this.hitH;
      this.hitCtx = this.hitCanvas.getContext("2d", { willReadFrequently: true });
      this.hitAlpha = new Uint8Array(this.hitW * this.hitH);
      this._hitDirtyTimer = 0;

      // Active form & morph render state
      this.active = false;
      this.morphOpacity = 0.0;
      this.morphScale = [1.0, 1.0];
      this.morphFlash = 0.0;

      // Screen positioning (CSS pixels): anchor point is feet/seat/edge depending on pose
      this.posX = 420;
      this.posY = 560;
      this.baseHeightCss = 278; // Cute 2-head-tall desktop companion display size
      this.userScaleMul = 1.0;

      // Pose state: "idle" | "drag" | "side_peek" | "perch" | "sleep"
      this.pose = "idle";
      this.poseWeights = { idle: 1, drag: 0, side_peek: 0, perch: 0, sleep: 0 };
      this.sideEdge = "left"; // "left" | "right"
      this.sideHoverNear = false;
      this.perchTargetEl = null;
      this.perchRelX = 0.5;

      // Expression, blink & gaze state
      this.currentExpression = "normal";
      this.autoBlink = true;
      this.blinkTimer = 2.4;
      this.blinkPhase = -1;
      this.blinkVal = 0;
      this.gazeX = 0;
      this.gazeY = 0;
      this.mouthOpen = 0;

      // 2nd-Order Jelly Spring Physics (Squash & Stretch + Tilt + Head/Ponytail Wave + Jump Hop)
      this.squashSpring = new Spring1D(255, 12.2, 0); // +s = tall stretch, -s = wide pudding squish
      this.tiltSpring = new Spring1D(195, 13.0, 0); // radians
      this.headShearSpring = new Spring1D(175, 11.5, 0); // px in 1024 space
      this.peekPopSpring = new Spring1D(185, 15.2, 0); // 0 = half-hidden cat peek, 1 = popped-out happy wave
      this.hopOffsetY = 0;
      this.hopVelY = 0;

      // Drag tracking
      this.isDragging = false;
      this.dragGrabOffsetX = 0;
      this.dragGrabOffsetY = 0;
      this.dragVelX = 0;
      this.dragVelY = 0;
      this.lastPointerX = 0;
      this.lastPointerY = 0;
      this.snapCandidate = null; // { kind: "left"|"right"|"ledge", x, y, el, relX, label }

      // Sleeping Zzz particles
      this.zzzParticles = [];
      this.zzzSpawnTimer = 0;

      this.time = 0;
      this.physAccum = 0;
      this.dpr = 1;
      this.onPoseChange = null;
    }

    async loadManifest(url) {
      const resp = await fetch(url);
      if (!resp.ok) throw new Error("无法加载 Q 版图层清单: " + resp.status);
      this.manifest = await resp.json();
      const baseDir = url.substring(0, url.lastIndexOf("/") + 1);
      const cacheQuery = url.includes("?") ? url.substring(url.indexOf("?")) : "";

      await Promise.all(
        this.manifest.layers.map(
          (meta) =>
            new Promise((resolve, reject) => {
              const img = new Image();
              img.onload = () => {
                this.layers.set(meta.id, { img, meta });
                resolve();
              };
              img.onerror = () => reject(new Error("Q版图层加载失败: " + meta.file));
              img.src = baseDir + meta.file + cacheQuery;
            })
        )
      );
      this.loaded = true;
      this.resize();
      this.resetDefaultPosition();
      this._refreshHitCache();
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
      // Keep Chibi inside visible stage on resize
      if (this.pose === "side_peek") {
        this.posX = this.sideEdge === "left" ? 0 : cssW;
        this.posY = clamp(this.posY, 160, cssH - 90);
      } else if (this.pose === "perch" && this.perchTargetEl) {
        this._syncPerchToElement();
      } else {
        this.posX = clamp(this.posX, 110, cssW - 110);
        this.posY = clamp(this.posY, 210, cssH - 55);
      }
    }

    resetDefaultPosition() {
      const panelEl = document.getElementById("controlPanel");
      const panelOpen = panelEl && !panelEl.classList.contains("is-collapsed") && window.innerWidth > 900;
      const stageW = panelOpen ? window.innerWidth - 392 : window.innerWidth;
      this.posX = Math.round(stageW * 0.5);
      this.posY = Math.round(window.innerHeight * 0.74);
    }

    getRenderScaleCss() {
      // Full chibi height in 1024 canvas is y=85..990 (~905px)
      return (this.baseHeightCss * this.userScaleMul) / 905.0;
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

      this._hitDirtyTimer = 0;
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
        // Fallback recovery if perched panel is collapsed or offscreen!
        this.perchTargetEl = null;
        this.setPose("idle");
        return;
      }
      this.posX = rect.left + rect.width * this.perchRelX;
      this.posY = rect.top;
    }

    _drawLayerTo(ctx, id, alpha = 1.0) {
      if (alpha <= 0.004) return;
      const entry = this.layers.get(id);
      if (!entry) return;
      const [bx, by, bw, bh] = entry.meta.bbox;
      ctx.globalAlpha = clamp(alpha, 0, 1);
      ctx.drawImage(entry.img, bx, by, bw, bh);
    }

    _compositeCharacter() {
      const ctx = this.compCtx;
      ctx.clearRect(0, 0, 1024, 1024);
      const pw = this.poseWeights;

      // Mouth weights (3-stage live lip-sync overrides static emotion mouth seamlessly)
      const mo = this.mouthOpen;
      const wSpeakAll = smoothstep(0.03, 0.14, mo);
      const wOpen = smoothstep(0.42, 0.68, mo);
      const wMid = wSpeakAll * (1.0 - wOpen);
      const wStatic = 1.0 - wSpeakAll;

      const preset = CHIBI_EXPRESSION_MAP[this.currentExpression] || CHIBI_EXPRESSION_MAP.normal;

      const drawModularPose = (baseId, weight, isSidePeek = false) => {
        if (weight <= 0.004) return;
        this._drawLayerTo(ctx, baseId, weight);

        // Determine active eye overlay & static mouth for this pose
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
          this._drawLayerTo(ctx, "eyes_happy", weight);
        } else if (eyeType === "starry") {
          this._drawLayerTo(ctx, "eyes_starry", weight * (1 - this.blinkVal));
          this._drawLayerTo(ctx, "eyes_blink", weight * this.blinkVal);
        } else if (eyeType === "halfmoon") {
          this._drawLayerTo(ctx, "eyes_halfmoon", weight * (1 - this.blinkVal));
          this._drawLayerTo(ctx, "eyes_blink", weight * this.blinkVal);
        } else if (eyeType === "blink") {
          this._drawLayerTo(ctx, "eyes_blink", weight);
        } else if (this.blinkVal > 0.02) {
          this._drawLayerTo(ctx, "eyes_blink", weight * smoothstep(0.15, 0.75, this.blinkVal));
        }

        // Mouth overlay
        if (wStatic > 0.005) {
          const sm = staticMouth;
          if (sm === "cat") this._drawLayerTo(ctx, "mouth_cat", weight * wStatic);
          else if (sm === "pout") this._drawLayerTo(ctx, "mouth_pout", weight * wStatic);
          else if (sm === "open_static") this._drawLayerTo(ctx, "mouth_open", weight * wStatic);
          else if (sm === "mid_static") this._drawLayerTo(ctx, "mouth_mid", weight * wStatic);
          else this._drawLayerTo(ctx, "mouth_closed", weight * wStatic);
        }
        if (wMid > 0.005) this._drawLayerTo(ctx, "mouth_mid", weight * wMid);
        if (wOpen > 0.005) this._drawLayerTo(ctx, "mouth_open", weight * wOpen);

        if (blushOp > 0.01) this._drawLayerTo(ctx, "decal_blush_lines", weight * blushOp);
        if (sweatOp > 0.01) this._drawLayerTo(ctx, "decal_sweatdrop", weight * sweatOp);
      };

      drawModularPose("pose_idle_base", pw.idle, false);
      drawModularPose("pose_perch_base", pw.perch, false);
      drawModularPose("pose_side_peek_base", pw.side_peek, true);
      this._drawLayerTo(ctx, "pose_drag", pw.drag);
      this._drawLayerTo(ctx, "pose_sleep", pw.sleep);
      ctx.globalAlpha = 1.0;
    }

    _refreshHitCache() {
      this.hitCtx.clearRect(0, 0, this.hitW, this.hitH);
      this.hitCtx.drawImage(this.compCanvas, 0, 0, this.hitW, this.hitH);
      const data = this.hitCtx.getImageData(0, 0, this.hitW, this.hitH).data;
      for (let i = 0; i < this.hitW * this.hitH; i++) {
        this.hitAlpha[i] = data[i * 4 + 3];
      }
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
        pivotY = 452; // Suspended from collar under mouse!
      } else if (this.pose === "perch") {
        pivotX = 511;
        pivotY = 738; // Seated flush on window top border, legs dangling below!
      } else if (this.pose === "sleep") {
        pivotX = 511;
        pivotY = 922;
      } else if (this.pose === "side_peek") {
        pivotX = 335;
        pivotY = 640;
        mirrorX = this.sideEdge === "right" ? -1 : 1;
        const pop = this.peekPopSpring.x; // 0 = half-hidden, 1 = popped-out wave
        const tuckCss = lerp(-56, 20, pop) * this.userScaleMul;
        screenX = this.sideEdge === "left" ? tuckCss : window.innerWidth - tuckCss;
        baseRot += mirrorX * lerp(0.22, 0.30, pop); // Playful koala lean into screen!
      }

      return { s, jellySX, jellySY, pivotX, pivotY, screenX, screenY, mirrorX, rot: baseRot };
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
      const hx = clamp(Math.floor((lx / 1024) * this.hitW), 0, this.hitW - 1);
      const hy = clamp(Math.floor((ly / 1024) * this.hitH), 0, this.hitH - 1);
      const alpha = this.hitAlpha[hy * this.hitW + hx];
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

      // Smooth pose cross-dissolve weights
      const pLerp = 1 - Math.exp(-safeDt * 15.0);
      for (const k of Object.keys(this.poseWeights)) {
        this.poseWeights[k] = lerp(this.poseWeights[k], this.pose === k ? 1 : 0, pLerp);
      }

      // Natural Chibi Blinking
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

      // Side-peek hover pop-out target
      this.peekPopSpring.tx = this.sideHoverNear ? 1.0 : 0.0;

      // Target tilt & head shear
      if (this.isDragging) {
        this.tiltSpring.tx = clamp(-this.dragVelX * 0.00055, -0.42, 0.42);
        this.squashSpring.tx = clamp(Math.hypot(this.dragVelX, this.dragVelY) * 0.00018, -0.1, 0.20);
        this.headShearSpring.tx = clamp(-this.dragVelX * 0.025, -24, 24);
        this.dragVelX *= Math.pow(0.06, safeDt);
        this.dragVelY *= Math.pow(0.06, safeDt);
      } else {
        const gentleSway =
          this.pose === "idle" || this.pose === "perch"
            ? Math.sin(this.time * 1.45) * 0.022 + this.gazeX * 0.055
            : 0;
        this.tiltSpring.tx = gentleSway;
        this.squashSpring.tx = 0;
        this.headShearSpring.tx = this.gazeX * 11.0 + Math.sin(this.time * 1.45 + 0.6) * 3.2;
      }

      // Fixed 120Hz 2nd-order spring integration + vertical hop gravity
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

      // Sleeping Zzz particles
      if (this.pose === "sleep" && this.morphOpacity > 0.3) {
        this.zzzSpawnTimer -= safeDt;
        if (this.zzzSpawnTimer <= 0) {
          this.zzzSpawnTimer = 1.15;
          const [hx, hy] = this.chibiLocalToScreen(615, 225);
          this.zzzParticles.push({
            x: hx,
            y: hy,
            vy: -22 - Math.random() * 10,
            phase: Math.random() * Math.PI * 2,
            life: 0,
            maxLife: 2.6,
            glyph: this.zzzParticles.length % 2 === 0 ? "Zzz" : "z",
          });
        }
      }
      for (let i = this.zzzParticles.length - 1; i >= 0; i--) {
        const zp = this.zzzParticles[i];
        zp.life += safeDt;
        if (zp.life >= zp.maxLife) {
          this.zzzParticles.splice(i, 1);
          continue;
        }
        zp.y += zp.vy * safeDt;
        zp.x += Math.sin(this.time * 2.4 + zp.phase) * 14 * safeDt;
      }

      if (this.morphOpacity > 0.002) {
        this._compositeCharacter();
        this._hitDirtyTimer -= safeDt;
        if (this._hitDirtyTimer <= 0) {
          this._refreshHitCache();
          this._hitDirtyTimer = 0.12;
        }
      }
    }

    render() {
      const ctx = this.ctx;
      ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
      if (!this.loaded || this.morphOpacity <= 0.002) return;

      const m = this._getTransformMetrics();
      ctx.save();
      ctx.scale(this.dpr, this.dpr);

      // Soft contact shadow under feet when grounded in idle/sleep
      if ((this.pose === "idle" || this.pose === "sleep") && !this.isDragging) {
        const shadowAlpha = 0.24 * this.morphOpacity * clamp(1 - Math.abs(this.hopOffsetY) / 90, 0.3, 1);
        ctx.save();
        ctx.translate(m.screenX, this.posY + 4);
        ctx.scale(1.0 * m.jellySX, 0.24);
        const grad = ctx.createRadialGradient(0, 0, 4, 0, 0, 74 * this.userScaleMul);
        grad.addColorStop(0, `rgba(10, 12, 22, ${shadowAlpha.toFixed(3)})`);
        grad.addColorStop(1, "rgba(10, 12, 22, 0)");
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(0, 0, 74 * this.userScaleMul, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      ctx.translate(m.screenX, m.screenY);
      ctx.rotate(m.rot);
      ctx.scale(m.s * m.jellySX * m.mirrorX, m.s * m.jellySY);
      ctx.globalAlpha = clamp(this.morphOpacity, 0, 1);

      // 20-Slice Continuous Jelly Deformation (zero cut seams, soft head/ponytail wave + perch/drag leg wiggle!)
      const SLICES = 20;
      const sliceH = 1024 / SLICES;
      const headShear = this.headShearSpring.x;
      const legSwing =
        this.pose === "perch"
          ? Math.sin(this.time * 3.4) * 11.5
          : this.pose === "drag"
          ? Math.sin(this.time * 11.5) * 13.0
          : 0;
      const peekWave =
        this.pose === "side_peek" && this.peekPopSpring.x > 0.35
          ? Math.sin(this.time * 9.2) * 9.5 * this.peekPopSpring.x
          : 0;

      for (let i = 0; i < SLICES; i++) {
        const sy0 = i * sliceH;
        const syMid = sy0 + sliceH * 0.5;

        // Upper head & fluffy ponytail inertia shear
        const headWeight = smoothstep(520, 140, syMid);
        let offsetX = headShear * headWeight;

        // Perch / Drag lower dangling leg playful swing (below seat plane y=738)
        if (syMid > 730) {
          const legW = smoothstep(730, 960, syMid);
          offsetX += legSwing * legW;
        }

        // Side-peek upper waving arm gentle oscillation
        if (this.pose === "side_peek" && syMid >= 300 && syMid <= 520) {
          const armBand = Math.sin(((syMid - 300) / 220) * Math.PI);
          offsetX += peekWave * armBand;
        }

        // +0.65px overlap prevents sub-pixel transparent hairlines between adjacent canvas slices
        const drawH = i < SLICES - 1 ? sliceH + 0.65 : sliceH;
        ctx.drawImage(
          this.compCanvas,
          0,
          sy0,
          1024,
          drawH,
          -m.pivotX + offsetX,
          sy0 - m.pivotY,
          1024,
          drawH
        );
      }

      // Golden alchemy shimmer overlay during Full <-> Chibi morph flash
      if (this.morphFlash > 0.02) {
        ctx.globalCompositeOperation = "source-atop";
        ctx.fillStyle = `rgba(255, 232, 162, ${(this.morphFlash * 0.72).toFixed(3)})`;
        ctx.fillRect(-m.pivotX - 40, -m.pivotY - 40, 1104, 1104);
        ctx.globalCompositeOperation = "source-over";
      }

      ctx.restore();

      // Floating Alchemy Starlight Zzz bubbles in sleep mode
      if (this.zzzParticles.length > 0) {
        ctx.save();
        ctx.scale(this.dpr, this.dpr);
        for (const zp of this.zzzParticles) {
          const p = zp.life / zp.maxLife;
          const a = Math.sin(p * Math.PI) * 0.9 * this.morphOpacity;
          const sc = 0.8 + p * 0.45;
          ctx.save();
          ctx.translate(zp.x, zp.y);
          ctx.scale(sc, sc);
          ctx.globalAlpha = a;
          ctx.font = "700 15px 'Microsoft YaHei UI', sans-serif";
          ctx.fillStyle = "#ffe49c";
          ctx.shadowColor = "rgba(124, 242, 255, 0.75)";
          ctx.shadowBlur = 8;
          ctx.fillText(zp.glyph, 0, 0);
          ctx.restore();
        }
        ctx.restore();
      }
    }
  }

  // ===========================================================================
  // Unified Dual-Form AvatarAdapter & Stage 1B Interactive Wiring
  // ===========================================================================
  window.addEventListener("sophie:full-ready", async (ev) => {
    const { engine: fullEngine, showBubble, syncModeChips, syncExpChips, syncBubblePosition } = ev.detail;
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

    const chibi = new SophieChibiEngine(chibiCanvas);
    await chibi.loadManifest("assets/skins/sophie_a17_chibi/manifest.json?v=9");

    const chibiPoseLabels = {
      idle: "Q版 · 待机果冻态",
      drag: "Q版 · 拎起扑腾态",
      side_peek: "Q版 · 考拉扒边探头",
      perch: "Q版 · 坐窗口顶边晃腿",
      sleep: "Q版 · 抱配方书打盹",
    };

    let currentForm = "full"; // "full" | "chibi"
    let morphAnim = null; // { from, to, t, dur, swapped }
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
      if (sandboxWindowCard) sandboxWindowCard.hidden = !isChibi;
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

    const updateFloatingOverlays = () => {
      const anch = getActiveAnchorCss();
      if (currentForm === "chibi") {
        const speechBubble = document.getElementById("speechBubble");
        if (speechBubble) {
          const bx = clamp(anch.headX + 52, 16, Math.max(24, window.innerWidth - 360));
          const by = clamp(anch.headY - 28, 52, Math.max(60, window.innerHeight - 150));
          speechBubble.style.left = `${Math.round(bx)}px`;
          speechBubble.style.top = `${Math.round(by)}px`;
        }
      } else {
        syncBubblePosition();
      }

      if (hoverPillBar) {
        let px = anch.footX;
        let py = Math.min(window.innerHeight - 54, anch.footY - (currentForm === "full" ? 28 : -10));
        if (currentForm === "chibi" && chibi.pose === "side_peek") {
          px = chibi.sideEdge === "left" ? 185 : window.innerWidth - 185;
          py = clamp(chibi.posY + 75, 90, window.innerHeight - 58);
        }
        px = clamp(px, 190, Math.max(195, window.innerWidth - 190));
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

    const setForm = (targetForm) => {
      if (targetForm !== "full" && targetForm !== "chibi") return false;
      const desired = targetForm;
      if (!morphAnim && currentForm === desired) return true;
      if (morphAnim && morphAnim.to === desired) return true;

      fullEngine._ensureAudioCtx();
      morphCount++;

      // Align Chibi spawn center neatly with Full-Body center when transforming Full -> Chibi
      if (desired === "chibi" && chibi.pose !== "side_peek" && chibi.pose !== "perch") {
        const dpr = fullEngine.canvas.width / Math.max(1, fullEngine.canvas.clientWidth);
        const [fx] = fullEngine.worldToScreen(864, 1350);
        chibi.posX = clamp(Math.round(fx / dpr), 130, window.innerWidth - 130);
        chibi.posY = clamp(Math.round(window.innerHeight * 0.76), 230, window.innerHeight - 68);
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

    // Per-frame co-scheduler hooked directly into fullEngine's single RAF loop (zero duplicate RAF timers!)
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
      if (currentForm === "chibi" || (hoverPillBar && hoverPillBar.classList.contains("is-visible"))) {
        updateFloatingOverlays();
      }
    };

    // =========================================================================
    // Chibi Dragging, Snap Candidate Detection & 6-Zone Touch Interactions
    // =========================================================================
    let pointerDownInfo = null;

    const evaluateSnapCandidate = (clientX, clientY) => {
      // 1. Left / Right viewport screen-edge koala snap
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

      // 2. In-page Window Top-Edge Perch targets (sandboxWindowCard + controlPanel)
      const ledgeTargets = [
        { el: sandboxWindowCard, name: "窗口顶框" },
        { el: document.getElementById("controlPanel"), name: "手账面板顶框" },
      ];
      for (const item of ledgeTargets) {
        if (!item.el || item.el.hidden || item.el.classList.contains("is-collapsed")) continue;
        const r = item.el.getBoundingClientRect();
        if (r.width < 80) continue;
        // Chibi's seat plane sits ~85px below collar grab point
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
      // Hover pill detection for both Full-Body & Chibi
      if (!chibi.isDragging) {
        const hit =
          currentForm === "chibi" ? chibi.hitTest(e.clientX, e.clientY) : fullEngine.hitTest(e.clientX, e.clientY);
        if (hit.hit) revealHoverPill();
      }

      if (currentForm !== "chibi") return;

      // Side-peek proximity detection (mouse within 235px pops Chibi out to wave!)
      if (chibi.pose === "side_peek" && !chibi.isDragging) {
        const edgeX = chibi.sideEdge === "left" ? 0 : window.innerWidth;
        const dist = Math.hypot(e.clientX - edgeX, e.clientY - chibi.posY);
        chibi.sideHoverNear = dist < 235;
      }

      // Soft gaze / head-turn tracking in Chibi
      const [hx, hy] = chibi.chibiLocalToScreen(511, 340);
      chibi.gazeX = clamp((e.clientX - hx) / (window.innerWidth * 0.35), -1, 1);
      chibi.gazeY = clamp((e.clientY - hy) / (window.innerHeight * 0.35), -1, 1);

      if (pointerDownInfo && e.pointerId === pointerDownInfo.pointerId) {
        const dist = Math.hypot(e.clientX - pointerDownInfo.startX, e.clientY - pointerDownInfo.startY);
        if (!pointerDownInfo.moved && dist >= 7) {
          pointerDownInfo.moved = true;
          chibi.isDragging = true;
          if (chibi.pose === "side_peek") {
            // Elastic snap-off pop when pulled off screen bezel!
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

    const finishChibiPointer = (e) => {
      if (!pointerDownInfo || e.pointerId !== pointerDownInfo.pointerId) return;
      const info = pointerDownInfo;
      pointerDownInfo = null;

      if (chibi.isDragging) {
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
          // Drop landing onto floor plane beneath collar grab point with bouncy pudding squish!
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

      // Tap / Click on one of Chibi's 6 Interactive Touch Hit-Zones!
      if (chibi.pose === "sleep") {
        chibi.setPose("idle", { keepPos: true });
        chibi.setExpression("soft");
        showBubble("唔嗯……揉揉眼睛醒来啦，刚刚抱着普拉芙妲做梦呢～", 2800);
        return;
      }

      const z = info.zone;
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
      } else if (z === "boots") {
        chibi.setExpression("happy");
        chibi.triggerJellyHop(1.05);
        showBubble("咻——果冻蹦跳！Q版也能弹得高高的哦！", 2500);
      } else {
        chibi.setExpression("proud");
        chibi.triggerJellyHop(0.82);
        showBubble("噗哈哈！戳小肚子好痒呀～", 2500);
      }
      syncExpChips(chibi.currentExpression);
    };

    chibiCanvas.addEventListener("pointerup", finishChibiPointer);
    chibiCanvas.addEventListener("pointercancel", finishChibiPointer);
    chibiCanvas.addEventListener(
      "wheel",
      (e) => {
        if (currentForm !== "chibi") return;
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.07 : 0.935;
        chibi.userScaleMul = clamp(chibi.userScaleMul * factor, 0.55, 1.85);
        updateFloatingOverlays();
      },
      { passive: false }
    );

    window.addEventListener("resize", () => {
      chibi.resize();
      updateFloatingOverlays();
    });

    // =========================================================================
    // UI Controls Wiring: Dual-Form Switcher, Chibi Pose Chips & Hover Pill Bar
    // =========================================================================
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
          chibi.sideHoverNear = true;
          chibi.setPose("side_peek", { edge: btn.dataset.edge || "left" });
          showBubble("扒到屏幕边边啦！把鼠标移远一点看我缩回去偷看～", 2900);
        } else if (p === "perch") {
          chibi.setPose("perch", { targetEl: sandboxWindowCard });
          showBubble("坐到模拟窗口顶框上晃小短腿咯！你也可以直接用鼠标拽我过去吸附～", 3000);
        } else if (p === "sleep") {
          chibi.setPose("sleep");
          showBubble("呼……抱着普拉芙妲小睡一会儿……Zzz", 2800);
        } else if (p === "drag") {
          chibi.setPose("drag");
          chibi.squashSpring.impulse(2.4);
          showBubble("悬空手脚扑腾预览！平时直接用鼠标左键按住拎我就可以拖着走哦～", 3000);
        } else {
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

    // Also mirror expression clicks from right-hand console onto Chibi!
    document.getElementById("expressionGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-exp]");
      if (!btn) return;
      chibi.setExpression(btn.dataset.exp);
    });

    // Hover Pill Quick-Toolbar Buttons
    const pillCyclePose = document.getElementById("pillCyclePose");
    if (pillCyclePose) {
      pillCyclePose.addEventListener("click", () => {
        if (currentForm === "full") {
          const modes = ["idle", "akimbo", "behind", "flask", "staff", "book"];
          const next = modes[(modes.indexOf(fullEngine.actionMode) + 1) % modes.length];
          fullEngine.setActionMode(next);
          syncModeChips(next);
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

    // =========================================================================
    // Unified AvatarAdapter Public Object (window.sophieAvatar)
    // =========================================================================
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
  });
})();
