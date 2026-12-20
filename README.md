# AgentluoChat-Lite

独立、单用户、本地优先的 Windows 桌面聊天程序，按 `docs/spec/AgentluoChat-Lite/` 的规格实现
（原项目数据一次性导入、长期回忆、动态/私密日记、主动发言、朗读与固定曲库）。

- **形态**：PySide6 Widgets 桌面窗口 + 原生 Live2D（`live2d-py`），单一 Python 进程与进程内事件循环；不启动本地服务、不监听端口。
- **边界**：不含账号/登录/麦克风/录音/实时通话/自动学歌/外部采集/自动更新/主动普通动态；动态检查仅对用户新帖或新评论回应。
- **数据**：安装根目录下 `data/` 本地保存；密钥使用 Windows DPAPI 加密并绑定服务地址；备份、日志、缓存与索引分离。
- **分支**：`feat/agentluochat-lite`。仓库里保留的 `luotianyi/`、`assets/` 与 `tests/test_*.py` 属于此前 `dev` 旧实现参考，新的安装入口与测试以 `src/agentluo_lite/`、`tests/agentluochat/`、`tools/` 为准。

> ⚠️ 随包资源（Live2D 模型、参考音频、预制触摸语音、固定歌曲资料与两首裁剪唱段）来自旧仓库/上游，**公开分发前需逐项确认许可与权利**，详见 [`NOTICE.md`](NOTICE.md)。本分支当前仅保留在本地，未提交、未推送。

## 快速开始（开发/本机运行）

环境：Windows 10/11 x64、Python 3.10、PySide6 6.9+、PyOpenGL、ChromaDB 1.x、`live2d-py` 0.6.0（Windows）。

```powershell
# 在已安装依赖的 conda 环境（示例：agent）中
$env:PYTHONPATH = "src"
python -m agentluo_lite
# 或者安装为可编辑包后
python -m pip install -e ".[dev,tools]"
agentluo-lite
```

`python -m agentluo_lite` 默认把仓库根（或 PyInstaller 可执行文件所在目录）作为安装根；`--root <目录>` 或环境变量 `AGENTLUO_CHAT_ROOT` 可覆盖。
首次启动可选择：空白起步、导入原项目 v2 完整包、恢复 Lite 整档备份（之后只要档案仍为空，也可在设置→档案与备份中重新进入导入）。

> 没有模型密钥也能启动、查看历史、管理档案与设置；此时输入框会提示先配置聊天模型。

## 模型配置

在「设置 → 模型与朗读」中：

- **百炼一键配置**：填写 API Key（以及 TTS 需要的业务空间编号，可选），按默认配置六类模型：
  | 用途 | 默认模型 |
  |---|---|
  | 聊天 | `glm-5.2` |
  | 功能（点歌判断/选曲、摘要、画像、动态回复、日记） | `qwen3.8-flash` |
  | 图片理解 | `qwen3-vl-plus` |
  | 语音合成（TTS） | `qwen-audio-3.1-tts-next`（`{workspace}.cn-beijing.maas.aliyuncs.com` 百炼音频生成接口） |
  | 文本向量化 | `text-embedding-v4` |
  | 检索重排 | `qwen3.7-text-rerank` |
- **手动配置**：逐用途填写兼容 OpenAI 接口的地址、模型名和密钥（TTS 为百炼音频生成，重排为 DashScope rerank 接口）。
- **保存 ≠ 验证**：保存只记录配置并清空旧验证状态；点“验证（可能计费）”才会发真实请求。失败不会自动切换服务、模型或密钥。
- **密钥**：以 Windows DPAPI（CurrentUser）加密保存于 `data/secrets/secrets.json`，并与服务地址绑定；修改地址会移除旧密钥，只有填入新密钥才会重新保存。界面从不回显密钥，日志过滤常见令牌格式。换电脑需重新填写密钥。

## 功能速览

