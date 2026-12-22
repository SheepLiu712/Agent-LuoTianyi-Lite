# AgentluoChat-Lite 实施验证记录

日期：2026-12-20 初版，2026-12-21 更新（Asia/Shanghai）。

分支：`feat/agentluochat-lite`。**当前工作区证据见[第 8 节](#8-2026-12-21-修正记录)**。第 1–6 节保留初版实测记录，第 7 节为 `1299fb1` 的问题快照；本轮修正未提交、未推送。

Python：conda `agent` 环境解释器（3.10.21，PySide6 6.9.2，PyOpenGL 3.1.10，ChromaDB 1.5.9，live2d-py 0.6.0）

## 1. 自动化测试（全部通过）

命令：

```powershell
python -m pytest -q --tb=short
```

结果：`27 passed`（`tests/agentluochat/`，使用离线 `httpx.MockTransport` 模拟模型/TTS/重排服务，不消耗真实额度）。

| 文件 | 数量 | 覆盖内容 |
|---|---:|---|
| `test_core_chat.py` | 5 | 安装根/档案布局与 DPAPI 绑定、六类模型保存与验证分离/换地址清密钥、逐段交付必须等实际播放完成、旧回复播放中新消息立即可见但延后回答、首段交付前打断合并去重 |
| `test_memory.py` | 2 | 长期回忆状态机（disabled/unbuilt/ready/mismatch/error/corrupt）、稳定快照建索引、召回链路（向量+BM25+重排）、仅换重排不重建、新增正本仍可用关键词、删除同步向量、损坏检测 |
| `test_archive.py` | 4 | 原项目 v2 `all` 预览/取消/导入（不调用模型）、媒体/通话/记忆/偏好映射、旧动态只读已读与旧帖新评论正常处理、坏包/范围/父链/环/媒体篡改/路径穿越拒绝、已有个人数据禁止导入、Lite 备份往返/损坏包拒绝/整档替换/索引需确认重建/不含密钥与缓存等 |
| `test_tasks.py` | 3 | 动态回复/明确不回应/失败独立状态与不无限重试、记忆写入与回复分离、功能模型未就绪保持 pending；日记 49→50 条门槛与 22 点触发、写成后不追加、不可评论、并发幂等；次日只补一次、第三天不补 |
| `test_singing.py` | 4 | 缺曲库时诚实不可唱不下载；会唱什么只回答不播放；显式点歌文本+`<sing/>`+预裁剪片段+逐行歌词+唱歌表情；曲库外/只有资料时不播放且提供固定知识；制包工具裁剪/校验/排除；真实随包歌曲包契约（2 曲 11 段，逐行时间边界、音频时长、3414 条资料） |
| `test_more_chat.py` | 4 | 选图即发与原图字节保留/压缩副本识图/失败图片排除；打字窗口延迟与取消前批；点停止/驻留托盘停音保留文字且不补播、托盘触摸静音、前台触摸预制音；主动发言半衰期单次机会、关闭取消机会、重开不重建、新输入恢复一次 |
| `test_security.py` | 5 | TTS 返回音频 URL 的 SSRF 防护（仅 HTTPS/公网 IP、禁止内网/回环/元数据/非 HTTP、重定向逐跳校验、失败不发出内网请求）；目录归档拒绝 NTFS junction；日志异常 traceback 完整脱敏；远端验证消息脱敏入 settings；备份暂停拒绝写命令/活跃回复期间拒绝备份；Lite 备份拒绝 0 字节数据库、非法/越界参考音频、夹带密钥字段与未引用媒体 |

其它检查：

```powershell
python -m ruff check src/agentluo_lite tools tests/agentluochat
# All checks passed!
python -m compileall -q src/agentluo_lite tools
# exit 0
```

## 2. 真实桌面 / 原生 Live2D 冒烟

命令（临时安装根，复制 `resources/`，使用真实 Win32 窗口与原生 GL；仅 `--root` 指向临时目录）：

```powershell
$env:PYTHONPATH = "<repo>\src"
python -m agentluo_lite --root <临时目录> --smoke --smoke-out <临时目录>\smoke-report.json --smoke-delay 2400
```

结果（见 `docs/verification/agentluochat-lite/smoke-report.json`，截图 `smoke-main.png`）：

- `ok=true`、`ready=true`、`screenshot_ok=true`，窗口逻辑尺寸 `1180x760`（截图 `1770x1140`，DPR 1.5）。
- `native_live2d=true`、`live2d_ready=true`，模型表达式 12 个（含 `sing`、`moemoe` 等），实际渲染出洛天依模型，非静态占位。
- `tray_available=true`（系统托盘创建成功）；`packaged_songs=true`（随包歌曲列表/知识库读取成功）；`models_ready` 均为 `false`（未填写密钥时的诚实状态）。
- 日志写入 `data/logs/app.log`（脱敏过滤器；窗口关闭与核心退出流程执行完成，退出码 0）。

## 3. 桌面端到端界面冒烟（模拟后端）

脚本驱动真实的 `MainWindow`、`EngineThread`、`SettingsDialog`、`MomentsDialog` 与 `Live2DWidget`，模型/TTS/重排用 `httpx.MockTransport` 模拟（临时安装根，不联网）：

- 主窗口启动、`save_one_key` 后通过设置接口保存 embedding 维度、发送文字并收到分段回复，历史气泡/表情/底部对话气泡出现（`ui-main-chat.png`）。
- 设置对话框打开，五个标签页可渲染：模型与朗读（`ui-settings-models.png`）、偏好与头像、主动发言与长期回忆（`ui-settings-memory.png`）、档案与备份、缓存与使用说明。
- 动态对话框打开并发布新动态，列表/详情刷新（`ui-moments.png`）。
- Live2D 触摸命中：在模型上网格点击能返回 `头 / 手 / 身体` 三组（旧模型文件无 `HitAreas`，改用 `HitPart` 实测命中点 + 固定角色布局分类，避免“触摸无反应”）。
- 结果：`docs/verification/agentluochat-lite/ui-sim-report.json` 显示全部步骤通过。

说明：以上为临时目录运行与模拟后端结果；未使用真实付费 API，也未用真实音频输出设备验证“可听声”的播放终点（核心用可注入 `playback_ended` 验证时序，UI 播放器用 QtMultimedia 的 `EndOfMedia/error` 事件回报）。

## 4. 随包歌曲资源

- 制包工具：`tools/build_song_pack.py`（独立运行；构建期用 `soundfile` 解码/裁剪/归一化，产物只读）。
- 本机生成命令：`python tools/build_song_pack.py --knowledge-db <旧库> --songs-dir <旧歌曲目录> --output resources/song_pack --song 66CCFF --song 纯蓝`
- 实际结果：`counts.songs=2`、`counts.segments=11`、`counts.knowledge=3414`、`audio_bytes=41,588,548`、`ok=true`；其中 `66CCFF` 8 段、`纯蓝` 3 段；被排除的唱段（`66CCFF#9` 歌词行时长非法）记录在 `resources/song_pack/build_report.json`。
- 许可提示：歌曲资料、裁剪音频、参考音频、预制语音与 Live2D 模型均来源于旧项目本机资料/上游，已在 `NOTICE.md` 标明 **公开分发前需确认授权**；本轮仅本地保留。参考音频 WAV 已剥离载有旧制作工程路径的 `LIST/bext/iXML/_PMX` 元数据块（仅保留 `fmt `/`data` PCM 音频，时长/格式未变），并已从资源中移除 19 个新实现未使用的旧功能提示词、重写 8 项的触摸语音清单。

## 5. 未在本轮验证 / 已知限制

1. 真实阿里云百炼模型（聊天/功能/视觉/TTS/向量/重排）联网调用与付费验证：没有可用密钥，未执行；请求形状与错误边界由 MockTransport 覆盖。
2. 真实音频设备出声、QMediaPlayer 在目标 Windows 机器上的编解码表现：只验证了界面创建、事件连接与模拟播放结束；未实机听音。
3. PyInstaller onedir 发布构建：本机未安装 PyInstaller，未构建；已提供 `scripts/build_agentluochat_windows.ps1` 与入口脚本，发布前需在干净构建机验证（含 `live2d_py` 原生 DLL、Chromadb/Chromium 资源收集）。
4. 跨机恢复：Lite 备份/恢复在同机临时目录验证；另一台电脑恢复与密钥需重新填写仅由设计保证，未实机验证。
5. 旧 `tests/test_*.py` 与 `luotianyi/` 为 `dev` 旧实现保留参考，不作为本分支入口或默认测试；`pyproject.toml` 已切换为 `src/agentluo_lite` 与 `tests/agentluochat`。
6. 资源可再分发范围（尤其歌曲/参考音频/预制语音/模型）尚待项目方确认，见 `NOTICE.md`。
7. TTS 下载 URL 已限制为 HTTPS 公网地址并逐跳校验重定向/内容类型/大小；校验时解析 DNS 结果后由 httpx 连接时重新解析，理论上仍存在极窄的 DNS rebinding 窗口（需攻击者控制 TTS 服务返回域名且 TTL=0），已在清单安全记录中如实保留。

## 6. 独立安全审查

独立 `security-audit` subagent 两轮只读审查：第一轮 FAIL（NTFS junction 目录包越界、TTS 下载 SSRF/自动重定向、Lite 备份未验证实际 SQLite/settings 语义等 3 个 Medium 与若干 Low）；修复并新增 `test_security.py` 后第二轮 **PASS WITH NOTES**，3 个 Medium 全部闭合，复审 Low 项（媒体路径唯一、在途暂停检查、未使用 ASR 文本、日记偏好断言）也已补强，仅保留 TTS DNS rebinding 理论边界说明。审查期间未发生任何提交或远端推送。

## 7. 从根提交到当前 HEAD 的 P0–P3 问题复审

> 本节保留 **2026-12-20、HEAD `1299fb1` 的审查快照**；以下数量、描述与代码行号属于修正前状态，不是当前工作区仍有 11 项未修复的声明。2026-12-21 修正证据和当前门禁状态见第 8 节。

审查范围：初始提交 `be2a8b9830bc9d5727733dd6b71c1154464ae2c2` 至当前 `HEAD=1299fb1fdeaa673a591a15ad52581815aa63b907`。只计当前仍存在、且违反已确认 Lite 规格或仓库检查规则的问题；已修复项与重复表述不计。

| 级别 | 问题数 | 说明 |
|---|---:|---|
| P0 | 0 | 未发现当前仍存在的 P0 级阻断问题 |
| P1 | 1 | 备份时定时写入可能尚未结算 |
| P2 | 9 | 规格/功能缺陷，见下文 |
| P3 | 1 | Ruff 硬错误；维护性观察与工具链提示另列，不并入问题总数 |

**计入问题总数：11 项**（10 项规格/功能问题 + 1 项 Ruff 错误）。现有验证记录中的 27 项测试通过是有限范围证据，不代表下列未覆盖的规格场景也通过。

### P1：高优先级

1. **备份没有等待动态和日记在途写入结束。** SPEC 第 225 行要求暂停定时写入并等待当前写入结算。`core.py:216-248` 只在动态/日记循环开始工作前检查 `_paused`；`core.py:655-665` 的备份只检查聊天任务并取消聊天维护，没有等待这两个循环。日记在 `tasks.py:212-216` 先把机会标为已使用，再等待模型，期间备份可能拍下未完成状态。影响是备份内容可能与任务的最终发布状态不一致。

### P2：规格与功能缺陷

1. **模型验证的迟到结果可能被记到新配置上。** `Core.verify_model` 在网络验证 `await` 返回后直接调用 `set_verification`（`core.py:423-433`）；手动保存新配置会清除旧验证状态（`settings.py:283-296`），但验证结果没有绑定配置版本或地址（`settings.py:329-332`）。`EngineThread.invoke` 为每条命令单独投递协程（`desktop/engine.py:83-96`），因此验证请求等待网络时仍能保存配置。旧配置的验证结果可能显示为新配置已验证，违反 SPEC 第 53、129 行的配置归属要求。
2. **导入的通话记录没有查看入口。** 旧通话结果、时长和概要被写入 `call_records`（`storage/archive.py:883-912`），但当前核心/UI 没有查询和展示路径；数据库侧除存在性统计外没有读取接口（`storage/chat_db.py:355-363`）。因此 PRD 第 103、155 行要求的只读通话记录无法查阅。
3. **单实例互斥没有按安装目录隔离。** SPEC 第 192 行要求每个安装目录最多运行一个写入实例。`__main__.py:48-61` 对所有安装根使用固定的 `Local\\AgentluoChat-Lite-SingleInstance` 名称，导致一个安装目录中的程序会阻止另一个目录启动。
4. **后三类模型服务地址没有限制在已适配服务。** SPEC 第 183 行规定聊天、功能和图片理解可配置兼容地址，TTS、向量化和重排只列已适配服务；设置页对六类用途都提供可编辑地址（`desktop/settings_dialog.py:109-120`），`ModelConfigService.save_manual` 也没有针对后三类的服务限制（`settings.py:260-296`）。因此这些能力可被配置到规格未支持的地址。
5. **设置中缺少“刷新历史”操作。** SPEC 第 39-40 行和 PRD 第 112、156 行都要求刷新历史。设置窗口当前只建立五个标签页（`desktop/settings_dialog.py:63-67`）；主窗口的历史操作只有增加分页条数（`desktop/main_window.py:971-982`），没有从本机重新读取历史的显式入口。
6. **点歌前缀会把普通或按心情请求当成歌名。** SPEC 第 187 行要求先识别普通聊天、询问能力、立即点唱和混合意图。`singing.py:211-221` 先用固定前缀提取歌名；例如“唱一首开心的歌”会把“开心的歌”当作曲名，“唱首歌吧”会把“吧”当作曲名，并直接返回 `no_match`，绕过后续功能模型意图识别。
7. **原项目归档没有校验轮次材料引用是否指向真实消息。** SPEC 第 223 行要求轮次引用校验。`archive.py:458-461` 只检查 `materials_json[].message_id` 是非空字符串，没有对照已收集的 `conversations[].uuid`（`archive.py:400-429`）；悬空消息引用因此可以通过预览校验。
8. **头像设置缺少裁剪。** PRD 第 110 行要求头像选择、裁剪和恢复默认。设置页只提供选择/恢复默认按钮（`desktop/settings_dialog.py:360-379`），`Core.set_avatar` 将源图片直接存为头像原件（`core.py:369-386`），没有裁剪操作。
9. **异常中断后的索引无法从界面重新建立。** SPEC 第 221 行要求索引损坏或中断后由用户确认重建。持久化状态仍为 `building` 时，`memory.py:215-218` 报告该状态；设置页据此禁用建立按钮（`desktop/settings_dialog.py:527-530`）。若进程退出后没有活动任务，取消操作也不会重置状态（`core.py:476-481`），用户无法从界面恢复。

### P3：低优先级

1. **Ruff 有 1 条硬错误。** 执行 `python -m ruff check src/agentluo_lite scripts tools tests/agentluochat` 失败于 `scripts/launch_agentluochat_lite.py:2`：`sys` 未使用（F401）。

以下为审查中的维护性观察，不是 Ruff 硬错误，也不计入 11 项问题总数：

- 重复逻辑：代码围栏清理在 `maintenance.py`、`tasks.py`、`singing.py` 重复；两个 SQLite 存储模块也有重复连接与事务封装。
- 模块边界：`core.py` 直接读取 `ChatService` 的 `_current`、`_pending`、`_image_tasks` 私有状态；导入与恢复流程存在重复的暂停/切换代码。
- 未使用代码或状态：例如 `reply_text.py:344` 的 `render_reply_messages`、`chat.py` 中只写不读的状态字段。
- 配置定义散落：模型用途列表和设置字段在多个模块重复维护；增加用途或字段时容易漏改。
- 超长函数：`archive.py:304` 的 `inspect_upstream_v2` 与 `archive.py:731` 的 `import_upstream_into_profile` 承担较多步骤。

**验证提示（不计入问题总数）：** `scripts/check.py:14` 的编译步骤只覆盖旧 `luotianyi/`，没有编译新 `src/agentluo_lite/`。该脚本被清单第 41 行标记为保留的旧基线工具；其显式 `pytest tests` 会收集新测试，因此不把它描述为漏跑新测试。新实现的编译检查仍应使用本记录第 32 行的命令。

## 8. 2026-12-21 修正记录

范围经用户确认扩大为正式 11 项与五类维护性问题，可重组模块并允许兼容旧数据的必要迁移；不提交、不推送、不付费，不碰真实档案、原始 ZIP、旧 dev 参考实现。计划见[修复计划](agentluochat-lite-remediation-plan.md)。

### 正式问题与证据映射

**11 项正式问题均已修正，五类维护性整理已完成。** 核心与存储第二轮、桌面与启动第三轮独立复审均通过。下表对应第 7 节原始编号，结论仅适用于本次工作区及下文所列验证范围。

| 原项 | 修正落点 | 可复核的回归证据 | 当前状态 |
|---|---|---|---|
| P1-1 备份后台写入竞态 | `lifecycle.WriteGate`、完整聊天结算、快照/封包所有权与失败回滚 | `test_archive_lifecycle.py`、`test_chat_gate.py::test_normal_finalize_settles_all_memory_before_backup`、`test_lifecycle.py` 封包/退出用例 | Gate1 PASS |
| P2-1 验证迟到错配 | 冻结 Endpoint、配置/密钥/档案票据、原子保存时作废、恢复清验证 | `test_lifecycle.py` verify/ticket 用例、`test_config_registry.py` | Gate1 PASS |
| P2-2 旧通话无法查阅 | `ChatDB.call_records_page`、`Core.call_records`、`desktop.call_records`；v2 新列独立保留结果 | `test_storage.py` 迁移/分页、`test_lifecycle.py::test_call_records_read_only_page_contract`、`test_desktop_ui.py` 通话分页/跨档案用例 | Gate2 PASS |
| P2-3 单实例跨目录冲突 | `single_instance.InstallIdentity/SingleInstanceGuard` 与对应窗口属性路由 | `test_single_instance.py`：真实 Windows 同根/异根/跨进程/属性路由；`test_desktop_ui.py` 原生托盘恢复 | Gate2 PASS |
| P2-4 未适配服务地址 | `model_registry` 唯一用途/服务策略、运行时保存校验、后三类界面服务选择 | `test_config_registry.py` 正反地址与旧配置恢复、`test_desktop_ui.py::test_models_registry_controls_and_payload_rules` | Gate2 PASS |
| P2-5 缺刷新历史 | 设置→档案与备份→刷新历史；本地读取、气泡复用、事件/请求/档案隔离 | `test_desktop_ui.py` 设置按钮、乱序快照、分页、滚动与播放不变用例 | Gate2 PASS |
| P2-6 自然点歌前缀误判 | 精确曲名快捷路径，心情/随机/混合/取消交给功能模型，选段核验 | `test_singing.py`、`test_chat_gate.py`、`test_chat_lifecycle.py` | Gate1 PASS |
| P2-7 归档轮次悬空引用 | `storage.upstream_archive` 消息/角色映射、轮次与记忆对象来源校验 | `test_archive_refs.py`、`test_storage_gate.py::test_round_materials_reject_other_character_same_owner` | Gate1 PASS |
| P2-8 缺头像裁剪 | EXIF 转置后像素裁剪、受限 PNG 编码、Qt 拖动/缩放预览与取消 | `test_avatar.py`、`test_desktop_ui.py::test_avatar_crop_controls_bounds_exif_and_cancel_vs_confirm` | Gate2 PASS |
| P2-9 索引中断后不能重建 | Core 真实活动状态/构建代次，孤立标记可重建；UI 只对真实任务启用取消 | `test_memory.py` 崩溃/活动/切档用例、`test_desktop_ui.py::test_memory_ui_uses_build_active_and_fences_stale_callbacks` | Gate2 PASS |
| P3-1 F401 | 删除启动包装脚本未使用导入 | 全范围 Ruff | 通过 |

### 维护性整理

- `textutil` 共享 JSON 围栏/meta 处理；日记的不同文本语义单独保留；`SQLiteStore` 统一两库连接和事务封装，保留原嵌套行为并测试。
- Core 通过 ChatService 公开的忙状态、同步静默与完整结算接口协作，不再读聊天私有字段；档案独占和候选服务图分离，SettingsDialog 跨模块刷新改为公开方法。
- 确认调用关系后清理无用函数/状态，不改旧实现/测试；用途、服务、默认值和字段规则集中到 `model_registry/settings_schema`，运行时与备份共用校验。
- 原归档校验/导入按阶段拆到 `archive_support/upstream_archive/upstream_import`；制包、召回与交付按职责拆分。两阶段结构扫描均未发现循环或对旧实现的依赖；第二阶段的行为复审单列于下文。

### 主调度整合实跑

- 修正前基线：27 项通过，junction 子进程输出存在解码线程警告；含 scripts 的 Ruff 为 1 条 F401。
- Gate1 整合：179 项通过；随后自有 HTTP 客户端惰性创建新增 5 项聚焦由主调度复测通过。
- 桌面/启动整合：`agent` Python 执行 `-m pytest tests/agentluochat -o addopts='' -q --tb=short`。首次 213 项，初审修订后 250 项，**第二轮修订后 266 passed in 130.86s**，无上述解码警告。数字为各次完整运行结果，不累加。
- `-m ruff check src/agentluo_lite scripts tools tests/agentluochat` → All checks passed；`-m compileall -q src/agentluo_lite tools scripts/launch_agentluochat_lite.py tests/agentluochat` → exit 0；`git diff --check` → exit 0。
- 迁移与回退：`test_storage.py` 覆盖 v1 旧档案先备份再迁移、备份失败中止、事务失败回滚、结构与版本不符拒绝、旧 Lite 备份恢复后迁移。`chat.sqlite.v1.bak` 只包含迁移前数据，不能替代后续整档备份。Lite 包封装、记忆库和设置均未升版。

### 独立复审与验证边界

- [Gate1](agentluochat-lite-gate1.md)：初审 REVISE，按 16 项受控反例修订；同一 Oracle 第二轮 PASS。构造资源所有权追加补丁已回读和聚焦复测。
- [Gate2](agentluochat-lite-gate2.md)：初审、第二轮均为 REVISE，第三轮独立复审 **PASS**。`test_startup_exit.py`、`test_profile_commands.py`、`test_desktop_profile.py` 独立复跑 24 项通过；`test_desktop_ui.py -k queued` 另有 2 项通过。生产 `EngineThread` 与 Core 探针确认：界面仍显示 A、后台已切到 B 时，旧确认返回 `ProfileChanged`，未在 B 建立索引；切档载入失败时禁止发送，重载可恢复；普通最小化仍能确认播放结束，托盘静音跨档案保留。测试使用模拟模型和音频，不等于实机听音。
- 本机默认 Qt 插件路径不匹配，旧基线与当前均停于 `QApplication` 构造。仅在冒烟子进程指定 PySide6 包内插件目录，用临时安装根复跑生产入口，**exit 0**；`ready/native_live2d/live2d_ready/screenshot_ok/tray_available=true`。本轮[原生截图](verification/agentluochat-lite/remediation/smoke-native.png)显示模型和真实窗口，[脱敏报告](verification/agentluochat-lite/remediation/smoke-native.json)记录退出码、核心停止日志核对结果和截图摘要。未改全局设置；`--smoke` 跳过互斥，单实例另由 Windows 专项测试覆盖。
- 真实付费模型、实机听音、干净机器打包、跨机恢复与资源再分发许可仍未验证。
