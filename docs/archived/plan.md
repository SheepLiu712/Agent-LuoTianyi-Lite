# AgentLuo Lite 开发计划

> 版本：2026-12-20 v1（共识稿）
> 上游基准：`SheepLiu712/Agent-LuoTianyi` 的 `dev` 分支 `62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d`
> 工作区：`C:\Users\Administrator\Desktop\agentluo-lite`（独立项目，新仓库分支 `dev`）
> 状态图例：`[ ]` 未开始，`[~]` 进行中，`[x]` 已验证完成
>
> **执行状态（2026-12-20 收尾）**：P0–P5 已全部落地并验证；下方复选框保留为最初计划原文，实际完成情况、与计划的偏差和未验证项见文末「10. 执行结果与偏差」及 `docs/verification.md`。

## 1. 需求共识（已与用户对齐）

| 编号 | 决策 | 口径 |
|---|---|---|
| R1 | 独立项目 + `dev` 基准 | 新仓库、新代码、新数据库；仅复用上游 `dev@62009fe` 的 MIT 许可提示词/人设/映射/资产，并保留出处与许可。 |
| R2 | 砍掉账号与远程服务器连接 | 无注册/登录/邀请码/JWT/用户协议/管理台/换服/远程地址；无本地 HTTP/WS 监听；不启动 FastAPI/uvicorn/sidecar。 |
| R3 | 原生桌面程序 | 选用 `PySide6 + 单个 QWebEngineView 全网页 UI + QWebChannel`，Qt 原生窗口/托盘/文件对话框，Python 引擎同进程；QtWebEngine 辅助进程允许存在。 |
| R4 | 功能范围：除账号/远程外全部保留 | 包括 Live2D、实时通话、演唱、自动学歌、图片/语音输入、数据导入导出、相处偏好、头像、主动发言等；重依赖按可选安装处理，缺配置/缺依赖给出可读提示。 |
| R5 | TTS 走 API | 同时支持 OpenAI 兼容 `POST /audio/speech` 与原生 GPT-SoVITS `api_v2.py` 的 `/tts`，并兼容旧版 `api.py` 的 `/api/tts`；不再加载本地 GPT-SoVITS 模型。 |
| R6 | 记忆方案 B | SQLite 正本 + OpenAI 兼容 `/embeddings` 语义召回，保留双路（关键词+向量）RRF、同轮补全、近期去重、滚动摘要、用户画像校验。 |
| R7 | 世界任务全部保留、无定时 | 8 类任务全部保留；每个本地自然日仅在**进程首次启动**时检查并并发执行；当日失败任务在当天后续启动时重试，成功的不重复；跨日不重启不自动触发；保留手动立即刷新。 |
| R8 | 并发 | 单轮流式 LLM + 按句并发 TTS；后台嵌入/摘要/画像/世界任务与聊天并发；新用户消息取消当前轮并开始新一轮；后台任务按 key 单飞。 |
| R9 | 初始假设 | 不迁移旧账号/聊天/记忆数据（数据导入导出功能保留）；LLM 与辅助模型统一走 OpenAI 兼容接口；配置与数据默认位于 `%APPDATA%\AgentLuo-Lite`，可用 `--data-dir`/`AGENTLUO_LITE_HOME` 覆盖；密钥只存本地，不进备份、日志与版本库。 |

## 2. 非目标 / 明确不做

- 不做任何账号体系、多用户隔离、管理后台、远程服务端与客户端模型委托协议。
- 不内置 GPT-SoVITS 模型、QQ/平台 Cookie、API Key、受版权保护的曲库/歌曲音频与 ML 权重；用户自备或在设置中指向已有资源目录。
- 不打包真实自动学歌 ML 权重；该组件以可选 worker 形式保留，缺依赖/资源时任务入口仍在并返回明确原因。
- 本轮不承诺完成 Windows 安装器与实际 PyInstaller 冻结产物（提供打包脚本与说明，未验证部分如实标注）。

## 3. 技术架构

