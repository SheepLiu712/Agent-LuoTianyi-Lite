# 第二阶段：桌面与启动整合门禁

日期：2026-12-21。结论：**PASS（第三轮独立复审）**。整合测试 266 项通过，显式指定 Qt 插件路径的原生冒烟复测通过。下文按时间保留两次 REVISE 的反例与修订依据，最终结论见末节；不代表发布构建或真实付费服务已验收。

## 已实现范围

- 桌面：只读通话记录独立字段/分页、本机历史刷新与回调隔离、头像方形裁剪确认/取消、后三类已适配服务选择、真实索引活动状态、SettingsDialog 公开刷新接口与已确认无用代码清理。
- 启动：按规范化安装根隔离互斥与窗口属性路由、x64 Win32 原型、重复启动只唤起相同安装目录、窗口属性和句柄清理、启动/冒烟职责拆分。
- 原生唤起：真实 Windows 子进程发现仅 `ShowWindow` 不足以同步 Qt 内部可见性与 Core 托盘状态，桌面层以 `WM_SHOWWINDOW` 桥接 `show_main()`。`test_desktop_ui.py::test_native_show_window_restores_hidden_tray_window_with_core_tray_reset` 覆盖原生唤起后的前台恢复。

## 首次整合证据

- `agent` Python：`-m pytest tests/agentluochat -o addopts='' -q --tb=short` → **213 passed in 48.41s**。
- `-m ruff check src/agentluo_lite scripts tools tests/agentluochat` → **All checks passed**。
- `-m compileall -q src/agentluo_lite tools scripts/launch_agentluochat_lite.py tests/agentluochat` → exit 0；`git diff --check` → exit 0。
- 新桌面测试使用真实 MainWindow/SettingsDialog/HistoryList，替换 GL/音频与命令桥以控制事件/结果乱序；原生唤起测试为独立 Windows QPA 子进程并连接真实 Core，但依然使用 FakeStage/FakeAudio，不能当作实机听音或真实 Live2D 证据。

## 原生 Live2D 冒烟：环境限制定位与受限通过

临时安装根复制随包资源，不填密钥，使用生产 `-m agentluo_lite --smoke` 启动：初次管道采集在 65 秒后超时，没有生成报告。改为文件直接采集，受限子进程退出码 **3221226505 / 0xC0000409**，输出只到 Live2D SDK 初始化完成；档案库尚未创建，应用日志为空。

仅在子进程内绕过新增 MainWindow.nativeEvent 再启动，出现同样退出码与阶段。后续只读诊断使用相同受限 harness 比较当前源码与隔离的 `HEAD=1299fb1` 源码，两者都完整通过 Live2D 初始化与桌面导入，停在 `QApplication` 构造。`QLibraryInfo` 默认插件位置不存在，已安装插件实际位于 PySide6 包内；当前环境没有显式插件路径。

主调度仅给自己的冒烟子进程传入 `QT_QPA_PLATFORM=windows` 与从 `PySide6.__file__` 推导的插件目录（`QT_QPA_PLATFORM_PLUGIN_PATH=.../plugins/platforms`、`QT_PLUGIN_PATH=.../plugins`），未修改全局环境或应用配置。生产入口再次运行 → **exit 0**，`ok/ready/native_live2d/live2d_ready/screenshot_ok/tray_available=true`，真实加载并渲染模型，日志确认 Core 正常停止；无密钥时六类模型均未就绪。窗口逻辑尺寸 1180×760，12 个表情可读取。

本轮截图与脱敏报告：[`smoke-native.png`](verification/agentluochat-lite/remediation/smoke-native.png)、[`smoke-native.json`](verification/agentluochat-lite/remediation/smoke-native.json)。该证据证明**明确插件路径的子进程环境下**真实窗口与原生渲染通过，不证明本机裸环境无需设置即可开发启动，也不证明干净发布包已通过。

结构扫描 **PASS**，未发现阻断项。行为复审另见下文。

## 初审结论：REVISE；各项最终状态

初审确认指定插件路径的原生冒烟通过，但提出 6 项问题和 3 项补充边界。下表列出每项最终通过的轮次，不重新开启 Gate1 已关闭项。

