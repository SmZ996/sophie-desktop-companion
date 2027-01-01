# 苏菲（Sophie Neuenmuller）桌面陪伴企划 · 进度与交接记录（NEXT.md）

> **唯一续接权威**：任何新开会话或阶段切换均以本文件为当前进度指针。

## 1. 当前完成状态与私有仓库存档

- **Stage 0（半身 2.5D 原型 v3 + KYS 活人眼微演出 + 6 步 SOP）**：`已完成（driver-accepted）`
- **Stage 1A / 1A.1 / 1A.2（`A17` 等比全身终修标杆版 + 模块化动作插件机制）**：`已完成（driver-accepted，tag: stage1a.2-driver-accepted）`
- **Stage 1B（`A17` 同款二头身 Q 版多姿态资产 + WebGL2 连续网格果冻弹簧物理 + 本体↔Q版变身沙盒）**：`已完成（driver-accepted，tag: stage1b-dual-form-chibi）`
- **Stage 1C / 1C.1（Windows 无焦点透明穿透悬浮宿主 + 全桌面炼金闪现巡游 + 真实窗口顶边自动吸附 + 浅色桌面壁纸镂空精修 · First Playable 首版闭环）**：`已完成（driver-accepted，tag: stage1c.1-driver-accepted）`
- **Stage 2（异世界陪伴大脑 · 5 槽位多模型路由 + 认知锁&好感度双轴系统 + 双语流式/44条离线真语音 + 游戏陪玩&活动窗口裁切看屏 + 全区域双击触摸&主模型触摸回复 + 本地嵌入向量混合记忆优雅降级 + 五孔插件/MCP 排插 + Claude 13 项 UI 防呆打磨）**：`已完成（driver-accepted，tag: stage2-driver-accepted）`
  - **一键启动入口（`?v=24` 全链路缓存号同步，已合入本地嵌入向量记忆接口 + 优雅降级 FTS5、全区域双击防拖拽误触、活动窗口高分裁切看屏、Fish 持久连接池及 `A17` 双皮肤 WebGL2 零闪烁热切换）**：
    - 桌面悬浮陪伴 + 共鸣大脑模式：双击根目录 [`启动苏菲桌面陪伴.bat`](启动苏菲桌面陪伴.bat)（自动清除 `ELECTRON_RUN_AS_NODE`，无感拉起本地 `127.0.0.1:18790` `companion_core` 后端与无焦点透明穿透悬浮窗）；
    - 网页调试沙盒模式：双击根目录 [`启动2.5D预览.bat`](启动2.5D预览.bat)（即使不跑后端也能完整播放 44 条内置离线日文真语音与实时三段口型同步）。
  - **`Stage 2` 六大落地交付物**：
    1. **多模型 5 槽位协同大脑 & 独立接口/密钥隔离（`config/settings.example.toml` + `companion_core/config.py` + `companion_core/llm_router.py`）**：
       - 支持「单主模型一键包揽」与「5 职能槽位（`fast_gate` 极速打分浓缩 / `visual_mind` 视觉看图 / `persona_replyer` 苏菲灵魂对白 / `tool_planner` 工具与 MCP 编排 / `memory_archivist` 手账记忆归档）各自独立配置 `协议类型 + Base URL + 专属 API Key + 模型名 + 单槽一键测通` + 故障自动回退主模型」；
       - 本地密钥安全存放于受 `.gitignore` 保护的 `config/settings.toml`（`/health` 与 `/api/bootstrap` 对主模型与 5 个子槽位均 100% 脱敏掩码，零明文泄漏）。
    2. **44 条初代苏菲真实日文离线语音包预烘焙 & 三通道双语流式 TTS（`tools/bake_builtin_voices.py` + `companion_core/tag_parser.py` + `companion_core/tts.py`）**：
       - 绑定已确认的 Fish Audio 苏菲专属日文声线 `reference_id = "4b0ce1a9f71f4551a8923b69a112705a"`（显式传 `model = "s2.1-pro-free"` 防 402，支持独立 `proxy_url`），保留本地 `GPT-SoVITS`（`127.0.0.1:9880` 强制绕过代理）与 `bubble_only` 降级；
       - 实盘预烘焙 44 条高频日文真语音 MP3 落盘至 `web_25d/assets/voices/a17_novice/`（完整覆盖全身与 Q 版头顶、脸颊、胸部 `chest`、大腿 `thighs`、足部 `feet`、裙腰的低/中/高三档好感度语音差分、乱晃抗议、双形态变身、Q 版拎起/坐窗口/扒边/打盹、久坐提醒、暂离归来、深夜催睡、配方发想与未配 Key 温柔提醒）；
       - 实装跨任意 SSE 分片零漏标签的 `[exp][posture][motion][ja]` 流式分句器、括号动作词剥离与日文假名硬门禁，驱动全身 2.5D 与 Q 版实时 WebAudio 三段口型同步。
    3. **「四阶段世界认知锁 + 陌生程序暗查异世界滤镜 + 观测手账/配方发想」×「借鉴 MaiBot `feyumy` 的六级好感度」双轴约束（`companion_core/storage.py` + `plugins/affection_system/` + `plugins/web_search/`）**：
       - `win32_helper.py` 每 2 秒低频采样前台窗口与键鼠闲置时长（命中密码管理器/网银/无痕窗口黑名单立即跳过不入库），按真实启动次数与陪伴分钟数动态锁定 `Stage 0（初见未知硬禁令）~ Stage 3（老搭档里程碑）`；
       - 首次撞见未知应用自动经 `web_search` 插件暗查一次并用 `Slot A` 提炼纯客观画面现象（防现代百科超游），支持记录玩家亲口教学的 `sophie_notes` 及里程碑解锁《超眩目海胆闪光袋》《清醒薄荷符文茶》等「✦ 炼金配方灵光一闪」；
       - 六级工房风关系阶梯 `[-20, 100]`：回复前纯态度注入（零 `<function_calls>` 污染）+ 回复后 `Slot A` 异步 JSON 打分（联动初代 `1.2x` / 大老师期 `0.9x` 倍率）+ 高位（`>40`）与连续负面双重 `×0.5` 阻尼 + 吐槽游戏/工作防误伤豁免 + 桌面物理摸头/乱戳联动 + 面板手改与 `Locked` 锁定。
    4. **零代码时代/衣柜包 & 五孔极简插件排插（`eras/` + `skins/` + `companion_core/plugin_host.py` + `plugins/`）**：
       - 落地 `eras/a17_novice/`（初代 16 岁新手期）与 `eras/a19_teacher/`（20~24 岁成熟旅行大老师期）双时代人设包及 `skins/sophie_a17/` 皮肤包，支持同代换装不断连、跨代自动隔离短期语气；
       - 永久锁定 `PluginContext v1` 五孔接口（`on` / `add_prompt_block` / `llm_generate` / `perform` / `register_tool + add_tray_toggle`）及内置外部标准 `MCP`（`stdio` / `HTTP`）透传桥；平时闲聊 `0` 工具 Token 开销，随包附带 35 行 `example_media_control` 切歌/报时示例插件。
    5. **全量落地 Claude 评审 13 项 UI 防呆打磨规范 + 实机试玩专项调优（`web_25d/index.html` + `companion.css` + `companion_ui.js`）**：
       - 透明悬浮窗顶部留出气泡净空区，气泡从头巾上方往上生长绝不遮脸（超长气泡自动向脸侧避让），铭牌与红色 `⏹ 停止` 胶囊强制单行不挤扁，悬停浮现紧凑图标三小件（`📋 / 🔊 / 📖`）；
       - 底栏 `⚙️ / 📖 手账 / 👗 时代衣柜` 支持再点一次直接关闭侧栏；连点 Q 版起飞保持 0ms 物理弹跳，触摸语音不排队防复读并在狂点 `>=5` 次时自动切断插播单句抗议；移除点脚闪现，改为纯「巡游」开关控制（默认 10 分钟低频移动一次，可自由拖拽）；
       - 设置首屏提供「启用画面识别」总开关（及可选主动看屏子开关），开启时聊天框支持 `🖼` 传图、**`Ctrl+V` 直接粘贴截图 / 拖拽发图**与**`👀 看一眼当前屏幕`**（纯内存不落盘，自动避开隐私窗口）；连通模型后切换活动窗口停留 10s（或点底栏 `✨ 搭话`）即可触发 `Slot C` 大模型结合当前窗口即兴开口 + 实时日语配音；
        - 后端返回 `chat.ack` 前及上游报错时 100% 保留输入框草稿与图片附件并附「🔄 一键重试」；未保存修改按 `Esc` / 关闭触发防丢拦截；快捷键 100% 配置驱动。
    6. **Stage 2 体验精修四大模块 + 开机连读防撞车补丁（`?v=17`）**：
       - **主动搭话重构与单句合并防连读**：移除连续 2 次不回话自动静音 20 分钟限制；`last_proactive_ts` 初始化为开机时间戳（杜绝开机 10 秒抢跑搭话）；主动搭话与主模型触摸改为「单句整句合并合成（`_coalesce_single_short_utterance`，单次气泡 + 单次 TTS，长啰嗦自动截断，彻底消除多感叹号拆成 3~4 段连读与 `Slot A` 多余补翻）」；全程同步 `generating / speaking / idle` 忙状态闭环，且用户触摸/发消息时立即抢占取消在途后台主动搭话、前端队列严禁后台搭话堆积。
       - **游戏陪玩模式（`companion_game`）**：`win32_helper.py` 补充 `pid` 与 `is_fullscreen` 全屏检测；支持「自动检测 4 秒消抖弹窗询问（零 F8/F9 热键冲突 + `data/app_preferences.json` 记住偏好）」与底栏 **`🎮 陪玩`** 手动一键开关双入口；陪玩期间默认强制看屏走 `Slot B`、冷却缩短（`25s / 40s / 90s`）并启用 `[SILENT]` 静默守卫、自动角落避让与游戏退出自动欢迎回来。
       - **重点部位主模型实时触摸回复**：新增 `llm_touch_enabled` 开关，重点部位（头顶/脸颊/胸部/大腿/裙摆/足部）单路互斥直连 `Slot C` 四维情境单流式生成回复与在线日语配音（小道具与狂戳 `>=5` 次仍走 0ms 离线语音），仅在未配 Key 或吐字前报错时兜底离线语音。
       - **设置页折叠化瘦身**：仅「主模型接口」默认直出展开，其余 4 板块重构为带右侧实时状态摘要徽章的 `<details class="settings-fold-card">` 折叠卡片，折叠/展开不误触发未保存脏状态。
       - **本地嵌入语义记忆接口 + 未开启优雅降级 FTS5（`companion_core/embeddings.py` + `storage.py` `handbook_vectors` + `?v=18`）**：支持本机 Ollama（自动识别 `bge-m3` / `bge-m3:567m` 等标签，强制绕过系统代理，`companion_game` 游戏陪玩自动切 `num_gpu=0` 零显存争抢）及 OpenAI 兼容 `/v1/embeddings`；在线时启用「0.55 向量余弦 + 0.45 FTS5 BM25 混合召回、近义事实 `>=0.90` 去重、离线期间旧手账自动补算向量」；本地服务未启动或中途关闭时 `<=0.7s` 静默熔断 30s（期间对话 `0ms` 额外耗时），100% 零报错无缝回退现有 FTS5 手账记忆模式。
  - **自动化与真机验收闭环证据（`?v=18`，`driver-accepted`）**：
    - **自动化语法与单测证据**：
      - `node --check` 全部 JS（`companion_ui.js` / `sophie_chibi.js` / `sophie25d.js` / `desktop_host/main.js` / `desktop_host/win32_bridge.js` / `desktop_host/preload.js`）与 `"E:\Python3.14\python.exe" -X utf8 -m py_compile` 全部 Python 模块零语法错误；
      - `tests/test_stage2_core.py` **14 / 14 项单元与集成测试全绿**，完整覆盖流式零漏标签、假名硬门禁、44 条预烘焙离线日文 MP3 与胸/腿/足三档好感差分、5 槽位独立接口四元组脱敏与主模型回退、四阶段认知锁与隐私黑名单、MaiBot 六级好感度双重阻尼与锁定、Fish Audio 持久连接池与冷握手重试、开机防抢跑与短句单句合并发声、全区域双击触摸单路互斥、`companion_game` 游戏陪玩强制看屏与 `[SILENT]` 守卫、活动窗口高分裁切看屏防旧百科覆盖、以及本地 Ollama `bge-m3:567m` 混合语义召回/旧手账自动补算向量/游戏切 CPU/服务关闭 0ms 熔断回退 FTS5。
    - **真实宿主与驾驶员实机验收证据**：
      - 真实 Electron 35.7.5 桌面宿主 `--smoke-test`（`?v=18`，隔离端口 `18794`）：`SMOKE_EXIT=0`，`win32BridgeReady: true`，`companionCoreReady: true`，`fullLayers: 58`，`chibiLayers: 16`，`companionUiReady: true`，退出零残留；
      - 驾驶员完成桌面日常挂机、双语聊天配音、全区域双击触摸、主动看屏、游戏陪玩试玩与本地嵌入降级全流程实机验收，确认 `Stage 2` 完结封版（`driver-accepted`）；所有实战经验与 10 条跨项目避坑铁律已沉淀入 [`2.5D立绘动态化实验总结与避坑手册.md`](2.5D立绘动态化实验总结与避坑手册.md) 第 7~8 节。

