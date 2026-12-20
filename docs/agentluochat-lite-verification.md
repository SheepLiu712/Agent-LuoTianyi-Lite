# AgentluoChat-Lite 实施验证记录

日期：2026-12-20（Asia/Shanghai）  
分支：`feat/agentluochat-lite`（基于 `dev` 旧实现，未提交、未推送）  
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
