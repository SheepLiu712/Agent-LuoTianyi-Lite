# AgentluoChat-Lite 提交前检查清单

> 规则：先写清单、再经独立检查，之后才允许 `git commit`。自本次发布起，用户 2026-12-22 已要求并授权将 `feat/agentluochat-lite` 推送到远端；`dev` 与其他分支不变，逐项范围见下方第 7 节，本地提交仍须通过本节所列检查。
> 第 1–6 节保留 2026-12-20 初版交付记录（`1299fb1`，已本地提交、未推送）。本轮修正见[第 7 节](#7-2026-12-21-修正清单)与[验证记录第 8 节](agentluochat-lite-verification.md#8-2026-12-21-修正记录)。初版的安全复审和截图不能替代本轮验收。分支 `feat/agentluochat-lite`。
> 清单编写日期：2026-12-20。实现说明见 `README.md`，验证证据见 `docs/agentluochat-lite-verification.md`。

## 1. 本次改动文件清单

### 已跟踪文件的修改
- [x] `pyproject.toml`：项目描述/依赖改为新包（PySide6、PyOpenGL、ChromaDB、live2d-py 等）；入口 `agentluo-lite = agentluo_lite.__main__:main`；包目录 `src`；默认测试目录 `tests/agentluochat`；删除旧 `song-learning` 重依赖。
- [x] `.gitignore`：新增 `!resources/**/*.wav`，避免随包参考音频/预制语音/唱段被 `*.wav` 忽略规则漏掉。
- [x] `README.md`：按新规格重写使用、配置、功能、数据布局、验证与目录说明（旧 dev 实现仅作参考）。
- [x] `NOTICE.md`：更新为真实来源与许可说明，明确歌曲/参考音频/预制语音/模型需发布前确认授权，并同步 `resources/NOTICE.md`。
- [x] `docs/agentluochat-lite-plan.md`：更新实施状态说明（初始计划原文保留，实际完成情况以本清单与验证记录为准）。

### 新增实现（`src/agentluo_lite/`，均未跟踪）
- [x] `__init__.py`、`__main__.py`、`py.typed`
- [x] 核心：`paths.py`、`timeutil.py`、`events.py`、`redaction.py`、`secrets.py`、`settings.py`、`model_client.py`、`prompts.py`、`reply_text.py`、`touch.py`、`chat.py`、`core.py`、`memory.py`、`maintenance.py`、`moments.py`、`tasks.py`、`singing.py`
- [x] 存储：`storage/__init__.py`、`chat_db.py`、`memory_db.py`、`media.py`、`archive.py`
- [x] 桌面层：`desktop/__init__.py`、`engine.py`（QThread + 独立 asyncio 循环桥接）、`live2d.py`（原生 QOpenGLWidget + live2d-py）、`audio.py`（统一 QMediaPlayer）、`widgets.py`、`settings_dialog.py`、`main_window.py`、`logging_setup.py`

### 新增工具与文档/测试
- [x] `tools/__init__.py`、`tools/build_song_pack.py`（独立只读歌曲包制包：裁剪/统一音量/逐行时间校验/排除报告/产物核验）
- [x] `scripts/launch_agentluochat_lite.py`、`scripts/build_agentluochat_windows.ps1`（PyInstaller 单目录构建脚本；本轮未执行）
- [x] `tests/agentluochat/`：`__init__.py`、`conftest.py`、`test_core_chat.py`、`test_memory.py`、`test_archive.py`、`test_tasks.py`、`test_singing.py`、`test_more_chat.py`、`test_security.py`（共 27 个测试）
- [x] `docs/agentluochat-lite-verification.md`、`docs/agentluochat-lite-implementation-checklist.md`（本文件）
- [x] `docs/verification/agentluochat-lite/`：桌面/界面冒烟截图与 JSON 报告（`smoke-main.png`、`smoke-report.json`、`ui-*.png`、`ui-sim-report.json`）

### 新增资源（`resources/`，均未跟踪）
- [x] `resources/gui/`（22 个界面图标/气泡素材，取自旧仓库/上游）
- [x] `resources/live2d/`（`models/luo/` 原生模型、背景图、`interface_config.json`；8.2 MB）
- [x] `resources/prompts/`（目录仅保留新实现实际使用的 7 个 JSON 提示词：按规格改写的 `reply_agentluo.json`、`singing_selection_agentluo.json`，以及 `diary_prompt.json`、`dynamic_reply_prompt.json`、`summary_prompt.json`、`user_profile_update_prompt.json`、`vision_interaction_prompt.json`；已移除 19 个未使用的旧功能提示词及未使用的 `call_asr_instructions.txt`，动态/日记模板已加入统一 `preference_context`）、`resources/persona/`
- [x] `resources/prepared_speech/`（8 个预制触摸 WAV + 已重写为对应 8 项的 `manifest.json`）、`resources/tts/`（10 个参考音频 WAV，已剥离携带旧制作工程路径的 `LIST/bext/iXML/_PMX` 元数据块，仅保留 PCM 音频；`lrc.json` + `tts_interface_config.json`）
- [x] `resources/song_pack/`（`tools/build_song_pack.py` 生成：`catalog.json`、`knowledge.json`（3,414 条资料）、`66CCFF` 8 段 + `纯蓝` 3 段 WAV、`build_report.json`；约 45.1 MB）
- [x] `resources/licenses/`、`resources/NOTICE.md`
- 说明：`resources/song_pack/segments/` 下 WAV 由 `.gitignore` 例外放行；不包含 `__pycache__`、`data/`、`*.pyc`（均被忽略）。

### 明确不提交
- [x] `AgentluoChat-Lite.zip`（用户原始规格包，保持未跟踪不纳入提交）
- [x] `data/`、日志、缓存、索引、临时安装根、`__pycache__`、`.pytest_cache`（运行期产物；提交前检查 `git status`）
- [x] 旧 `luotianyi/`、`assets/`、`tests/test_*.py`、旧 `scripts/check.py`/`package.ps1`/`smoke_desktop.py` 未被本次修改；保留为 dev 基线参考，不安装、不作为新入口。

## 2. 规格功能对照清单

### 形态与边界
- [x] PySide6 Widgets 桌面 + 原生 Live2D（`live2d-py`），单进程单事件循环，无本地服务/监听端口（QtMultimedia 使用 FFmpeg 库，无旧 WebEngine 子进程）。
- [x] 无账号/登录/麦克风/录音/语音消息发送/实时通话/拨号回拨/自动学歌/下载/外部采集/自动更新/主动普通动态入口或实现。
- [x] 首次启动引导（空白/导入原项目/Lite 恢复）；无密钥也能进入设置与查看历史；后续仅在空档案时开放原项目导入。
- [x] 关闭窗口驻留托盘（首次说明）、托盘返回/退出；驻留静音、只提示；明确退出停播/取消生成/停调度/标记未答复；单实例互斥并唤起已有窗口（Win32 Mutex + EnumWindows）。

### 模型、密钥、日志
- [x] 六类用途默认模型与地址；百炼一键配置（可选业务空间编号；无业务空间时 TTS 明确未就绪）；逐项手动配置。
- [x] 保存与验证分离；验证前提示计费；验证失败保留原因；错误不自动换服务/模型/密钥；验证接口覆盖六类（TTS 需参考音频）。
- [x] DPAPI（CurrentUser + 附加熵）加密密钥；`data/secrets/secrets.json` 不含明文；密钥绑定服务地址，改地址删除旧密钥，不把旧密钥发往新地址；UI 不回显；清密钥/覆盖保存清验证状态。
- [x] 日志写入 `data/logs/app.log`，含 `sk-*`、Bearer、api_key/token/secret/password 形式脱敏过滤；导入/预览/查看记录/本地播放不调用模型。

### 聊天与播放时序
- [x] 文字/图片聊天；选图即发；原图原字节保存（`media/<id>/original.<ext>`）；模型使用压缩副本 data URL；同批 1s / 最近打字 10s / 选图最长 60s 等待，图片任务全部完成后组织回复。
- [x] 失败图片留在原位并标记、排除描述；只有失败图片/无有效内容时不生成回复（标记 `no_reply`）；同批文字仍正常生成。
- [x] 首段正式交付前新的有效输入、打字、开始选图取消未交付生成；未消费消息回到待处理并去重；首段交付后普通输入不撤销当前回复；旧回复播放中新消息立即保存展示、延后生成新批次。
- [x] 逐段交付：先写入/展示已显示文字与表情，再等实际 `playback_ended`（completed/stopped/failed 或超时 failed）才交付下一段；合成完成不算；无声音/关闭自动朗读/未同意 TTS 直接放行。
- [x] 停止/托盘：停音、取消未开始合成（合并任务取消）、余下文字继续交付且不再合成/播放；回前台不补播；触摸在播放中/托盘仅视觉；前台空闲触摸播放预制音频；TTS 失败保留文字并提示错误。
- [x] 未显示草稿仅在交付任务队列/内存，不写入 DB/记忆/备份；退出时不提交新段；UID 历史只读/未答复标记可显示。

### 偏好、主动发言、长期回忆、维护
- [x] 五项偏好（关系预设/自由、称呼、表达风格、性格特点、补充背景）保存即生效；`build_preference_context` 统一生成当前偏好块，注入聊天、主动发言、动态回复与日记提示；旧历史/画像/摘要不覆盖当前偏好（测试断言动态回复与日记提示词同时包含称呼、关系、表达风格等当前偏好）。
- [x] 主动发言：沉默 30s、半衰期 60s、阈值 0.5；新有效输入恢复一次机会；轮次结束开始计时；关闭取消机会、重开不重建；主动机会用完需新输入；主动失败/沉默不报错；托盘只提示不出声。
- [x] 长期回忆：Chroma 持久索引 + BM25 + DashScope 重排 + 正本 `memory.sqlite`；disabled/unconfigured/unbuilt/building/mismatch/error/corrupt/ready 状态；未就绪明确不可用但不影响历史/摘要/画像。
- [x] 建索引需用户确认（材料数量与费用提示）；稳定快照→补齐新增（最多 8 轮）→计数核验→写 ready；失败/取消标记 error 不报可用；退出自动取消/不续跑付费任务。
- [x] 索引版本含服务地址/模型/维度/分片/分词规则；仅换重排模型无需重建；建立后新增正本可被关键词检索，重建补齐；删除同步向量；索引损坏/数量不一致不自动重建。
- [x] 摘要压缩（阈值 60、保留 30、CAS 版本/序号）与用户画像（引用校验、纠正/新增、200 字压缩）实现并仅对正式已显示、非只读消息运行（近期上下文/摘要/画像 SQL 均排除 `read_only=1`，导入的只读旧消息只保留在历史视图与记忆正本）；退出不调用摘要/画像模型。

### 动态、日记
- [x] 动态约每 240s 检查待处理用户帖/评论；天依可回复或明确不回复；状态 pending/replied/ignored/failed 可区分；失败不重试、不伪装沉默；功能模型未就绪保持 pending；同源去重。
- [x] 动态记忆写入与回复分离；新动态/新评论（包括旧帖下的新评论）写入记忆；动态回复按原帖/父评论关联；日记不可评论；旧帖旧评论 read_only、已读、不追评；未读只统计天依新回复、打开动态列表后标已读。
- [x] 日记北京时间 22 点起、当日正式已显示消息（排除只读/未显示草稿/历史镜像）≥50、未尝试时冻结材料提交一次；提示词带当前偏好；写成后不可评论、不追加、按目标日期幂等；并发单飞。
- [x] 当晚失败/未写成且最终达标仅次日启动或跨零点补试一次；状态按目标日期与机会持久化；第三天起不补；导入/恢复不触发日记。

### 导入、备份与恢复
- [x] 原项目 v2 校验：manifest/data 格式版本、仅 `scope=all`、文件 sha256 与清单一致、ZIP/目录包、zip 滑路径/重复条目/符号链接/大小与条目限制、JSON 重复键/非有限数；媒体清单与文件、媒体路径/哈希/缺失警告；会话归属/类型/元数据/媒体引用；动态归属/私密/作者/图片引用/评论父链无环；通话终态字段；记忆对象/接纳/内容字段、归属、可见性、来源唯一、禁止公共歌曲、材料范围、回复父链、动态材料与动态业务一致。
- [x] 仅空档案/无个人交互可预览与提交；仅保存过模型配置仍可导入；预览取消/失败不占机会；确认时重新校验内容未变与空档案；新档案目录构建完成后原子切换，失败清理新目录不影响旧档；全程不调用模型。
- [x] 导入内容：消息按顺序/时间保留（无时区按北京时间转 UTC）、只读标志、媒体原件原字节（缺失占位）、摘要、画像、偏好（`nickname`/`address`→称呼、`speaking_style`/`expression`→表达风格，关系缺失留空）、动态/评论只读已读与动态图片引用、记忆正本（含动态帖/评论分开记忆，排除公共歌曲）、通话概要/时长只读（来自终态 `call_sessions` 与旧 `type=call` 会话 meta），导入后关闭入口，恢复过档案也不重新开放。
- [x] Lite 备份：manifest 格式/版本、两库 schema、路径/大小/sha256；SQLite backup API 一致性快照 + 固定媒体原件，快照完成即解除暂停再封装；排除密钥/缓存/索引/日志/资源；恢复前校验、预览、明确确认整档替换；写入新档案后原子切换，失败旧档保留；恢复后需用户确认重建索引、不自动嵌入；备份/恢复不调用模型。
- [x] 缓存清理只清理朗读缓存，不删原图/头像/语音原件/记忆正本/索引。

### 歌曲与界面
- [x] 只读固定歌曲包（catalog、knowledge、预裁剪 WAV）；`SingingService` 运行时不解码整曲、不嵌入曲库、不下载；缺失包时 `packaged=false` 诚实不可唱。
- [x] 制包工具：从旧歌曲 JSON/音频与 knowledge_db 生成；校验起止时间/歌词行顺序与越界、音频时长、时长映射；统一音量（RMS 目标、峰值限制）；原子替换产物；产物自检（文件存在、时长一致、歌词行边界）；排除项写入报告。
- [x] 点歌：显式 `唱/点歌/点歌名` 直接选曲；普通询问走功能模型 JSON 协议（sing/clarify/no_match/no_sing），只能选 catalog 中精确 song_id/segment_id；返回文本+`<sing/>` 时先文字再播放片段；显示同步歌词与唱歌表情；曲库外不承诺学习/下载；单次 `<sing/>` 校验。
- [x] UI 页面：左 Live2D 舞台（标题、思考提示、对话气泡、歌词条）+ 右历史气泡（文字/图片缩略图点击原图/语音回放/只读与失败标记）+ 动态/设置按钮 + 输入区（图片/停止/发送、Enter 发送 Shift+Enter 换行、打字状态）；动态窗口（发帖/评论/列表/详情/已读/图片预览/不可评论提示）；设置五页（模型与朗读、偏好与头像、主动发言与长期回忆、档案与备份、缓存与使用说明）；虚拟环境/无真实音频/无密钥下的真实 Live2D 冒烟已通过（含截图）。
- [x] 构建/依赖：`pyproject.toml` 新包与依赖；`scripts/build_agentluochat_windows.ps1` 构建脚本与入口脚本；冻结运行时资源回退 `_MEIPASS/resources` 逻辑（未实际构建）。

## 3. 验证记录（本轮实跑）

- [x] `pytest -q`: **27 passed**（离线 MockTransport；详见验证记录）。
- [x] `ruff check src/agentluo_lite tools tests/agentluochat`: **All checks passed**；`compileall`: 退出 0。
- [x] 真实桌面冒烟（临时安装根，真实 Win32 窗口/原生 OpenGL/Live2D/托盘创建）：`ok=true`、`live2d_ready=true`、`tray_available=true`、`packaged_songs=true`、截图与报告在 `docs/verification/agentluochat-lite/`。
- [x] 端到端界面冒烟（模拟后端）：主窗口对话、设置页、动态发帖、Live2D 命中区域（头/手/身体）全部步骤通过，报告 `ui-sim-report.json`。
- [x] 安全回归测试（`test_security.py`，5 项）：TTS 下载 URL 仅 HTTPS 公网地址并拒绝内网/回环/元数据/重定向到内网；目录归档拒绝 NTFS junction；异常 traceback 完整脱敏；远端错误经过脱敏才写入验证状态；备份暂停拒绝写命令/活跃回复期间拒绝备份；Lite 备份拒绝 0 字节数据库、越界参考音频、夹带密钥字段与未引用媒体。
- [x] 真实歌曲包契约测试：2 曲 11 段，音频存在、时长一致、歌词行不越界不倒退；3,414 条资料可加载。
- [x] 未验证项已如实记录于 `docs/agentluochat-lite-verification.md` 第 5 节（真实付费 API、真实音频设备、PyInstaller 构建、跨机恢复、资源公开分发授权）。

## 4. 安全检查项（等待独立安全检查 agent 复核）

### 密钥与隐私
- [x] 仓库与资源中无真实 API Key/令牌/个人数据（仅测试用 `sk-test`/`sk-other`/假串；无 `.env`/secrets/日志进入变更集；已剥离参考 WAV 的旧制作工程路径元数据、清理文档/报告中的本机用户名路径）。
- [x] 密钥只经 DPAPI 加密落盘 `data/secrets/`，不进备份/日志/settings/模型状态回显；修改服务地址不携带旧密钥；界面密钥框密码模式且刷新清空。
- [x] 日志脱敏：`RedactingFormatter` 在最终输出层统一脱敏（含 `exc_info` traceback），保留 `RedactFilter` 预处理；远端验证错误消息经 `redaction.redact` 后才写入 verification/settings；日志文件滚动限制 2MB×3。
- [x] 资源文件（歌曲/参考音频/预制语音/模型）权利与许可风险在 `NOTICE.md` 明确标注，无虚假“可分发”声明；未擅自推送或公开发布。

### 路径与文件安全
- [x] 档案/缓存/索引/日志路径全部基于安装根（`InstallPaths`），不使用 cwd/相对路径；`current` 与 JSON 原子写入；版本名白名单校验；冻结运行时资源回退 `_MEIPASS/resources`。
- [x] 归档解包只读：限制条目数/单文件/展开总大小/ZIP 压缩方式；目录改用 `os.scandir` + `lstat` 拒绝符号链接、Windows junction/挂载点/重解析点（`FILE_ATTRIBUTE_REPARSE_POINT`）并校验解析后仍在归档根内；拒绝 `..`、绝对路径、盘符/反斜杠/空名/重复条目。`inspect_*` 不解压到档案/安装目录（Lite 备份的 SQLite 校验仅在系统临时目录写入只读副本并自动清理）；导入/恢复仅写新建档案目录，媒体写入校验解析后路径在档案根内。
- [x] `MediaStore._abs` 校验解析后仍在档案根内；TTS 返回音频 URL 仅允许 HTTPS 公网地址（解析所有 DNS 结果并拒绝回环/私网/链路本地/多播/保留/未指定/IPv4 映射私网），使用独立 ``follow_redirects=False`` 客户端逐跳校验重定向（最多 4 跳）、校验 `audio/*` 或 `application/octet-stream` Content-Type 并流式限制 40MB；业务未发现本地监听端口。
- [x] 恢复/导入失败清理新目录并保留旧档；不做破坏性删除（临时目录清理仅自建目录）。

### 依赖与实现
- [x] `pyproject.toml` 依赖中不含已移除功能的重依赖；新依赖（PyOpenGL/chromadb/live2d-py）来源正当、非本地绝对路径 wheel。
- [x] `tools/build_song_pack.py` 只读输入、写输出目录，不执行外部命令/不下载、不包含绝对路径到产物；`catalog.json`/`build_report.json` 不含本机用户名路径（已核对）。
- [x] 备份/恢复暂停保护：`Core._paused` 期间所有写命令（发送/偏好/头像/模型配置/记忆/动态/缓存/触摸等）被拒绝；`ChatService` 驱动循环与后台维护检查 pause guard；备份前取消后台摘要/画像任务并要求无活跃回复、无待处理输入/图片任务；备份/恢复结束唤醒驱动。
- [x] 桌面层异常被记录而不吞掉关键失败；Qt 线程只通过排队信号通信，不跨线程访问 Core DB；退出路径请求核心 shutdown 后结束事件循环，不遗留后台付费任务。
- [x] 旧 `luotianyi/` 等基线文件不在本次改动/提交中；保留仅作 `dev` 旧分支参考，不安装、不作为新入口。
- [ ] 交付前 `git status` 复核未暂存 `AgentluoChat-Lite.zip`、`data/`、`__pycache__`、临时文件（提交时执行）。

## 5. 提交门禁

- [x] 独立安全检查 agent 复审通过（第一轮 FAIL；第二轮 **PASS WITH NOTES**，见第 6 节）。
- [x] 清单与验证文档按第一轮审查结果更新。
- [x] 仅在通过后本地提交（不推送远端）；提交范围仅限上述实现/资源/测试/文档，排除 `AgentluoChat-Lite.zip` 与运行期数据（`feat/agentluochat-lite` 本地提交，提交后工作区仅剩未跟踪的用户原始规格包）。

## 6. 独立安全检查记录

- 第一轮（2026-12-20，`security-audit` subagent，只读）：**FAIL**。
  - Medium-1：目录包 NTFS junction 可绕过 `is_symlink()` 读取归档外文件 → 已改为 `os.scandir + lstat + FILE_ATTRIBUTE_REPARSE_POINT` 拒绝并加 junction 回归测试。
  - Medium-2：TTS 返回 URL 可驱动回环/私网/元数据请求且共享客户端自动跟随重定向 → 已改为独立禁重定向下载客户端、HTTPS 公网地址解析校验、逐跳校验、Content-Type 与流式 40MB 限制，并加 SSRF 回归测试。
  - Medium-3：Lite 备份只校验外层 manifest，未验证 SQLite 实际 schema/完整性及 settings 引用语义 → 已加入只读 `integrity_check`、表/列/schema_version/外键检查、媒体记录与归档成员一一对应校验、settings 白名单/类型/参考音频白名单/禁止密钥字段校验，restore 前再次校验，并加坏备份回归测试。
  - Low-4：备份暂停不完整 → 已加 Core 写命令保护、Chat pause guard、取消后台维护与活跃任务检查，并加测试。
  - Low-5：日志过滤未覆盖 traceback → 已改为最终输出层 `RedactingFormatter`，并加测试。
  - Low-6：远端错误文本落盘 → 已统一 `redact` 后再写入验证状态/错误消息，并加测试。
  - Low-7：文档/报告/NOTICE/WAV 元数据含本机路径 → 已脱敏文档与报告、更新 NOTICE、剥离参考 WAV 元数据块并扫描资源。
  - Low-8：清单不一致/规格缺口/旧资源 → 已补全五项偏好注入动态与日记、摘要/画像/近期上下文排除只读旧消息、移除 19 个未用旧提示词、重写 8 项触摸清单、更新清单与验证文档。
- 第二轮（2026-12-20，同一 `security-audit` subagent，只读复审）：**PASS WITH NOTES**。确认第一轮 3 个 Medium 全部闭合、Low-4/5/6/7/8 功能已修复；复跑 `pytest -q -p no:cacheprovider` 27 passed、ruff All checks passed，独立探针确认 junction 拒绝、WAV 仅 `fmt `/`data` 块、文档资源无本机路径、未发现真实密钥。
  - 复审 Low-1：Lite 校验媒体记录未强制 `rel_path` 唯一 → 已修复（`_validate_lite_members` 拒绝重复媒体相对路径、`snapshot_lite_backup` 拒绝重复路径并加重复媒体回归测试）。
  - 复审 Low-2：已在执行中的异步命令可能越过暂停 → 已补强：`set_avatar` 在读取与保存后检查暂停并清理刚写入的头像记录，`verify_model` 在暂停时拒绝写入验证状态，`ChatService.send_image` 在保存媒体后检查暂停并清理，导入/恢复同样要求无待处理聊天/图片任务并先取消后台维护。
  - 复审 Note-3：未使用通话 ASR 文本 → 已删除 `resources/prompts/call_asr_instructions.txt`；`NOTICE.md` 已注明动态/日记提示词也按规格加入偏好变量。
  - 复审 Note-4：日记偏好断言不足 → 已在 `test_tasks.py` 保存全部五项偏好并断言日记提示词包含称呼/关系/表达风格。
  - 复审 Note-5（保留风险说明）：TTS 下载 URL 已校验 DNS 解析结果但 httpx 连接时会再次解析，理论上存在 TTL=0 的 DNS rebinding 窗口；已阻断明文 HTTP、字面量私网/回环/元数据、重定向与 `file:`，该理论边界在验证记录中如实保留。

## 7. 2026-12-21 修正清单

- [x] 保留原 11 项问题快照；逐项列出实现、回归与门禁。五类维护性改动包括共享文本和 SQLite 逻辑、封装私有状态、清除无用代码、统一配置规则、拆分长流程。见[验证记录](agentluochat-lite-verification.md#8-2026-12-21-修正记录)。
- [x] 旧档案兼容：聊天库 v1 在迁移前生成 `chat.sqlite.v1.bak`，事务增加独立通话结果字段；备份失败中止迁移，迁移失败回滚。Lite 封装保持 v1，旧包可恢复；`test_storage.py` 覆盖上述路径。记忆库和设置未升版。
- [x] [第一阶段](agentluochat-lite-gate1.md)第二轮通过；候选装配失败时的客户端资源管理追加 5 项聚焦回归，已纳入整合测试。
- [x] 第二轮修订后整合：`tests/agentluochat` **266 passed in 130.86s**；覆盖入口的 Ruff、编译与 `git diff --check` 通过。临时安装根显式指定 Qt 插件路径后，真实原生 Live2D [截图](verification/agentluochat-lite/remediation/smoke-native.png)与[报告](verification/agentluochat-lite/remediation/smoke-native.json)已复核，退出码 0；单实例另由专项测试覆盖。
- [x] [第二阶段](agentluochat-lite-gate2.md)第三轮独立复审通过：启动和退出、切档失败恢复与过期命令、最小化和托盘、动态草稿。生产引擎与 Qt 窗口探针确认，界面仍显示旧档案时的索引确认不会应用到新档案。
- [x] 复核 `git status --short --branch --untracked-files=all` 和 `git diff --cached --name-status`：`HEAD` 保持 `1299fb1` 快照不变，暂存区为空，原始规格 ZIP 仍未跟踪，旧实现与资源无改动。
- [x] 独立发布检查通过（对 `ca88979..1299fb1` 差异与本轮候选）：未发现运行数据、密钥材料、个人信息或本机用户路径；样例密钥均为占位值；旧实现、原始 ZIP、临时产物和 `.slim` 进度文件未纳入。
- [x] 按依赖顺序分项提交，每项提交仅含本单元文件并通过 `git diff --cached --check`；随后用户 2026-12-22 明确授权，仅推送 `feat/agentluochat-lite` 到 `origin`，不改 `dev`、不强推、不建 PR 或 Release。
- [ ] 发布前另验：真实模型、实机音频、干净机器构建、跨机恢复和资源再分发许可。本次离线通过不代表上述项目通过。