- **聊天与图片**：文字/图片聊天；选图即发（原图原字节入档，识图使用内存中压缩副本）；同一批消息按“新输入后 1 秒 / 最近打字后 10 秒 / 选图最长 60 秒”等待并等全部图片理解完成；首段正式显示前新输入、打字或开始选图可取消未交付生成并把未消费消息并入下一批；首段显示后普通输入不可撤销；已显示段先写入历史并更新界面/表情，有声音时必须等实际播放结束（或停止/失败）才交付下一段；未显示草稿不落库、不进记忆/备份；停止/进托盘会取消本轮余下声音，余下文字继续显示且不补播；失败图片保留原位并标记，只有失败图片时不生成回复。
- **朗读与点唱**：首次启用 TTS 会先说明上传参考音频与台词、可能计费与临时文件处理，确认后才开启。手动/自动朗读、点唱片段、触摸预制音和历史语音共用同一播放器；关自动朗读不影响点唱与手动回放。曲库为只读固定包：询问会唱什么只介绍能力；点名会唱的歌会播放已校验唱段、同步歌词与唱歌表情；只有资料的歌明确不能唱，不学习、不下载、不承诺。音频缺失不会自动重新合成。
- **主动发言**：沉默 30 秒、热度半衰期 60 秒、阈值 0.5；新有效输入恢复一次机会，关闭开关取消机会，重开不重建；驻留/托盘静音只提示，不自动合成或播放。
- **动态**：约每 240 秒检查待处理用户帖/评论；天依对原帖和评论都可回复或明确不回复，状态区分为已回复/明确不回应/处理失败；失败不伪装沉默且不无限重试；新内容进入记忆与是否回复分开记录；旧帖与新评论分离处理（导入的旧帖只读、已读、不追评，但用户在旧帖下新发的评论仍会正常处理）。
- **私密日记**：按北京时间；当天 22 点起、当天正式已显示消息（排除只读/未显示草稿）达到 50 条且未尝试时冻结当日材料生成一次；写成后当天不追加、不可评论、按目标日期幂等；当晚未写成且最终达标，仅次日首次启动或持续运行跨零点补试一次，第三天起不补；导入/恢复本身不触发写作。
- **长期回忆**：`memory.sqlite` 正本 + Chroma 本地向量 + BM25 关键词 + DashScope 重排。未启用/未配齐/未建索引/版本不符/损坏/建立中时明确不可用，但历史、摘要、画像照常工作。首次启用、恢复备份后、更换向量模型时需用户确认再后台建立索引（稳定快照 → 补齐期间新增 → 核验后切换）；更换重排模型无需重建向量。退出不自动续跑付费建索引任务。索引建立后新增的正本条目仍可被关键词命中，重建时补齐向量。
- **偏好**：关系/称呼/表达风格/性格特点/补充背景五项保存后从下一次生成生效，统一注入聊天、主动发言、动态回复与日记；历史/摘要/画像不覆盖当前偏好。
- **原项目 v2 导入**：只接受 `agentluo-data` v2、`scope=all` 的 ZIP 或同结构目录；仅空档案（仅填过模型配置仍可）；校验 manifest/data/媒体哈希、归属、评论父链、记忆引用与动态材料；预览取消或失败不占机会；导入后旧消息/旧动态/旧评论/通话记录只读，媒体原件与通话概要保留，称呼（`nickname`/`address`）与表达风格（`speaking_style`/`expression`）映射到偏好，关系留空；全程不调用模型；成功导入或恢复过后关闭入口。
- **Lite 整档备份/恢复**：ZIP 内 `manifest.json` 列出格式、两库版本、路径、大小与 sha256；用 SQLite 一致性快照与固定媒体原件；只含聊天库、记忆库、设置与关联媒体（含头像）；排除密钥、缓存、索引、日志、随包资源。恢复前只读校验与预览，确认后写入全新档案目录并原子切换 `current`，失败保留旧档；恢复后需用户确认才重建索引。
- **托盘与退出**：首次关窗说明仍在后台运行并驻留托盘、静音；托盘可返回或明确退出。退出会停止播放、取消生成与调度、本地记录已显示段并标记未答复的待处理/中断消息，不调用摘要/画像模型；重启不自动续答、不补发主动消息。单实例互斥，重复启动会唤起已有窗口。

