# agentluo-lite 重型功能调研：Live2D / call.v1 / 演唱与自动学歌 / 图片与语音输入 / 数据迁移

> 调研对象：只读上游 `C:\Users\Administrator\AppData\Local\Temp\agentluotianyi-upstream-readonly`（`origin/dev` @ `62009fe3e29d7aeb68befc4cf24f85aeda6a7e5d`，2026-12-20），以及本机只读资源 `C:\Agent-LuoTianyi\server\res`。下文上游路径相对上游根目录；仅写 `res/...` 时指 `server/res/...`。上游与本地资源均未修改，本任务只落了这份报告。
> 实测环境：`C:\Users\Administrator\.conda\envs\agent\python.exe`（3.10.21）已装 PySide6 6.9.2（QtWebEngineCore/Widgets、QtWebChannel、QtMultimedia、QtWebEngineProcess.exe 均在）、sounddevice 0.5.6（默认输入“麦克风阵列”、输出“扬声器”）、PyAudio 0.2.14、openai/httpx/websockets/numpy/scipy/pillow；**未装 ffmpeg**（pydub 导入即告警找不到 ffmpeg/avconv）。系统 anaconda base（3.14）是 PySide6 6.11.0 且缺 QtMultimedia，不要混用。

## 0. 速览

| 能力 | 上游实现本质 | lite 判断 |
| --- | --- | --- |
| Live2D | 网页版 pixi + Cubism Web SDK，JS 接口由 WebView 注入调用；Godot 端另用 gd_cubism 原生渲染 | **可直接搬网页资源进 Qt WebEngine**，QWebChannel 替代 WebView 注入/回传；模型授权独立于代码 MIT |
| 实时通话 | 仅 Android App + 服务端 `/call_ws`；Qwen Realtime 负责听说（文本输出）、本地 TTS 转 24k PCM、回调式账本与 3 秒重连 | 无服务器版改为**进程内通话控制器直连实时供应商**；强依赖实时 API key，缺 key 必须禁用并说明 |
| 演唱 | 聊天触发，读本地曲库切片 MP3 成 WAV 回放，不走 TTS | 可完全本地保留；需曲库音频与（pydub 解码用）ffmpeg，或改用 QtMultimedia 定时截播 |
| 自动学歌 | QQ 音乐凭证 + MSST 两阶段模型(~1.48GB) + MSAF + LLM 分段，每日 04:00 任务 | **可选安装、默认关闭**；缺依赖只禁用“学歌”，不影响现曲库演唱 |
| 图片/语音输入 | 聊天 WS 上传 → 媒体库 → VLM(qwen3-vl-plus) / Omni 音频模型(qwen3.8-omni-flash) | 保留“本地存原件 + 云端理解”的结构，去掉 WS 分块上传/账号归属；缺 key 可降级保存不识别 |
| 数据迁移 | 个人 v2 归档 `agentluo-data`（ZIP/目录、sha256、scope all/chat/memory），另有 MD/TXT 阅读副本；只认自家 v2 | lite 可做**本地 v2 兼容适配器 + 阅读副本导出**；砍掉 Bearer、跨账号重绑、服务器暂存与回执 |

## 1. Live2D

### 1.1 资源清单与体量

- `app/public/live2d/` 共 **34 文件、6.1 MB**：`live2d.html`（22,211 B，正式页）、`live2d_with_debug.html`（18,333 B）、`live2d copy.html`（13KB，重复副本）、`mouth_value_proj.json`（206 B）；`js/pixi.min.js`（457KB）、`js/live2dcubismcore.min.js`（207KB）、`js/cubism4.min.js`（120KB，pixi-live2d-display 的 Cubism4 构建）；`models/luo/`：`Moc.moc3` 1.07MB、`Textures_.png` 4.41MB、`Physics.json` 54KB、`luo.cdi3.json` 10KB、`model.model3.json`（运行时加载的入口）、`model.model3_copy.json`、`model.json`（旧 Cubism Editor 格式，引用了不存在的 `Motions_Tap*.json`、`luo.motion3.json`，**不要用它加载**），13 个 `expressions/*.exp3.json`、7 个 `motions/*.json`。
- `model.model3.json`：`FileReferences` 列 12 个表情（`fear/angry/moemoe/dumb/normal/like/ease/resonate/sleepy/sad/sing/yanndere`；磁盘上多出的 `excited.exp3.json` 未注册）、7 个动作组（`Tap辫子/Tap左腿/Tap袖/Tap耳机/Tap8/Tap头/倾听点头`）、11 个 `HitAreas`（`辫子,左腿,袖,耳机,8,头,身体,裙子,右腿,左手,右手`，Id 均为 ArtMeshNN）、`Groups.EyeBlink=[ParamEyeLOpen,ParamEyeROpen]`。
- **Godot 端**自带同模型：`client-godot/assets/live2d/` 28 文件 5.33MB，另有 `character.json` 与 `live2d_interface_config.json`（表情映射 + 口型投影 + `touch_meshes`）。移动端 `app/` 则只读 `app/public/live2d/`（`app/shell/MainScreen.tsx` 用 WebView 加载 `live2d.html`）。

### 1.2 驱动链路（`app/public/live2d/live2d.html`、`app/shared/character/live2d_helper.ts`）