- **Stage 3.0（`A17` 双皮肤 WebGL2 零闪烁热切换架构 + 官方动画/Live2D 幼态精修皮肤 `sophie_a17_noco` `v1.5-C` · `?v=24`）**：`已完成（driver-accepted，tag: stage3.0-driver-accepted）`
  - **双皮肤并存与零泄漏热切换交付物**：
    1. **主皮肤 `skins/sophie_a17/`（默认 · 初版清爽动画风）**：`web_25d/assets/skins/sophie_a17_full/` 与 `tools/build_full_a17.py` 100% 保持 `Stage 1A.2` 标杆原态不变，全身同源赛璐璐线条，长句对口型与全表情切换稳定顺眼；
    2. **可替换精修皮肤 `skins/sophie_a17_noco/`（官方动画/Live2D 幼态精修版 `v1.5-C`）**：`web_25d/assets/skins/sophie_a17_noco_full/`（58 层，`manifest.json` `version: 1A.5-official-live2d-v1.5`）+ `tools/build_full_a17_noco.py`；在保留初版深酒红发色、刘海中段水平天使环高光（防头顶高光显大脑门）及右侧饱满厚发平衡侧马尾重心三大动态顺眼要素的基础上，融合右侧外挂双细发环、16 岁短下庭小尖下巴、高拱饱满圆弧上睫毛自然半包「上酒红→下暖金琥珀」渐变虹膜，消除切件上三白瞪眼、鼻梁粉灰暗影与刘海缝隙薄横眉重影；
    3. **WebGL2 无闪烁热切换与显存零泄漏（`sophie25d.js` + `sophie_chibi.js` + `companion_ui.js`）**：引擎动态读取当前皮肤 `manifest.json` 的 `anchors / mouth` 五官锚点；切换衣柜卡片时后台预加载新纹理与深度图、就绪后单帧原子切换，并通过 `_disposeLayerList` 完整 `gl.deleteTexture / deleteVertexArray / deleteBuffer` 释放旧显存；同时支持桌面陪伴后端 `/api/era-skin/switch` 持久化与纯离线网页预览 `localStorage` 回退。

