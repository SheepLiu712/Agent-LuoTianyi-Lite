# agentluo-lite 原生桌面外壳选型调研

> 日期：2026-12-20｜范围：外壳形态与最小技术验证，不写实现代码、不改上游  
> 上游：`SheepLiu712/Agent-LuoTianyi` `origin/dev @ 62009fe`（只读临时检出）  
> 本机：Windows x64 Console 会话；Python 3.10.21（conda `agent`）；PySide6 6.9.2（QtWebEngine 6.9.2 / Chromium 130）

## 0. 结论

**推荐：PySide6 + 单个 `QWebEngineView` 承载全部网页界面 + `QWebChannel` 桥 + Qt 原生外壳（托盘、热键、文件对话框、音频）。置信度 0.78（中高）。**

- 这是**单应用、单 Python 运行时、零本地 HTTP/WS 监听**：实测进程树无 `LISTEN`、无 `INET` 连接。但**不是字面意义的单 OS 进程**：每个 `QWebEngineView` 会拉起 `QtWebEngineProcess.exe`（实测 1 个），属 Chromium 多进程渲染。
- 上游 `app/public/live2d/live2d.html` 与 `models/luo` **不修改即可经 `file://` 在 QtWebEngine 6.9.2 中加载并真实绘制**（离屏与真实桌面窗口均验证）；只需把 `ReactNativeWebView.postMessage` 垫片改接 QWebChannel。
- **不要把 `--disable-gpu` 当默认值或通用“无 GPU 开关”**：本机离屏实测它令 PIXI/Live2D 直接失败（`Unable to auto-detect a suitable renderer.`）；本机默认 GPU 路径（ANGLE D3D11 / Intel Arc）正常。
- 主要未验证项：麦克风真实采集与全双工低延迟（本机会话中 sounddevice/PyAudio 打开输入流均阻塞）、真实打包产物（本机无 PyInstaller/Nuitka）、无 GPU/RDP 场景、托盘/全局热键/透明宠物窗/中文输入法。

## 1. 上游与需求事实（只读核对）

- 上游界面 `app/` 是 **React Native + Expo**（react-native 0.81.5、expo ~54），不是可直接复用的纯网页 UI。`live2d.html` 是独立 Web 页面：向 `window.ReactNativeWebView.postMessage` 上报 `modelLoaded`、`mouthAnalysisWindow`、`touch`、`audio_stopped`、`audio_finished`；向宿主暴露 `setPresentationMode`、`setExpression`、`setMouthOpenY`、`setCallMouthRms`、`resetCallMouth`、`feedAudioChunk`、`stopServerAudio`。
- Live2D 资产 `app/public/live2d` 共 **6.1 MB**：`js/pixi.min.js`、`js/live2dcubismcore.min.js`（Cubism Core 5.1.0）、`js/cubism4.min.js`、`models/luo`（moc3、表情、动作、4.4 MB 贴图、Physics 等）。
- 上游旧 Python 客户端 `client/`（**61 个 .py、11,966 行**）是 PySide6 Widgets 先例：`QOpenGLWidget` + 仓库自带 `client/setup/live2d_py-0.6.0-cp310-cp310-win_amd64.whl`（293 KB）做原生 Live2D；`QSystemTrayIcon`、`QMediaPlayer`、PyAudio；有动态、数据迁移对话框。但它深耦合账号/WebSocket 服务器（`websocket` 命中 27 处），无实时语音通话（`realtime`/`voice_call` 0 处），不能原样复用。
- 上游默认 Godot 客户端 `client-godot/`（目录 16.8 MB，无引擎 exe）锁定 **Godot 4.7.1 + 导出模板**与原生插件，自述提供 Live2D、WebSocket 聊天、按句 TTS、SQLite 历史、动态、导入导出、配色；架构含 HTTP/WS/SSE 与账号作用域。其 README“平台边界”明确 Windows 10、集显、多显示器、长时间稳定性等尚未验收；本机未安装 Godot。
- 引擎 `server/pyproject.toml` 要求 Python `>=3.10,<3.11`；基础依赖含 `chromadb`、`librosa`、`playwright`、`sqlalchemy`、`openai`、`fastapi/uvicorn/websockets`；可选 `speech`、`song-learning`（torch/demucs/transformers 等重型 ML）。世界任务目录为 `bili_event_updater、citywalk、diary、dynamic_interaction、get_new_songs、learn_sing_songs`；`bili_event_updater/cookie_manager.py` 调用 `async_playwright()`。去掉服务器后，这些依赖与浏览器/计算子进程仍在。
- 口径建议：“单进程零本地服务器”落为 **单一应用 + 单一 Python 运行时 + 不启动/不监听任何本地 HTTP/WS 端口、无独立 sidecar 服务；允许渲染器/浏览器/计算辅助子进程**。若坚持整个进程树只允许 1 个 OS 进程，本需求（QtWebEngine、WebView2、Playwright、Godot+Python sidecar）基本都不满足。