- **加载**：`window.PIXI = PIXI`；`new PIXI.Application({view:canvas, transparent:true, backgroundAlpha:0, antialias:true, resolution:devicePixelRatio})`；`Live2DModel.from('./models/luo/model.model3.json',{autoInteract:false})`；`model.eventMode='none'`；启动默认 `normal`；按 `chat/call` 两套比例缩放居中（`setPresentationMode(mode)`）。资产清单由 `collectModelAssetUrls` 预取（`fetch(url,{cache:'force-cache'})`）。
- **目光**：`window.addEventListener('pointermove'|'touchmove')` → `model.focus(clientX, clientY)`；`pointerleave` → `focusController.focus(0,0)`。指针事件用 `clientX/clientY`，模型位置为窗口绝对坐标而非 canvas 内坐标。
- **表情**：上游消息下行 `payload.expression` 是中文命令（如 `微笑脸`），`getExpressionCmd` 用 `LIVE2D_CONFIG.expression_projection`（`app/shared/character/live2d.ts`）：`微笑脸→normal、生气脸→angry、呆呆脸→dumb、害怕脸→fear、难过脸→sad、温柔脸→ease、喜欢脸→like、卖萌→moemoe、唱歌→sing`；也接受直接英文 id。服务端由 `res/agent/persona/llm_tones_mapping.json` 的 `llm_tone_to_l2d_expression`（语气→中文表情）给出。JS `window.setExpression(id)`：`dumb` 时关掉自动眨眼（`model.internalModel.eyeBlink=undefined`），否则恢复；调用 `model.expression(id)` 并立即 `setMouthOpenY(mouthValueProjection[id] || -1)`。投影：`normal/angry/sad/ease=-1`、`dumb/like/moemoe=1`、`fear=0.732`（`-1` 表示交由底层默认闭合）。
- **口型**：`window.setMouthOpenY(value, weight=1)` 直接 `coreModel.setParameterValueById('ParamMouthOpenY', value, weight)`。60fps `requestAnimationFrame` 循环：聊天流播放时从 WebAudio `AnalyserNode`（`fftSize=256`，`getFloatTimeDomainData` 取后 128 点）算 RMS → `target=clamp(rms*25-1, -1, 1)`，以 `weight=0.3` 平滑写入；通话时改由 `window.setCallMouthRms(0..1)` 注入（Android 原生播放器回报的 RMS），`resetCallMouth()` 置零；通话与聊天两路按 `visualOwner` 互斥，谁先写谁持有，停止/归静后 `resetMouth` 把口型复位 `-1`。
- **聊天音频回执**：`window.feedAudioChunk(base64Audio, isFinal, uuid)`：解码 base64；若以 `RIFF` 开头则解析 `fmt`（声道/采样率）并跳过块找 `data`，否则按首包 44100Hz/单声道原始 PCM16 处理；`Int16/32768` 转 Float；WebAudio 预排程（`nextStartTime=currentTime+0.05` 留 50ms 缓冲）；`isFinal` 后最后一段 `onended`（rAF 兜底）触发 `ReactNativeWebView.postMessage({type:'audio_finished',uuid})`；`window.stopServerAudio()` 停止全部源并回 `audio_stopped`。**chat 文本/语音回复与演唱音频都走这一接口**。
- **页面→宿主消息**：`modelLoaded {success,error}`、`mouthAnalysisWindow {sampleRate,samples}`、`touch {touchArea[],timeSinceLastSentTouch,touchCount}`、`audio_finished`、`audio_stopped`。上游宿主在 `app/shell/MainScreen.tsx` / `app/features/chat/useChatLogic.ts` 用 `injectJavaScript` / `window.ReactNativeWebView.postMessage` 对接。
- **触摸**：`model.hitTest(x,y)` 返回 ArtMesh 名，页面 `_hitarea_to_touch` 归一为 **头**（头/辫子/耳机/8）、**身体**（身体/袖）、**腿**（左腿/右腿）、**手**（左手/右手），`裙子` 未映射即忽略；1 秒节流、合并本秒区域与次数，命中时画浅蓝涟漪；页面不自行播放动作（移动端代码中无 `.motion(` 调用）。App `ws_transport.ts` 发 `user_touch`（`touchArea/touch_area`、`click_frequency`、`client_msg_id`）。服务端 `agent/handlers/stimulus/touch.py`：`TouchReactionSkill` 从 `res/agent/prepared_speech/luotianyi/manifest.json`（22 条，含 `touch_voice1..8.wav` 等，部分 `expression` 为空回退 `normal`）挑预制音频，发一条 `EPHEMERAL_REACTION` 的 SAY（瞬时语音+表情），随后单独一条 `RestoreExpression('normal')`；概率由 `agent_runtime.skills.touch_reaction.characters.luotianyi.probability=1.0` 控制。Godot 端动作播放见 `client-godot/src/platform/cubism_avatar_driver.gd` 的 `play_motion(group,index)`。

### 1.3 Qt WebEngine + QWebChannel 落地方案

1. 复制 `app/public/live2d/models/luo/` 与 `js/`、`live2d.html`、`mouth_value_proj.json` 到 lite 资源目录（可丢弃 `live2d copy.html`、debug 页、`model.json`、`model.model3_copy.json`，约 6MB；若只要 AB 测试可用 `live2d_with_debug.html` 不改正式页）。**保留相对路径结构**；最好通过自定义 scheme（`QWebEngineProfile.installUrlSchemeHandler`，如 `l2d://app/`）或 `qrc:` 提供，其次才是 `QUrl.fromLocalFile`，避免含空格/中文路径与 file:// 限制。
2. `QWebEngineView` + `QWebEngineProfile`（显式设置 persistent storage/cache 路径到用户数据目录）；`settings` 打开 `JavascriptEnabled`、`WebGLEnabled`、`LocalContentCanAccessFileUrls`、`PlaybackRequiresUserGesture=false`；`page.setZoomFactor`/固定尺寸随窗口 resize；`page.setBackgroundColor(Qt.transparent)`，容器 `setAttribute(WA_TranslucentBackground)` 或直接用不透明背景。
3. **替代 ReactNativeWebView**：`QWebChannel` 注册 `bridge`（`@Slot(str)`/`@Slot(...)` 暴露 `report(kind, json)`、`emitTouch(...)`）；用 `QWebEngineScript`（`InjectionPoint.DocumentCreation`，`WorldId.MainWorld`）注入 `qrc:///qtwebchannel/qwebchannel.js` 与 30 行胶水代码：`new QWebChannel(qt.webChannelTransport, ch => window.py = ch.objects.bridge);`，并覆写 `window.ReactNativeWebView.postMessage = s => py.report(s)`；或直接为兼容上游 HTML 保留该全局对象，这样 **live2d.html 可少改或不改**（仅把 `window.ReactNativeWebView` 存在性判断保留即可生效）。Python→JS 优先 `bridge` 暴露的方法（页面主动拉取/订阅）或 `page.runJavaScript("window.setExpression('sing')")`；注意 `runJavaScript` 必须回主线程、且只在 `modelLoaded success` 后发送。
4. **推荐把音频播放/口型权威留在 Python**：TTS/演唱用 sounddevice（或 `QtMultimedia.QAudioSink/QMediaPlayer`）播放，按播放缓冲 30–50ms 算 RMS，经 QWebChannel 调 `window.setCallMouthRms(...)`（或 `window.setMouthOpenY(v,0.3)`）；挂断/停止时 `resetCallMouth()`。若想省事，也可让页面继续用 `feedAudioChunk(base64,isFinal,uuid)` 走 WebAudio 自己出声，但要处理 Chromium 自动播放策略（首次用户手势后 `AudioContext.resume()`；探针里看到未手势时告警 `The AudioContext was not allowed to start`）。两路不要同时出声。
5. **实测证据（本机 agent 解释器，离屏 `QT_QPA_PLATFORM=offscreen`）**：① 页面内 `<script src="qrc:///qtwebchannel/qwebchannel.js">` 成功加载，`QWebChannel(qt.webChannelTransport)` 回调到 Python 的 `@Slot(str)` 得到 `DONE qwebchannel=ok`；② `file://.../live2d.html` 能加载 `js/*` 并在 `--disable-gpu` 下 `mouth_value_proj.json response status: 200`；③ 离屏无 GPU 时 WebGL 为 `null`，页面报 `Live2D 初始化失败: Error: Unable to auto-detect a suitable renderer.`（加 SwiftShader 参数后进程异常退出）。**结论：页面/资产/QWebChannel 链路可行，渲染需要在真实桌面（有 GPU/ANGLE）下再验收**；离屏或远程桌面/无 GPU 机器要给静态立绘降级（从模型离线渲染一张 PNG）并保留聊天与语音。
6. 兼容/性能注意：Qt 6.9.2 用 Chromium 自带 WebGL 走 ANGLE/D3D11，远程桌面或虚拟机可能退化为软件渲染（未核实）；`QWebEngineView` 透明背景与输入法组合在 Windows 上偶有闪烁（未核实）；每帧 RMS 推 JS 不宜超过 30–50 次/秒；模型内存约几十 MB，主线程只做 QWebChannel 小消息。

### 1.4 授权与注意事项

- 仓库根 `LICENSE` 是 MIT（覆盖代码）。`app/public/live2d/js/live2dcubismcore.min.js` 属 **Live2D Cubism Core**，按 `client-godot/licenses/CubismCore.md` 为 **Live2D Proprietary Software License**；Cubism SDK 组件为 Live2D Open Software License / 需出版许可（`CubismSDK.md`：最近财年营收 ≥1000 万日元的事业者需 Cubism SDK Release License）。分发要保留 `client-godot/licenses/` 的 `CubismCore.md`、`CubismSDK.md`、`CubismNOTICE.md` 并在“关于/许可”列出 Live2D 链接。
- **模型**：`client-godot/licenses/RESOURCES.md` 写明 `luo` 模型由「火爆鸡王」发布、**非商业用途免费使用**；角色形象/图标沿用该许可，MIT 不覆盖素材。商用、再分发或公开分发前需向原作者/权利人确认（具体授权文本**未核实**，上游仓库未附该模型独立许可全文）。
- `js/cubism4.min.js`、`pixi.min.js` 未在 `licenses/` 找到单独声明（**未核实**；pixi-live2d-display 一般为 MIT，但应以包内 banner/上游仓库为准）。上游 **git 仓库的 `server/res` 不含模型资源**，模型网页也只存在于 `app/public/live2d/` 与 `client-godot/assets/live2d/`；lite 复制时两处模型内容除 `model.json` 等旧文件外基本一致。

