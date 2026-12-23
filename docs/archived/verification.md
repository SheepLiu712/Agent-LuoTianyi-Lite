# AgentLuo Lite 验证记录（2026-12-20）

环境：Windows x64，`C:\Users\Administrator\.conda\envs\agent\python.exe`（Python 3.10.21，PySide6 6.9.2），真实交互桌面。
工作区：`C:\Users\Administrator\Desktop\agentluo-lite`，git 分支 `dev`。
上游基准：`SheepLiu712/Agent-LuoTianyi` `dev @ 62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d`（只读临时检出，未改动）。

## 1. 离线自动化测试

命令：`& $py -m pytest tests --tb=short`

结果：`93 passed in 4.49s`

覆盖面（全部为离线/Mock 测试）：

- 配置校验、密钥遮罩/保留/清除、SQLite 建表/WAL/事务回滚、事件总线
- OpenAI 兼容客户端：chat 非流式/流式 SSE/错误/429 重试、embeddings 归一化与校验、vision/audio 请求形状
- 上游提示词/人设加载与渲染；回复协议 `[语气]正文`、括号动作剥离、`<sing/>` 严格协议、语气映射
- TTS：OpenAI `/audio/speech`、GPT-SoVITS `api_v2` `POST /tts`、legacy `GET /api/tts`、语气参考音频覆盖、错误与缓存
- 记忆方案 B：来源幂等/冲突、BM25 关键词、归一化向量点积、RRF 融合、同轮补全、近期排除、预算截断标记、embedding 失败降级为关键词、后台重试/模型变化重建
- 维护：摘要压缩保留近期与版本 CAS、失败保留旧值；画像引文校验/纠正/新增/长度压缩
- 聊天：流式落库、按句并发 TTS 入队、新消息取消上一轮并保留正式前缀、失败兜底不入长期记忆、欢迎语、回顾记忆注入提示词
- 动态/评论/未读/角色幂等回复/记忆索引、相处偏好审核与清除
- 调度器：首次启动并发、同日二次启动跳过成功项、失败项当天重试、业务跳过不重试、异常记为失败、崩溃遗留 running 重试、跨日不重启不触发、手动立即刷新绕过成功且单飞、禁用任务拒绝
- 世界任务 8 类：过期清理、B站动态拉取/解析/去重/缓存（Mock HTTP）、日记（前一日素材/幂等）、动态互动、城市漫步（Mock 高德 + LLM）、VCPedia 解析与任务（Mock）、自动学歌编排（Mock worker + 真实子进程协议测试）、QQ 凭据（缺失/未临期/缺 SDK）
- 媒体：图片校验压缩/存储/data URL/删除，图片理解 Mock，语音理解 Mock 与失败降级
- 演唱：曲库扫描、显式点歌、唱段轮换、愿望清单、LLM 选歌
- 数据迁移：ZIP 导出、Markdown 阅读副本、预览、合并导入去重、清空自动备份、从备份恢复（含媒体）、损坏包拒绝、未确认替换拒绝
- 实时通话：能力检查、`session.update` 载荷、PCM 上行、转写/文本增量/回复完成→TTS、`speech_started` 打断→`response.cancel` + 停止播放、挂断摘要落库
- 主动发言：空闲热度触发、写入 `proactive` 记忆；到期事件提醒并记录 `event_notifications`
- 引擎：装配 8 个世界任务、启动不阻塞、`dispatch` 主流路径、配置热重载

## 2. 编译检查

命令：`& $py -m compileall -q luotianyi scripts`

结果：退出码 0。

## 3. 真实桌面冒烟（含监听端口检查）

命令：`& $py scripts\smoke_desktop.py --screenshot <临时目录>\agentluo-lite-final-smoke.png --json-out <临时目录>\agentluo-lite-smoke-report.json`

结果（退出码 0）：

```json
{
  "ok": true,
  "smoke": {
    "ok": true,
    "bridge_ready": true,
    "live2d_loaded": true,
    "elapsed_ms": 4052,
    "expression_result": "ok"
  },
  "listening_sockets": [],
  "process_names": ["QtWebEngineProcess.exe", "python.exe"],
  "returncode": 0
}
```

- 进程树中 `python.exe` 与 QtWebEngine 渲染辅助进程 `QtWebEngineProcess.exe` 均无 LISTEN 套接字。
- 应用正常运行时的整屏截图（另行探针）确认：左侧网页界面（欢迎语、导航、输入区）与右侧 Live2D 洛天依模型同时显示；观察到底部提示 `世界任务「song_knowledge」完成`，说明首次启动世界任务确实在后台并发启动并真实访问了 VCPedia（数据写入临时数据目录）。

## 4. 未验证与限制

- 真实 LLM / Embedding / VLM / 音频模型 / OpenAI TTS / GPT-SoVITS / Qwen Realtime 供应商接口未用真实密钥验收；仅按协议与 Mock 契约验证。
- 高德、B站（真实 cookie）、QQ 音乐真实账号流程未验收；VCPedia 仅观察了一次真实启动任务完成，内容质量未逐条人工核对。
- 麦克风录音、实时通话全双工延迟/回声、扬声器通知音未在交互桌面实测。
- 自动学歌真实 ML 子流水线（MSST/MSAF/LLM 分段）与模型权重要求未运行；仅 Mock worker 契约测试。
- PyInstaller 冻结产物未构建验证；`scripts/package.ps1` 仅供参考。
- `--disable-gpu` 下 Live2D 不可用（上游页面 WebGL 依赖），无 GPU 降级页面未实现。
- 上游 `agentluo-data` v2 归档导入未实现字段映射兼容（明确拒绝）。