## 2. 候选方案对比

| 方案 | 功能覆盖 | 进程 / 零本地服务器 | 依赖与打包体积 | 开发/测试成本 | 主要风险 |
|---|---|---|---|---|---|
| **PySide6 + 单 QWebEngineView 全网页 UI + QWebChannel（推荐）** | Live2D 实测通过；流式聊天气泡/通话页/演唱/动态/设置用 Web 前端最快；音频、导入导出、托盘、热键走 Python/Qt 原生 | 单应用单 Python；每视图 1 个 `QtWebEngineProcess.exe`；实测 0 监听端口（不是字面单进程） | 环境已装；精简外壳约 260–330 MB + 引擎依赖（估算，见 §4）；单运行时 | 中低：Python + HTML/JS/CSS 一套栈；桥逻辑可离屏测试，Live2D 渲染测试需 GPU/桌面 | 无 GPU/RDP、Chromium 内存、打包资源、桥/XSS 安全、Live2D 授权 |
| **PySide6 Widgets 原生 + QWebEngineView 仅 Live2D** | Live2D 同左；聊天/通话/设置/动态全用 Widgets 重写，富文本流式与动画成本高 | 同上：仍每视图 1 个 WebEngine 进程、零本地端口 | 仍付 QtWebEngine 约 300 MB，体积收益很小 | 中高：重写全部页面；旧 `client/` 可参考但旧且耦合 WS | 两套 UI 技术；QWebEngineView 嵌入/透明/高 DPI 需自测；原生“轻量”优势不成立 |
| **PySide6 Widgets + 原生 `live2d_py` OpenGL（无 WebEngine，旧客户端路线）** | Live2D 用 `live2d_py`（仅临时导入验证，实际 GL 渲染未验证）；聊天/通话/演唱 UI 全自建 | 无 WebEngine 辅助进程，最接近单进程（Playwright 任务仍可能起浏览器） | 外壳最小：Qt 必需 DLL + `live2d_py` 293 KB + 模型 6 MB；省掉 WebEngine/FFmpeg 大头 | 最高之一：富聊天、流式 Markdown、动画、通话页在 Widgets 中成本大 | wheel 仅 cp310 win_amd64 且无源码；Live2D Native SDK 授权；RDP/软件 GL/透明窗；渲染未验证 |
| **复用上游 Godot 客户端 + 本地 Python sidecar** | 现成 Live2D/聊天/历史/动态/导入导出/主题最全；但现版面向服务器，实时通话/演唱/世界任务入口需新增，网络层要由 WS 改 stdio/管道 RPC | Godot + Python 两个主进程；用 stdio/命名管道可零端口，用本地 socket 则违背 | Godot 4.7.1 + 导出模板 + pck + 原生 DLL + Python 引擎；本机无 Godot，需按 lock 文件校验 | 高：GDScript + Python 双语言、双测试、跨进程协议与状态同步 | 锁引擎版本；GL Compatibility 在集显/RDP；导出/长稳未验收；团队需熟 GDScript |
| **pywebview** | Web UI 可行（Windows 用 WebView2，WebGL 未实机验证）；托盘/热键/文件对话框/录音需自建 | WebView2 会拉起 `msedgewebview2.exe`；入口为本地相对路径时**默认自动起内置 HTTP 服务器**，违背零服务器；纯 serverless 只能内联 `html=`/Base64，或 `file://` + `ALLOW_FILE_URLS=True`（7.0 默认关闭） | 包本身小，但依赖系统 WebView2 Runtime + pythonnet；固定 Runtime 需另带约 150 MB+ | 小应用最低；本项目需托盘/音频/权限控制时掌控力弱；环境未装 | 7.0 安全默认变动；本地资产加载与零服务器难两全；对 QtWebEngine 无优势 |
| **Tauri / WPF + Python sidecar** | WebView2 可承载 Live2D/网页 UI；Tauri 官方 `externalBin` 可嵌 PyInstaller 产物；WPF 还需 WebView2+Cubism Web 或原生 SDK | 至少 2 个主运行时（Rust/C# 壳 + Python），再加 WebView2 辅助进程；stdio/pipe 可零端口 | 壳较小，但 Python 引擎仍全量打包；依赖 WebView2 Runtime | 高：Rust/JS 或 C#/XAML + Python 多栈；本机未装；双份打包与 IPC | 工具链/授权/调试成本高；对单人 Windows 应用收益不足 |