## 本地数据布局

```
<安装根>/
├─ resources/                     只读随包资源（模型、提示词、参考音频、歌曲包等）
└─ data/
   ├─ current                    当前档案版本名的原子指针
   ├─ profiles/<version>/
   │  ├─ chat.sqlite             聊天、轮次、摘要、画像、动态、已读、通话记录、日记状态
   │  ├─ memory.sqlite           长期记忆正本与分片
   │  ├─ media/                  原图、头像、导入的历史语音等原件
   │  └─ settings.json           非敏感设置（模型地址/名称、偏好、开关、头像引用）
   ├─ secrets/secrets.json       DPAPI 加密密钥（绑定服务地址，不进备份）
   ├─ indexes/<version>/         Chroma 索引与 index_meta.json（可重建，不进备份）
   ├─ cache/<version>/tts/       朗读合成缓存（可清理，不进备份）
   ├─ logs/app.log               脱敏本地日志
   └─ ui_state.ini               首次引导/托盘提示已读标记
```

## 验证与测试

```powershell
python -m pytest -q                         # 默认运行 tests/agentluochat（离线模拟后端）
python tools/build_song_pack.py --knowledge-db <knowledge_db.db> \
    --songs-dir <sing_song/luotianyi> --output resources/song_pack \
    [--song <目录名> ...] [--max-songs N]
python -m agentluo_lite --root <临时安装根> --smoke \
    --smoke-out <报告.json> --smoke-delay 2200   # 真实桌面/Live2D 冒烟截图
```

- `tests/agentluochat/`（27 个测试）覆盖：档案与 DPAPI、六类模型配置/验证/换地址丢密钥、分段交付与实际播放门控、新消息插入、首段前取消合并、图片批处理与失败排除、打字等待、停止/托盘静音、主动发言机会与衰减、长期记忆索引生命周期/损坏/重排变更/删除同步、动态回复/不回应/失败/记忆分离与完整偏好注入、日记阈值/幂等/不可评论/次日补试/第三天不补、点歌缺失包与完整流程、制包工具裁剪校验、v2 归档校验/一次性导入/旧帖新评论、Lite 备份恢复往返与损坏包拒绝，以及 TTS 下载 SSRF 防护/目录 junction 拒绝/日志 traceback 脱敏/备份暂停/伪造 Lite 备份拒绝等安全回归。
- 真实付费模型、音频输出设备、PyInstaller 构建与跨机恢复未在离线测试中执行；相关状态与实际验证证据见 `docs/agentluochat-lite-implementation-checklist.md` 与 `docs/agentluochat-lite-verification.md`。

## 发布构建（未在本轮执行）

本轮环境未安装 PyInstaller，因此未生成可执行发布目录；已提供 `scripts/build_agentluochat_windows.ps1` 与入口脚本 `scripts/launch_agentluochat_lite.py`，发布前需在干净的 Windows 构建机安装依赖后执行 PyInstaller onedir 构建（`resources/` 打包进 `_internal/resources`，冻结运行时由 `_MEIPASS/resources` 回退读取）。
入口：`agentluo_lite.__main__:main`；只读数据：`resources/`；请勿把 `data/` 打包进分发物。

## 目录结构（新实现）

- `src/agentluo_lite/`：核心（`core.py` 装配与命令、`chat.py` 时序协调、`memory.py` 长期回忆、`model_client.py`、`settings.py`、`secrets.py`、`moments.py`、`tasks.py`、`singing.py`、`maintenance.py`、`storage/`）。
- `src/agentluo_lite/desktop/`：仅此层依赖 Qt（窗口、设置、原生 Live2D、播放器、桥接线程、脱敏日志）。
- `tools/build_song_pack.py`：离线歌曲包制包工具（构建期解码/裁剪/统一音量/校验；运行时只读产物）。
- `docs/spec/AgentluoChat-Lite/`：规格原文；`docs/agentluochat-lite-*.md`：计划、验证与提交前检查清单。
- `AI_DECISIONS.md`：实施中的待定决策记录。