```text
Qt 主线程
  QApplication → 主窗口 / 单个 QWebEngineView（file:// 本地 UI）/ QSystemTrayIcon / QFileDialog
  QWebChannel 门面：request/response + event 事件流（白名单方法，JSON）
  QMediaPlayer + 本地音频门面；QWebEngineProfile 数据目录在用户数据区
        ▲ Qt 信号（跨线程排队） / run_coroutine_threadsafe
引擎线程
  asyncio 事件循环 + Engine（唯一业务入口）
  ├─ 配置 / 路径 / SQLite（WAL，单写者队列，迁移）
  ├─ LLM 客户端（httpx：chat SSE/JSON、embeddings、vision、audio）
  ├─ 记忆（记忆正本/切片/向量/BM25/FTS、摘要、画像、后台 worker）
  ├─ 聊天（提示词渲染、流式解析、按句 TTS 流水线、轮次、取消、主动发言）
  ├─ TTS（OpenAI 兼容 / GPT-SoVITS v2+legacy，语气映射，缓存）
  ├─ 动态 / 评论 / 日记 / 偏好 / 事件库 / 主动提醒
  ├─ 世界任务调度器（8 类任务，首启并发、失败同日重试、手动刷新）
  ├─ 重型功能（Live2D 桥、演唱、通话、图片/语音、数据导入导出）
  └─ 日志 / 诊断
本地数据
  %APPDATA%\AgentLuo-Lite\{config.json,data\agentluo-lite.db,data\media,data\audio,...}
```

- **单应用零本地服务**：不创建 socket 监听；`Bridge` 只暴露白名单 JSON 方法，不暴露任意文件/网络/命令。
- **并发边界**：Qt 主线程不等待网络/LLM/世界任务；引擎线程运行 asyncio，阻塞 I/O（PIL、requests、pipeline）放 `asyncio.to_thread`；SQLite 写经串行 writer；HTTP 调用不持有 DB 事务。
- **UI 资源**：`assets/ui/` 本地 HTML/CSS/JS；`assets/live2d/` 放 Cubism Web SDK 与 luo 模型；不访问 CDN；外部链接交系统浏览器。
- **文件访问**：UI 通过 `file://` 加载；媒体/音频/头像以已校验的本地文件 URL 或小体量 JSON 传给 UI；不使用网页麦克风/自动播放作为音频前提，放音由 Python/Qt 负责。
- **目录布局**：
  - `luotianyi/core/`：paths、config、db、llm、events、text/time
  - `luotianyi/memory/`、`chat/`、`tts/`、`moments/`、`events/`、`preferences/`
  - `luotianyi/world/`：scheduler、runtime、tasks、可选移植模块
  - `luotianyi/features/`：media、singing、call、transfer、proactive
  - `luotianyi/desktop/`：app、bridge、audio、tray、single_instance
  - `luotianyi/vendor/`：选择性移植的上游 MIT 代码（保留出处注释）
  - `assets/`：prompts、persona、live2d、licenses、ui；`tests/`；`docs/`；`scripts/`

## 4. 关键契约

### 4.1 Bridge（Qt ↔ 引擎）

- JS → Python：`bridge.request(request_id, method, params_json)`；Python → JS：`response(request_id, ok, payload_json)`、`event(event_json)`。
- 方法白名单（实现时以 `luotianyi/desktop/bridge_methods.py` 为唯一登记处）：
  - `app.bootstrap`、`app.ping`
  - `chat.send_text`、`chat.cancel`、`chat.send_image`、`chat.send_voice`、`chat.history`、`chat.clear_media`、`chat.touch`
  - `voice.start_record`、`voice.stop_record`、`voice.cancel_record`
  - `moments.list`、`moments.publish`、`moments.comment`、`moments.mark_read`
  - `memory.list`、`memory.delete`、`memory.update_profile`、`memory.rebuild_index`、`memory.maintain_now`
  - `world.status`、`world.run`、`world.rerun_failed`
  - `singing.catalog`、`singing.play`、`singing.stop`、`singing.recent`
  - `call.capability`、`call.start`、`call.hangup`、`call.set_mute`
  - `preferences.get`、`preferences.submit`、`preferences.clear`
  - `avatar.pick`、`avatar.reset`
  - `settings.get`、`settings.save`、`settings.test_model`、`settings.test_tts`、`settings.choose_dir`、`settings.choose_file`
  - `data.export`、`data.preview_import`、`data.commit_import`、`data.restore_backup`、`data.reset`
  - `logs.list`、`logs.open_dir`