**补充判断**：旧客户端证明 PySide6 原生 Widgets、托盘、QMediaPlayer、PyAudio 在本项目历史上可行，可作为原生能力的参考实现；但“全功能对齐 + 快速迭代”仍以网页 UI 更划算。

## 3. 最小技术验证（临时探针在 `%TEMP%\agentluo-shell-probe`，未写入仓库）

环境核对（命令：`& $py -c "import PySide6, ..."`，`$py` 为 conda `agent` 的 `python.exe`）：

```text
3.10.21 | packaged by Anaconda, Inc. | (main, Aug 27 2026, 14:35:39) [MSC v.1942 64 bit (AMD64)]
PySide6 6.9.2
PySide6.QtWebEngineWidgets True; PySide6.QtWebEngineCore True; PySide6.QtWebChannel True; PySide6.QtMultimedia True
sounddevice True; pyaudio True; webview False; sqlite_vec False; keyring False; PyInstaller False; nuitka False
```

### 3.1 QtWebEngine 离屏 + QWebChannel 本地 `file://` 双向通信

命令：`& $py "$T\probe_webengine.py" --html "$T\probe.html" --offscreen --disable-gpu`（`T=%TEMP%\agentluo-shell-probe`）

```text
ENV QT_QPA_PLATFORM= offscreen QTWEBENGINE_CHROMIUM_FLAGS= --disable-gpu
SETTINGS LocalContentCanAccessFileUrls= True PlaybackRequiresUserGesture= False
PY_ECHO js->py
LOAD_FINISHED True
PROCS self= 8600 children= [(21560, 'QtWebEngineProcess.exe')]
LISTEN_SOCKETS_IN_TREE= []
INET_CONNS_IN_TREE= []
PROBE={"fetchFile":"ok:true","fetchXhr":"status:200:{\"ok\": true, \"probe\": \"file-fetch\"}\n","channel":"open","roundtrip":"py:js->py","pushFromPy":"py->js:73347","gl":{"ok":false}}
UA= ... QtWebEngine/6.9.2 Chrome/130.0.0.0 Safari/537.36
EXIT_OK 0
```

结论：`file://` 页面可加载 `qrc:///qtwebchannel/qwebchannel.js`、可 `fetch`/XHR 本地 JSON；JS→Python 调用(Qt Slot) 与 Python→JS 信号推送(含字符串参数) 均通；进程树无监听端口/网络连接；`--disable-gpu` 下 WebGL 不可用（`gl.ok=false`）。去掉 `--disable-gpu` 再跑同一探针：`gl={"ok":true,"renderer":"ANGLE (Intel, Intel(R) Arc(TM) Graphics ..., D3D11)"}`、`EXIT_OK 0`。

### 3.2 实际加载上游 `live2d.html` 与 `luo` 模型