## 2. 实时通话（call.v1）

### 2.1 上游现状与协议

- **注意文档滞后**：`contracts/call_v1/README.md` 仍写“尚未接入 call_ws 或生产端点”，但当前代码 `server/src/web/websocket/call_endpoint.py`（`/call_ws`，先鉴权再 `adapter.open(initial_message=...)`）、`server/src/adapter/websocket/call_v1/`（adapter/session/delivery/protocol_translate）以及 `app/features/call/` 已完整接入；`server_runtime.py` 按 `call_transport.enabled` 装配 `CallWebSocketAdapter` 与 `QwenOmniSessionFactory`。Godot 桌面端**没有通话**，只有 Android App 有（`client-godot/README.md` 功能列表无通话）。
- **控制契约** `contracts/call_v1/control.schema.json`（16 种消息）：`call.switch_prepare/switch_ready`（切入通话前挂起/恢复聊天）、`call.start`（带 `seq,client_request_id,character_id,audio{encoding:'pcm_s16le',sample_rate:16000,channels:1}`）、`call.state`（preparing/ringing）、`call.active`（`connected_at_ms`）、`call.hangup`（reason user_hangup/backgrounded）、`call.ended`（outcome connected/cancelled_before_answer/declined、end_reason、active_duration_ms）、`call.resume/call.resumed`（`last_contiguous_client_seq/last_contiguous_server_seq`）、`ack/nack`、`audio.stream_started`（`audio_route:'CALL', stream_id, response_id, encoding:'pcm_s16le', sample_rate:24000, channels:1`）、`playback.completed`、`playback.stop`（`retire_server_seq:{from,through}`, reason user_interrupted）、`playback.stopped`（`stop_seq`）、`error`。`call_id` 必须 UUID，`seq` 1..4294967295；JSON 最大 16384 字节、拒绝重复键。
- **音频帧** `contracts/call_v1/fixtures/audio_frames.json`：15 字节 **大端**头 `version:u8(=1) | route:u8(1=CHAT,2=CALL) | flags:u8(FINAL=1) | stream_id:u32 | seq:u32 | payload_length:u32` + payload；`seq≥1`、`stream_id` 0..2^32-1、单帧 payload ≤16384 字节、PCM16 单声道偶数字节。客户端上行 16kHz 单声道 PCM16，服务端下行 24kHz 单声道 PCM16。

### 2.2 供应商、配置键与请求

- 配置（`server/config/config.json.template`）：`call_transport.enabled=true`；`call_transport.realtime_speech.{enabled:true, api_key:"$QWEN_API_KEY", model:"qwen3.5-omni-plus-realtime", endpoint:"wss://dashscope.aliyuncs.com/api-ws/v1/realtime", max_sentence_silence:500}`；可选 `workspace_id`、`connect_timeout_seconds`(10)、`session_timeout_seconds`(10)、`close_timeout_seconds`(5)、`cleanup_timeout_seconds`(2)、`write_queue_size`(32)、`event_queue_size`(64)、`max_audio_frame_bytes`(65536)。校验在 `infrastructure/config/validation.py::_validate_realtime_speech` 与 `realtime_speech/config.py`：`api_key` 必填且不能以 `$` 开头（未解析占位符）、`model` 必填、`endpoint` 或 `workspace_id` 二选一、`endpoint` 必须 `wss://`、`max_sentence_silence` 200..6000ms；不合法直接启动校验错误。
- **实际生产路径只有 Qwen Realtime Omni**：`realtime_speech/omni.py::QwenOmniSessionFactory.from_mapping` 强制 `model` 以 `qwen` 开头且含 `realtime`，否则抛 `ValueError("通话必须使用 Qwen Realtime 模型")`。连接 `wss://dashscope.aliyuncs.com/api-ws/v1/realtime`，头 `Authorization: Bearer <api_key>`；`session.update`：`modalities:["text"]`、`instructions`（来自 `server/res/agent/prompts/realtime_call_prompt.json` 渲染，内含角色设定/称呼/画像/偏好/历史/召回记忆，要求每次回复“每句以 `[语气]` 开头、1–2 句口语、禁止 `[sing]`”）、`input_audio_format:"pcm16"`、`input_audio_transcription:{model:"qwen3-asr-flash-realtime"}`、`turn_detection:{type:"server_vad", silence_duration_ms:max_sentence_silence}`、函数工具 `lookup_call_memory {query}`；输入 `input_audio_buffer.append {audio: base64}`；开场/安静唤醒用 `conversation.item.create(role:"system", content:[input_text]) + response.create`。模型只出文本增量（`response.text.delta` 等），**语音由本地 TTS 合成**。
- **aliyun / fun_asr 现状**：`realtime_speech/aliyun.py`（Aliyun Qwen-Audio realtime 会话，16k 单声道 PCM 输入，直接收文本/音频事件）与 `fun_asr.py`（Fun-ASR **纯转写**：二进制音频帧 + 句子事件，不生成回复）都在树里，`factory.py::AliyunRealtimeSpeechSessionFactory` 按模型 `fun-asr-realtime*` 选 `inference` 路径、否则 `realtime`（`websocket_url`：`wss://{workspace_id}.cn-beijing.maas.aliyuncs.com/api-ws/v1/{protocol}`），但 `server_runtime` **未使用**该工厂，只装配 `QwenOmniSessionFactory`；`aliyun.py` 的 `_session_update` 还会请求 `output_audio_format:"pcm"`，与当前 `modalities:["text"]+TTS` 路线不同。lite 第一版不要承诺“任意供应商即插即用”，先做 Qwen Realtime（DashScope 协议）；要支持纯 ASR 供应商（Fun-ASR 等）需自写“语音→ASR→文本 LLM→TTS”的替代管道，或在 lite 里定义 `RealtimeProvider` 接口后另实现（未核实这些非生产适配器当前可用性）。
- 相关配置：`stage_manager.call_setup_timeout`（默认 10s）；`stage_manager.call_stage.{time_limit_seconds:默认 1800, time_limit_warning_seconds:默认 30, proactive_idle_seconds, proactive_half_life_seconds, proactive_threshold}`（模板给 5/15/0）；`agent_runtime.omni_prompt_file`（real time prompt）；`agent_runtime.skills.call_summary.llm_module`（挂断摘要模型，模板指向 `qwen3.8-flash`，prompt `call_summary_prompt.json`，≤200 字）；`res/agent/prompts/call_asr_instructions.txt`（专名纠错提示）。

### 2.3 会话语义：VAD / 打断 / 重连 / 结算 / 就绪

