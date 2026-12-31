# 苏菲（Sophie Neuenmuller）桌面陪伴企划 · 进度与交接记录（NEXT.md）

> **唯一续接权威**：任何新开会话或阶段切换均以本文件为当前进度指针。

## 1. 当前完成状态与私有仓库存档

- **Stage 0（半身 2.5D 原型 v3 + KYS 活人眼微演出 + 6 步 SOP）**：`已完成（driver-accepted）`
- **Stage 1A（`A17` 等比全身初版打样）**：`已完成并存档（tag: stage1a-v1-checkpoint）`
- **Stage 1A.1 / 1A.2（`A17` 全身终修标杆版 + 模块化动作插件机制）**：`已完成（driver-accepted，tag: stage1a.2-driver-accepted）`
- **Stage 1B（`A17` 同款二头身 Q 版多姿态资产 + WebGL2 连续网格果冻弹簧物理 + 本体↔Q版变身沙盒）**：`已完成（driver-accepted，tag: stage1b-dual-form-chibi）`
- **Stage 1C / 1C.1（Windows 无焦点透明穿透悬浮宿主 + 全桌面炼金闪现巡游 + 真实窗口顶边自动吸附 + 浅色桌面壁纸腋下/手肘镂空精修 · First Playable 首版闭环）**：`已完成（driver-accepted，tag: stage1c.1-driver-accepted）`
  - **GitHub 私有仓库**：https://github.com/SmZ996/sophie-desktop-companion （`isPrivate: true`，分支 `main`，最新验收标签 `stage1c.1-driver-accepted`）；
  - **一键启动入口**：
    - 桌面悬浮陪伴模式：双击根目录 [`启动苏菲桌面陪伴.bat`](启动苏菲桌面陪伴.bat)（已内置清除 IDE 终端 `ELECTRON_RUN_AS_NODE` 保护，加载最新 `?v=12` 净边图层）；
    - 网页调试沙盒模式：双击根目录 [`启动2.5D预览.bat`](启动2.5D预览.bat)（`?v=12` 完整保留网页端沙盒与验边对照功能）。
  - **`Stage 1C` 落地交付物（`desktop_host/` + `web_25d/` 双端打通）**：
    1. **永久无焦点透明穿透桌面悬浮窗（`desktop_host/main.js` + `preload.js` + `win32_helper.py` + `win32_bridge.js`）**：
       - `focusable: false` + `showInactive()` + `WS_POPUP` 剥离标题栏位 + `PatBlt(BLACKNESS)` 32 位零 Alpha GDI 表面清扫，彻底根除 Win11 顶部幽灵白条，启动与点击拖拽全程零抢当前打字/游戏窗口焦点；
       - 基于预计算低清 Alpha 掩码的像素级鼠标穿透（空白区 `alpha < 24` 直穿底层桌面/软件，角色区与悬停胶囊条可交互，单参数 `setIgnoreMouseEvents` 同步原生 `WS_EX_TRANSPARENT`）；
       - 全桌面鼠标光标追踪（穿透状态下苏菲眼神仍实时跟随全屏鼠标，Q 版扒边时按全屏鼠标距离 `235px` 自动探头挥手/缩回偷看）；
       - 动静双频省电调度（互动/拖拽/说话/特效期全刷新率 `120Hz+`，静置待机自动降至 `30Hz` 低功耗，托盘隐藏休眠降至 `0%` GPU）；
    2. **等比全身全桌面炼金星光闪现巡游**：
       - 开启「巡游」或点击「✦ 闪现」后，苏菲在桌面挥动刚体魔法杖、化作星光魔法阵缩隐，跨越当前显示器 `workArea` 的 5 个水平桌面区间瞬移现身并触发衣摆发丝二阶落地回弹；亦支持左键按住全身像直接拖拽换位（带动衣摆发丝惯性微摆）；
    3. **Q 版屏幕边缘考拉探头 & 任意真实 Win32 软件窗口顶框 `✦ 松手吸附`**：
       - 左键按住拎起 Q 版（扑腾态 + 果冻拉伸倾斜），拖近显示器左/右边缘 `84px` 浮现 `✦ 松手吸附屏幕左/右缘 · 考拉探头`；
       - 拖近桌面上任意可见、未被前景遮挡的软件窗口顶框（通过 `EnumWindows` Z 序遮挡剔除 + `DWMWA_EXTENDED_FRAME_BOUNDS` 剔除 Win11 7px 隐形阴影边 + `DWMWA_CLOAKED` 过滤后台挂起窗 + Per-Monitor DPI V2 转换）浮现 `✦ 松手吸附「窗口标题」`；松手后严丝合缝坐在目标窗口顶边晃小短腿，并以 `60Hz` 实时跟随目标窗口拖动/缩放；
    4. **异常自动脱附恢复、系统托盘与 `pet_state.json` 持久化（`desktop_host/tray.js`）**：
       - 被栖息窗口最小化、关闭、最大化贴顶或移出屏幕可见区时，Q 版不悬空卡死，自动触发星光闪现落回当前屏幕安全区；
       - 右下角苏菲头像系统托盘支持双击或菜单「✦ 唤回屏幕中央」、形态切换、自主巡游开关、Q 版快捷边缘/窗口栖息、抱书打盹、锁定全穿透（游戏防误触）、`80%~135%` 缩放、帧率档位、手账调试抽屉开关、隐藏休眠与退出；
       - `pet_state.json` 自动记住形态、桌面位置、边缘吸附偏好、缩放比例、巡游开关与帧率模式。
  - **自动化与真实宿主核验证据**：
    - `node --check` 全部 6 份宿主与渲染脚本零语法错误；
    - 真实外部 Win32 测试窗口端到端校验：`EnumWindows` 准确识别 DWM 真实可视边框，`MoveWindow(+90, +50)` 触发 `60Hz` `perch_rect` 零误差同步跟随，`ShowWindow(SW_MINIMIZE)` 立即触发 `perch_lost (reason: "minimized")` 自动脱附；
    - 真实 Electron 35.7.5 桌面宿主 `--smoke-test` 实机校验（`?v=12`）：`EXIT_CODE=0`，启动前后 `GetForegroundWindow()` 句柄 `100%` 不变（零抢焦点），`58` 层全身 + `16` 层 Q 版 WebGL2 全透明加载（`rgba(0,0,0,0)`），天蓝底 `#9BBAD7` 双手叉腰手肘镂空区 `L=0, R=0` 零残影、人工肩部补片外溢 `0px`，退出后后台进程零残留；九大避坑铁律与 8 项交付前必查核对表已固化入 [`2.5D立绘动态化实验总结与避坑手册.md`](2.5D立绘动态化实验总结与避坑手册.md)。

