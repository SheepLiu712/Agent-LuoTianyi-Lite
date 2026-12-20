# AI_DECISIONS

本文件记录 AgentLuo Lite 在非人在回路推进过程中遇到的待定项、调研依据、候选方案与取舍。不记录任何密钥、Cookie 或个人隐私。

## 2026-12-20 原生桌面外壳选型

**待定问题**：独立单人桌面版应选择哪种“原生程序”形态，既满足无远程服务器、无本地 HTTP/WS 服务，又能承载上游除账号/远程外的全部功能（Live2D、实时通话、演唱、图片/语音、导入导出）？

**背景约束**：上游 `origin/dev @ 62009fe` 是 Python 3.10 引擎 + Godot/Android/Python 多客户端；需求为单应用、无账号、无远程通讯、零本地监听。本机已装 PySide6 6.9.2（QtWebEngine/QtWebChannel/QtMultimedia）、sounddevice，未装 Godot；WebView2 运行时存在；Web 版 Live2D 资源（6.1 MB）随上游仓库提供。

**调研参考**：`docs/research/native-shell-options.md`、`docs/research/heavy-features.md`。本机实测：QtWebEngine `file://` + QWebChannel 双向通信成功，进程树无 LISTEN/INET；上游 `live2d.html` 在真实桌面窗口与默认 GPU 离屏均 `modelLoaded success:true`、可切表情，`--disable-gpu` 会使 WebGL 失败且 SwiftShader 退出崩溃；`QMediaPlayer` 播完测试 WAV；麦克风采集在自动化 Console 会话中未验证。参考官方文档 Qt for Python QWebChannel、Qt WebEngine 部署说明与 PyInstaller QtWebEngine hooks。

**候选方案**
1. **PySide6 + 单个 QWebEngineView 全网页 UI + QWebChannel + Qt 原生壳**：单应用单 Python 运行时，零本地监听；Live2D 与富 UI 复用 Web 技术，音频/文件/托盘/Qt 原生能力走 Python；每视图有 1 个 QtWebEngineProcess 辅助进程。
2. **PySide6 原生 Widgets + QWebEngineView 仅 Live2D**：Live2D 同左，但聊天/通话/设置/动态全部用 Widgets 重写，UI 成本高且仍需 WebEngine 体积。
3. **复用上游 Godot 客户端 + 本地 Python sidecar**：界面现成，但需安装锁定版本 Godot、双语言/双运行时、跨进程协议改造，并仍要 IPC/sidecar，违反“单原生程序、砍通讯”的方向。
4. **pywebview / Tauri / WPF + Python sidecar**：额外运行时或 IPC；pywebview 本地资产默认自动起 HTTP 服务；Tauri/WPF 无法省去 Python 引擎，工具链成本高。
5. **PySide6 Widgets + native live2d_py OpenGL**：接近单进程、少 WebEngine 体积，但 wheel 仅 cp310 且渲染未验证，全部 UI 自建成本最高。

**选择**：方案 1（PySide6 + 单 QWebEngineView + QWebChannel）。

**选择理由**：唯一在本机同时实测通过 Live2D 真实绘制、QWebChannel 双向桥、无本地端口、Qt 原生播放的方案；富聊天/动态/设置页面用 HTML/CSS/JS 迭代最快，单 Python 运行时避免双栈；后续可迁移为 PyInstaller onedir（未验证，标注在计划）。

**未选原因**
- 方案 2：省不下 WebEngine 体积，却把全部页面改成 Widgets，成本和风险更高。
- 方案 3：本机无 Godot 4.7.1，需新协议/双运行时，且 sidecar 与“砍掉服务器通讯”冲突。
- 方案 4：引入第二主运行时或默认 HTTP 服务，对单人工具收益不足；Tauri/WPF 仍需 Python 引擎。
- 方案 5：Live2D 原生渲染未验证且 UI 全部重写，开发成本最高。

**验证方式**：`docs/research/native-shell-options.md` 的探针输出（QWebChannel roundtrip、无监听端口、Live2D `modelLoaded`、QMediaPlayer）；实现后运行 `scripts/smoke_desktop.py` 再验并截图；`--disable-gpu` 只用于不测 WebGL 的离屏逻辑测试。