- **状态**（`app/features/call/call_state.ts`）：`IDLE→REQUESTING_PERMISSION→(SWITCH_PREPARING)→CONNECTING→PREPARING→RINGING→ACTIVE→ENDING→ENDED|DECLINED|FAILED`；`ACTIVE` 断链进 `RECONNECTING`（`call_transport.ts`：`RECOVERY_WINDOW_MS=3000`、控制重试 `1000ms`、原生结束 `3000ms`、`call.resume` 带游标，服务端重放；`RECOVERING` 时客户端停采集/停播，**不重播开场**；超时 `RECOVERY_TIMEOUT`）。UI 在 `app/features/call/CallScreen.tsx`：状态文案、通话计时、重连提示“不会重复播放开场语音”、挂断按钮、结束原因。
- **服务端 `CallStage`**（`server/src/stage/call/call_stage.py`）：建立阶段 setup 超时→`SETUP_TIMEOUT`；`CallAnswerRequestedHandler` 默认接听；`CallStage.disconnect()` 置 3 秒恢复截止时间，`resume()` 超时→`RECOVERY_TIMEOUT`；`time_limit_seconds` 到点前 `time_limit_warning_seconds` 用固定文案“通话时间快到了，我们很快就要结束啦。”提示后结束；主动发言策略 `proactive_idle_seconds=5` 等用于安静时发“电话刚刚接通…”/“通话短暂安静了…”系统提示让模型开口。
- **VAD 与打断**：Qwen `server_vad` 端上检测；收到 `input_audio_buffer.speech_started` → `CallStage._on_omni_event` 立刻 `_interrupt(item_id)` 并 `_cancel_model_replies()`（撤销本轮回复许可、向客户端发 `playback.stop{retire_server_seq, reason:'user_interrupted'}`、对供应商 cancel；客户端停声并回 `playback.stopped`）；正常放完回 `playback.completed`；`speech_stopped` 记录端点；`conversation.item.input_audio_transcription.completed` 记用户事实。上行音频还要 `ack`，服务端用 seq 窗口/重放（`adapter/websocket/call_v1/_session.py`, `_delivery.py`），`audio_acknowledged/audio_sent` 统计 TTS→ACK 延迟。
- **回复与音频**：模型输出 `[语气]正文` 经 `CallReplySegmentReadyHandler` 按 `llm_tone_to_tts_tone` 与 `llm_tone_to_l2d_expression` 选语气/表情，交给 `Say`（`CallSpeechDelivery(audio_route=CALL, display_in_chat=False, is_ephemeral=True, response_id=...-segment-n)`）；TTS 模块 `speaking/tts_module.py::stream_synthesize_call_pcm_with_tone` 输出 24kHz PCM16 单声道；`speaking/call_pcm.py` 把完整 WAV clip 校验（PCM16 单声道）并用 scipy `resample_poly` 归一到 24kHz；`tts_module` 在 lite 要替换为“TTS API 输出 → 24k/16k 单声道 PCM”的适配器。上游就绪检查 `speaking/skill.py::supports_call_audio` 要求模块有 `stream_synthesize_call_pcm_with_tone`。
- **通话记忆 & 结算**：Omni 可随时调用 `lookup_call_memory` → `LookupCallMemoryHandler` 从长期记忆检索并回填；用户轮次/角色确认回复写入 `ConversationEntry`（`call-turn-N-user`）。挂断后 `CallEndingHandler → FinalizeCall → FinalizeCallHandler`：先 `cognitive_maintenance.maintain(INTERACTION_ENDING)`（画像/记忆压缩等，失败不短路），再 `CallSummarySkill.generate`（LLM 摘要，prompt `call_summary_prompt.json`）写入会话工作概要，失败回退旧概要；`call_sessions/call_maintenance` 落库供历史与迁移。**通话不保存录音**，归档只承诺已保存的结果、轮次时长与概要，不承诺逐字原文（上游迁移文档明确）。
- **就绪门控**：`application/user/call_capability.py` 依序检查 `enabled→trusted_host→provider_ready→call_tts_ready→summary_ready→settlement_ready→stage_binding_ready→character_unavailable→available`；`GET /call/capability`。`trusted_host` 在 `server_runtime.py` 取 `ServerHostContext.supports_single_process_calls`（上游要求单进程可信宿主，未核实具体判定）。App `call_failure.ts` 有 `SERVER_CALL_UNAVAILABLE`、`NATIVE_CALL_UNAVAILABLE`、`RECOVERY_TIMEOUT`、麦克风权限等文案。

### 2.4 lite 单人本地版保留方式

- **定位**：单人本地版没有自建服务器，但实时通话仍要外网模型；“离线”= 不依赖上游账号/自建服务，不是断网可用。**第一版保留 Qwen Realtime 一个可配置供应商**（上表 `call_transport.realtime_speech.*` 改名或原样存本地 `settings`，API key 存本地配置/系统凭据），进程内 `CallController` 直接 `websockets.connect`；**可选**再抽象 `RealtimeProvider` 支持纯 ASR+LLM 组合。上游 `call.v1` 细粒度控制消息/序号/ACK/NACK/重放是**传输层**，进程内版可用直接方法调用保留语义（`start/accept_pcm/interrupt/playback_completed/playback_stopped/hangup/resume/time_limit_warning/finalize`），不必重造 WebSocket 与 15 字节帧；但若要保留 `call.v1` 兼容/单测，可移植 `contracts/call_v1` 的 JSON schema 与 fixture。
- **缺 key / 配置**：启动时校验（模型以 `qwen` 开头且含 `realtime`，key 非空且非 `$` 占位）；不满足时“通话”按钮置灰并给出明确原因，如“实时通话未配置：请在 设置→语音与通话 填写 DashScope API Key 与实时模型（需含 realtime）”；TTS API 未配→“缺少通话语音合成配置”；摘要 LLM 未配→可不阻断通话（降级为不生成摘要，只存时长/轮次）；不解释成“离线也能打电话”。通话设置页：provider（当前仅 DashScope compatible realtime）、base_url/endpoint、model、api_key、`max_sentence_silence`、`time_limit_seconds`、开场/安静主动发言开关（默认开）、摘要开关。
- **UI 需要**：通话按钮/来电态（可选简化：点按即呼叫、无响铃可保留“呼叫中…”）、麦克风权限检查（Windows 设置→隐私→麦克风；sounddevice 打不开设备时报明确错）、通话叠层（状态、计时、挂断、重连提示、失败原因、是否在看 Live2D 通话构图）、结束后的通话记录条目（时长、概要，可点开）。
- **音频能力**：`sounddevice.InputStream(samplerate=16000, channels=1, dtype='int16', blocksize=320|640)` 采集 20–40ms 帧上送；`sounddevice.OutputStream`/`RawOutputStream` 播 24kHz 单声道 PCM16（设备不支持 24k 时重采样到设备采样率）；对端可参考 `app/features/call/call_audio/native_call_audio.ts` 与 `playback_progress.ts`（RMS 推 `setCallMouthRms`、`resetCallMouth`）。TTS API 若返回 MP3/WAV，需要解码后重采样为 PCM16（ffmpeg 或 soundfile/soxr，MP3 解码仍是 ffmpeg 依赖，**未核实**能用纯 Qt 解码流式 MP3 的稳妥方案）。
- **风险/降级**：桌面外放会串音导致 server_vad 误判“用户打断”；建议默认提示戴耳机/支持按键说话，并提供“关闭自动打断（Ptt 或仅手动结束）”降级（需本地 VAD 阈值，未核实效果）。断链恢复：单进程直接重连供应商即可，3 秒窗口可保留；恢复失败自动挂断并保存已得部分记录。挂断后生成摘要（可选）写入本地 `call_records` 并进入记忆/上下文；不保存原始录音。上游本地 TTS 依赖（`res/tts` 1.86GB：`gsv` 1.25GB + `luotianyi` 606MB GPT-SoVITS）在 lite 中**不需要**。

## 3. 演唱与自动学歌

### 3.1 曲库、格式、体量

