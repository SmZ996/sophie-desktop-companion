# 苏菲（Sophie Neuenmuller）桌面陪伴企划 · 进度与交接记录（NEXT.md）

> **唯一续接权威**：任何新开会话或阶段切换均以本文件为当前进度指针。

## 1. 当前完成状态与公开仓库里程碑存档

- **当前运行基线与一键启动入口（前端缓存号 `?v=26` 全链路同步，GitHub 公开仓库 `SmZ996/sophie-desktop-companion`）**：
  - **桌面悬浮陪伴 + 共鸣大脑模式**：双击根目录 [`启动苏菲桌面陪伴.bat`](启动苏菲桌面陪伴.bat)（自动清除 `ELECTRON_RUN_AS_NODE`，注入单次会话 `SOPHIE_SESSION_TOKEN` 鉴权，无感拉起本地 `127.0.0.1:18790` `companion_core` 后端与无焦点透明穿透悬浮窗，后台日志自动轮转落盘至 `data/logs/companion_core.log`）；或直接使用桌面快捷方式 `苏菲桌面陪伴.lnk`。
  - **网页调试沙盒模式**：双击根目录 [`启动2.5D预览.bat`](启动2.5D预览.bat)（即使不跑后端也能完整试玩双皮肤 WebGL2 渲染、5 套 `.motion.json` 轨道演出、44 条内置离线日文真语音与实时三段口型同步）。
  - **Python 依赖安装与隔离规范**：根目录已提供 [`requirements.txt`](requirements.txt)（`aiohttp` / `tomli`）；本地私有密钥 `config/settings.toml`、运行库 `data/` 与内部设计/经验手稿 `local_notes/` 均受 `.gitignore` 严格隔离，绝不随公开仓库上传。

- **Stage 0（半身 2.5D 原型 v3 + KYS 活人眼微演出 + 6 步拆层 SOP）**：`已完成（driver-accepted）`
- **Stage 1A / 1A.1 / 1A.2（`A17` 等比全身终修标杆版 + 刚体魔杖 + 12 表情体系 + 模块化动作插件机制）**：`已完成（driver-accepted，tag: stage1a.2-driver-accepted）`
- **Stage 1B（`A17` 同款二头身 Q 版多姿态资产 + WebGL2 连续网格果冻弹簧物理 + 本体↔Q版变身沙盒）**：`已完成（driver-accepted，tag: stage1b-dual-form-chibi）`
- **Stage 1C / 1C.1（Windows 无焦点透明穿透悬浮宿主 + 全桌面炼金闪现巡游 + 真实窗口顶边自动吸附 + 浅色壁纸镂空精修 · First Playable 首版闭环）**：`已完成（driver-accepted，tag: stage1c.1-driver-accepted）`

- **Stage 2（异世界陪伴大脑 · 5 槽位多模型路由 + 认知锁&好感度双轴 + 双语流式/44条离线真语音 + 游戏陪玩&裁切看屏 + `bge-m3` 混合语义记忆 + 五孔插件/MCP 排插）**：`已完成（driver-accepted，tag: stage2-driver-accepted）`
  1. **多模型 5 槽位协同大脑**：支持「单主模型包揽」与 5 职能槽位（`fast_gate` / `visual_mind` / `persona_replyer` / `tool_planner` / `memory_archivist`）独立配置四元组、单槽测通与故障回退，接口返回密钥 100% 脱敏掩码。
  2. **44 条初代苏菲真实日文离线语音包 & 三通道双语流式 TTS**：绑定 Fish Audio 苏菲声线（`4b0ce1a9f71f4551a8923b69a112705a`，`s2.1-pro-free`），兼容本地 `GPT-SoVITS` 与 `bubble_only`；预烘焙 44 条离线日文 MP3（覆盖全身与 Q 版头顶、脸颊、胸部 `chest`、大腿 `thighs`、裙腰 `skirt`、足部 `feet` 低/中/高三档好感差分及日常关怀），配合跨分片零漏标签流式分句器驱动实时三段口型，并支持重点部位直连主模型实时触摸回复（`llm_touch_enabled`）。
  3. **四阶段世界认知锁 × 六级好感度双轴约束**：按应用真实启动次数与陪伴时长推进 `Stage 0~3` 认知阶段与里程碑「✦ 炼金配方灵光一闪」；移植 MaiBot 六级工房风关系阶梯 `[-20, 100]`（含初代 `1.2x` / 大老师期 `0.9x` 倍率、高位与连负双重 `×0.5` 阻尼、支持 `open_romance` 恋爱向关系上限与面板 `Locked` 锁定）。
  4. **零代码时代/衣柜包、五孔插件排插与混合记忆**：落地 `eras/a17_novice/` 与 `eras/a19_teacher/` 双时代包、`PluginContext v1` 五孔接口与外部 `MCP` 透传桥；支持本机 Ollama `bge-m3` 混合向量召回（游戏陪玩自动切 `num_gpu=0` 零显存争抢，离线 `0ms` 熔断回退 SQLite FTS5）。
  5. **桌面防呆 UI 与游戏陪玩模式（`companion_game`）**：气泡头顶向上生长不遮脸、草稿断线不丢、设置折叠卡与未保存 `Esc` 拦截、剪贴板粘贴/裁切看屏（纯内存不落盘）、全屏游戏自动角落避让与单句整句合并防连读；实战避坑铁律已归档于本地 `local_notes/2.5D立绘动态化实验总结与避坑手册.md`。