**风险与回滚**：QtWebEngine 在 RDP/无 GPU 下 WebGL 可能失败 → 静态立绘降级与明确提示；网页 XSS/导航风险 → 门面白名单、输出转义、拦截外部导航；每视图多一个 QtWebEngineProcess 辅助进程 → 已在口径中说明；若 QtWebEngine 不可用，可回退方案 2（仍用同一 Python 引擎与 Bridge 契约）。

---

## 2026-12-20 上游代码复用边界：干净 lite 核心 + 选择性移植世界任务

**待定问题**：应在完整上游服务端代码上删改账号/网络层，还是重建轻量单人核心并选择性复用上游模块？

**背景约束**：用户要求“其他功能不砍、全部 8 类世界任务保留”，但上游服务端约 7 万行代码，深度依赖 SQLAlchemy 多用户表、FastAPI/WS、Chroma、LLM/VLM 注册表与 ServerRuntime；直接改造需要同时替换传输、账号、存储、记忆与模型层，测试基线 326 个测试文件且本机未跑。上游世界任务中 citywalk/get_new_songs/song_learner 含大量稳定业务细节，重写成本高且易丢语义。

**调研参考**：`docs/research/upstream-feature-map.md`、`docs/research/world-tasks.md`、`docs/research/memory-and-chat.md`、`docs/research/heavy-features.md`。借鉴上游“领域契约/提示词/幂等语义”，不照搬其账号与传输层。

**候选方案**
1. **完整 fork 上游服务端内核，删改通信/账号层**：行为最接近上游，但改动面巨大、隐式依赖多、Chroma/SQLAlchemy/FastAPI 残留难清，独立性和可维护性差。
2. **干净重写全部功能（含世界任务）**：架构最轻，但 citywalk/VCPedia 解析/自动学歌等模块重写风险高、周期长。
3. **干净 lite 核心 + 选择性移植上游 MIT 模块/提示词/资源**：核心（聊天、记忆 B、TTS、动态、调度、外壳）自建；城市漫步、VCPedia 新歌、自动学歌 worker 等复杂模块按 MIT 移植并适配本地接口，保留出处与许可。

**选择**：方案 3。

**选择理由**：保持单人本地引擎的简洁和可测，同时最大程度保留上游复杂任务语义；符合“基于 dev 分支开发”与“独立项目”的双重要求。

**未选原因**
- 方案 1：为了保留功能引入整套多用户/服务端架构，无法真正做到轻量独立，且难以在本轮完成可靠验证。
- 方案 2：重复造高复杂度解析/流水线，回归风险高于移植；用户明确不想砍功能。

**验证方式**：移植模块保留来源注释与许可，写本地接口适配与离线 mock 测试；逐项对照 `docs/plan.md` 功能矩阵。

**风险与回滚**：移植引入 `src.*` 导入或隐式依赖 → 仅移植必需模块并改导入/加兼容层，不复制凭据/模型/音频；未通过测试的模块不进入主路径并如实标注；每个阶段独立 commit 可回退。

---

## 2026-12-20 TTS 双后端策略

**待定问题**：如何“TTS 用 API”同时兼容 OpenAI 与原生 GPT-SoVITS？

**背景约束**：用户指定 OpenAI 兼容 + 原生 GPT-SoVITS API（`api_v2.py` 并兼容旧版 `api.py`）；本地不再加载 GPT-SoVITS 模型；上游语气映射 7 种 LLM 语气→4 类 TTS 语气。

**调研参考**：上游 `speaking/tts_module.py`、`tts_server.py`、`llm_tones_mapping.json`；`docs/research/upstream-feature-map.md`、`docs/research/heavy-features.md`。GPT-SoVITS 官方 API 结构（用户确认的标准口径）。

**候选方案**
1. 仅 OpenAI 兼容 `/audio/speech`。
2. 仅 GPT-SoVITS。
3. 双 `TTSProvider`：OpenAI 兼容 `/audio/speech` + GPT-SoVITS `api_v2` `/tts`（同时支持 legacy `/api/tts`），配置切换；语气映射到 voice/参考音频。

