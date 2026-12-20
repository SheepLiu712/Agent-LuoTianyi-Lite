# 来源与许可说明

AgentluoChat-Lite 是独立实现的本地桌面程序，参考并选择性复用了
[`SheepLiu712/Agent-LuoTianyi`](https://github.com/SheepLiu712/Agent-LuoTianyi)
`dev` 分支 `62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d` 中 MIT 许可的部分提示词、人设设定、语气映射、
回复解析协议、归档校验思路与 Live2D 模型资源（上游根 `LICENSE` 保存在 `LICENSE.upstream`）。

## 随包资源来源

- `resources/prompts/*.json`、`resources/persona/*.json`：取自上游 `server/res/agent/` 的提示词与人设（仅保留新实现实际使用的 7 个 JSON，已移除未被引用的旧通话/采集/学歌/城市漫步等提示词）；
  其中 `reply_agentluo.json`、`singing_selection_agentluo.json` 为本项目按规格改写（移除学习歌曲、非家人关系限制等旧规则），`diary_prompt.json`、`dynamic_reply_prompt.json` 已加入统一当前偏好上下文变量。
- `resources/live2d/`：取自上游 `client/res/live2d/`（模型 `models/luo/`、`interface_config.json`）以及上游旧界面背景图。
- `resources/gui/`：取自上游旧桌面客户端的界面图标与气泡素材。
- `resources/prepared_speech/`、`resources/tts/reference_audio/`：取自旧项目本机资料目录的预制触摸语音与参考音频（8 个预制触摸 WAV；10 个参考 WAV 及 `lrc.json`；参考 WAV 已剥离携带旧制作工程路径的元数据块，仅保留 PCM 音频）。
- `resources/song_pack/`：由 `tools/build_song_pack.py` 从旧项目本机资料库的 `knowledge_db.db`（3,414 条歌曲资料）
  与 `sing_song/luotianyi/songs` 中的 `66CCFF`、`纯蓝` 生成：只读 `catalog.json`、`knowledge.json`、逐段裁剪并统一音量的 WAV 与 `build_report.json`。
- `resources/licenses/`：上游随附的 Live2D Cubism 与第三方许可原文。

**发布前必须确认**：上述角色形象、声库/参考音频、预制语音、歌曲资料与裁剪音频的权利归属与可再分发范围，
尚未由项目方逐项取得书面确认；本工作副本仅用于本地实现与安全检查，不代表已获公开分发授权。
请勿在未核对许可前公开发布或商业使用这些资源。

## 第三方许可

- **Live2D Cubism Core / SDK**（`live2d-py` 内置及随包模型）：遵循 Live2D 专有/开放软件许可；原文见 `resources/licenses/`。
- **PySide6 / Qt**：LGPLv3/GPLv3/商业授权；Qt Multimedia 使用 FFmpeg（LGPL）等组件。
- **PyOpenGL**：BSD 许可。
- **httpx、Jinja2、NumPy、Pillow、ChromaDB** 等：遵循各自开源许可。
- **soundfile / libsndfile**（仅制包工具需要）：遵循各自开源许可。

## 数据与隐私

- 本程序不含账号、登录、录音、麦克风、实时通话、自动学歌、下载、百科采集或自动更新功能。
- 模型密钥只以 Windows DPAPI 加密保存在本机 `data/secrets/`，绑定服务地址；不会写入日志、备份或随包资源。
- 导入、预览、查看旧记录、播放本地音频不调用模型；模型调用只会发生在本机所配置服务地址的对应用途。
- 本项目不提供任何形式的担保；外部模型服务的可用性、费用、条款与生成内容合规由使用者自行确认。