- 事件：`chat.*`、`tts.*`、`avatar.*`、`moments.*`、`memory.*`、`world.*`、`sing.*`、`call.*`、`preferences.*`、`toast`、`state`。

### 4.2 数据（单一 SQLite，WAL）

核心表：`schema_meta`、`messages`、`chat_rounds`、`memory_items`、`memory_chunks`、`context_state`、`user_profile`、`preferences`、`dynamic_posts`、`dynamic_comments`、`dynamic_read_state`、`events`、`event_notifications`、`world_task_runs`、`media`、`call_records`、`knowledge_songs`、`proactive_state`、`kv`。
约束：不含 `user_id` 隔离列；来源级幂等（`source_key UNIQUE` + `source_hash`）；`_transfer_history_only`/`_transfer_external` 记忆不进入活跃上下文；向量按 `embedding_model+embedding_dim` 记录，模型变化标 stale 重建；不自动删除原文/记忆。

### 4.3 世界任务调度

- 表 `world_task_runs(local_date, task_key, status, attempts, last_error, started_at, finished_at, detail_json, PRIMARY KEY(local_date, task_key))`。
- 启动（以及仅当新用户消息到达时若进程启动后未检查过，**不**跨日轮询）：计算 `local_date = 本地自然日`；选择 `status IS NULL OR status='failed' OR status='running'（视为上次崩溃）` 的已启用任务，`asyncio.gather` 并发执行；`success` 不重复。
- 任务返回 `Outcome(status='success'|'skipped'|'failed', message, detail)`；业务跳过（如城市漫步抽样未中、无待学愿望、QQ 凭据未配置且关闭）由各任务明确分类。`failed`/异常 → 写 failed，同日下一次启动重试。
- 不注册定时器、不监听午夜/跨日；进程刚启动时只检查一次；手动 `world.run(task_key)` 可绕过当日 success 并单飞（不并行重入）。
- 任务列表（全部）：`bili_dynamic_fetcher`、`dynamic_interaction`、`diary`、`citywalk`、`song_knowledge`、`auto_song_learner`、`qq_music_credential_refresh`、`expired_event_cleanup`。

### 4.4 TTS 双后端

- `TTSProvider.synthesize(text, tone, cancel_event) -> AudioResult(bytes, format, mime, duration_ms)`。
- OpenAI 兼容：`POST {base_url}/audio/speech`，JSON `{model, input, voice, response_format, speed}`；`tone_voices` 可按语气覆盖音色，失败按配置回退默认 voice。
- GPT-SoVITS：`api_v2` `POST/GET {base_url}/tts`（`text, text_lang, ref_audio_path, prompt_text, prompt_lang, text_split_method, media_type, speed_factor, streaming_mode=false` 等）；`legacy` `GET/POST {base_url}/api/tts`（`text, text_language, refer_wav_path, prompt_text, prompt_language, cut_punc`）；语气可映射到不同参考音频/提示词；按响应 Content-Type 或魔数保存 wav/mp3。
- 合成按句并发（每轮信号量 `tts.concurrency`），取消时丢弃过期结果；TTS 失败不阻塞文字显示，UI 显示可重试原因；音频文件缓存在数据目录。

### 4.5 记忆（方案 B）

- 写入：用户输入即时存原文；回复正式草稿逐句存消息；轮次结束/中断冻结正式材料，按侧合并为 `memory_items`（`chat_user`/`chat_character`、`dynamic_post`、`dynamic_comment`、`diary`、`citywalk`、`song`、`accepted_fact` 等）+ `memory_chunks(pending)`；后台 worker 调 embeddings 写归一化 float32 BLOB → ready。
- 召回：输入原文（不做 LLM 改写）；向量 top-N + 关键词（FTS5 trigram/instr，失败时 LIKE 兜底）→ RRF(k=60) → 同轮/父链补全 → 排除当前近期上下文 → `max_items`/`max_tokens` 裁剪并带 `truncated` 标记。
- 降级：embedding 查询超时→仅关键词；都失败→跳过长期记忆但保留近期历史+摘要+画像继续回复；写入失败保留 pending 后台重试；不伪装召回完整。
- 摘要：未压缩消息 > `raw_context_limit`(默认 60) 时压缩前缀保留最近 `keep_recent`(30) 条，校验旧版本/覆盖水位；失败保留旧值。
- 画像：只采信用户原话，`correct/add` + `quote` 校验，200 字上限；模型失败保留旧画像；维护后台单飞，提交后立即生效。