离屏（无 `--disable-gpu`）命令：`& $py "$T\probe_live2d.py" --html "<上游>\app\public\live2d\live2d.html" --offscreen --wait 20 --expr excited --extract "$T\live2d_hw_extract.png"`

```text
LOAD_FINISHED True
Live2D assets preloaded: 23
[CSM][I]Live2D Cubism Core version: 05.01.0000 (83951616)
[CSM][I]CubismFramework.startUp() is complete.
RNMSG {"type":"modelLoaded","success":true}
===== Live2D 初始化完成 =====
FINAL_STATE= {"msgs":["{\"type\":\"mouthAnalysisWindow\",\"sampleRate\":48000,\"samples\":128}","{\"type\":\"modelLoaded\",\"success\":true}"],"errs":[],"loaded":true,"canvas":[521,761]}
EXPR_RESULT= ok
EXTRACT_SAVED= 1860237 ...\live2d_hw_extract.png
EXIT_OK 0
```

真实桌面窗口（默认 `windows` 平台，窗口短暂显示后自动关闭）：`LOAD_FINISHED True`、`modelLoaded success:true`、`EXPR_RESULT= ok`、`SHOT_SAVED= True`、`EXIT_OK 0`；对 PIXI 导出帧与窗口截图人工查看，均为完整洛天依 Live2D 形象（无黑屏/花屏）。`live2d.html` 的 `fetch('./model.model3.json')`、`mouth_value_proj.json` 与 PIXI/Cubism 资源全部经 `file://` 成功加载。

仅 `--disable-gpu` 离屏（命令同上加 `--flags=--disable-gpu`）：

```text
Live2D 初始化失败: Error: Unable to auto-detect a suitable renderer.   (live2d.html:315)
RNMSG {"type":"modelLoaded","success":false,"error":"Unable to auto-detect a suitable renderer."}
FINAL_STATE= {"msgs":["{\"type\":\"modelLoaded\",\"success\":false,\"error\":\"Unable to auto-detect a suitable renderer.\"}","{\"type\":\"mouthAnalysisWindow\",\"sampleRate\":48000,\"samples\":128}"],"errs":[],"loaded":false,"canvas":[300,150]}
EXTRACT_RESULT= NO_MODEL
EXIT_OK 0
```

强制软件渲染标志 `--flags="--disable-gpu --use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader"`：`modelLoaded success:true`、`EXTRACT_SAVED= 953240`、`EXIT_OK 0`，但**进程随后以退出码 `-1073741819` 结束**（退出阶段访问冲突）；不能据此承诺稳定的软件渲染回退。另一次 `--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist` 的简单 WebGL 探针直接以 `-1073740791` 崩溃。**默认 GPU 路径优先；`--disable-gpu` 仅用于不需要 WebGL 的离屏逻辑测试。**

补充观察：本机 `PlaybackRequiresUserGesture` 设置虽打印为 `False`，实际加载时 Chromium 仍报 `The AudioContext was not allowed to start. It must be resumed ... after a user gesture`（`live2d.html:347`）。因此聊天/TTS/通话音频建议由 Python 播放，Live2D 页面只做视觉与口型；不要把网页内 `AudioContext` 自动播放当作可靠前提。

### 3.3 音频：QMediaPlayer 与 sounddevice

`QMediaPlayer` 命令：`& $py "$T\probe_qmedia.py"`（offscreen 与 `QT_QPA_PLATFORM=windows` 各一次；外加上层 10 秒超时包装 `run_child.py`）：

```text
qt.multimedia.ffmpeg: Using Qt multimedia with FFmpeg version 7.1.1 LGPL ...
PLATFORM= offscreen QT_AUDIO_OUTPUTS= ['扬声器 (Realtek(R) Audio)']
QMP_MEDIA_STATUS MediaStatus.LoadedMedia
QMP_PLAYBACK_STATE PlaybackState.PlayingState
QMP_MEDIA_STATUS MediaStatus.BufferedMedia
QMP_TICK 3 state= PlaybackState.PlayingState mediaStatus= MediaStatus.BufferedMedia position= 170 duration= 400 error= Error.NoError
QMP_MEDIA_STATUS MediaStatus.EndOfMedia
QMP_RESULT_OK max_position= 400 duration= 400 ticks= 4
CHILD_EXIT 0
```