**选择**：方案 3。

**选择理由**：满足用户明确要求，单一 `TTSProvider` 接口可替换/测试；不绑定厂商；缺配置时清楚提示。

**未选原因**
- 方案 1：不满足“兼容原生 GPT-SoVITS”。
- 方案 2：不满足“TTS 用 OpenAI 兼容”.

**验证方式**：httpx MockTransport 断言两种协议的路径/字段/参数与错误处理；测试音频落盘与语气回退；真实供应商未验证将标注。

**风险与回滚**：供应商响应格式差异（MP3/WAV/流）→按 Content-Type/魔数检测，解码/播放走 QMediaPlayer；默认音色/参考音频配置错误 → 设置页“测试发音”与回退默认语气；可切回另一 provider。

---

## 2026-12-20 记忆方案 B 与单人化

**待定问题**：如何在移除按用户隔离的同时保留上游记忆体验，并满足方案 B（SQLite + embeddings）？

**背景约束**：用户选择方案 B；上游现行记忆是原文轮次索引 + 向量/BM25 双路 + RRF + rerank + 摘要/画像，非旧式事实抽取；Chroma/SQLAlchemy/多用户列均可去掉。

**调研参考**：`docs/research/memory-and-chat.md`（上游 `_streaming_reply_parser.py`、`agent/memory/*`、`persistence/memory/*`、`skills/cognitive_maintenance/*`、提示词/测试语义）。参考确认的做法：原文先落盘、来源级幂等、同轮双方补全、超预算带截断提示、画像引文校验、摘要 CAS。

**候选方案**
1. 保留 Chroma + BM25 + rerank 全套。
2. 纯 SQLite FTS/关键词，无向量。
3. SQLite 正本 + OpenAI 兼容 embeddings 向量 BLOB + FTS5/instr 关键词，RRF 融合，lazy/后台嵌入，不引入 Chroma/rerank。

**选择**：方案 3（方案 B 的具体落地）。

**选择理由**：单人万级分块用 numpy 点积足够；去掉 Chroma/rerank 依赖与配置；保留语义+关键词双路和上游核心语义；embedding 失败有明确降级。

**未选原因**
- 方案 1：引入服务端级依赖与索引运维，不符合 lite 独立性。
- 方案 2：不满足用户选的方案 B 语义召回。

**验证方式**：确定性假 embedding 下的双路召回/同轮补全/去重/预算截断测试；embedding 失败降级测试；摘要版本冲突/画像 quote 校验测试；真实 embedding 未验证标注。

**风险与回滚**：更换 embedding 模型/维度 → 按 `embedding_model+dim` 过滤并后台重嵌（stale），不混用向量；失败不丢原文；可按 `memory.rebuild_index` 重建；数据目录可独立备份。

---

## 2026-12-20 世界任务首次启动调度

**待定问题**：如何把上游 `WorldClock`（0/4 点 daily、240s/21600s interval）改为“每天第一次启动时执行”，并区分失败/业务跳过？

**背景约束**：用户确认：全部 8 类世界任务保留；严格每天首次启动（跨日不重启不自动触发）；失败任务当天后续启动重试，成功任务不重复；手动刷新可用。上游 `WorldClock` 把 `WorldTaskResult.failure/skipped` 当完成，citywalk 还把缺 AMap key 当 skipped；需纠正。

**调研参考**：`docs/research/world-tasks.md` §1/§5；上游 `world_clock.py`、`world_runtime.py`、各任务 `run_once` 与结果类型。

**候选方案**
1. 改造 `WorldClock`，保留 daily/interval 混合。
2. 单 SQLite `world_task_runs` 表 + 启动检查：只运行今天非 success 的任务并 `asyncio.gather` 并发；任务返回结构化 `Outcome(success|skipped|failed)`；业务跳过记 success，依赖/网络/异常记 failed；手动刷新单飞。
3. 只跑一次且用内存去重：重启丢状态，无法满足失败重试。

**选择**：方案 2。

**选择理由**：跨进程可恢复、幂等、严格符合用户口径；并发执行，不引入定时器；任务单飞防止手动刷新重入。