- **Stage 3.0（`A17` 双皮肤 WebGL2 零闪烁热切换架构 + 官方动画/Live2D 幼态精修皮肤 `sophie_a17_noco` `v1.5-C`）**：`已完成（driver-accepted，commit: e0ae35d，tag: stage3.0-driver-accepted）`
  - 默认清爽动画风 `skins/sophie_a17/` 与官方动画/Live2D 幼态精修版 `skins/sophie_a17_noco/`（58 层，融合双细发环、短下庭小尖下巴与高拱圆弧上睫毛半包酒红→琥珀渐变虹膜）双皮肤并存；
  - `sophie25d.js` / `sophie_chibi.js` 动态读取当前皮肤 `manifest.json` 五官锚点，后台预加载就绪后单帧原子切换并完整释放旧 WebGL2 纹理/VAO/VBO 显存。

- **Stage 4（陪伴深度进化九项核心落地 · 前后端全双工语音对讲 + 声明式动作轨道/昼夜着色器 + 记忆/光谱/工坊来信总装）**：`已完成前后端总装与公开仓库整理（commits: 6e5de1b, b2cf121, 1415b3a）`
  - **已落地并合入主干的九大能力（对应 Stage 4 企划 `00~05、07~09`）**：
    1. **`00 + 07 + 08` 声明式 `.motion.json` 轨道底座、自主待机小剧场与昼夜护眼着色器**：60Hz 骨骼/5维表情校验器（`tools/motion_builder.py`）与 5 套内置 `.motion.json` 待机微剧场（翻书灵光一闪/深夜打盹/凑近扩瞳盯看/晃鼠标惊吓/哼歌摇摆）+ `fxCanvas` 情绪符号；全身与 Q 版片元着色器实装预乘 Alpha 安全钳位的 24 小时昼夜环境光护眼着色与夜间烧瓶/法杖呼吸微光（零透明窗白边）。
    2. **`01 + 02` 双轨防超游认知锁、异界通用见闻卡（`Concept Cards`）与跨天挂念钩子（`Open Threads`）**：堵死 `Stage 0` 进程名/标题泄漏超游，支持剥离专有名词的通用见闻迁移与跨天未完事件主动追问。
    3. **`03 + 04 + 09` 场景默契作息光谱、双时代工坊平行时间线来信（20 条）与 24 节气/生日/免 Key 天气插件**：基于键鼠占空比与历史互动反馈（EWMA）自适应调节搭话冷却；手账顶置伙伴火漆来信、未完挂念与见闻卡三合一面板；常态晴朗普通日 `0 Token` 开销。
    4. **`05` 三通道实时语音输入耳朵（STT）与全局无焦点 PTT 对讲桥**：纯 `aiohttp` 架构接入百炼 / Soniox / 本地 `SenseVoice`，前端 `AudioWorklet` AEC3 16kHz 抗混叠降采样、WebAudio 平滑降音/秒打断与双语 `SemanticEchoGuard` 防回声；Win32 125Hz 无焦点 `Mouse4/Mouse5/组合键` 按住对讲及设置页临时授焦热键录制（修复 `Alt+V` 录制）。

