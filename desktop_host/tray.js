"use strict";

const { Menu, Tray, nativeImage } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

function createSophieTrayIcon() {
  const iconPath = path.resolve(__dirname, "tray_icon.png");
  if (fs.existsSync(iconPath)) {
    const img = nativeImage.createFromPath(iconPath);
    if (!img.isEmpty()) {
      return img.resize({ width: 16, height: 16 });
    }
  }
  const size = 16;
  const buf = Buffer.alloc(size * size * 4);
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const dx = x - 7.5;
      const dy = y - 7.5;
      const dist = Math.hypot(dx, dy);
      const off = (y * size + x) * 4;
      if (dist <= 6.6) {
        const inner = dist <= 4.2;
        buf[off] = inner ? 102 : 118;
        buf[off + 1] = inner ? 72 : 196;
        buf[off + 2] = inner ? 174 : 238;
        buf[off + 3] = 255;
      }
    }
  }
  return nativeImage.createFromBuffer(buf, { width: size, height: size });
}

class SophieTrayManager {
  constructor(initialState, callbacks) {
    this.callbacks = callbacks;
    this.tray = new Tray(createSophieTrayIcon());
    this.tray.setToolTip("苏菲 · 炼金工房桌面陪伴 (Stage 2)");
    this.tray.on("double-click", () => {
      if (this.callbacks.onSummonCenter) this.callbacks.onSummonCenter();
    });
    this.rebuildMenu(initialState);
  }