- 配置 `agent_runtime.skills.singing.characters.luotianyi.{character_name:"洛天依", resource_path:"data/singing/luotianyi"}`。上游发布脚本 `server/scripts/deploy/release/migrate_resource_layout.py` 把 `res/sing_song` 移到 `data/singing`；本机只读 `C:\Agent-LuoTianyi\server\res\sing_song\luotianyi` 即此结构。
- **目录结构**：`songs/<song_id>/<song_id>.json`（`title, lrc_offset, segments:[{description,start_time,end_time,lyrics:[{duration,content}]}], emotion_tags, 可选 aliases`）、`<song_id>.lrc`（时间轴歌词）、`<song_id>.cleaned.mp3`（优先，回退 `<song_id>.mp3`）、可选 `<song_id>.clear.lrc/.llm.lrc/.mp3/.inst.mp3`、`boundary_origin.txt/boundary_inst.txt`、`workflow_status.json`（各步骤布尔：download_song/clean_audio/generate_boundary/generate_clear_lrc/generate_llm_lrc/generate_song_json/sync_output_files，用于断点续跑）。根 `metadata.json`：`{"wished_songs": {name: {safe_name,unified_name,request_count,first_requested,last_attempt,attempt_count,status:"pending|redirected|abandoned|awaiting_audio|learned",failure_reason,redirected_to}}, "recently_learned": [...]}`。
- **本机体量**（只读实测）：`res/sing_song` 585 文件 **575.7MB**（177 个 .mp3：原曲/cleaned/inst；173 lrc、137 json）；`songs/` 87 个目录，**71 首可加载**（json+lrc+音频齐备；51 首有 cleaned.mp3，其余回退原 mp3），共 424 个唱段；`metadata.json` 愿望 69 条（pending 28、redirected 24、abandoned 15、awaiting_audio 2）。示例 `66CCFF.json` 有 9 段（`段落2..段落11`），首段 31.39–46.06s，逐行 `duration/content`。**上游 git 仓库不含这些音频**（`server/res` 仅 agent/admin_ui/user_agreements 小资源）；音频版权/再分发权需自行确认，lite 默认不带，仅支持“导入/指向本机已有曲库目录”。

### 3.2 点歌与合成链路

- 点歌是**普通聊天文本**触发，没有独立 HTTP/UI 面板：`agent/skills/cognitive/singing_decision.py` 用决策模型 `llm_service.available_decision_models.singing_request`（`api_type:"bailian-systemone"`, `endpoint:"$BAILIAN_DECISION_ENDPOINT"`, `model:"decision-model"`, key `$QWEN_API_KEY`；技能键 `agent_runtime.skills.singing_decision.decision.name="singing_request"`）区分普通聊天/仅问能力/立即点歌/混合；`singing_planner.py` 用 `agent_runtime.skills.singing_selection.llm_module`（默认 `qwen3.8-flash`）从曲库快照选歌名（逐字匹配原始目录名）；`SingingSkill.prepare_segment` 在磁盘复核并选“最近最久未唱”的唱段（全部未唱则取第一段）；无匹配时 `request_learning` 记愿望（`SingingWishlist`，`metadata.json` 的 `wished_songs`），多匹配要求澄清。回复模型以独立 `<sing/>` 行标注演唱位置；`SingHandler`（`agent/handlers/action/sing.py`）在 `to_thread` 里 `SingingManager.get_song_segment`：**pydub** `AudioSegment.from_file(mp3)` → 按 `start_time/end_time` 切片（毫秒）→ `apply_gain` 到 `target_dbfs=-26.48` → 导出完整 WAV bytes；随后发 `ExpressionDraft`（如唱歌表情）+ `AudioChunkDraft(framing=COMPLETE_FILE)` + 文本/结束包。Web 端 `feedAudioChunk` 解析 RIFF 后 WebAudio 播放并驱动口型；**TTS 不参与演唱**。
- **lite 保留**：曲库目录可配置（默认 `assets/singing/luotianyi` 或用户指定），首版支持“显式点歌”（如 `/唱 66CCFF` 或 UI 歌单点击）+ 可选 LLM 意图路由（仅当聊天 LLM 配置存在）。播放两种实现：① 沿用 pydub 切片 → 需要 ffmpeg（当前解释器 PATH 上无 ffmpeg，pydub 已告警；可要求用户安装或随包附带，未核实许可/体积细节）；② 用 `QtMultimedia.QMediaPlayer` 播放整首 `cleaned.mp3`，`setPosition(start_ms)` 起播、`QTimer` 到 `end_ms` 停播，免 ffmpeg 解码，音量归一可省（推荐先做）。播放时下发 `sing` 表情与口型（走 Live2D 桥），完毕恢复 `normal`。歌词仅用于上下文/展示，不必逐字对齐。

### 3.3 自动学歌工作流与重型依赖

- 配置 `world.auto_song_learner.{enabled:true, clock_config daily 04:00, songlearner_dir:"src/world/learn_sing_songs/song_learner", songlearner_resource_dir:"res/song_learner", prompt_file:"res/agent/prompts/song_segmentation_prompt.json", qq_credential_file:"config/qq_music_credential.json", qq_credential_refresh_before_seconds:86400, llm_module.llm.name:"qwen3.8-flash"}`；另有 `world.qq_music_credential_refresh`（每 21600 秒续期）。任务 `world/learn_sing_songs/task.py::LearnSingSongsTask` 取愿望 → `auto_song_learner.py::AutoSongLearner._try_learn_one` → 检查 QQ 凭证（无效时尝试生成 `qq_login_qr.png` 供扫码，未核实是否需要人工确认）→ 子进程 `run_song_workflow.py`，总超时 **SL091 20 分钟**。
- **步骤**（`server/src/world/learn_sing_songs/song_learner/run_song_workflow.py` + `src/pipeline/*`）：① `download_qq_song.py` 用 `qqmusic-api-python==0.6.9` 登录凭证搜洛天依并下载音频/歌词（标题不匹配会重定向或中止）；② `clean_music_workflow.py` 用 **MSST 两阶段**：`model_bs_roformer_ep_317_sdr_12.9755`（639MB ckpt，人声/伴奏分离）+ `model_mel_band_roformer_denoise`（`dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt` 913MB，去混响降噪），权重/配置在 `res/song_learner/msst/{pretrain,configs}`；产出 cleaned/inst；③ `msaf_segment_boundaries.py`（内置 `msaf` + scipy 做伴奏结构边界）；④ `make_clear_lrc.py` 生成 `clear.lrc`；⑤ `make_llm_lrc.py` 调 LLM 精修分段（`re_segment_prompt.json`/`song_segmentation_prompt.json`）；⑥ `make_song_json.py` 生成最终 `songs/<name>/<name>.json`；⑦ `sync_output_files` + 校验；错误码 `SL001/SL010/SL020/SL030/SL040/SL050/SL060/SL070/SL080/SL090/SL091/SL092/SL093/SL099`（`ERROR_CODES.md`，stderr `[SONGLEARNER_ERROR] code=...`）；失败写 `abandoned/redirected` 与 `failure_reason`，不自动重试。
- **重型依赖**：`qqmusic-api-python`（需 QQ 账号扫码登录，凭证属敏感信息；上游 `pyproject.toml` 开发组还列 `demucs==4.0.0` 等，但本流实际用 `msst_core` 的 bs_roformer/mel_band_roformer 权重，未见调用 demucs；**是否另有 demucs 路径未核实**）；PyTorch + MSST 推理栈（`torch, torchaudio, librosa, soundfile, segmentation-models-pytorch, pytorch-lightning` 等一长串，上游 `pyproject.toml` 以可选依赖组列出）；MSAF（vendored）；LLM API；本地资源 `res/song_learner` 实测 **1,480.5MB**（两 ckpt + 配置 + `re_segment_prompt.json` + 一个 `.qq_music_credential.json`）。**注意：本机 `res/song_learner/.qq_music_credential.json` 是真实登录凭证，绝不能复制进 lite 仓库/报告/安装包**。
- **可选模块化**：`world.auto_song_learner.enabled=false` 默认关闭；独立 venv/子进程（仅把 lite 的歌曲输出目录与 LLM 配置传入），Web/桌面设置页展示“学歌组件”卡片，逐项自检：`song_learner/run_song_workflow.py` 存在、两 ckpt 存在、`import qqmusic_api`、`import torch`/msaf、凭证有效、LLM 可用。缺任一 → “学歌”按钮禁用并显示具体缺项与修复指引（如“请安装可选组件 song-learner（约 1.5GB 模型，需 PyTorch）并登录 QQ 音乐”），不影响曲库演唱、聊天、通话。愿望登记可保留在 `metadata.json`，仅当组件启用时才排队。LLM 分段若 provider 不支持长 JSON，保留人工分段/仅产出 `clear.lrc` 的降级（未核实其质量）。