- **Stage 4.1（全栈安全加固、记忆与搭话状态机闭环及桌面多屏体验精修 · `?v=26`）**：`已完成编码与全量自动化/真机宿主冒烟验证`
  1. **本机会话鉴权与网关三层安全防线（`companion_core/server.py` + `desktop_host/main.js` + `web_25d/companion_ui.js`）**：
     - 启动自动签发随机 `SOPHIE_SESSION_TOKEN`（全量 `/api/*`、`/ws`、`/ws/audio` 强制校验 `X-Sophie-Token` 或 `?token=`，`/health` 保持无敏探活）；
     - 基于 `urlparse().hostname` 严格校验回环主机名（拦截 `http://localhost.evil` 前缀绕过，无有效 Token 拒绝 `Origin: null`），`POST /api/*` 强制 `Content-Type: application/json`（防跨站表单盲发），且 HTTP `/api/settings` 严禁注入或篡改 `stdio` MCP 本地可执行命令/参数/环境变量（防本地提权 RCE）。
  2. **熟练度防刷、持久化记忆归档队列与挂念/来信状态机防吞闭环（`storage.py` + `cognition_v2.py` + `timeline_engine.py` + `orchestrator.py`）**：
     - `app_cognition` 新增 `last_seen_pid` 迁移，同进程窗口切换不再虚增 `launch_count`；`Stage 1` 解锁须同时满足 `launch_count >= 3` 与 `accompanied_minutes >= 5`，配方发想须同时达标陪伴分钟数；
     - 新增 `pending_chat_turns` SQLite 持久化队列 + 闲置定时触发归档 + 启动自动补刷未归档对话，彻底消除未满阈值关闭应用导致的记忆丢失；
     - `Open Threads` 关键词匹配剥离时间词/日常寒暄停用词与单字噪声（防“今天好累/想吃饭”误结案）；挂念钩子、伙伴来信、久坐与深夜提醒统一改为「先只读 `peek`、确认非 `[SILENT]` 真正开口后再 `commit` 消费」；主动搭话台词同步写入 `_short_history` 保障玩家接话上下文连贯。
  3. **点击自身防失忆、全屏影音防误判、气泡 `0ms` 预览与多屏/托盘/隐私打磨（`orchestrator.py` + `plugin_host.py` + `plugins/web_search/` + `desktop_host/*` + `web_25d/*`）**：
     - `win32_helper.py` 标记苏菲自身窗口 `is_self` 与瞬态空句柄，点击苏菲输入消息或点「👀 看屏」时保留最近 5 分钟真实外部活动窗口（配合顶层可见非自身窗口兜底）；
     - 浏览器与影音播放器全屏观看自动排除出游戏陪玩弹窗，退出全屏自动从 `hibernated` 恢复 `idle`，陪玩确认卡新增「仅角落陪伴（不截图发给视觉模型）」显式开关；
     - 在线 TTS 合成前先行下发 `assistant.bubble_preview` 实现文字气泡 `0ms` 即刻上屏且语音到达零重复入队；隐藏至托盘时同步 `desktop.visibility` 暂停后台搭话、遥测与免提听写；
     - 修复多显示器自由拖拽被主屏工作区吸回及右侧栏展开左移后关闭未复位问题；未知应用联网暗查彻底剥离 `window_title`（仅查进程名 + 30 分钟重试冷却），看屏截图与遥测统一共享 15 项隐私黑名单；MCP 工具触发词支持驼峰/下划线词干与中英领域同义词扩展；宿主子进程输出流式写入 2MB 轮转日志并配限流崩溃自愈。
  4. **二次元角色互动边界声明与验证证据（`?v=26`）**：
     - 100% 保留 Galgame / Live2D 标准全身与 Q 版全热区触摸反馈（含 `chest` / `thighs` / `skirt` / `feet` 三档好感度差分与主模型实时触摸回复）及 `open_romance` 恋爱向关系上限；
     - **自动化与真机宿主证据**：Python 单测 **`83 / 83` 全绿（`2.70s`，含新增 `tests/test_audit_hardening.py`）**；前端 JS 单测 **`33 / 33` 全绿（`205ms`）** 且 `node --check` 零报错；真实 Windows Electron 35.7.5 `--smoke-test` **`SMOKE_EXIT=0`**（`data/logs/companion_core.log` 轮转落盘与本机 Ollama `bge-m3:567m` 连通核验通过）。