- **Stage 4 第一批 · 七大后端核心进化模块与双时代工坊来信库（`00 + 01 + 02 + 03 + 04 + 05 + 09` 后端层）**：`已完成总装接线与实机宿主冒烟验证（待驾驶员确认验收）`
  - **已落地并接入 `CompanionOrchestrator` / `CompanionServer` 的七项能力**：
    1. **`00` 声明式动作轨道底座与前瞻细化拆件协议（`schemas/sophie_rig_schema.json` + `tools/motion_builder.py`）**：精确对齐 WebGL2 全身骨骼、5 维表情、情绪贴片与镜头范围，实现 60Hz 贝塞尔过冲越界、防瞬移速度、眼睑防重影互斥与循环闭合校验器，并预置 `ext.part.* / ext.prop.*` 动态子关节扩展协议；
    2. **`01 + 02` 双轨防超游认知锁 & 跨天「未完待续钩子」（`companion_core/cognition_v2.py`）**：彻底堵死 `Stage 0` 在系统提示词与主动搭话 `cue` 中泄漏软件进程名/标题的超游通路；实现剥离专有名词的异界通用见闻卡（`Concept Cards`）与问过一次即原子归档的跨天挂念钩子（`Open Threads`），支持 `bge-m3` 混合召回与离线 `0ms` FTS5 降级；
    3. **`03` 场景默契自适应隐式作息光谱（`companion_core/rhythm_spectrum.py`）**：基于键鼠活跃占空比、领域聚类与玩家历史回话/点停止按钮反馈（EWMA），动态调节主动搭话冷却倍率与陪伴姿态，支持 `/api/rhythm/reset` 一键重置；
    4. **`04` 工坊平行时间线 & 伙伴信箱引擎 + 双时代原味文案库（`companion_core/timeline_engine.py` + `eras/a17_novice/workshop_events.json` + `eras/a19_teacher/workshop_events.json`）**：内置初代基尔亨·贝尔（普拉芙妲/摩妮卡/奥斯卡/哈罗尔/朱利欧/柯尔涅莉雅/泰斯）与旅行大老师期（菲莉丝/莉迪&苏瑞/普拉芙妲/莉亚妮/伊尔梅莉亚）共 20 条双向共鸣事件与手账未读伙伴来信；
    5. **`05` 实时语音输入耳朵三通道移植（`companion_core/stt/*` + `WS /ws/audio`）**：将 `Makise Kurisu` `stt` 完整迁移为纯 `aiohttp` + 标准库架构，支持 `PTT` 按住说话、免提双语 `SemanticEchoGuard` 防回声、开口秒打断 `TurnTakingController`、`companion_game` 自动暂停常驻听写及百炼/Soniox/本地 `SenseVoice` 三通道（密钥 100% 脱敏）；
    6. **`09` 二十四节气 / 生日 / 免定位低频天气五孔插件（`plugins/season_weather/plugin.py`）**：纯数学 24 节气与生日按日首次庆贺去重锁 + 免 Key 天气 45 分钟缓存与 15 分钟 `0ms` 断网熔断，常态晴朗普通日 `0 Token` 开销。
  - **自动化与真实宿主验证证据**：
    - 全部 Python/JS 静态编译零报错、零未安装第三方库导入；`tests/` 下 **76 / 76 项单元与全栈集成测试全绿（`2.162s`）**；
    - 真实 Electron 35.7.5 桌面宿主隔离端口 `18794` `--smoke-test`：`REAL_SMOKE_EXIT=0`，`win32BridgeReady: true`，`companionCoreReady: true`，`fullLayers: 58`，`chibiLayers: 16`，退出零残留（`LEFTOVER_18794_COUNT=0`）。