## 4. 图片 / 语音输入

### 4.1 图片消息

- **上传协议**：聊天 WS `user_image`；payload `image_base64`（原始 base64）、`mime_type`；消息总帧上限 `max_image_frame_bytes` 默认 8MiB+128KiB（`adapter/websocket/chat/adapter.py`）。App 侧先压缩：`app/features/chat/image_compression.ts` 目标 5.5MB、硬上限 6MB，分阶段缩放（如 2560/0.8 → 2048/0.6 …，PNG 保留透明）；`network_client.ts::sendImage` 读文件转 base64 后提交。
- **服务端入库**：`adapter/websocket/chat/_input.py::_prepare_image` → `PermanentMediaStore.persist_image`（`infrastructure/media/media_store.py`，上限 `max_bytes=6MiB`、`max_encoded_bytes=8MiB`，对应 `infrastructure.media_resolution.{root:"data/media",max_bytes:6291456,max_encoded_bytes:8388608}`）；`image_validation.py`：识别 JPEG/PNG/WEBP/GIF，MPO/TIFF 或多帧 GIF/PNG/WEBP 取主图/首帧（PNG 保透明，否则 JPEG q95）；不信任声明 MIME。落盘 `data/media/<media_id>/{content.bin,metadata.json}`（含 owner/character/kind/mime），`MediaRef` 绑定用户防越权。展示：App `app/features/chat/CachedImage.tsx` 通过 `activeCache().media(message_id,"image")` 拉取并缓存本地显示（`GET /media/...` 路由在 `web/http/routes.py`）。
- **识别**：`agent/skills/cognitive/image_understanding.py::ImageUnderstandingSkill`：解析媒体 → `data:<mime>;base64,<...>` → `llm_service.register_vlm_module("skill.image_understanding.describe", config.vlm_module)` → `message.content = [text prompt, {"type":"image_url","image_url":{"url": dataURL,"detail":"auto"}}]`；配置 `agent_runtime.skills.image_understanding.{vlm_module.vlm.name:"qwen3-vl-plus", prompt_name:"vision_interaction_prompt"}`；模型目录 `llm_service.available_vlms.qwen3-vl-plus.{api_type:"openai", model:"qwen3-vl-plus", api_key:"$QWEN_API_KEY", base_url:"https://dashscope.aliyuncs.com/compatible-mode/v1", can_enable_thinking:false, can_use_json:false, default_params:{temperature,max_tokens,top_p}}`（`infrastructure/models/vlm/interface.py` 是 OpenAI 兼容 `chat.completions`）。结果以 `[一张图片]:<描述>` 注入聊天上下文并持久化。

### 4.2 语音消息（非通话）

- App `voice_recorder.ts`：Android/iOS 录 `.m4a`，AAC-LC、44.1kHz、单声道、128kbps（`durationMs`）。上传走 WebSocket `user_voice` 四阶段 `begin/chunk/finalize/abort`（`server/src/adapter/websocket/chat/_voice_upload_helper.py`）：`MAX_CHUNK_BYTES=48KiB`、`MAX_TOTAL_BYTES=1MiB`、`MAX_CHUNKS=32`，`mime_type="audio/mp4"`、`total_chunks`、`duration_ms`；服务端校验 M4A/AAC-LC 与时长（`infrastructure/media/audio_validation.py::parse_m4a_audio`），分块可续传/去重；`voice_upload.{max_incomplete:128,ttl_seconds:600}`；`VOICE_UPLOAD_BUDGET_MS=15000`（`app/features/chat/message_processor.ts`）。
- **识别**：`agent/skills/cognitive/audio_understanding.py::AudioUnderstandingSkill`：把 M4A 转 `data:<mime>;base64,...` 送 `llm_service.register_audio_model_module` → OpenAI 兼容 `chat.completions`，content `[text prompt, {"type":"input_audio","input_audio":{"data":dataURI,"format":"mp4"}}]`；配置 `agent_runtime.skills.audio_understanding.{audio_model_module.audio.name:"qwen3.8-omni-flash", prompt_name:"audio_understanding_prompt", use_json:true}`；模型 `llm_service.available_audio_models.qwen3.8-omni-flash.{api_type:"openai", model:"qwen3.8-omni-flash", base_url:".../compatible-mode/v1", api_key:"$QWEN_API_KEY"}`。每次 `timeout=20s`、失败重试 2 次（间隔 1s）；期望纯 JSON `{transcript, emotion, sound_description}`（三键必须齐全、值 string|null，transcript 为空时 emotion 必须 null）；两次失败返回 `NOT_UNDERSTOOD`，语音消息仍保存并展示。

### 4.3 lite 简化与降级

- **本地存储与显示**：单人无需 owner/账号隔离；本地 `data/media/<uuid>/{content.bin, metadata.json}`（保留 mime/kind/duration_ms/sha256 校验、原图/缩略图），聊天记录引用 `media_id`；界面直接读本地文件显示图片/播放语音气泡；不必保留 WS 分块上传，改文件选择/粘贴/拖拽、sounddevice 或 QtMultimedia 录音。
- **图片处理**：用 Pillow（已装）做格式探测/EXIF 方向/压缩（≤6MB，最长边 2560 或更小，保留 PNG 透明）；存储原件+展示图可选。识别：调用 OpenAI 兼容 VLM（DashScope `qwen3-vl-plus` 或用户配置的 `base_url/model/api_key`，视觉模型须支持 `image_url` data URI）；**缺配置时**：图片仍可发送并本地展示，消息显示“（未配置视觉模型，无法识别图片）”，或按设置弹窗提示去配置；不阻断聊天。建议配置键（lite 新键，沿用上游语义）：`models.vision.{enabled,base_url,api_key,model,prompt}`。
- **语音处理**：录音后可直接把 WAV（或转 M4A/AAC）存本地；若沿用上游 Omni 音频接口，它固定 `format:"mp4"`，需要 **ffmpeg** 做 WAV→M4A 转码（当前 PATH 无 ffmpeg，需随包或用可选组件；或改配支持 WAV/其它格式的 ASR/Omni provider，**未核实** DashScope Omni 是否接受 WAV input_audio）。可选上游风格 `input_audio` 兼容接口（DashScope qwen-omni 系列），或独立 ASR（需另接，不属于上游消息图片/语音路径）。**缺配置时**：语音气泡仍可本地回放，不生成转写/情绪/声音描述（消息标注“未配置语音理解模型”）；超时 20s、2 次重试后同样降级，不弹错误风暴。配置建议 `models.audio.{enabled,base_url,api_key,model}`。
- **上下文注入**：理解成功后把 `[一张图片]:...` 或转写文本+情绪/声音描述写入该用户消息的“模型可见内容”，原文（图片路径、语音文件）保留供 UI 回放；不要把 base64 写进聊天数据库。