**未选原因**
- 方案 1：保留定时与跨日触发，违反“无需定时、首次启动”。
- 方案 3：重启即重复、失败无法区分重试。

**验证方式**：假时钟/假任务测试：同日两次启动只跑未成功/失败项；成功不重复；失败同日重试、成功项不重复；跨日不重启不触发；次日启动新一轮；并发启动；手动刷新绕过成功且单飞。

**风险与回滚**：`running` 状态遇崩溃 → 视为可重试；失败重试可能重复生成报告（citywalk 每次新 report_id）→ 沿用上游动态/日记幂等 source；不注册任何后台定时器；可通过 `world.tasks.<key>.enabled=false` 关闭单任务。

---

## 2026-12-20 回归基线

当前工作区初始为空仓库，基线为无代码、无测试。首阶段建立 `tests/` 与 `scripts/check.py` 后，以首次全绿结果作为后续改动安全网；不引用上游历史测试分数作为本轮通过率。

---

## 2026-12-20 复杂世界任务：等价重建而非整包移植

**待定问题**：城市漫步、VCPedia 新歌知识、自动学歌是否直接整包移植上游代码？

**背景约束**：上游这些模块依赖 `src.*` 全局导入、ServerRuntime/LLMService/数据库 ORM、1.5GB 学歌权重与 QQ SDK；本轮为独立单人 Lite 版，需要可离线测试且不打包受版权/敏感资源。

**调研参考**：`docs/research/world-tasks.md`（上游任务语义、错误码、子进程协议 `[SEGMENT]/[RESULT]/[SONGLEARNER_ERROR]`、wishlist metadata 结构）。

**候选方案**
1. 整包复制上游 `citywalk/get_new_songs/learn_sing_songs` 并改写导入/服务接口。
2. 按上游可观察行为在当前引擎内重建轻量实现；自动学歌仅保留愿望队列并对接上游 worker 子进程协议。
3. 删除这些任务入口。

**选择**：方案 2。

**选择理由**：功能入口与核心用户结果全部保留，代码量与隐式依赖可控，可全部用离线 Mock 测试；真实重型 ML 以可选外部 worker 形式存在，缺依赖时给出明确原因。

**未选原因**
- 方案 1：需要引入大量上游基础设施与兼容层，回归周期长、偏离“轻量独立”目标。
- 方案 3：违反“世界任务全部保留”的明确要求。

**验证方式**：`tests/test_world_tasks_more.py`（城市漫步 Mock 高德/LLM 全链路、VCPedia 解析与任务、自动学歌 Mock worker 两阶段与失败计数、QQ 凭据）全部通过。

**风险与回滚**：VCPedia 启发式解析覆盖有限（已写入 README 未验证项）；真实学歌流水线需用户自备上游 worker 与权重；各任务可用 `world.tasks.<key>.enabled=false` 独立关闭，改动可按 commit 回退。

---

## 2026-12-20 聊天流式失败兜底与数据导入格式

**待定问题**：流式回复在首个草稿前失败时如何处理？数据迁移是否兼容上游服务端归档？

**背景约束**：上游流式失败不自动兜底；上游 `agentluo-data` v2 归档表结构与 Lite 单人 SQLite 表差异大。

**候选方案**
1. 沿用上游不兜底；导入兼容上游归档全部表。
2. 首个草稿前失败时写入本地标记为 `is_fallback=1` 的道歉消息（不进入长期记忆），并广播 `chat.error`；导入只支持 Lite 自有 `agentluo-lite-data` v2 并对上游归档给出明确拒绝原因。
3. 完全不支持导入导出。

**选择**：方案 2（兜底消息为保证桌面体验的明确偏离；导入导出保留自有 ZIP/阅读副本/预览/替换前备份）。

**选择理由**：用户能立即看到失败提示而非空等；`is_fallback` 避免把系统兜底话术当角色经历写入记忆；不猜测上游字段映射可避免数据损坏。

**未选原因**
- 方案 1：流式首包失败时用户界面无反馈；上游字段映射工作量大且未在真实上游包上验证。
- 方案 3：丢失已有功能。