## 2. 当前工作区 Git 状态与下一阶段待选主线

1. **当前仓库状态**：
   - GitHub 公开仓库：`https://github.com/SmZ996/sophie-desktop-companion.git`（分支 `main`），代码基线已推进至 **`Stage 4.1（?v=26）`**；
   - 3 份内部设计与经验文档（`2.5D立绘动态化实验总结与避坑手册.md`、`Stage2_陪伴大脑与语音感知设计方案.md`、`Stage4_陪伴深度进化与桌面生命力升级企划案.md`）均安全存放于本地 `local_notes/`（受 `.gitignore` 保护）。
2. **待选主线 A（`Stage 3` · 多时代人设与多套换装立绘扩充）**：
   - 按 [`项目实施蓝图.md`](项目实施蓝图.md) 与本地 `local_notes/2.5D立绘动态化实验总结与避坑手册.md` 第 4~8 节标准化 SOP，零改核心代码逐批扩充新内容（每套均含「等比全身 + 同款 Q 版 + 时代专属小动作/道具/语音」）：
     - **批次 3.1（推荐首做）**：《苏菲的炼金工房 2》梦境成长期人设 + **`A23` 青蓝大袖外套**（手头已有最全官方正背三视图 `2d_portraits/Sophie_2_Concept_Art.jpg`）；
     - **批次 3.2**：《莉迪与苏瑞》成熟大老师期 **`A19` 白红旅行外套** 完整双形态皮肤与专属配音；
     - **批次 3.3**：初代新手期第二套换装 **`A17_2` 神奇配方红黑礼服** 及更多炼金道具（捧热茶、羽毛笔、噗尼点心）互动差分。
3. **待选主线 B（`Stage 4` · 剩余未实施体验池，已剔除 `00~05、07~09` 已完工项）**：
   - **原企划剩余 2 项独立特性**（详见本地 `local_notes/Stage4_陪伴深度进化与桌面生命力升级企划案.md`）：
     - **`06` 系统音乐节拍感知（`WASAPI Loopback`）**：只读系统混音振幅包络与鼓点脉冲（不录音、零隐私风险），听歌时驱动全身/Q 版苏菲同步点头晃腿飘音符；
     - **`10` 噗尼（`Puni`）伴宠桌面小生态**：复用 WebGL2 果冻弹簧网格衍生蹲在脚边或任务栏的 Q 弹噗尼伴宠及苏菲×噗尼双人待机小互动。
   - **可选轻量陪伴增强点子**（按需挑做）：
     - **苏菲的每日观测手记**：跨天首次唤醒时由 `Slot E` 将前一日共同经历与解锁见闻浓缩为一页带日期的工房手记卡片存入《手账》；
     - **炼金锅调合专注计时**：点选 25/45 分钟番茄钟，专注期间自动压低主动打扰并在完成时触发专属「调合大成功！」欢呼演出；
     - **带时间锚点的挂念约定**：扩展 `Open Threads` 识别具体时间词（如“今晚八点”“周五下午”），到点温柔接茬提醒。

## 3. 下一轮新对话一键续接提示词（直接复制开场即可）

```text
工作区：e:\Sophie Neuenmuller
请先依次读取以下工程权威文档接手上下文：
1. e:\Sophie Neuenmuller\NEXT.md（唯一进度续接指针，当前基线 Stage 4.1 · ?v=26）
2. e:\Sophie Neuenmuller\项目实施蓝图.md 与 e:\Sophie Neuenmuller\local_notes\Stage4_陪伴深度进化与桌面生命力升级企划案.md
3. e:\Sophie Neuenmuller\local_notes\2.5D立绘动态化实验总结与避坑手册.md（第 5~8 节立绘拆件、大脑并发与新增皮肤避坑护栏）

接手后请先检查 Git 状态并简短汇报当前基线，然后我们讨论本轮是跟进 Stage 4.1 实机试玩微调，还是开始推进 Stage 3.1（《苏菲2》A23 青蓝大袖外套）或 Stage 4 剩余子项（06 WASAPI 听歌律动 / 10 噗尼伴宠 / 每日观测手记）。
```