## 5. 数据导入导出（`server/docs/dev/聊天与记忆导入导出.md` 为一手依据）

### 5.1 上游格式与接口

- **v2 原生归档**：`format="agentluo-data"`、`version=2`（整数，仅 v2 接受）；ZIP 或同结构目录包：`manifest.json`（format/version/scope/warnings/各文件 sha256）+ `data.json`（全部业务数据）+ `media/<id>/content.bin`。常量 `server/src/infrastructure/data_transfer/_schema.py`：`MAX_UPLOAD_BYTES=1GiB`、`MAX_EXPANDED_BYTES=2GiB`、`MAX_ENTRY_BYTES=64MiB`、`MAX_ARCHIVE_ENTRIES=4096`、`MAX_RECORDS=100000`；压缩只允许 STORED/DEFLATE，绝不按路径解包；重复键/NaN/非 UTF-8 拒绝；`_archive.py::decode_archive` 校验 manifest 与 payload 一致、媒体路径与 sha256 匹配。`warnings` 报告缺失媒体，媒体行 `path:null, sha256:null` 才允许。
- **范围**：`scope∈{all,chat,memory}`。`chat`：`conversations/contexts`、`media`、`chat_rounds`、`chat_maintenance`、`call_sessions`、`call_maintenance`（`_v2.py` 的 CHAT 常量）；`memory`：`memory_objects`、`memory_acceptances`、`memories`（内容节点）、`dynamic_posts`、`dynamic_comments`、`memory_maintenance`、`profile`（description + preferences 偏好/画像）；`all` 两者并共享身份映射。拒绝公共/角色公开记忆、公共别名、索引投影（`PROTECTED` 与 `PERSONAL={user_private,user_character_private}`）；不迁移账号密码/令牌/模型密钥、公共动态、好感度、服务端路径、客户端 TTS/演唱缓存、管理员别名和全局曲库/歌曲知识。
- **API**（`server/src/web/http/data_transfer_routes.py`；全部 `Authorization: Bearer <message_token>`）：`GET /user/data/export?scope=&format=zip|markdown|txt`；`POST /user/data/import/preview?scope=`（body 为 ZIP 原始字节）→ `{preview_id, scope, counts:{conversations,memories,media}, warnings}`；`POST /user/data/import/commit` body `{preview_id, mode:"merge"|"replace", confirm_replace:bool, status_only?:bool}`；`GET /user/data/backups/{backup_id}`。回执 `{success, committed, failed_phase:"commit"|"index"|null, backup_id, imported/skipped, warnings}`：数据已提交但索引未完成时 `success=false, committed=true, failed_phase="index"`，可用同一 `preview_id` 续跑。`replace` 前先生成完整 v2 备份；`merge` 去重、冲突报错、目标已有上下文时合并记录作为历史展示。导出会解除该账号聊天绑定，交互暂停，存在通话/收尾时返回 409；预览有效期 1 小时。
- **阅读副本**：`format=markdown|txt` 走 `_render.py::render_readable`，输出“AgentLuo 聊天与记忆阅读副本”，含范围、警告、聊天记录（时间/角色/来源/类型/正文/元数据）、上下文概要、长期记忆、画像与偏好、媒体清单；**明确不可用于恢复**。桌面/Android 都可导出 MD/TXT；Godot 端 `client-godot/src/ui/data_transfer_page.gd` 支持 zip/目录包/markdown/txt（`ExportFormat.DIRECTORY`）。
- **外部/旧记录**：上游对用户只开放“本软件 v2 ZIP/目录包”，**第三方聊天文件和未提交的旧第三方预览一律拒绝**；原生 v2 内可以携带旧版写入的 `meta_data._transfer_external`（历史外部记录）与 `_transfer_history_only`（仅历史展示）标记，导入时**原样保留**，并在 `conversation_service.py::_CONTEXT_ELIGIBLE`、通话种子、认知维护/记忆迁移中被排除（`memory_migration/chat.py` 也识别这两个键），即“能展示、不参与活跃推理”。维护者离线迁移 `scripts/migrate_memory_v1.py`（`application/memory_migration/`）是另一条路：读旧业务库/歌曲库生成新库和记忆索引，不是 UI 导入。

### 5.2 lite 单人版保留与简化

- **保留**：① 自产备份（推荐仍用 `agentluo-data` v2 结构：`manifest.json + data.json + media/*/content.bin` 与 sha256），可导出 ZIP；② “阅读副本” Markdown/TXT（直接复用 `_render.py` 语义，增加通话记录章节）；③ 导入前预览（实际范围/条数/警告）、`merge`/`replace` 两模式、替换前自动写一份本地备份文件并可回滚；④ 损坏包/未知版本/路径穿越/超限体积拒绝；⑤ **尽量兼容导入上游 v2 归档**：`scope=chat` 的 `conversations/chat_rounds/call_sessions` 与 `media`、`scope=memory` 的 `memories/profile` 映射到本地单用户库（`user_id/character_id` 统一改为本地唯一用户与 `luotianyi`，原 `source_user_id` 只保留展示/来源注记；`_transfer_external/_transfer_history_only` 保留并继续从推理上下文排除），不认识的字段（如与上游记忆投影/索引有关的表）可忽略并给 warning，或拒绝并说明（建议默认“可识别的部分范围导入 + 明文警告”，先用上游 `server/tests/unit/infrastructure/test_data_transfer_formats.py` 与 `fixtures` 验证解码）。
- **砍掉/简化**：Bearer 鉴权、账号隔离、跨账号身份重绑（`identity*.py`）、服务器 `transfers/` 暂存与 `preview_id` 回执、`call_maintenance`/`memory_maintenance` 等运行态表、index 修复流程、后台索引任务（lite 记忆若用本地 SQLite/FTS 则导入后重建一次或按需懒建）；导出无需暂停 WS，改为暂停当前生成/播放即可；由用户自带备份文件，不设服务器 `backup_id`，改为本地 `backup_path`。若首版不想兼容上游包，则只做自有 v2 结构 + 阅读副本，上游兼容放第二批（工作量 +1–2 人日，主要为字段映射与测试）。
- **验证**：往返（导出→清空数据→导入→逐条比对内容/时间/媒体）+ 破坏性用例（截断 ZIP、改 sha256、改 version=1/3、路径 `../`、重复 JSON 键、超限条目）+ 媒体缺失警告 + merge 去重/冲突 + replace 生成备份并可还原；空库与已有数据两种目标态；含 `_transfer_external` 记录的包导入后可见但不进上下文。

## 6. 优先级、工作量、配置、降级与验证

> 工作量以“熟悉 PySide6 的一名工程师工作日（人日）”粗估，含自测不含 UI 美术打磨；单人 lite 首版建议总工期 2–3 周。

