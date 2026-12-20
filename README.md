# AgentLuo Lite

独立、单人、本地优先的 **洛天依** 桌面伴侣 —— 基于 [SheepLiu712/Agent-LuoTianyi](https://github.com/SheepLiu712/Agent-LuoTianyi) 的 `dev` 分支（`62009fe`）重新整理的 **Lite 版**。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-lightgrey.svg)
[![GitHub](https://img.shields.io/badge/GitHub-jinyiwei2012%2FAgent--LuoTianyi--Lite-181717?logo=github)](https://github.com/jinyiwei2012/Agent-LuoTianyi-Lite)

> 仓库地址：<https://github.com/jinyiwei2012/Agent-LuoTianyi-Lite>（默认分支 `dev`）

- **没有账号系统、注册、邀请码、JWT、管理台或远程服务器连接**
- **不启动本地 HTTP/WS 服务、不监听任何端口**（单一应用 + 单一 Python 引擎线程；QtWebEngine 会拉起一个渲染辅助进程 `QtWebEngineProcess.exe`）
- **TTS 全部走 API**：同时支持 OpenAI 兼容 `/audio/speech` 与原生 GPT-SoVITS `api_v2.py`（并兼容旧版 `api.py`），不再加载本地 GPT-SoVITS 模型
- **记忆方案 B**：SQLite 正本 + OpenAI 兼容 `/embeddings` 语义召回 + 关键词 BM25 风格双路 RRF
- **全部世界任务保留**：不再凌晨定时/轮询，改为**每个自然日严格在当天首次启动时并发执行**；当天失败的任务在后续启动时重试，成功的不重复；跨日不重启不自动触发；保留手动「立即刷新」
- **上游除账号/远程通讯外的用户功能全部保留**：见下方功能清单；需要外部密钥/重型资源的功能会明确提示缺项

> 详细调研与架构取舍见 `docs/research/`、`docs/plan.md` 与 `AI_DECISIONS.md`。

---

## 1. 快速开始

环境：Windows 10/11 x64，Python 3.10+（已在 Windows 11 x64 + Python 3.10.21 + PySide6 6.9.2 下验证）。

```powershell
git clone -b dev https://github.com/jinyiwei2012/Agent-LuoTianyi-Lite.git
cd Agent-LuoTianyi-Lite
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
python -m luotianyi
```

如果使用已有的 conda / 虚拟环境，激活后把 `python` 换成对应解释器即可。首次安装 PySide6 体积较大，请耐心等待下载；Live2D 模型与舞台资源已随仓库提供，无需另外下载。

首次启动会：

1. 创建数据目录 `%APPDATA%\AgentLuo-Lite`（可用 `--data-dir <目录>` 或环境变量 `AGENTLUO_LITE_HOME` 覆盖）
2. 打开原生桌面窗口（左侧为本地网页界面，右侧为 Live2D 舞台），显示两条欢迎语
3. 在后台检查当天世界任务（只检查这一次；不注册任何世界任务定时器）

### 命令行参数

| 参数 | 说明 |
|---|---|
| `--data-dir <目录>` | 覆盖用户数据目录 |
| `--smoke` | 启动后自动验证 QWebChannel 桥 + Live2D 加载 + 表情切换，然后退出（返回码 0/1） |
| `--screenshot <png>` | 冒烟结束时保存窗口截图 |

### 配置模型（必须）

打开桌面端「设置」页填写，或直接编辑 `%APPDATA%\AgentLuo-Lite\config.json`。所有模型都使用 **OpenAI 兼容接口**：

| 用途（`providers.*`） | 默认基址 | 默认模型 | 说明 |
|---|---|---|---|
| `chat` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `glm-5.2`（可改任意兼容模型） | 主对话，流式 `/chat/completions` |
| `assist` | 继承 `chat` 的 `base_url`/`api_key` | `qwen3.8-flash` | 摘要、画像、动态、日记、城市漫步、世界任务等 |
| `embedding` | 继承 `chat` | `text-embedding-v4`，`dimensions: 1024` | 记忆语义召回 `/embeddings` |
| `vision` | 继承 `chat` | `qwen3-vl-plus` | 图片理解（`image_url` data URI） |
| `audio` | 继承 `chat` | `qwen3.8-omni-flash` | 语音理解（`input_audio`） |
| `realtime` | `wss://dashscope.aliyuncs.com/api-ws/v1/realtime` | `qwen3.5-omni-plus-realtime` | 实时通话（Qwen Realtime，模型名必须含 `realtime`） |

`api_key` 只保存在本机 `config.json`；界面只显示「已设置/未设置」，留空保存会保留旧值，不会回传、写日志或进入导出备份。`assist`/`embedding`/`vision`/`audio`/`realtime` 未单独填写 `base_url`/`api_key` 时自动继承主对话设置。

### 配置 TTS

「设置 → TTS」页选择后端：

**A. OpenAI 兼容 `/audio/speech`**
- `base_url`（如 `https://api.openai.com/v1`、本地兼容服务）、`api_key`、`model`、`voice`、`response_format`、`speed`
- 可选 `tone_voices`：按语气（`happy`/`tender`/`sad`/`angry`）覆盖音色
- 请求：`POST {base_url}/audio/speech`，`{model, input, voice, response_format, speed}`

**B. 原生 GPT-SoVITS**（远程/本机运行的 GPT-SoVITS 服务，不是内嵌模型）
- `api_version`：`v2`（`api_v2.py`）或 `legacy`（旧版 `api.py`）
- `base_url`（默认 `http://127.0.0.1:9880`）、`ref_audio_path`、`prompt_text`、`text_lang`、`prompt_lang`、`text_split_method`、`media_type`、`speed_factor` 等
- `api_version=v2`：`POST {base_url}/tts`，JSON 字段 `text/text_lang/ref_audio_path/prompt_text/prompt_lang/text_split_method/media_type/streaming_mode/speed_factor/top_k/top_p/temperature`
- `api_version=legacy`：`GET {base_url}/api/tts`，参数 `text/text_language/refer_wav_path/prompt_text/prompt_language/cut_punc`（自动使用 `legacy.*` 或顶层同名字段）
- 可选 `tone_refs`：按语气（`happy`/`tender`/`sad`/`angry`）覆盖参考音频与参考文本

合成按句并发（`tts.concurrency`，默认 2），结果缓存在 `data/audio/`；文字始终先显示，TTS 失败不会阻塞聊天，界面提供「重试」。

---

## 2. 功能清单

| 功能 | 说明 |
|---|---|
| 文本聊天 | 流式 SSE 回复、按标点分句、`[语气]正文` 协议、括号动作仅显示不朗读、新消息打断上一轮并保留已交付前缀 |
| Live2D 舞台 | 复用上游 `assets/live2d/`（Cubism Web / pixi）；表情随回复切换、音频播放时口型驱动、触摸命中经 QWebChannel 回传 |
| 语音 TTS | 双后端 API（见上）、按句并发、缓存、自动播放、试听、重试 |
| 记忆（方案 B） | 原文轮次写入（用户/角色两侧、来源幂等）、SQLite 正本、后台向量索引（OpenAI 兼容 embedding）、关键词 BM25 + 向量 RRF 融合、同轮补全、近期去重、预算截断提示；embedding 查询失败自动降级为关键词并明确标记 |
| 摘要与画像 | 超阈值滚动摘要（保留最近 N 条，版本校验）；用户画像只采信用户原话、`correct/add`+引文校验、200 字上限、抽取式压缩；后台维护不阻塞聊天 |
| 相处偏好 | 称呼/表达习惯/相处愿望直接保存；相处约定提议经辅助模型审核（无模型时进入待审核，不静默生效）；生效内容与规则注入提示词 |
| 动态 / 评论 / 日记 | 用户发动态与评论、角色动态与幂等回复、未读红点；私密日记（前一天素材、不可评论、幂等 source） |
| 图片输入 | 本地选图/粘贴 → Pillow 校验与压缩 → 本地媒体库；配置视觉模型时生成 `[一张图片]:描述` 进入上下文，未配置仍可保存与显示并标注无法识别 |
| 语音消息 | 录音（16k WAV）→ 本地媒体库与回放 → 配置音频模型时转写/情绪/声音描述；未配置保留消息并标注 |
| 演唱 | 兼容上游曲库格式（`songs/歌名/歌名.json` + `.cleaned.mp3`/`.mp3`）；`/唱 歌名`、聊天意图选歌、曲库缺失登记愿望清单（`metadata.json` 兼容上游）；唱段按最久未唱轮换；QMediaPlayer 切片播放 |
| 自动学歌 | 保留任务与愿望队列；`world.tasks.auto_song_learner.{resource_dir,song_learner_dir,credential_file}` 指向上游 `run_song_workflow.py` 与 1.5GB 模型 + `qqmusic-api-python` 凭证后以子进程运行（`[SEGMENT]`→LLM 分段→`[RESULT]`→`new_song` 事件 + 学会新歌动态 + 记忆）；缺组件时任务返回明确失败原因且不影响其他功能 |
| 实时通话 | 进程内直连 Qwen Realtime（`session.update`、PCM16 16k 上行、VAD 打断取消回复、`lookup_call_memory` 函数调用、文本输出 + 本地 TTS 24k PCM 播放、时间提醒、挂断摘要与 `call_records`）；缺 key/TTS 时按钮给出具体原因 |
| 城市漫步 | 高德地理编码/周边搜索/步行路线/地点详情 + LLM 选址/见闻/动态文案；报告 JSON 原子写回、`travel` 事件、城市漫步记忆、角色动态 source 幂等；概率抽样未中记为业务跳过，缺 Key 记为失败可在当天后续启动重试 |
| B站官方动态同步 | 拉取空间动态、cookie 文件可选、已见去重缓存、LLM 解析活动并回退规则、事件库按标题+日期（±2 天）去重 |
| VCPedia 新歌知识 | 抓取当年模板解析歌名 → 逐曲抓取 wikitext 启发式提取简介/歌词 → `knowledge_songs` 表 + 歌曲语义记忆；已收录跳过 |
| QQ 凭据刷新 | 未配置凭据时业务跳过；有凭据且安装 `qqmusic-api-python` 才尝试刷新，未临期不请求 |
| 过期事件清理 | 清理非周期/非 user 来源的过期事件（软删除，幂等） |
| 首次欢迎 / 主动发言 / 事件提醒 | 首次欢迎两条；空闲计时+热度概率的主动话题；到期事件每日每事件一次提醒 |
| 数据备份 | 自有 `agentluo-lite-data` v2 ZIP（含媒体、sha256 校验）；Markdown/TXT 阅读副本；预览、合并导入、替换导入前自动备份；清空数据前自动备份 |
| 头像 / 主题 / 托盘 | 本地头像上传/恢复、浅色/深色/跟随系统、字号/音量/语速、关闭到托盘与单实例锁 |

---

## 3. 世界任务首次启动语义

- 8 个任务：`bili_dynamic_fetcher`、`dynamic_interaction`、`diary`、`citywalk`、`song_knowledge`、`auto_song_learner`、`qq_music_credential_refresh`、`expired_event_cleanup`。
- 调度表：`world_task_runs(local_date, task_key, status, attempts, last_error, started_at, finished_at, detail_json, outcome)`。
- 应用启动时 `WorldScheduler.check_on_startup()` 只调用一次：按本地自然日（默认 `Asia/Shanghai`）并发执行 `status` 不存在 / `failed` / `running`（视为上次崩溃遗留）的已启用任务。
- 任务返回 `Outcome`：`success`（含业务性 `Outcome.skipped`，例如城市漫步概率未中、没有待学愿望、无待处理动态）当天视为完成不重试；`failed` 或抛异常写入失败原因，当天后续启动时重试。
- **没有**午夜定时、4 点定时或 240s/21600s 轮询；进程跨日不重启不会触发；次日首次启动开启新一轮。
- 手动「立即刷新」绕过当天 `success` 状态并单飞（同一任务不在两个协程中同时执行），同时更新当天记录。

---

## 4. 数据目录与隐私

默认 `%APPDATA%\AgentLuo-Lite\`：

```
config.json                 配置与 API Key（本机明文 JSON，请勿分享）
data/agentluo-lite.db       单一 SQLite（WAL）：消息、记忆、动态、事件、媒体索引、世界任务记录等
data/media/<id>/            图片/语音/头像文件
data/audio/                 TTS 缓存
data/singing/luotianyi/     曲库（songs/ + metadata.json，可改 singing.resource_path）
data/citywalk_reports/      城市漫步报告 JSON
backups/                    导出与替换/重置前自动备份
logs/agentluo-lite.log      轮转日志（不记录 API Key）
cache/webengine/            QtWebEngine 持久化存储与缓存
```

- 无 `user_id` 隔离列、无账号、无登录、无远程同步。
- 密钥字段：`providers.*.api_key`、`tts.openai.api_key`、`world.tasks.citywalk.amap_key`（以及可选的 `bili_dynamic_fetcher.cookie_file`、`auto_song_learner.credential_file` 文件）。
- 导入格式：仅接受 AgentLuo Lite 自身导出的 `agentluo-lite-data` v2；上游服务端 `agentluo-data` 归档会被明确拒绝（字段映射不同，未实现兼容导入）。

---

## 5. 架构

```
PySide6 主线程（luotianyi/desktop/）
  QApplication / MainWindow / QSystemTrayIcon / QMediaPlayer / QFileDialog / 单实例锁
  QWebEngineView(assets/ui) + QWebEngineView(assets/live2d)
  QWebChannel "bridge"：request/response + event 推送（白名单方法）
        │ asyncio.run_coroutine_threadsafe / Qt 跨线程信号
引擎线程（luotianyi/engine.py）
  Engine.dispatch(method, params) → ChatService / MomentsService / MemoryService /
  MaintenanceService / PreferencesService / SingingService / MediaStore /
  CallService / TransferService / WorldScheduler / ProactiveService
  ├─ attachments/表达解析（reply_text.py，移植自上游 MIT 实现）
  └─ 世界任务（luotianyi/world/）
本地数据：SQLite + 文件
```

目录速览：

```
luotianyi/
  __main__.py  engine.py  config.py  app_paths.py  prompts.py  reply_text.py  tts.py
  chat.py  memory.py  maintenance.py  moments.py  preferences.py  proactive.py
  core/        db.py llm.py events.py activity.py timeutil.py jsonutil.py
  world/       scheduler.py tasks_core.py tasks_more.py
  features/    media.py singing.py transfer.py call.py
  desktop/     app.py bridge.py audio.py
assets/
  ui/          index.html style.css app.js
  live2d/      上游 Live2D 页面/JS/模型（许可见 NOTICE.md）
  prompts/ persona/ prepared_speech/ licenses/
tests/         93 个离线测试
docs/          plan.md research/ verification.md
scripts/       check.py smoke_desktop.py package.ps1
```

---

## 6. 验证

在项目环境中执行（本轮验证环境：Windows 11 x64、Python 3.10.21、PySide6 6.9.2）：

```powershell
python scripts\check.py                 # compileall + pytest
python scripts\smoke_desktop.py         # 真实桌面窗口：桥就绪 + Live2D 加载 + 表情调用 + 零监听端口
```

本轮验证结果（2026-12-20，详见 `docs/verification.md`）：

- `pytest tests`：**93 passed**
- `compileall luotianyi scripts`：通过
- 桌面冒烟：`bridge_ready=true`、`live2d_loaded=true`、`expression_result="ok"`，进程树（`python.exe` + `QtWebEngineProcess.exe`）**无本地监听端口**；真实屏幕截图确认聊天界面与 Live2D 形象正常显示
- 启动时世界任务真实发起了 VCPedia 请求并完成任务（见证据记录）；其余外部服务（LLM/TTS/Embedding/高德/B站/QQ/实时通话）仅在离线 Mock 契约测试中验证，**尚未用真实密钥/账号验证**（见下）

### 未验证 / 已知限制（如实列出）

- **真实外部服务**：LLM、Embedding、OpenAI TTS、GPT-SoVITS 服务、VLM/音频模型、高德、B站、VCPedia、QQ 音乐、Qwen Realtime 均未在真实凭据/账号下做端到端验收。
- **语音与通话硬件**：麦克风采集与实时全双工在自动化会话中未验证；音频解码/播放仅 `QMediaPlayer` 播放与 PCM 转换有离线测试/探针。
- **自动学歌重型流程**：仅验证了任务编排与子进程协议（Mock worker），真实 MSST/MSAF/LLM 分段、1.5GB 模型与 QQ 登录未运行。
- **打包**：`scripts/package.ps1` 未执行（本机未装 PyInstaller）；真实冻结产物未验证。
- **上游 v2 归档导入**：未实现字段映射兼容（会明确拒绝并提示使用 Lite 导出的 ZIP）。
- **Live2D 在无 GPU / RDP 环境**：依赖 WebGL；本机真实桌面与默认 GPU 路径验证通过，`--disable-gpu` 不可作为默认（会令 Live2D 失败）。无 GPU 时的静态立绘降级页面尚未实现。
- **多模态理解提示词**：VLM 请求结构按上游字段实现（`image_url` data URI、`input_audio`），真实供应商兼容性未验证。
- **VCPedia 解析**：Lite 使用启发式 wikitext 提取（不是上游完整 40KB 解析器），规则覆盖有限；以真实站点结果为准需人工核对。

---

## 7. 许可与致谢

见 `LICENSE`、`LICENSE.upstream`、`NOTICE.md`、`assets/licenses/`。特别提醒：Live2D 模型为「火爆鸡王」发布、非商业用途免费使用；Cubism Core 为 Live2D 专有许可；洛天依 IP 与声库权利不归本项目所有。

感谢上游 [Agent-LuoTianyi](https://github.com/SheepLiu712/Agent-LuoTianyi) 项目及所有贡献者。

- 本项目仓库：<https://github.com/jinyiwei2012/Agent-LuoTianyi-Lite>
- 上游仓库：<https://github.com/SheepLiu712/Agent-LuoTianyi>（基准 `dev@62009fe`）
