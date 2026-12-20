# 来源与许可说明

AgentLuo Lite 是独立项目，不是上游仓库的分支代码拷贝。它参考并选择性复用了
[`SheepLiu712/Agent-LuoTianyi`](https://github.com/SheepLiu712/Agent-LuoTianyi) `dev` 分支
`62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d` 中 MIT 许可的提示词、人设设定、语气映射、
Live2D 舞台页面与部分协议/校验逻辑（上游根 `LICENSE` 已原样保存在 `LICENSE.upstream`）。

- `assets/prompts/*.json`、`assets/persona/*.json`：来自上游 `server/res/agent/`，保留其原文。
- `assets/live2d/`：来自上游 `app/public/live2d/`（`live2d.html`、`js/`、`models/luo/`、`mouth_value_proj.json`）。
- 回复解析、语气映射、画像校验合并、压缩提示词等逻辑为本项目重新整理实现，注释中标注了上游来源。

## 第三方许可（重要）

- **Live2D Cubism Core / SDK**：`assets/live2d/js/live2dcubismcore.min.js`、`cubism4.min.js` 遵循 Live2D 专有/开放软件许可；
  上游许可证原文保存在 `assets/licenses/`（CubismCore.md、CubismSDK.md、CubismNOTICE.md）。
- **洛天依 Live2D 模型**：上游说明为「火爆鸡王」发布、非商业用途免费使用（见 `assets/licenses/RESOURCES.md`）。
  角色形象与模型素材的权利不归本项目所有；商用或公开再分发前请自行确认授权。
- **洛天依 IP 与声库**：本项目不包含任何 GPT-SoVITS 声库、训练模型、预录音频或受版权保护的歌曲音频。
- **VCPedia 内容**：新歌知识采集来自 VCPedia，按其 CC BY-NC-SA 3.0 CN 等条款使用；采集到的数据仅保存在用户本机。
- **PySide6 / Qt**：LGPLv3/GPLv3/商业授权；Qt WebEngine 内含 Chromium 与 FFmpeg（LGPL）等第三方组件。
- 其他 Python 依赖遵循各自许可证。

本项目不提供任何形式的担保；真实外部服务（LLM、TTS、Embedding、高德、B站、VCPedia、QQ 音乐、实时通话）的可用性、费用、条款与内容合规由使用者自行确认。