### 4.6 聊天与并发

- 新用户消息到达：取消上一轮进行中的 LLM/TTS（已交付正式草稿保留并结算 `interrupted`），立即保存新消息并开始新轮。
- 单轮：保存用户消息→启动 query embedding 预取→构建提示（人设模板 + 画像/偏好/记忆/摘要/近期历史）→流式 LLM→解析草稿→逐条落库并推送 UI→按句并发 TTS→推送音频/表情/口型；轮次结束后台冻结记忆并触发维护。
- 提示词：复用上游 `reply_glm_v471.json` + `persona.json` + `llm_tones_mapping.json`；保留 `[语气]正文`、`<sing/>`、括号动作显示/TTS 剥离、7 种语气回退规则；演唱轮次严格校验占位符。
- 主动发言：首次欢迎（两条）、空闲主动话题（计时器/概率配置，可关）、到期事件（节日/官方活动/个人事件）当日触发一次；不阻塞常规聊天。

## 5. 功能对账清单（上游 → lite）

| 上游能力 | lite 实现 | 验证 |
|---|---|---|
| 文本聊天/流式/打断/思考状态 | 本地引擎 ChatService + UI 事件流；新消息取消旧轮 | 单测：本地解析、取消、并发；集成：假 LLM 流 |
| 人设/语气/表情映射 | 复用上游提示词、persona、llm_tones_mapping | 提示词渲染/映射单测 |
| 相处偏好/约定 | `preferences` 本地表 + 设置页；LLM 审核（可配置关闭自动通过并明确提示） | 单测 + 假 LLM |
| 用户画像/长期记忆/摘要 | 4.5 方案 B | 假 embedding 双路召回、画像校验、压缩 |
| 图片输入/理解 | 本地媒体库 + Pillow + OpenAI 兼容 VLM；缺配置保留图片并标注 | 媒体/缺配置单测；假 VLM |
| 语音消息/理解 | Python 录音保存 WAV/音频 + OpenAI 兼容 audio 输入；缺配置保留可回放 | 单测/假模型；真实麦克风标注未验证 |
| 动态/评论/未读/日记 | `dynamic_*` 表 + MomentsService + UI 动态页 | 单测/集成；日记任务 |
| TTS 朗读/语气/回放 | 双后端 TTS + 缓存 + QMediaPlayer + 语气映射 | MockTransport 请求契约、音频落盘/播放 smoke |
| 触摸互动/表情/口型 | Live2D 页面 + QWebChannel；触摸→表情/预制语音（有资源时）；口型由播放 RMS 驱动 | QtWebEngine 真实窗口 smoke；触摸桥单测 |
| 演唱/学歌 | 本地曲库 QMediaPlayer 切片；显式/LLM 选歌；愿望清单；可选 song_learner worker | 目录/切片/选歌单测；重 ML 可选未跑标未验证 |
| 实时通话 call.v1 | 进程内 CallController 直连 Qwen Realtime + TTS PCM 输出 + UI 通话层；不保存录音，结束摘要入库 | 协议/状态机假服务测试；真实通话需 key/麦克风，标未验证 |
| 城市漫步 | AMap + LLM 决策（移植/适配上游模块）→ 报告/事件/记忆/动态 | mock AMap/LLM 单测 |
| 官方动态同步 | B站空间 API + cookie/可选刷新；解析→事件；缓存幂等 | mock HTTP 单测 |
| VCPedia 新歌知识 | 移植解析器 + 本地歌曲知识库 + 语义记忆 | 模板/解析离线样例 + mock 抓取 |
| 自动学歌/QQ 凭据 | 愿望队列/编排保留；QQ SDK/凭证可选；song_learner 子进程可选 | 缺依赖/凭据分类测试；真实 ML 标可选 |
| 世界任务调度 | FirstLaunchDailyScheduler | 专项测试覆盖全部语义 |
| 数据导入导出 | 自有 v2 结构 ZIP/目录（含媒体）+ MD/TXT 阅读副本 + 预览/合并/替换/替换前备份；兼容上游 v2 尽力映射并明确警告 | 往返/损坏/越界/备份测试 |
| 设置/主题/托盘/头像/日志 | 设置页（模型/TTS/语音/外观/数据/关于许可）、主题变量、托盘、单实例、头像本地、日志页 | 静态/桥契约测试；真实托盘/热键桌面验收 |
| 首次欢迎/主动发言/事件提醒/预制语音 | 主动服务 + 事件库 + 本地 manifest（无 WAV 时仅文本/表情） | 假时钟单测 |