## 2. 当前所处关卡与下一步

1. **已跨过里程碑（`First Playable` 首版桌面纯视觉陪伴闭环 `driver-accepted`）**：
   - `Stage 0` → `Stage 1A / 1A.1 / 1A.2` → `Stage 1B` → `Stage 1C / 1C.1` 全部实机验收通过并打标归档（`tag: stage1c.1-driver-accepted`）。按蓝图红线在此停步待命，不擅自提前滑入后端改动。
2. **下一阶段待启动（等待驾驶员明确指令后开启 `Stage 2`）**：
   - **`Stage 2`**：接入轻量化 Python 本地陪伴大脑（独立可聚焦悬浮聊天输入框与头顶气泡、`StreamingTagStripper` 流式情绪+炼金动作标签联动、TTS 语音分句播放与 WebAudio 实时三段口型同步、SQLite 轻量长期记忆）及 `eras/（多时代人设）× skins/（双形态服装衣柜）` 热切换底座。
   - **开工前待拍板的 2 个小配置项**：① 对话大模型接口来源（复用本机/现有 OpenAI 兼容 API 配置还是先接某一家特定接口）；② 苏菲 TTS 语音路线（如参考 `Makise Kurisu` 本机现有 TTS 方案、Edge-TTS 零成本路线或 GPT-SoVITS / 商业音色）。