  rebuildMenu(state) {
    if (!this.tray || this.tray.isDestroyed()) return;
    const isChibi = state.form === "chibi";
    const dockDesc =
      state.hibernated
        ? "已隐藏休眠 (0% GPU)"
        : isChibi
        ? state.dockMode === "side_peek"
          ? `Q版 · 扒在屏幕${state.sideEdge === "left" ? "左" : "右"}缘`
          : state.dockMode === "perch"
          ? `Q版 · 栖息于窗口顶框`
          : "Q版 · 桌面自由待机"
        : state.autoRoam
        ? "全身 2.5D · 自主闪现巡游中"
        : "全身 2.5D · 桌面陪伴中";

    this.tray.setToolTip(`苏菲 · 桌面陪伴 (${dockDesc})`);

    const template = [
      {
        label: `苏菲 · ${dockDesc}`,
        enabled: false,
      },
      {
        label: "💬 呼出苏菲聊天框",
        click: () => this.callbacks.onOpenPanel && this.callbacks.onOpenPanel("chat"),
      },
      {
        label: "📖 打开《苏菲观测手账》",
        click: () => this.callbacks.onOpenPanel && this.callbacks.onOpenPanel("handbook"),
      },
      {
        label: "👗 时代人设与服装衣柜切换",
        click: () => this.callbacks.onOpenPanel && this.callbacks.onOpenPanel("wardrobe"),
      },
      {
        label: "⚙️ 共鸣设置中心（模型 / 语音 / 好感 / 快捷键）",
        click: () => this.callbacks.onOpenPanel && this.callbacks.onOpenPanel("settings"),
      },
      {
        label: "✨ 重新打开 3 步炼金共鸣向导",
        click: () => this.callbacks.onOpenPanel && this.callbacks.onOpenPanel("wizard"),
      },
      { type: "separator" },
      {
        label: "✦ 唤回屏幕中央（防丢兜底）",
        click: () => this.callbacks.onSummonCenter(),
      },
      {
        label: "✦ 等比全身 2.5D 形态",
        type: "radio",
        checked: !isChibi,
        click: () => this.callbacks.onSetForm("full"),
      },
      {
        label: "✦ 二头身 Q 版果冻形态",
        type: "radio",
        checked: isChibi,
        click: () => this.callbacks.onSetForm("chibi"),
      },
      {
        label: "全身桌面自主闪现巡游",
        type: "checkbox",
        checked: Boolean(state.autoRoam),
        click: () => this.callbacks.onToggleAutoRoam(),
      },
      {
        label: "立即触发一次炼金闪现换位",
        enabled: !isChibi && !state.hibernated,
        click: () => this.callbacks.onTriggerTeleport(),
      },
      {
        label: "Q 版快捷边缘栖息",
        submenu: [
          {
            label: "扒在屏幕左侧边缘探头",
            click: () => this.callbacks.onQuickDock("side_left"),
          },
          {
            label: "扒在屏幕右侧边缘探头",
            click: () => this.callbacks.onQuickDock("side_right"),
          },
          {
            label: "坐到最前可见窗口顶框",
            click: () => this.callbacks.onQuickDock("perch_top_window"),
          },
          {
            label: "回到自由待机站姿",
            click: () => this.callbacks.onQuickDock("free"),
          },
        ],
      },
      {
        label: "🌙 抱配方书安静打盹",
        click: () => this.callbacks.onSleepPose(),
      },
      { type: "separator" },
      {
        label: "🔇 紧急静音 / 切断当前说话",
        click: () => this.callbacks.onEmergencyMute && this.callbacks.onEmergencyMute(),
      },
      {
        label: "锁定全穿透（游戏/绘画防误触）",
        type: "checkbox",
        checked: Boolean(state.lockedClickThrough),
        click: () => this.callbacks.onToggleLockClickThrough(),
      },
      {
        label: `角色缩放 (${Math.round((state.scale || 1) * 100)}%)`,
        submenu: [
          {
            label: "80% · 小巧精致",
            type: "radio",
            checked: Math.abs((state.scale || 1) - 0.8) < 0.04,
            click: () => this.callbacks.onSetScale(0.8),
          },
          {
            label: "100% · 标准大小（默认）",
            type: "radio",
            checked: Math.abs((state.scale || 1) - 1.0) < 0.04,
            click: () => this.callbacks.onSetScale(1.0),
          },
          {
            label: "120% · 清晰偏大",
            type: "radio",
            checked: Math.abs((state.scale || 1) - 1.2) < 0.04,
            click: () => this.callbacks.onSetScale(1.2),
          },
          {
            label: "135% · 近景陪伴",
            type: "radio",
            checked: Math.abs((state.scale || 1) - 1.35) < 0.04,
            click: () => this.callbacks.onSetScale(1.35),
          },
        ],
      },
      {
        label: "帧率与省电调度",
        submenu: [
          {
            label: "动静双频 120Hz / 30Hz（推荐省电）",
            type: "radio",
            checked: state.fpsMode === "adaptive",
            click: () => this.callbacks.onSetFpsMode("adaptive"),
          },
          {
            label: "常驻高刷 (120Hz+)",
            type: "radio",
            checked: state.fpsMode === "high",
            click: () => this.callbacks.onSetFpsMode("high"),
          },
          {
            label: "常驻低功耗省电 (30Hz)",
            type: "radio",
            checked: state.fpsMode === "low",
            click: () => this.callbacks.onSetFpsMode("low"),
          },
        ],
      },
      {
        label: "展开动作/12表情调试抽屉",
        type: "checkbox",
        checked: Boolean(state.drawerOpen),
        click: () => this.callbacks.onToggleDrawer(),
      },
      {
        label: "开机自动唤醒苏菲",
        type: "checkbox",
        checked: Boolean(state.autoLaunch),
        click: () => this.callbacks.onToggleAutoLaunch && this.callbacks.onToggleAutoLaunch(),
      },
      { type: "separator" },
      {
        label: state.hibernated ? "☀ 唤醒显示苏菲" : "暂时隐藏到托盘（0% GPU 休眠）",
        click: () => this.callbacks.onToggleHibernate(),
      },
      {
        label: "退出苏菲桌面陪伴",
        click: () => this.callbacks.onQuit(),
      },
    ];

    this.tray.setContextMenu(Menu.buildFromTemplate(template));
  }

  destroy() {
    if (this.tray && !this.tray.isDestroyed()) {
      this.tray.destroy();
    }
  }
}

module.exports = { SophieTrayManager };