`QT_QPA_PLATFORM=windows` 命令：`$env:QT_QPA_PLATFORM='windows'; & $py "$T\run_child.py" 10 "$T\probe_qmedia.py"`。结果同样 `QMP_RESULT_OK max_position= 400 duration= 400 ticks= 5`、`CHILD_EXIT 0`。即 QtMultimedia/FFmpeg 在本机可枚举输出设备并完整播放静音 WAV（音量 0，0.4 秒到 `EndOfMedia`，无错误）。

`sounddevice` 与 PyAudio：

```text
sd.version 0.5.6 default.device [1, 3]
default_output 扬声器 (Realtek(R) Audio) hostapi MME
default_input 麦克风阵列 (适用于数字麦克风的英特尔® 智音技术) hostapi MME
sd.play(0.15s silence @48k) OK elapsed_ms= 1975.9
```

输入测试（每次外加上层 8 秒硬超时；命令形如 `& $py "$T\run_child.py" 8 "$T\probe_sd_input.py" --device <n> --rate <rate> --seconds 0.2`；单独定位阻塞点用 `probe_sd_open.py --device 9 --rate 48000 --api sd|pa`）：

```text
device 1  MME 麦克风阵列:        CHECK_INPUT_OK → CHILD_TIMEOUT_KILLED（未打印 STREAM_OPENED）
device 4  DirectSound 主捕获:    CHECK_INPUT_OK → CHILD_TIMEOUT_KILLED（未打印 STREAM_OPENED）
device 9  WASAPI 麦克风阵列:     16k 报 Invalid sample rate [-9997]；48k CHECK_INPUT_OK → CHILD_TIMEOUT_KILLED（BEFORE_OPEN 后阻塞）
pyaudio   WASAPI dev9 48k:       PYAUDIO_INIT_OK → BEFORE_PYAUDIO_OPEN 后 CHILD_TIMEOUT_KILLED
WDM-KS dev13/dev17:              Error opening InputStream: 'Blocking API not supported yet' [-9999]
```

结论：**放音可行**（QMediaPlayer 完整验证；sounddevice 阻塞播放 0.15 秒静音成功，但 MME 冷启动耗时约 2 秒，低延迟需另选 WASAPI/`QAudioSink` 并实测）。**采集在本自动化会话中不可用/未验证**：会话为 Console、麦克风隐私键 `Allow`、设备状态 OK，但 MME/DirectSound/WASAPI 的实际输入流打开均阻塞，PyAudio 同样阻塞；这不足以判定真实交互桌面不可用，但必须列为验收项，并在实现中做设备可选、打开超时/看门狗与降级。

`live2d_py`（原生 OpenGL 路线）命令：`& $py -m pip install --no-deps --target "$T\live2d_pkg" "<上游>\client\setup\live2d_py-0.6.0-cp310-cp310-win_amd64.whl"; $env:PYTHONPATH="$T\live2d_pkg"; & $py -c "import live2d.v3 as l; print(l.LIVE2D_VERSION, hasattr(l,'LAppModel'))"`：

```text
live2d_py import OK, LIVE2D_VERSION= 3
has glInit= True LAppModel= True
```

仅验证了导入/导出符号，未验证 QOpenGLWidget 实际渲染。

## 4. 推荐方案分层与关键设计

```text
[Qt 主线程] QApplication → 主窗口 / 单个 QWebEngineView / QSystemTrayIcon / 全局热键 / QFileDialog / 音频门面
                  │ QWebChannel 门面对象（专用 QObject，仅白名单 slots + signals，JSON 可序列化数据）
                  ▼
[本地网页 UI] index.html + 打包的 CSS/JS/字体 + Live2D 模块（复用 live2d.html 的 JS/SDK/模型与全局函数）
                  ▲ 线程安全桥（Qt/引擎之间）
[引擎线程] 独立 asyncio 事件循环；保留上游 domain/application/agent/adapter/world/infrastructure 分层；
           不启动 FastAPI/uvicorn/WebSocket；用进程内直接调用/队列替代 HTTP/WS
                  ▼
[本地数据] SQLite + 文件缓存/媒体 + 向量库；默认 %APPDATA%\agentluo-lite（或 %LOCALAPPDATA%）
```