## 6. 分阶段执行与检查点

### P0 计划、选型与仓库初始化（本次）
- [x] 5 份只读调研报告（`docs/research/`）
- [x] 用户口径确认：R1–R9
- [x] `docs/plan.md` + `AI_DECISIONS.md`
- [ ] git 初始化（分支 `dev`）+ 许可证/出处 + 上游提示词/人设/映射/Live2D 资源复制

### P1 基础与聊天/记忆/TTS 核心
- [ ] 项目骨架、`pyproject`、配置/路径、SQLite 连接/迁移/写者队列
- [ ] OpenAI 兼容客户端（chat 流式/非流式/JSON、embedding、vision、audio）+ 假传输单测
- [ ] TTS 双后端 + 语气映射 + 缓存 + 假传输单测
- [ ] 人设/提示词加载、回复解析器、ChatService（流式、取消、并发 TTS、轮次）单测
- [ ] 记忆方案 B：写入/嵌入 worker/FTS/向量/RRF/补全/预算、摘要、画像 + 测试
- [ ] 检查点：`pytest` 核心用例全绿，基线记录

### P2 动态、偏好、事件库、世界任务
- [ ] MomentsService（发帖/评论/未读/动态互动/记忆索引）+ UI 所需 API
- [ ] 偏好/画像页服务、事件库/节日/提醒、主动发言与首次欢迎
- [ ] 6 个调度任务（bili、dynamic_interaction、diary、citywalk、song_knowledge、cleanup）+ 2 个可选项（auto_song_learner、QQ refresh）
- [ ] 上游复杂逻辑（citywalk、get_new_songs、必要适配层、song_learner 可选组件）移植与出处
- [ ] 调度器 + 任务测试；检查点：全量单测绿

### P3 重功能
- [ ] 图片/语音输入与本地媒体库 + 头像
- [ ] 演唱目录/选歌/播放桥；自动学歌愿望与可选 worker
- [ ] 实时通话控制器（Qwen Realtime）+ 音频采集/播放门面 + TTS PCM 适配
- [ ] 数据导出/导入/预览/合并/替换前备份/阅读副本
- [ ] Live2D 资源接入页面；静态立绘降级
- [ ] 检查点：相关测试绿；未验证的真实外部依赖清单

### P4 Qt 外壳与前端
- [ ] `luotianyi/desktop/`（app、bridge、audio、tray、single-instance、外部导航拦截）
- [ ] `luotianyi/ui/` 单页应用：聊天（Live2D + 气泡 + 输入 + 图片/语音/通话/演唱）、动态/日记、记忆/画像、世界任务、歌曲、设置、数据/关于
- [ ] 事件流契约与 UI 假数据/真引擎切换
- [ ] Qt offscreen 桥冒烟 + 自动关闭真实桌面 smoke + 截图人工检查

### P5 收尾验收
- [ ] 全量 `pytest`（含调度/并发/数据/UI 契约）+ 静态检查（ruff/py_compile）
- [ ] 真实桌面 smoke：UI 加载、Live2D modelLoaded、QWebChannel 往返、零监听端口检查
- [ ] `README`、配置模板、资源导入脚本、打包脚本、`NOTICE`/第三方许可、`AI_DECISIONS.md` 更新
- [ ] 最终逐条对账 R1–R9 与功能矩阵；未验证项明确列出；本地原子 commit

## 7. 验证矩阵与基线