| 编号 | 级别 | 修复声明 | 负责域 | 最终状态 |
|---|---|---|---|---|
| G2-01 | P1 | 启动期间退出立即中止后续启动请求，失败时关闭数据库；不强制中断本地结算 | 启动 | 第三轮 PASS |
| G2-02 | P1 | 切档载入失败禁止旧界面写入，重试后可恢复；历史、记忆删除、动态回调按档案隔离 | 桌面、启动 | 第三轮 PASS |
| G2-03 | P1 | 普通最小化不阻断播放；驻留托盘切档后新 ChatService 保持静音直到明确返回 | 桌面、核心 | 第三轮 PASS |
| G2-04 | P2 | 导入通话结果/概要/标识长度受限，Qt 以纯文本显示，不解释 HTML | 存储、桌面 | 第二轮 PASS |
| G2-05 | P2 | 索引活动以 `build_active` 优先；即使长期回忆开关关闭，活动任务仍可取消 | 桌面 | 第二轮 PASS |
| G2-06 | P2 | 头像裁剪对话框执行后释放，反复取消不积累窗口/大图引用 | 桌面 | 第二轮 PASS |
| G2-02a | P1 | 后台已切档但界面尚未更新时，旧索引确认不得用于新档案 | 桌面、启动、核心 | 第三轮 PASS |
| G2-01a | P1 | 退出后 Qt 队列中的迟到播放/展示事件不得重新启动音频或改变舞台 | 桌面 | 第三轮 PASS |
| G2-06a | P2 | 用户 MessageBubble 构造时立即应用头像，启动历史与新增消息不能回退默认头像 | 桌面 | 第二轮 PASS |

### Gate2 初审已核对的非阻断项

- 单实例真实 Win32 属性登记、同根互斥、异根隔离、隐藏窗口唤起和属性/句柄清理有独立回归；启动结构扫描 PASS。
- 显式设置 PySide6 插件路径的原生冒烟已通过；裸环境 Qt 默认插件路径不匹配仍是本机环境限制，已与旧 HEAD 对比，不归因于本轮代码。

## 修订证据

- 全套新实现：`-m pytest tests/agentluochat -o addopts='' -q --tb=short` → **250 passed in 65.39s**。
- 全范围 Ruff → All checks passed；compileall exit 0；`git diff --check` exit 0。
- 桌面聚焦：22 项；启动/单实例聚焦：27 项；存储 Gate2 字段聚焦并入全套，storage 相关 lane 79 项聚焦通过。具体测试文件为 `test_desktop_ui.py`、`test_startup_exit.py`、`test_single_instance.py`、`test_storage_gate.py`。
- 显式插件路径原生冒烟报告 `docs/verification/agentluochat-lite/remediation/smoke-native.json`：`ok/ready/native_live2d/live2d_ready/screenshot_ok/tray_available=true`，真实模型加载、窗口截图和 Core 正常停止；无密钥时模型全部未就绪。裸环境插件路径失败已由旧 HEAD 对比确认属于本机环境限制。

## 审查重点与所有者

### 第二轮结论与剩余反例

审查服务的 DNS 中断恢复后，同一 Oracle 完成第二轮：**REVISE**。此前 250 项通过是这一轮修订之前的工作区证据，不能用来覆盖下列新反例，也不算修订后的整合通过。

- **G2-01（P1）**：启动期退出请求虽然挂起，`Core.start()` 仍可能继续发起下一次日记模型请求；启动 bootstrap 失败路径也需确保完整关闭 Core。启动任务、退出任务必须有唯一所有者，退出立即阻断后续启动工作。
- **G2-02（P1）**：切档 bootstrap 失败后旧界面仍可提交命令；多次打开的旧记忆窗口未全部失效，可能删除新档案同编号记录。未就绪期间禁止档案写入，提供重载恢复入口；窗口生命周期绑定创建时档案，后端校验命令来源。
- **G2-02a（P1）**：后台已切档但 Qt 尚未处理 `profile.changed` 时，界面 epoch 检查仍会放过旧确认。建立索引请求必须携带确认前的档案版本，由后台在执行前拒绝错配，不能仅依赖界面事件及时送达。
- **G2-03（P1/P2）**：`hideEvent` 把普通最小化误判为托盘，导致播放事件丢失、核心等待播放确认；返回前台也可能未清除 Core tray 状态。托盘意图只由明确关窗驻留/返回操作改变，并在核心层跨档案继承。
- **G2-02 相邻回退（P2）**：动态更新事件触发查询重载，误作发布命令结果的失效条件，使已提交的帖子/评论草稿不清空。查询请求序列与写操作归属应分离，保留请求期间用户新输入。

第二轮确认 G2-04、G2-05、G2-06、G2-06a 闭合，原生冒烟和去除强制终止的证据继续有效。其余反例在下一轮聚焦复审。

### 修订分工与验证要求

- 启动 lane：`engine.py`、必要的入口、启动专属测试；负责启动任务取消、失败清理和命令档案版本校验，不写其它桌面文件。
- 核心 lane：`core.py` 与核心专属测试；负责索引确认的后端档案版本校验、应用级前后台状态跨档案继承，不写 Qt 层。
- 桌面 lane：除 `engine.py` 外的桌面层与桌面专属测试；负责失败界面禁写/重载、多窗口失效、最小化、延迟事件与动态草稿回退，不写 Core。
- 新增回归必须覆盖 **后台已切档但 Qt 事件尚未消费**、真实窗口最小化、实际 `Core` 启动模型等待、多个记忆窗口，以及 `moments.updated` 先于命令结果。各 lane 只跑聚焦测试，整合后再由主调度统一验证并交同一 Oracle 复审。

