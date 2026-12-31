# 苏菲（Sophie Neuenmuller）桌面 AI 伴侣 · 立绘动态化试水与项目交接

> 本文件用于新开对话窗口直接接手工作区 `E:\Sophie Neuenmuller`，包含当前目标、已收集素材清单、外部工程参考与下一步执行路线。

---

## 1. 核心目标

打造一套 **Windows 桌面 AI 伴侣**（核心目标角色为《炼金工房》系列的**苏菲·诺伊恩缪勒**，架构层面兼容双角色热插拔，后续也可复用莱莎或官方资产）：

- **当前阶段目标（先验证视觉皮囊）**：
  - 由于官方 `SophieChat:AI` 尚未正式上线（暂无官方 Spine 4.2 骨骼），且全网暂无现成公开的高质量苏菲 Live2D，**本阶段先拿本目录已备好的官方 2D 高清立绘试水**：
  - 跑通 **「AI 自动拆层（含遮挡补全）→ 本地像素对齐去白边 → 纯 WebGL2 2.5D 类 Live2D 实时预览原型」**。
  - **零软件授权费**：不依赖付费 Live2D Cubism Pro 或 Spine 编辑器，直接产出可在浏览器 / Electron 透明穿透窗中运行的轻量 2.5D 动态模型。
- **中长期目标（接回现有成熟底座）**：
  - 表现层通过统一 `AvatarAdapter` 接口（`setExpression` / `playMotion` / `setMouthOpen` / `setGaze` / `hitTest`）解耦。
  - 等 2.5D 动态预览质感达标后，直接接入已沉淀的 **Electron + Python 桌面 AI 伴侣通用架构**；未来官方 `SophieChat:AI` 上线后，只需把苏菲的渲染器配置热切换为 Spine 4.2，人设与长期记忆无缝保留。

---

## 2. 本目录已有素材清单

### 2.1 官方 2D 立绘（`2d_portraits/`，共 8 张）
均来自 `atelier.wiki.gg` 原分辨率存档：

| 文件名 | 分辨率与格式 | 说明 | 推荐用途 |
| :--- | :--- | :--- | :--- |
| `Sophie_A17.png` | 2479×4500 透明 PNG | 《苏菲1》经典蓝外套全身立绘 | **首选拆层试水图** |
| `Sophie_A17_SQ.png` | 1424×1424 透明 PNG | 《苏菲1》经典蓝外套半身正脸 | **快速半身原型首选** |
| `SophieChat_Sophie_sprite_cut.png` | 1768×1800 透明 PNG | 《苏菲2 / SophieChat》闭眼微笑半身 | 闭眼/微笑表情参考 |
| `Sophie_2_Concept_Art.jpg` | 4071×1920 JPG | 《苏菲2》官方设定稿（含 12 种表情） | 表情差分与五官绘制参考 |
| `Sophie_A17_2.png` | 2428×2990 透明 PNG | 《苏菲1》第二套服装持杖全身 | 备用服装立绘 |
| `SophieA23.webp` | 879×933 透明 WebP | 《苏菲2》持杖全身立绘 | 备用立绘 |
| `Sophie_A19.png` | 1621×2108 透明 PNG | 《莉迪与苏瑞》白外套全身立绘 | 备用服装立绘 |
| `Sophie_A25.png` | 960×1280 PNG | 《蕾斯莱莉娅娜》眨眼立绘 | 眨眼/wink 参考 |

### 2.2 公开 3D 模型预览图（`3d_previews/`，共 5 张，备选路线）
若后续想对比 3D（Three.js + `@pixiv/three-vrm` / GLB）路线，其中 04、05 可直接免费下载：

- `01_VRoidHub_Sophie_Classic_by_Rein.png` — VRoid Hub（仅预览，不可下载）
- `02_VRoidHub_Sophie_by_Kinako.png` — VRoid Hub（仅平台内使用，不可下载）
- `03_Sketchfab_Sophie_AtelierSophie_by_tarako_ko.png` — Sketchfab（仅预览，不可下载）
- `04_Sketchfab_Sophie_PureAngel_Resleriana_Downloadable.png` — **Sketchfab 可免费下载**（需登录，纯白天使装）：https://sketchfab.com/3d-models/sophie-pure-angel-atelier-resleriana-9f0501f4b8954266b6248a01d5fd73e7
- `05_Sketchfab_Sophie_MightyBoss_Resleriana_Downloadable.png` — **Sketchfab 可免费下载**（需登录，战斗装）：https://sketchfab.com/3d-models/sophie-mighty-boss-atelier-resleriana-6839e86deab344c992f09eece027a51c

---

## 3. 核心工程底座与外部参考

1. **本机自有通用桌面伴侣架构手册（后续接入主工程必读）**：
   - `c:\Users\ADMIN\Documents\deepseek-harness\default-workspace\04-开发与小工具\Live2D桌面AI伴侣通用工程架构与踩坑速查手册.md`
   - 已包含：Electron 无焦点透明穿透窗、Win32 硬件鼠标桥、5 槽位多模型路由、双轨流式 TTS 与口型同步、Chromium AEC3 全双工打断、纯内存差分看屏、四层 SQLite+向量记忆、本地网关三层安全加固与 NSIS 打包配方。
2. **《炼金工房》社区本地重做参考仓库**：
   - `https://github.com/zeroa234/ryza-ai-revive`（轻量 Web/Electron/Android 三端架构，值得借鉴：Spine 4.2 WebGL 接入、免 Function Calling 的 `<state>` 数值结算协议、Fish Audio 新旧接口兼容与分模式 ASMR 降速柔化）
   - `https://github.com/onion-aqua/AgentAtelierR`（Flutter 全家桶，值得借鉴：莱莎/苏菲多角色隔离设计、动作轨道互斥演出队列、本地响度均衡/立体声、冷启动互动与虚拟手机/NPC 私信）

---

## 4. 新对话窗口建议执行步骤（Next Steps）

1. **选定试水原图**：从 `2d_portraits/Sophie_A17_SQ.png`（半身更快出效果）或 `2d_portraits/Sophie_A17.png`（全身）中选 1 张作为首版测试图。
2. **规划图层与 AI 拆层**：
   - 定义最小可用图层集：后发、身体/衣领、头部底图、左右眼白/瞳孔/眼睑、嘴巴（闭/微张/张开）、前刘海、头饰/丝带。
   - 调用图像编辑/拆层能力产出独立图层，并用 Python（`Pillow`）做尺寸对齐、去白边与透明通道检查。
3. **搭建 WebGL2 2.5D 预览器（单页可运行）**：
   - 实现基础动效：呼吸、自动眨眼、鼠标视线追踪、2.5D 头部/身体轻度视差、刘海/丝带弹簧物理、测试音频/滑块驱动口型开合、表情切换。
4. **验收与后续**：
   - 肉眼确认动态自然度（发丝/边缘是否穿帮）；如需微调，用 Krita/PS 手修边缘。
   - 效果满意后，按《通用工程架构与踩坑速查手册》封装为 `AvatarAdapter` 并接入 Electron 透明穿透窗、LLM、TTS 与长期记忆。