- **Stage 4 第二批 · 前端实时语音对讲桥 + WebGL2 声明式动作轨道/昼夜护眼着色器 + 手账三合一与共鸣设置扩展总装（`?v=25`）**：`已完成总装接线与实机宿主冒烟验证（待驾驶员实机试玩验收）`
  - **已落地并完成总装的四项前台/宿主能力**：
    1. **前端实时语音采集与全双工对讲桥（`web_25d/stt_audio_client.js` + `desktop_host/win32_helper.py` + `desktop_host/win32_bridge.js` + `desktop_host/main.js` + `desktop_host/preload.js`）**：
       - `index.html` CSP 放行 `script-src 'self' blob:; worker-src 'self' blob:;`，支持 Chromium AEC3 原生独立音频线程 `AudioWorklet`（48k/44.1kHz 盒式抗混叠降采样至 16kHz 3200B `s16le` PCM 帧）及 `ScriptProcessorNode` 兜底；
       - `win32_helper.py` 接入 125Hz 无焦点 `GetAsyncKeyState` 全局 `Mouse4 / Mouse5 / 键盘组合键` 按住/松开透传（严禁 F8/F9 冲突），全屏打游戏不切焦点即可按侧键对讲；
       - `companion_ui.js` 接入 WebAudio `GainNode` 平滑降音（`duck` / `unduck`）与秒打断（`abort` / `hard_stop`），并向 `/ws/audio` 实时同步 `active_utterance_id` 与已播报 `spoken_utterance_ids`，打通双语回声门控与截断记忆归档；
    2. **WebGL2 声明式 `.motion.json` 动作轨道播放器、无声自主待机小剧场 & 预乘安全昼夜护眼着色器（`web_25d/motion_player.js` + `web_25d/assets/motions/*.motion.json` + `web_25d/sophie25d.js` + `web_25d/sophie_chibi.js`）**：
       - 全身与 Q 版片元着色器新增预乘 Alpha 安全钳位（`clamp(texel.rgb * uAmbientTint, 0.0, texel.a)`）的 24 小时昼夜护眼着色与夜间炼金烧瓶/法杖呼吸微光（`uPropEmissiveGlow`），彻底杜绝透明窗白边光晕；
       - 导出并 60Hz 校验 5 套内置 `.motion.json` 剧本（翻书灵光一闪/深夜打盹点头/凑近扩瞳盯你/晃鼠标惊吓/轻快哼歌摇摆），接入 `fxCanvas` 情绪符号（`♪ / !? / zzz / 💡`）、全桌面鼠标靠近/快晃逗猫感应及沙盒一键试播；
    3. **手账三合一新面板 & 共鸣设置 Stage 4 扩展组件（`web_25d/stage4_panels.js` + `web_25d/stage4_panels.css` + `web_25d/companion_ui.js`）**：
       - 手账页顶置「伙伴来信（未读红点与火漆拆信已读）」「未完待续挂念（一键结案）」「异界通用见闻卡（编辑/删除/亲口教真名）」三卡；
       - 设置页新增「🎤 实时语音听写与 PTT 录制」「🕰 场景默契作息光谱查看与一键重置」「🌤 节气生日天气 & 昼夜护眼着色」折叠卡，密钥 100% 零脱敏回写保护、未保存脏状态防丢联动与切换通道保持折叠卡展开。
  - **自动化与真实宿主验证证据（`?v=25`）**：
    - `node --check` 全部 12 个宿主/前端/单测 JS 文件零语法错误；`node --test tests_js/test_stage4_*.js` **33 / 33 项前端单测全绿（`210ms`）**；
    - 5 套导出 `.motion.json` 经 `tools/motion_builder.py --validate` **5 / 5 项 60Hz 校验 `errors=0, warnings=0`**；
    - `tests/` 下 **76 / 76 项 Python 后端单元与集成测试全绿（`2.162s`）**；
    - 真实 **Electron 35 `--smoke-test`**：`exit code 0`，`ok: true`，`win32BridgeReady: true`，`companionCoreReady: true`，`bodyBg: "rgba(0, 0, 0, 0)"`，`fullLayers: 58`，`chibiLayers: 16`，`companionUiReady: true`，`stage4Ready: true`，`cornerClickThroughIgnore: true`，双形态点击穿透与命中测试全绿。