| # | 能力 | 优先级 | 工作量 | 外部/本地配置 | 缺依赖/失败降级 | 验证方式（可核对） |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Live2D 展示+表情+口型+目光+触摸反馈 | P0 | M（2–4d，含 QWebChannel 桥、口型 RMS、触摸上送） | 无外网；模型资源 + 表情/中文映射 + 触摸预制语音（可省） | WebGL 失败→静态立绘 + 文字/语音照常；模型缺失→角色舞台提示 | 真实桌面启动：console 出“Live2D 初始化完成”；`setExpression('微笑脸')`/`sing` 生效；放 3s 音频口型随 RMS 动；点击头/手/身体出 `touch` 事件；断网可用 |
| 2 | 图片输入+视觉理解 | P0 | S–M（1–2d） | `base_url/api_key/model`（默认 `qwen3-vl-plus`） | 无 key→可保存/显示图片但不识别并标注；API 失败→保留图片+错误提示可重试 | 选图→缩略图显示+消息内 `[一张图片]:...`；换错 key 提示；6MB 拒收/压缩 |
| 3 | 语音消息录制+理解 | P1 | M（1–2d） | `models.audio`（默认 `qwen3.8-omni-flash`）+ ffmpeg（如需 m4a） | 无 key/无 ffmpeg→语音可回放不识别并标注；超时 2 次→NOT_UNDERSTOOD | 录 3s 语音→气泡可回放；有 key 时得转写/情绪/声音描述并进入下一轮回复；超时用例 |
| 4 | 演唱（本地曲库、显式点歌，可选 LLM 选歌） | P0–P1 | S–M（1–3d，取决于是否做意图路由） | 曲库目录（用户自备）；可选聊天 LLM | 曲库缺失/空→“尚未导入曲库”；切歌/停止立即静音并恢复 `normal`；无 LLM→仅 `/唱`/歌单 | 点《66CCFF》→从 31.39s 起播至 46.06s 附近停止、嘴型动、表情 `sing`；连点两次按最久未唱换段；无此歌不进演唱 |
| 5 | 实时通话 call.v1（单进程） | P1（第二批首项） | L（4–7d，含重连/打断/挂断摘要） | `realtime.{endpoint,api_key,model}`（Qwen Realtime）+ TTS API + 可选摘要 LLM | 缺实时 key→通话按钮禁用并写明原因；缺 TTS→禁用/提示；缺摘要 LLM→通话可用但无摘要；断链 3s 超时结束并保存记录 | 真机自测：拨通→开场白播报；说话端点后 TTS 出声；插话立即停播并回口型；断网 3s 内恢复不重播开场；到 30min 前提示并结束；挂断后记录含时长/摘要；缺 key 截图提示 |
| 6 | 数据导出/导入（自有 v2 + 阅读副本） | P0 | M（1–2d） | 无外部配置 | 写文件失败/损坏包→清楚报错不破坏现有数据；替换前自动备份可回滚 | 往返恢复后逐项比对；损坏/越权/版本用例；MD/TXT 可读且不含密钥 |
| 7 | 兼容导入上游 v2 包 / 外部只读记录 | P2 | S–M（1–2d） | 无 | 未知字段降级为警告或明确拒绝；`_transfer_external` 记录只展示不进上下文 | 用上游测试构造的 v2 包导入；断言外部标记不进入 LLM 上下文；缺失媒体给出警告 |
| 8 | 自动学歌（可选组件） | P2（默认关闭） | XL（3–6d + 组件 1.5GB 模型与 QQ 登录） | QQ credential、MSST ckpt、独立 venv/torch、LLM key | 缺任一→“学歌”禁用+缺项清单；子进程超时 20min 杀；失败写 `failure_reason`；不影响现曲库 | 依赖自检矩阵；mock 流程测试；真机用一首歌跑通产出 `songs/<name>/{json,cleaned.mp3,clear.lrc,llm.lrc}` 并出现在点歌里；`SL0xx` 错误展示 |

**第一批可验收范围（建议）**：① Live2D 舞台（表情映射、聊天/演唱口型、目光跟随、触摸命中→表情/预制语音/涟漪，含静态降级）；② 图片消息（本地存储/显示 + VLM 理解 + 缺 key 降级）；③ 预置/用户导入曲库的演唱（显式点歌 + 最久未唱轮换 + 可选 LLM 意图）；④ 数据导出/导入（自有 v2 结构、替换前备份、阅读副本）。语音消息理解紧随第一批（M），实时通话作为第二批主打，自动学歌与上游 v2 兼容导入列入后续可选。**第一批不包含自动学歌与通话**，避免被 QQ 凭证/1.48GB 权重/实时 API 阻塞主体验。

**后续可选模块**：实时通话（可再分两步：先 Qwen Realtime 文本输出+TTS+手动挂断，再补 3s 重连、打断账本、主动安静提示、摘要）；语音消息理解；LLM 意图点歌；v2 兼容导入；自动学歌；多供应商 realtime/ASR（需另写适配并逐家验证）。

### 6.1 建议的 lite 本地配置形状（新键名，保留上游语义名便于对照）

```json
{
  "models": {
    "vision": {"enabled": false, "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key": "", "model": "qwen3-vl-plus"},
    "audio": {"enabled": false, "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key": "", "model": "qwen3.8-omni-flash"},
    "realtime": {"enabled": false, "endpoint": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime", "api_key": "", "model": "qwen3.5-omni-plus-realtime", "max_sentence_silence": 500},
    "tts": {"base_url": "", "api_key": "", "model": "", "sample_rate": 24000}
  },
  "call": {"time_limit_seconds": 1800, "time_limit_warning_seconds": 30, "auto_interrupt": true, "summary": true},
  "singing": {"resource_path": "data/singing/luotianyi", "enable_llm_intent": true},
  "song_learner": {"enabled": false, "resource_dir": "res/song_learner", "llm": {"model": ""}}
}
```
（上表 lite 建议，不改上游文件；不建议把 `api_key` 明文写进仓库或随安装包分发，放用户目录配置或系统凭据。）

## 7. 未核实与风险清单

- **Qt WebEngine 实际 WebGL 渲染**未在真实桌面窗口验证（离屏无 GPU 失败）；需在目标 Windows 机器上验收帧率、透明背景、远程桌面降级和首帧时间。`qrc:///qtwebchannel/qwebchannel.js` 与 QWebChannel 往返已实测通过。
- `pixi.min.js`/`cubism4.min.js` 的许可声明、洛天依模型商用/再分发具体条款**未核实**；给用户打包时不要声称模型是 MIT。歌曲 MP3 与 `res/song_learner/.qq_music_credential.json` 都**不得随 lite 仓库分发**。
- 非生产路径的 `aliyun.py` / `fun_asr.py` / `AliyunRealtimeSpeechSessionFactory` 是否可用、是否支持当前模型、协议细节未验证；上游 `ServerHostContext.supports_single_process_calls` 具体判定未核实；`contracts/call_v1/README.md` 状态描述已过时。
- DashScope Omni 是否接受 WAV `input_audio`、TTS API 输出格式/采样率与重采样链、Windows 上外放回声导致 server_vad 自打断的实际表现，均未在本任务中实测；ffmpeg 当前不在 PATH，pydub 无法解码 MP3（仅见告警，未做解码实测）。
- 自动学歌：本地资源里的权重配置对应上游特定版本（`res/song_learner/msst`）；是否必须 GPU、CPU 耗时、QQ 登录/续期在无头界面的可行性未核实。`demucs==4.0.0` 在 `pyproject.toml` 列出但当前 `clean_music_workflow.py` 导入的是 `msst_core`，两者关系未核实。
- 上游 `res/` 里实际部署的目录布局（`res/sing_song` vs 运行期 `data/singing`、`res/tts`、`res/song_learner`）与本机 `C:\Agent-LuoTianyi\server\res` 对照得到；上游 git 仓库只含小型资源，迁移/发布脚本可能另有处理（`server/scripts/deploy/release/`，仅抽查 `migrate_resource_layout.py`）。