**验证方式**：`test_llm_failure_without_draft_saves_fallback_excluded_from_memory`、`test_transfer_export_preview_merge_reset_restore` 等通过。

**风险与回滚**：需要上游归档的用户需先用上游导出后手工转换或等待后续映射适配（已写入 README 限制）；兜底消息可通过 `chat.py` 中分支回退。

---

## 2026-12-20 最终验收口径

- 离线测试 93 passed、编译检查通过、真实桌面冒烟通过且无监听端口、整屏截图确认 UI 与 Live2D 正常。
- 真实外部服务（LLM/TTS/Embedding/高德/B站/QQ/实时通话）与真实麦克风、自动学歌重型流水线、PyInstaller 打包未验证，已在 `README.md` 与 `docs/verification.md` 中逐项标明，不宣称已实测。

---

## 2026-12-20 独立分支承接 AgentluoChat-Lite 规格

**待定问题**：`AgentluoChat-Lite.zip` 中的 PRD/SPEC/迁移清单与此前 `dev` 上交付的 Lite 在桌面外壳、功能范围、TTS、记忆、聊天时序与数据布局上全面不同，应在哪里落地？

**背景约束**：用户明确要求「单开一条分支」；`dev`（已推送 `origin/dev`）需保持原样。规格文档状态为「方案已讨论确认，待其他开发者审核，尚未实施」；迁移清单声明上游基线 `1b7b6bdd`，本机 GitHub API/搜索与本地旧仓均未找到该提交。用户随后确认：若 `62009fe3` 存在则以它为准。

**候选方案**
1. 直接在 `dev` 上覆盖改造当前 Lite。
2. 从 `dev` 切出独立分支 `feat/agentluochat-lite`，把 spec 文档与实施计划落盘，按 spec 逐步实现；`dev` 保持旧方案不动。
3. 暂不建分支，仅保留评审意见。

**选择**：方案 2。

**选择理由**：满足「单开一条分支」；隔离两套互不兼容的产品口径，避免破坏已公开的 `dev`；先把规格文档和基线差异、阶段计划写清再编码。

**未选原因**
- 方案 1：会直接推翻并覆盖已交付的旧口径实现，且无法并行保留两套方案。
- 方案 3：没有承接后续实施。

**验证方式**：`git branch` 可见 `feat/agentluochat-lite` 从 `886fd3c` 切出；`docs/spec/AgentluoChat-Lite/` 四份文档与 `docs/agentluochat-lite-plan.md` 在该分支提交；`dev` 引用不变。

**风险与回滚**：spec 基线 `1b7b6bdd` 缺失；已核对 `62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d` 存在于上游与本机只读克隆，并按用户指示作为本分支基准（迁移清单的旧路径/数量待按此复核）。若后续确认口径有变，可直接切回 `dev`，本分支改动不合并即可回退。

---

## 2026-12-20 上游基线更正为 62009fe3

**待定问题**：`AgentluoChat-Lite` spec 声明的上游基线 `1b7b6bdd` 在公开仓库不可得，是否有可用的替代提交？

**背景约束**：用户指示「`62009fe3` 看看这个短 hash 有没有，如果有的话以这个为准」；当前 `dev` 方案本身也基于 `62009fe`。

**核对证据**：
- GitHub API `repos/SheepLiu712/Agent-LuoTianyi/commits/62009fe3` 返回完整 SHA `62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d`（2026-12-19T16:49:44Z，提交标题 `优先遵守当前称呼约定，补充同源错误记忆的纠正验收 (#552)`）。
- 本机临时只读克隆 `git rev-parse 62009fe3` 得到同一完整 SHA，`git log -1` 时间 2026-12-20 00:49:44 +0800。

**选择**：以 `62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d` 为 `feat/agentluochat-lite` 分支的上游代码基线；`1b7b6bdd` 不再作为依据。

**验证方式**：计划文档与 `AI_DECISIONS.md` 更新后，分支提交可见；后续移植按 `62009fe3` 重新核对迁移清单路径/资源。

**风险与回滚**：迁移清单的旧基线描述可能与 `62009fe3` 实际目录不一致，需逐项复核；`dev` 分支不受影响，可随时切回。