## 2. 当前工作区 Git 状态与下一步待命（Stage 3 / Stage 4）

1. **当前 Git 基线说明**：
   - 远端已推送基线：`e0ae35d`（`tag: stage3.0-driver-accepted`，含 `Stage 3.0` 双皮肤热切换、`sophie_a17_noco` `v1.5-C` 幼态精修皮肤与 `Stage 4` 企划案）；
   - 当前工作区包含 `Stage 4` 第一批七大后端模块、双时代工坊来信文案包及总装测试（待驾驶员确认后随时可归档提交，或继续对接前端 UI 面板 / 明日细化拆件与新皮肤）。
2. **下一阶段主线 A（`Stage 3` · 多时代人设与多套换装内容批量扩充）**：
   - 按 [`项目实施蓝图.md`](项目实施蓝图.md) 与 [`2.5D立绘动态化实验总结与避坑手册.md`](2.5D立绘动态化实验总结与避坑手册.md) 第 4~8 节标准化 SOP，零改核心代码逐批扩充新内容（每套均含「等比全身 + 同款 Q 版 + 时代专属小动作/道具/语音」）：
     - **批次 3.1（推荐首做）**：《苏菲的炼金工房 2》梦境成长期人设 + **`A23` 青蓝大袖外套**（手头已有最全官方正背三视图 `2d_portraits/Sophie_2_Concept_Art.jpg`）；
     - **批次 3.2**：《莉迪与苏瑞》成熟大老师期 **`A19` 白红旅行外套** 完整双形态皮肤与专属配音；
     - **批次 3.3**：初代新手期第二套换装 **`A17_2` 神奇配方红黑礼服** 及更多炼金道具（捧热茶、羽毛笔、噗尼点心）互动差分。