- 改动前基线：工作区为空；无既有测试（0 passed / 0 failed）。上游测试未运行，仅作行为参考。
- 统一解释器：`C:\Users\Administrator\.conda\envs\agent\python.exe`（3.10.21）。
- 每阶段验证命令（计划统一用 `scripts/check.py` 或直接 pytest）：
  - `python -m pytest tests -q`
  - `python -m compileall luotianyi`
  - `python -m luotianyi --self-check`（无 GUI 配置/数据/调度自检，后补）
  - `python scripts/smoke_desktop.py`（真实桌面窗口、自动关闭、检查 Live2D/桥/无监听端口）
  - `git status --short`、关键阶段提交前 diff 检查
- 证据要求：每项完成贴命令与结果；真实外部 API（LLM/TTS/Embedding/AMap/Bilibili/VCPedia/QQ/Realtime）无凭据不声称实测；仅 mock/契约测试通过的明确降级说明。
- 安全网：分阶段本地原子 commit；任何阶段可单独回滚；数据目录与代码分离。

## 8. 风险与回滚

| 风险 | 应对 |
|---|---|
| 全功能范围大，核心与重功能互相阻塞 | 先定契约与核心，再并行子模块；每阶段测试与提交；重模块缺依赖可读降级但不静默消失。 |
| QtWebEngine 在无 GPU/RDP 下 Live2D 失败 | 默认 GPU 路径，不设 `--disable-gpu`；失败时静态立绘/文本提示；真实桌面 smoke 验证，CI 只做离屏非 WebGL 测试。 |
| WebChannel 暴露面/XSS/外部导航 | 只注册门面；白名单参数校验；UI 输出转义；拦截导航/弹窗；无远程 URL 加载；密钥不回传 UI/备份。 |
| 世界任务首启同时开跑导致资源争用 | 并发执行但每任务单飞、外部调用有超时；重任务放线程/子进程；SQLite 串行写；UI 逐任务状态。 |
| 上游模块移植带来隐式依赖/授权 | 只复制 MIT 代码并注明出处；本地资源自带许可；复制前列依赖清单与缺失检测；不复制凭据/模型/音频。 |
| 供应商 API 兼容差异 | 提示词/JSON 解析容错；embedding/TTS/VLM 契约测试；超时/降级明确；设置页“测试连接”。 |
| 未验证的真实麦克风/通话/重 ML | 明确标为未验证，不写进“已完成”；提供诊断与缺项提示和手动测试步骤。 |
| 用户数据损坏 | 替换导入/重置前自动备份；WAL + 原子写；导入前校验；回滚脚本/备份恢复入口。 |

## 9. 回滚方式

- 代码：按阶段本地 commit，`git revert <commit>` 回到上一检查点。
- 数据：所有破坏性操作（replace 导入、重置）先自动写入 `<data_dir>/backups/`；可经 UI/脚本恢复；开发测试全部用临时数据目录，不污染真实数据。
- 配置：`config.json` 保存前保留 `config.json.bak`；提供 `--safe-mode`/重置配置入口（实现时补）。

## 10. 执行结果与偏差（2026-12-20）

- **验证**：`pytest tests` 93 passed；`compileall luotianyi scripts` 退出码 0；真实桌面冒烟（`scripts/smoke_desktop.py`）`bridge_ready=true`、`live2d_loaded=true`、`expression_result="ok"`、监听端口 `[]`、退出码 0；整屏截图确认聊天界面与 Live2D 模型显示。详见 `docs/verification.md`。
- **与原计划的偏差**：
  1. 上游复杂世界模块未整包移植，而是按等价用户行为重建：城市漫步直接实现高德/LLM 流程；VCPedia 使用启发式 wikitext 解析；自动学歌保留任务/愿望队列并与上游 `run_song_workflow.py` 子进程协议对接，重型依赖默认不打包。
  2. 未实现 `--safe-mode`；配置损坏时直接报错（`config.json.bak` 仍会保留）。重置/替换前备份已实现。
  3. 上游 `agentluo-data` v2 归档兼容导入未实现（明确报错提示使用 Lite 导出包）。
  4. 无 GPU/RDP 的 Live2D 静态立绘降级页面未实现。
  5. PyInstaller 打包脚本已提供但未实际验证。
  6. 真实外部 API、真实麦克风/通话、自动学歌真实 ML 流水线未验证（与计划风险表一致，离线 Mock 覆盖）。
- **交付状态**：本地 git 仓库 `dev` 分支，按阶段原子提交；未推送远端。