- Oracle：生产桌面回调/档案/构建代次隔离、播放刷新不变、裁剪坐标与安全输入、只读记录不引入新外部访问、前后台恢复、单实例持锁/退出顺序与核心结算一致。仅复核第二阶段与其整合风险，不机械重开 Gate1 已关闭项。
- 结构 Explorer：desktop helper/registry 单一来源、无跨线程窗口/数据库对象、无循环和旧实现依赖、无测试专用旁路或越界改动。
- 原生冒烟只读探查：按精确受控子进程比较基线与当前；主调度最终回读、解释证据和记录未验证项。

## 第二轮修订与第三轮复审依据

- **启动和退出**：`desktop/engine.py` 持有启动和退出任务，退出请求中止还在等待的启动流程，失败路径先关闭 Core 再通知。`__main__.py` 的冒烟报告从公开的 `window.ready` 一次取值；仅提供公开属性的回归测试先失败，修订后通过。对应 `test_startup_exit.py`、`test_single_instance.py`。
- **切档和确认**：`desktop/main_window.py` 在档案未就绪时禁写，设置页可重试载入。记忆窗口复用并绑定创建时的档案，切档后失效。`desktop/settings_dialog.py` 在确认前捕获档案版本，`EngineThread.invoke` 执行前核验，`Core.start_build_index` 再核验。见 `test_desktop_profile.py`、`test_profile_commands.py`。第三轮需独立验证后台已切档而 Qt 仍显示旧档案的时序。
- **最小化和动态**：普通最小化不触发托盘意图；Core 在切档及恢复旧服务时继承明确的托盘状态。动态查询重载不再作废发布结果，成功时只清空未被用户改写的原草稿。见 `test_desktop_profile.py`、`test_profile_commands.py`。
- **整合**：conda `agent` 下 `-m pytest tests/agentluochat -o addopts='' -q --tb=short` → **266 passed in 130.86s**；上文所列 Ruff、compileall 和 `git diff --check` 再次通过。各阶段数字是不同快照，不累加。
- **最新原生复测**：只复制 `resources/` 至全新临时安装根，指定上文的 Windows 子进程插件路径，运行 `python -m agentluo_lite --root <临时安装根> --smoke --smoke-out <临时报告.json> --smoke-delay 2200`。退出码 0；窗口 1180×760，PNG 1770×1140，12 个表情，托盘可用，六类模型均未就绪；`app.log` 记录“核心已停止”。[脱敏报告](verification/agentluochat-lite/remediation/smoke-native.json) 包含[截图](verification/agentluochat-lite/remediation/smoke-native.png)的 SHA-256。`--smoke` 跳过单实例互斥；同根互斥、异根隔离与原生唤起由专项测试验证。

## 第三轮独立复审：PASS

同一审查者复验第二轮未闭合项、G2-01a 与修订引入的动态草稿回退，未发现仍阻断本阶段的实质问题。第二轮已确认的四项不重复计数。

- **专项复测**：`tests/agentluochat/` 下 `test_startup_exit.py test_profile_commands.py test_desktop_profile.py` → **24 passed in 15.59s**；`test_desktop_ui.py -k queued` → **2 passed in 0.69s**。均为整合套件的子集。
- **启动和退出**：启动期间取消正在等待的模拟日记请求，观察到总调用次数为 1，未发第二次请求；启动载入失败及退出请求已挂起时，两库均关闭，未发 `ready`。退出后迟到的 `play`、`present_segment`、消息和 `ready` 不会重启播放或更新界面。
- **生产线程与 Qt 时序**：独立探针使用真实 `EngineThread`、Core、临时安装根与模拟模型。界面仍显示 A、后台已经切至 B 时确认索引，收到 `ProfileChanged`，`builds=[]`，没有在 B 启动构建或发出模型调用。载入失败后发送被拒，重试成功后显示新档案历史。旧记忆窗口失效和同编号记录隔离由窗口回归覆盖。
- **最小化和托盘**：Windows QPA 上最小化期间仍能交付播放并收到 `playback_ended`。托盘隐藏时切档仍静音，明确返回后 Core 恢复前台。该探针模拟音频，不验证声卡输出。
- **动态草稿**：`moments.updated` 先于命令结果时，已提交的帖子或评论原文会清空；等待期间改写的新输入保留。

本阶段结论不涵盖真实付费模型、音频设备出声、干净机器构建、跨机恢复与资源再分发授权。本轮未提交、未推送、未打开真实用户档案。