- **线程边界**：Qt 必须在主线程。引擎用专用 Python 线程跑独立 `asyncio` 循环；Qt→引擎用 `asyncio.run_coroutine_threadsafe`；引擎→Qt 用 Qt 信号（跨线程自动排队）或 `QMetaObject.invokeMethod`。Bridge 的槽只做校验/入队，不在 Qt 主线程等待 LLM、TTS、世界任务或导入导出。
- **Bridge 建议**：只注册一个门面对象（如 `app`），命令类 `chat.send(text)`、`call.start/stop`、`file.pick(kind)`、`data.export/import`；事件类 `chat.delta/done`、`tts.state`、`call.level/state`、`world.progress`、`avatar.*`。流式 token 按 30–50 ms 合并推送，口型 RMS 按 20–33 ms 推送；大块二进制（图片/音频）不要走 WebChannel，改本地路径/临时文件或自定义 scheme。
- **Live2D 集成**：单个 WebEngine 视图内做单页应用，把 `live2d.html` 的初始化与绘制逻辑作为模块迁入（保留 `setExpression`、`setMouthOpenY`、`setPresentationMode('chat'|'call')`、`setCallMouthRms/resetCallMouth`）；`DocumentCreation` 注入脚本把 `window.ReactNativeWebView.postMessage` 转发到 QWebChannel。已在实测页面验证这些全局函数可被 `runJavaScript` 调用；把垫片与 QWebChannel 接到真实页面尚属待集成项（两部分目前分别验证通过）。若需要独立透明宠物窗，另开无边框透明窗口并实测，当前只验证了普通白底窗口。
- **音频归属 Python**：放音用 `QMediaPlayer`（文件/缓存，已验证）或 `QAudioSink`/sounddevice 流式输出；采集用可切换后端的 `sounddevice.InputStream`（本机未验证）。UI 仅显示状态/电平；实时通话的录音、VAD/ASR、TTS 流全部在引擎线程内完成，避免网页麦克风权限与自动播放限制。
- **任务调度**：独立 asyncio 调度器在应用启动后检查“当天首次”，替代上游凌晨定时器；保留取消、进度事件、失败重试与隔离；世界任务耗时操作放引擎线程/工作线程，绝不阻塞 Qt。
- **安全**：`file://` 已验证可用（Qt 默认 `LocalContentCanAccessFileUrls=True`）；若要更严格来源控制，可用 `QWebEngineUrlSchemeHandler` 注册 `app://`（未实测）。无论哪种都要拦截外部导航/弹窗、关闭发布版 devtools 与远程调试、对模型输出的 Markdown 做净化；QWebChannel 只暴露门面，不给任意文件读写/命令执行/网络原语，导入导出的路径由原生对话框选择并校验根目录。

## 5. 打包注意事项（PyInstaller / Nuitka）