3. **下一阶段主线 B（`Stage 4` · 陪伴深度进化与桌面生命力十项升级储备，已落盘）**：
   - 完整方向与既有底座复用路径已归档于 [`Stage4_陪伴深度进化与桌面生命力升级企划案.md`](Stage4_陪伴深度进化与桌面生命力升级企划案.md)（涵盖：`00` 声明式动作轨道底座 `.motion.json`；`01` 熟练度双轨防超游+`bge-m3`通用见闻卡；`02` 未完待续跨天挂念钩子；`03` 场景默契隐式作息光谱；`04` 工坊平行时间线与伙伴来信；`05` 移植 `E:\Makise Kurisu` 实时语音输入 STT；`06` `WASAPI` 系统音乐节拍律动；`07` 无声自主待机小剧场；`08` WebGL2 昼夜环境光护眼着色；`09` 节气/生日/天气小彩蛋；`10` 噗尼伴宠桌面小生态），后续挑任意单项热做前先与驾驶员对齐具体细节再实施。

---

## 3. 下一轮新对话一键续接提示词（直接复制开场即可）

```text
工作区：e:\Sophie Neuenmuller
请先依次读取以下工程权威文档接手上下文：
1. e:\Sophie Neuenmuller\NEXT.md（唯一进度续接指针）
2. e:\Sophie Neuenmuller\项目实施蓝图.md 与 e:\Sophie Neuenmuller\Stage4_陪伴深度进化与桌面生命力升级企划案.md
3. e:\Sophie Neuenmuller\2.5D立绘动态化实验总结与避坑手册.md（第 5~8 节立绘拆件、大脑并发与新增皮肤避坑护栏）

接手后请先简短汇报当前工作区状态，然后我们讨论本轮要先提交归档 Stage 3.0 双皮肤增量，还是开始推进 Stage 3.1（苏菲2 A23）或 Stage 4 子项。
```