- **本机实测组件体积**（`PySide6` 安装目录）：完整目录 599.1 MB；`Qt6WebEngineCore.dll` 190.3 MB；`resources/` 99.4 MB（其中调试用 `qtwebengine_devtools_resources.debug.pak` 73.8 MB、`*.debug.pak`、`v8_context_snapshot.debug.bin` 可删）；`translations/` 52.8 MB（`qtwebengine_locales` 53 个文件 38.3 MB，只留 `zh-CN.pak`、`en-US.pak` 即可）；`QtMultimedia` 的 5 个 FFmpeg DLL 共 17.5 MB；`QtWebEngineProcess.exe` 0.7 MB；`opengl32sw.dll` 19.7 MB 可选。生产通常只需非调试 QtWebEngine 资源约 13.4 MB（`icudtl.dat` 10.2、`qtwebengine_resources.pak` 2.1、`100p/200p` 0.4、`v8_context_snapshot.bin` 0.7；未含 devtools 资源，裁剪后需冻结冒烟）。
- **估算**：PySide6+WebEngine 外壳的未压缩 onedir 约 **260–330 MB**（组件相加估算，**未实际打包**），另加引擎依赖。因此尽量不要为了“省体积”再引入第二套运行时；Electron 之类不在候选内，Tauri/WPF 也省不掉 Python 引擎体积。
- **PyInstaller（建议首选验证）**：用 conda `agent` 的 3.10 解释器；`--windowed`、`--onedir` 起步。PyInstaller 的 PySide6 hook 已负责收集 `QtWebEngineProcess.exe`、翻译与 WebEngine 资源（见其 [`QtLibraryInfo.collect_qtwebengine_files`](https://raw.githubusercontent.com/pyinstaller/pyinstaller/75ca04fb55680bb24ea6e962c4173f794811ab1a/PyInstaller/utils/hooks/qt/__init__.py)），但必须以冻结产物冒烟为准：检查 `QtWebEngineProcess.exe`、`resources/*.pak`、`icudtl.dat`、`qtwebengine_locales`、`platforms/imageformats` 插件与 FFmpeg DLL 是否落在 `QLibraryInfo` 预期位置；必要时用 `QTWEBENGINEPROCESS_PATH`、`QTWEBENGINE_RESOURCES_PATH`、`QTWEBENGINE_LOCALES_PATH` 或 `qt.conf` 校正。本机 PyInstaller 未安装，**未验证**。
- **onefile vs onedir**：倾向 **onedir + 安装器**（Inno Setup/MSIX 等）。onefile 启动需解压 200 MB+ 到临时目录（启动慢、重复解压、杀软误报概率高；且本身父子两进程，再叠加 `QtWebEngineProcess`）；onedir 便于增量升级和定位缺文件。若必须单文件，把安装器做成单文件而非 PyInstaller `--onefile`。
- **Nuitka/pyside6-deploy**：Qt 官方提供 `pyside6-deploy`（封装 Nuitka，`--plugin-enable=pyside6`，支持 `--onefile` 或默认 standalone 目录，见 [Qt for Python Nuitka 文档](https://doc.qt.io/qtforpython-6/deployment/deployment-nuitka.html)）。优点是可编译为 C、启动与源码保护更好；代价是构建慢、需 C 工具链，QtWebEngine 额外资源/本地插件同样要核对且本机未安装。建议先用 PyInstaller 打通，再按启动/体积/保护需求评估 Nuitka，不要同时押两套。
- **引擎侧**：`server/pyproject.toml` 可选 `speech`、`song-learning` 体积很大。TTS 改 API 后可不带 `speech`；但“全部世界任务、演唱”保留意味着若 `learn_sing_songs` 仍需本地重依赖，应拆成按需安装组件或单独打包，避免主安装器膨胀。`chromadb`、`librosa`、`playwright`（浏览器二进制路径 `PLAYWRIGHT_BROWSERS_PATH`）等要有 hidden-import/data 清单与冻结后冒烟；`playwright` 浏览器体积与下载策略单列。
- **运行库/布局**：Qt 官方部署文档要求 Windows 上带 VC++ Redistributable 14.28+（[Deploying Qt WebEngine Applications](https://doc.qt.io/qt-6/qtwebengine-deploying.html)）；安装器需检测/引导。把 `QWebEngineProfile` 的缓存/存储路径设到 `%LOCALAPPDATA%`，不要写安装目录；用户数据默认放 `%APPDATA%`。
- **许可与合规**：PySide6/Qt 为 LGPLv3/GPLv3/商业授权（动态链接需保留声明、许可文本与可替换库的合规安排）；QtWebEngine 含 Chromium/FFmpeg（FFmpeg 构建为 LGPL）第三方声明；上游 Live2D Cubism Core 为专有 SDK、`luo` 模型上游声明为非商业用途免费使用（原作者火爆鸡王），发布前需逐项核对授权，不能只看代码 MIT。以上为工程提示，不构成法律意见。

## 6. 未验证点与验收清单

1. **实时语音通话与录音**：本机会话实际输入流打开全部阻塞；需在真实交互桌面用目标麦克风/声卡验收“录音→ASR→LLM→TTS→放音”闭环、回声处理/打断（若产品需要）、全双工延迟和长时间稳定性。先做设备枚举/选择、打开超时、错误提示与备用后端（`QAudioSource` / WASAPI），不要把 PortAudio 默认 MME 写死。
2. **无 GPU / 远程桌面**：`--disable-gpu` 令 Live2D 失败，强制 SwiftShader 标志本机虽出帧但退出崩溃；需在 RDP/禁用显卡/纯核显机器上实测默认路径与降级策略（例如提示/静态立绘/已验证的软件 GL 方案），CI 的 WebGL 渲染测试应放 GPU runner，桥逻辑测试可离屏。
3. **打包**：在干净 Windows 10/11 虚拟机验证 PyInstaller/Nuitka 产物（onedir + 安装器）：QtWebEngine 进程与资源、中文系统路径/含空格路径、VC++ 运行库、杀软误报、首次启动耗时与内存。
4. **前端集成**：真实 `live2d.html` 的 `ReactNativeWebView` 垫片接 QWebChannel 的端到端消息、流式音频/口型同步（`feedAudioChunk` 与 `setMouthOpenY`）、表情枚举与 `setPresentationMode('call')`；`file://` 下主 SPA 的 `fetch`/路由/刷新恢复；透明无边框宠物窗、置顶/穿透点击、多显示器与 DPI、输入法（中文候选框）、拖拽文件。
5. **原生外壳**：`QSystemTrayIcon` 可用性、`RegisterHotKey` 全局热键与冲突处理、单实例（优先命名互斥量 `CreateMutexW`，不要用本地 socket）、开机自启、通知、锁屏/休眠恢复。均未实测。
6. **性能与长稳**：Chromium 内存占用（单视图实测 1 个 helper；长期聊天/长历史/大量图片的 DOM 内存）、流式消息批量渲染、世界任务/演唱计算期间 UI 不卡顿。

## 7. 参考

- 上游只读检出（`C:\Users\Administrator\AppData\Local\Temp\agentluotianyi-upstream-readonly`，`62009fe`）：`app/public/live2d/live2d.html`、`app/public/live2d/models/luo/*`、`app/package.json`、`client/README.md`、`client/src/gui/main_ui.py`、`client/src/gui/cached_voice_player.py`、`client/setup/live2d_py-0.6.0-cp310-cp310-win_amd64.whl`、`client-godot/README.md`、`client-godot/project.godot`、`server/pyproject.toml`、`server/src/world/bili_event_updater/cookie_manager.py`。
- Qt for Python：[QWebChannel JavaScript API](https://doc.qt.io/qtforpython-6/overviews/qtwebchannel-javascript.html)、[QWebChannel API](https://doc.qt.io/qtforpython-6/PySide6/QtWebChannel/QWebChannel.html)、[Qt WebEngine 特性（软件渲染/disable-gpu）](https://doc.qt.io/qtforpython-6/overviews/qtwebengine-features.html)、[Deploying Qt WebEngine Applications](https://doc.qt.io/qt-6/qtwebengine-deploying.html)、[Nuitka 部署](https://doc.qt.io/qtforpython-6/deployment/deployment-nuitka.html)。
- [PyInstaller Qt hooks（collect_qtwebengine_files）](https://raw.githubusercontent.com/pyinstaller/pyinstaller/75ca04fb55680bb24ea6e962c4173f794811ab1a/PyInstaller/utils/hooks/qt/__init__.py)；[pywebview Application architecture](https://pywebview.flowrl.com/guide/architecture)；[pywebview 迁移到 7.0](https://github.com/r0x0r/pywebview/blob/45b96bd3a2a5f4fd788115ffe8ecbf1902f6b104/docs/guide/migration.md)；[Tauri Embedding External Binaries](https://v2.tauri.app/develop/sidecar/)。
