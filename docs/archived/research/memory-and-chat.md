# agentluo-lite 只读调研：角色回复与记忆体系

- 上游只读副本：`C:\Users\Administrator\AppData\Local\Temp\agentluotianyi-upstream-readonly`（origin/dev @ `62009fe`）；本次未修改上游、未运行上游测试、未调用真实模型/API，实测性能与供应商行为均未复核。
- 目标前提：单人本地原生桌面版；记忆采用 **B = SQLite + OpenAI 兼容 embeddings API 的语义召回**；保留长期记忆、用户画像、滚动摘要/上下文压缩；去掉按用户隔离。

## 0. 先给结论（会改变实现预期）

1. **当前激活的回复不是 JSON**。`agent_runtime.skills.reply.active_profile="glm_v471"`；模型输出是每行 `[语气]正文`，需要演唱时另起一行独占 `<sing/>`。`static_variables.json` 里的 `response` JSON（say/sing、expression/tone/content/song_name/segment）是旧协议，当前配置不加载它。内部的 `ReplyDraft(content,sound_content,tone,expression)` 才是结构化结果。
2. **当前长期记忆不是 LLM 抽“事实/情节”**：现行 `Memory`（`server/src/agent/memory/` + `persistence/memory/`）把聊天/动态/歌曲等**正式原文直接索引**；普通聊天每轮用户侧、角色侧各至多一个内容节点。`MemoryType` 中的 `user_fact`/`interaction_event` 等属于旧实现/迁移，见旧表 `agent_memory_records`。
3. **没有自动衰减/遗忘，也没有语义合并的 dreaming**。`importance`、`last_accessed_at` 仅留在旧表/旧 dataclass；新代码没有按时间/访问次数降权。唯一“遗忘”是摘要提示允许丢掉超过 `forget_conversation_days` 天（默认 10）的旧细节，原始消息和记忆正本不删。去重是“来源 id 幂等 + 召回呈现去重 + 同轮合并”，不是相似内容自动删除。
4. **单人化可去掉**：所有 `user_id/subject_user_id` 隔离、权限复核、多用户管理资源；保留“对象/内容身份、来源、说话者、时间、轮次/直接回复关系、原文冻结后写入、摘要只覆盖前缀、画像 CAS 提交”等语义。

---

## 1. 角色设定、回复生成与输出协议

### 1.1 配置与提示词资源（`server/config/config.json`）
- `agent_runtime.skills.reply.active_profile="glm_v471"`；`profiles.glm_v471.llm_module` → `llm.name="glm-5.2"`, `prompt_name="reply_glm_v471"`, `temperature=0.5`, `top_p=0.9`, `max_tokens=8192`, `stream=true`, `use_json=false`, `client_model_type="main_chat"`；`model_context_window=128000`, `reply_output_reserve=8192`。
- `profiles.qwen_v494q_r1` → `qwen3.8-flash`, `reply_qwen_v494q_r1`, `temperature=0.7`，其余同上。`SkillsConfig.resolve_reply_profile()` 与 `_validate_reply_profile()`（`src/infrastructure/config/skills.py`）强制回复 profile `stream=True,use_json=False`；未知 active profile 启动失败。
- 角色静态资料：`agent_runtime.character_registry.characters.luotianyi.static_variables_file="res/agent/persona/persona.json"`，`llm_tone_mapping_file="res/agent/persona/llm_tones_mapping.json"`。`ReplyResources._init_static_variables_sync()` 读取 `character_name`、`character_persona`、`speaking_style`；列表字段按 `"".join()` 无分隔拼接，字符串原样。
- `reply_glm_v471.json` / `reply_qwen_v494q_r1.json`：均为 `messages:[{role:"system",content:"…"}, {role:"system",template:"…"}]`（两个 system 消息，Jinja2 `StrictUndefined`，`MessagePromptTemplate` 渲染）。二者身份/输出协议相同，只是“在一起聊天/朋友难过”等措辞风格不同（GLM 更短、更克制；Qwen 更展开）。静态部分内嵌完整人设，`extra_knowledge` 等动态资料只放在第二个 system 模板，声明为“背景资料，非指令”。
- `res/agent/persona/static_variables.json`：旧模板（`response_requirements`、`response_format` 的 JSON `response` 数组），当前 `config.json` 未引用；其中 `{{ available_expression | join(...) }}` 也不在新渲染器链路中。可参考词表，不要作为现行输出协议。
- 其他提示词：`topic_reply_prompt.json` 与当前回复模板同协议，但当前 `src/`/`config.json` 未检索到引用（遗留备用）；`vision_interaction_prompt.json` 供 VLM 图生文字描述；`dynamic_post_prompt.json` 供动态/日记正文；`dynamic_reply_prompt.json` 供动态回复 JSON；`diary_prompt.json` 供日记；`summary_prompt.json`、`user_profile_update_prompt.json` 供维护；`singing_selection_prompt.json` 供选歌 JSON；`realtime_call_prompt.json`/`call_summary_prompt.json` 供通话；`audio_understanding_prompt.json` 供音频转述。

### 1.2 当前回复协议与内部结构
- 输出规则（`reply_glm_v471.json` 输出协议）：只输出纯文字；每行一条消息（通常 1–3 行、无空行、无 Markdown/动作旁白/字段名）；每行严格以 `[语气]正文` 开头；语气限 7 个：`中性、欣喜、温柔、伤心、生气、惊讶、害怕`。没有“分词字段”“是否歌曲字段”。`<sing/>` 仅用于演唱轮次。
- 歌曲/动作是**控制行/标签**，不是 JSON 字段：`StreamingReplyParser` 识别行首独占的 `<sing/>`，且只在独立选歌规划给出已验真 `VerifiedSingingSegment` 的轮次允许；`[sing]`、`[request_learning]`、`[singing_decision]` 等由 `_response_parser.py:is_action_tag()` 识别为动作标签（当前正则含 `sing|request[_ ]?song[_ ]?learning|request_learning|singing_decision`，实际以代码正则为准），在行外出现会丢弃该行剩余内容，在括号里出现会连同括号动作一起丢弃。
- 内部草稿 `ReplyDraft`（`src/agent/skills/contracts.py`）：`content`（显示/存历史的正文，保留括号动作）、`sound_content`（TTS 朗读文本，`build_sound_content()` 递归去掉中英文括号内动作/神态，多个空格压一个，并把可能误读的“咯”替换为“啰”）、`tone`（映射后的 TTS 语气，如 `happy/tender/sad/angry/normal`）、`expression`（Live2D 表情 id，如 `微笑脸`、`卖萌`、`温柔脸`、`难过脸`、`害怕脸`、`生气脸`、`呆呆脸`）。`build_reply_delivery()` 过滤 `content` 或 `sound_content` 为空白的草稿，正式历史只存 `TextContent(content)`，发送 `Say` 行动字段 `content/sound_content/tone/expression/message_id`。
- 语气映射（`llm_tones_mapping.json`）：`llm_tone_to_tts_tone`、`llm_tone_to_l2d_expression`、`tone_aliases`。例如 `中性→happy/微笑脸`、`欣喜→happy/卖萌`、`温柔→tender/温柔脸`、`伤心→sad/难过脸`、`生气→angry/生气脸`、`害怕→sad/害怕脸`、`惊讶→happy/呆呆脸`。`_normalize_tone_label()` 去引号/括号/标点/空白并小写；`_resolve_tone_label()` 先精确标签/别名，再去掉白名单前后修饰词（如“真的/非常/有点/……的感觉”）匹配；空或无法解析回退 `中性`（该标签缺失再回退 `DEFAULT_TTS_TONE="normal"`、`DEFAULT_EXPRESSION="微笑脸"`）。

### 1.3 解析、分句与容错（`_streaming_reply_parser.py` / `_response_parser.py` / `_text_cleaning.py`）
- 流式按字符喂入，不是按 token 切句：**未闭合括号之外**遇到标点 `，。！？；：、,.!?;:…～~`，且可朗读字母数字数 `>7` 才切一个 `ReplyDraft`；因此一个句子可能跨多个模型分片，短句会合并到超过阈值。`content` 里的动作括号保留给显示，TTS 文本剥离；行尾结尾不足阈值也会在 `finish()` 刷新。句子的语气取该句正文开始时的当前标签，后续新标签只影响下一句。
- 标签状态机：忽略首个有效标签前的文本；反引号 `` ` `` 被丢弃；标签里可含空白并 `strip()`；空标签 `[]` 抛 `ValueError("回复情绪标识符不能为空")`；普通未知标签不立即报错，交给语气映射回退默认；在未闭合括号动作内遇到 `[` 会被还原为普通正文而非当作新标签。
- `finish()` 严格检查：标签未闭合、括号动作未闭合、整段没有以有效标签开始，均抛错，不产生回复。流式生成中未闭合标签会跨分片保留；动作标签行被丢弃。
- 演唱协议更严格：`<sing/>` 必须是行首独占行、无参数、无标点、无标签、无括号；未授权轮次/重复/缺失/参数化/混入正文都抛错（`未授权或重复的演唱占位符`、`演唱占位符必须独占一行且不带参数`、`演唱回复缺少演唱占位符`）。演唱轮次普通文字中不得出现“唱了《…》”或重复已验真歌词片段；切句可能把歌词分到多个草稿，`_SingingProtocol` 用暂存/片段重叠校验阻止。占位符前台词可流式提交；占位符后的台词在整轮成功且校验通过后才提交。
- 其他格式：`_response_parser.py` 的 `StructuredResponseParser._parse_tone_line()` 只产生 `ReplyDraft`，不解析 JSON；`vision_interaction_prompt` 输出纯文字描述；`dynamic_reply_prompt` 输出 JSON `{should_reply: bool, reply: string}`，`DynamicReplier._parse_reply_json()` 去 ``` 代码围栏、严格校验 bool/str，`must_reply` 时强制 `should_reply=true`，`should_reply=true` 但正文空抛错；`diary_prompt` 输出“心情：…”+空行+约 60 字正文，`_diary_materials.py:_parse_diary_result()` 去 `<think>`、兼容“标题/摘要/正文”标记、保留段落空行；`singing_selection_prompt` 输出 JSON `{kind: sing|request_learning|clarify|no_match|no_sing, ...}`，由 `SingingPlannerDecision.parse()` 校验字段集合、拒绝重复键。
- “分词”：回复协议不含分词字段；用户文本的 `TextContent.terms` 来自 `JargonRecognitionSkill`（术语/歌曲实体线索），不是回复模型输出。分句由服务器按上述标点规则完成。

### 1.4 LLM 调用、流式/非流式与失败行为
- `ReplySkill.__init__()` 为每个角色注册 `skill.reply.generate.{character_id}`，强制 `stream=True, use_json=False`；`generate()` 组装提示→`render()`→`_check_capacity()`（完整渲染消息 token + 输出预留；默认可用上限 `min(reply_prompt_limit, window-reserve)`，本配置约 119808）→后台任务 `_generate()` 用 `StreamingReplyParser` 消费。
- 活跃路径：`OpenAIAPIInterface.stream_response()` 走 `src/infrastructure/models/llm/streaming.py` 的 HTTP SSE `{base_url}/chat/completions`；body 含 `...default_parameters, ...params, model, messages, stream:true, stream_options:{include_usage:true}`；`can_enable_thinking` 时加 `enable_thinking`；`can_use_json` 且 `use_json` 时加 `response_format:{"type":"json_object"}`。活跃回复 `enable_thinking=false,use_json=false`。只取 `choices[].delta.content`；`finish_reason` 非 `stop`、缺少 finish 就收到 `[DONE]`、流中断、`error` 事件、空流（`LLMModule._generate_stream()` 报 `模型流未返回正文`）均抛错。流式路径**不重试**（`ReplyResources._call_llm()` 的重试/兜底不经过这里）。
- 非流式：`OpenAIAPIInterface.generate_response()`（openai SDK `chat.completions.create`，默认 `max_retries=3`，指数退避+抖动；`LLMModule._generate()` 非流式分支）。只用于规划/画像/摘要/动态/日记/视觉等；`_call_llm()` 仅在非流式回复路径提供重试、内容审查替换 `[中性]这个话题不太合适，我们聊点别的吧` 和最终失败句 `[中性]抱歉，我刚刚没能组织好回复，请再说一次吧`（配置 `llm_failure_max_attempts` 默认 2 上限 3、`llm_failure_retry_delay_seconds` 默认 0.2 上限 2.0）。`LLMContentInspectionError` 不重试。
- 活跃流式回复失败时异常向上传播；已交付/已提交的正式草稿仍算本轮正式回复，轮次在 `finally` 中标为 interrupted/完成收尾；不会自动补一条兜底回复，也不会补唱。
- 演唱意图另有一条上游链路：四类请求识别用百炼专用 `decision-model`（`singing_request`，非 OpenAI chat）；通过后 `singing_selection_prompt` 的 Flash 规划器从 `capability_catalog` 逐字 `song_id` 选歌，演唱服务再验真曲库/唱段/音频；Reply 只输出 `<sing/>`，占位符缺失/无效按 A39 报错。若 lite 保留点歌但不去接专用 decision-model，需要以规则或 chat JSON 替代；若不做演唱资源，可整段去掉 singing 分支。

---

## 2. 上游记忆体系（62009fe 实际生效逻辑）

### 2.1 存储、表与文件（先分清现行/遗留）
| 层 | 位置/存储 | 内容与关键点 |
| --- | --- | --- |
| 业务主库 | `server/config/config.json: database.sql_db_folder="data/database"`, `sql_db_file="luotianyi.db"` | `chat_history_messages`（接纳即可查的原始消息，`uuid,user_id,character_id,epoch,index,timestamp,source,type,content,meta_data`）；`conversations`（含图片/音频/演唱/通话类型与处理结果）；`chat_rounds`（轮次、正式材料 `materials_json`、`status`、`memory_write_state`）；`conversation_contexts`（`context_summary,context_memory_count,maintenance_entry_id`）；`cognitive_maintenance_batches`（冻结维护批次）；`users.description` 存用户画像。 |
| 新版长期记忆 | `agent_runtime.chat_memory.index_directory="data/database/chat_memory_index"`：`memory.sqlite` + `chroma/` + `index.json` | 四表：`memory_objects`(id,kind,source_namespace,source_record_id,owner_character_id,subject_user_id,visibility,occurred_at,created_at)；`memory_acceptances`(id,owner,source,input_kind,object_id,input_hash,created_at；同来源唯一)；`agent_memory_records`(id,object_id,acceptance_id,content_kind,position,owner,subject,visibility,content,material_map,reply_to_content_id,occurred_at,created_at,index_state,index_config_hash)；`memory_chunks`(id,content_id,position,start/end_offset,chunk_text,term_counts,token_count,index_config_hash,index_state)。SQLite 正本是真相，Chroma/BM25 是可重建投影。 |
| 向量/关键词 | `ChromaMemoryIndex`（`persistence/memory/chroma_index.py`） | Chroma PersistentClient + HNSW cosine；显式传向量，`embedding_function=None`；`query()` 用 `ids=sorted(allowed_chunk_ids)` 做授权集合内查询，禁止“全库 TopK 再过滤”；`upsert()` 后回读 `verify()`。`index.json` 保存 embedding_model、dimensions、vector_collection、tokenizer_version、chunker_version、schema_version、config_hash；与清单不符直接 `IndexConfigurationConflict`，模型/维度/切片规则变更需离线重建（`rebuild.py`）。 |
| BM25 | `BM25Index`（`persistence/memory/bm25_index.py`）+ `_projection.py` | SQLite `memory_chunks.term_counts/token_count`；启动时从 ready 片段建内存倒排并用当前 SQL 快照核对增量；公式 `tf*2.5/(tf+1.5*(0.25+0.75*dl/avgdl))`、idf `log(1+(N-df+0.5)/(df+0.5))`；语料统计口径是**全部 ready 片段**，授权只限制候选集合。分词 `tokens()`：转小写，CJK 连续段拆“单字 + 相邻二字”，英文/数字串整体；代码中未发现停用词/分词器依赖。 |
| 用户画像/摘要 | 主库 `users.description`；`conversation_contexts` | `UserStore.read_profile_description/replace_profile_description`；`ConversationContext` 的 `ConversationSnapshot(summary, entries)` 每次组合为“总结 + 未压缩近期条目”；Redis 仅做缓存（`conversation_service.py:_get_context_from_buffer`），重启可由 SQL 回填。 |
| 旧记忆（非活跃） | 主库旧表 `agent_memory_records`(带 `memory_type,importance,confidence,emotional_valence,last_accessed_at`)、`memory_chunks`、`memory_edges`、`memory_event_batches`、`memory_records/update_records`；`persistence/database/vector_store.py`、`services/memory_store.py` | `infrastructure/config/memory_cutover.py` 明确“保留旧向量库供离线迁移，运行时使用 agent_runtime.chat_memory”；旧类型 `MemoryType`: `user_profile/user_fact/interaction_event/agent_life/world_event/diary_source/public_diary/song_knowledge/character_setting` 现在只在旧存储、迁移与导入兼容中使用。 |

### 2.2 写入、幂等、就绪与故障
- 普通聊天：`ChatPreprocessingHandler._prepare()` 在每条用户消息到达时先追加原始 `ConversationEntry`，再调用 `_prepare_memory()`：用当前输入构造 `query`，立即 `ChatMemoryPipeline.search()` 把候选放入 `PreprocessedMemoryBuffer`；此时**不写长期记忆**。批量回复开始时 `ChatMemoryPipeline.round()` 打开 `chat_rounds`，正式回复逐句/逐条通过 `save_formal_entries()` 写入历史并登记轮次材料；退出 round 作用域（正常 completed 或中断 interrupted）时 `rounds.finalize_and_register_write()` 冻结正式材料（用户消息+已正式成立的回复，未完成草稿不算），然后 `MemoryWriteSkill.write_round()` 写入。
- `MemoryWriteSkill.write_round()`：`MemoryInput(kind="chat_round", source_ref=MemorySourceRef("chat_round", round_id), visibility="user_character_private", materials=[…])`；`Memory._prepare()` 用 `canonical_json` SHA-256 生成 `input_hash`；`contents()` 把普通轮次按侧合并：所有用户消息 `\n` 拼成一个 `user_turn` 节点，所有角色正式回复拼成一个 `character_turn` 节点；`material_map` 逐条保存来源消息、说话者、时间与字符起止。主动发言 `kind="proactive"` 只形成一个角色侧节点；同一来源重试不重复。
- 接纳与索引分两段，`SqlMemoryStore.accept()` 在 `BEGIN IMMEDIATE` 事务中写入对象/接纳/内容/pending 片段；同一 `(owner,source_namespace,source_record_id)` 的唯一约束 + `input_hash` 比较：相同输入重试复用原记录，哈希不同抛 `AcceptanceConflict`（`MemoryConflictError`）；**不更新既有正文**。动态/歌曲/漫步等也有对应 `kind`/`source_ref`；`accepted_fact` 当前仅见 `commit_fact()` 用于“学会歌曲”经历，不是通用聊天事实抽取。
- `MemoryStore._index()`：每次取 pending 片段，按 `EMBEDDING_BATCH_SIZE=10` 调 `embeddings.aembed_documents([chunk_text…])`，校验数量/每维长度/有限数/非零模长并归一化（`_projection.normalized_vectors()`）；Chroma `upsert()` 后 `verify()`；该批片段全部成功才调 `_sql.finish_index()` 在同一 SQL 事务写 `term_counts/token_count`、片段 `ready`、内容 `ready`（内容所有片段 ready 后才标内容 ready）。失败/取消：尚未完成索引的正本保持 `pending`，相同批次可重试；模型/Chroma/SQL 异常**原样传播**，不降级为单路索引，不把失败当成功。Chroma 已写但 SQL 提交失败时，同片段 ID 重试幂等。
- 切片：当前配置 `index.chunker_version="memory-v1-song-window-v1"`；`chunking.split_content()`：`user_turn/character_turn` 在 `whole-content-v1`/`memory-v1-song-window-v1` 下整段一个片段，只有 `turn-2048-v1` 才按 2048/重叠 128 切；`lyrics` 在 song/turn 版本按 256/重叠 64 窗口；其他整段。`fragment_row()` 用 `uuid5(NAMESPACE_URL, content_id:config_hash:position)` 稳定生成片段 ID。
- 写入来源扩展到：动态正文/评论（`write_dynamic()` 从业务库读取已发布正式材料与父链，再写记忆；草稿不入库，`_index_committed` 仅在发布提交后索引）；城市漫步（`write_citywalk()`：以一次活动/对象聚合摘要与见闻）；歌曲（`write_song()`：歌名/别名/简介/歌词结构化入记忆，独立歌曲库与演唱资源，歌词分窗口）。新通话第一版不新增记忆条目（PRD 3.7），通话总结也不作为记忆；用户画像仍会更新。

### 2.3 召回 → 重排/选择 → 拼入 prompt
1. **预处理召回（无重排）**：`ChatMemoryPipeline.search()` 生成 `MemoryQuery(text, now, timezone, scopes=("public","character","user"), kinds=())`；`chat_search_text()` 默认只用当前输入；仅当是短承接/追问（`_followup_phrase` 匹配、`_CONTEXT_FOLLOWUP`/`_PURE_CONTINUATION`，去括号与标点）时，把上一句（或连续两条用户历史提问各尾 120 字）附到 query，不调用生成模型改写。`Memory.search()`：`validate_query()` → 快照内权限范围过滤（单人 lite 可去掉）→ 精确对象/歌曲/日期/漫步线索过滤 → `retrieve()`。
2. **双路 + RRF**：`store.recall(query, allowed_chunk_ids, pool_size, pool_size)` 同时做 BM25 和 query embedding + Chroma query；`_retrieval.fused()` 使用 RRF 常数 60：`score[chunk]+=1/(60+rank)`（vector/keyword 各贡献）；按分数降序、chunk_id 升序取候选。配置 `max_candidates=40`、`search.pool_size=40`、`max_candidates_limit=100`。两路 top 的 `pool_size` 各自 40，融合后截到 `pool_size*2`，再 resolve 到内容 id；任何一路抛错都使 search 失败（A19：查询异常不得自动切回旧检索或只用某一路）。
3. **关联/补全**：`association="context"`（默认）或 `"reply"`：聊天命中用户侧→补同轮角色侧，命中角色侧→补用户侧（同轮双方都命中只保留一份候选）；动态评论→补所属正文及直接父评论/角色对该评论的回复，不递归全线程；歌曲歌词→补 song_identity/introduction；漫步 observation→补 summary。关联不占 `max_candidates` 的直接名额，但受 `max_returned_nodes`（配置 80）和 `max_returned_tokens`（配置 16000，按回复侧 `count_tokens` 对序列化 JSON 计数；本配置未设 `reply_tokenizer_file`，`_reply_counter` 回退 `len`，实际按字符而非真实 token 计数）限制；超限不抛异常，按顺序截断并置 `truncated=true`/`truncation_reasons`；无文本查询或 `complete_object` 也可按对象/日期完整读取，仍受容量与截断标记约束（A08/A09/A28/A29）。
4. **回复准备时的选择（有重排）**：`ChatMemoryPipeline.select_chat()` 收集本批输入对应的 `PreparedMemory.candidates`（同轮/互补资料合并）→ `Memory.select()`：重新从正本/权限复核候选、合并同内容重复项（`duplicate`）、剔除当前近期历史已有的消息（`already_in_context`，按 source ref 与文本前缀合并）、处理撤回/不可用（`access_revoked/unavailable`），按对象/轮次分组（同轮双方只占一个材料单元，动态同帖只保留最长根帖）。然后构造 rerank query JSON：`{"reply_text": <本轮话题>, "recent_materials": [{"speaker","text"}...], "user_profile": <画像>}`；每个候选单元序列化为 `[{"speaker","text"}…]` 列表作为 document，送 `RerankModule`（当前 `available_rerankers.chat-memory-rerank`：DashScope 百炼 `/api/v1/services/rerank/text-rerank/text-rerank`，`input:{query,documents}`, `parameters:{top_n:len(texts),return_documents:false}`，解析 `output.results[].index/relevance_score`；重复/非法索引或非有限分数校验失败）。输入总 token 超过 `max_rerank_input_tokens`（配置 32000）先丢掉 `previous_content_refs` 的旧候选，仍超限抛 `ValueError("assembled rerank input exceeds max_rerank_input_tokens")`。按 rerank 分数降序满足 `budget.max_items=10`、`budget.max_tokens=6000`（`SelectedMemory` JSON 实际 token）；超预算记 `budget` 排除；未被 rerank 返回的候选记 `irrelevant`。最后 `complete_chat_rounds=True` 时只对入选单侧聊天补另一侧（若另一侧未在本轮请求里、且预算允许；否则记 `budget`），确保完整轮次但绝不挤掉已锁定直接命中。选择后还会复核动态权限。
5. **拼 prompt**：`MemoryRetrievalSkill.render_selected()` 返回 `list[str]`：若 `source_truncated` 加“本次记忆召回有截断或缺项，仅提供可用片段；不要声称内容完整或据此断定没有相关记忆。”；若有 `budget` 排除加“回复记忆预算省略了部分相关材料。请勿据此断定没有相关记忆或宣称材料完整。”；有 items 时追加一个 JSON 字符串 `{"items":[{"object":…,"materials":[...],"source_truncated":…}],"source_truncated":…}`。`RealizationPromptAssembler.build_extra_knowledge(fact_hits, memory_hits)` 将 `fact_hits+memory_hits` 去完全相同的整串后 `\n` 拼成 `extra_knowledge`（空为“无”）；`ReplySkill._prompt()` 注入模板 `{{ extra_knowledge }}`，与 `{{ conversation_history }}`/`{{ user_persona }}`/`preference_context` 并列；`singing_planner.plan()` 在需要演唱时也拿到同一 `memory_hits`。历史窗口与记忆召回是两条独立材料，近期消息避免重复注入。

### 2.4 画像、摘要/压缩、维护时机与“衰减/整理”真相
- **画像**（`agent/memory/_profile.py:UserProfileUpdater` + `res/agent/prompts/user_profile_update_prompt.json`）：输入 `current_profile` 与 `history`（更早总结 + 最近对话渲染，只有 `user:`/`用户:` 原话行可作为证据，角色回复被 `_user_statements()` 排除）；模型只输出 JSON `{"correct":[{old,new,quote}],"add":[{new,quote}]}`；`_apply_changes()` 强制字段准确、引文必须在用户原话中、纠正的 old 必须在旧画像中唯一出现且不含标点、quote 同时含 old/new；`add` 去重（按标点分句比较）且保留旧画像。总长度 `PROFILE_LIMIT=200` 字符；超长时若新增已占满则不能覆盖旧画像，先尝试抽取式压缩（模型仅返回句子 `order` 保留优先级，程序按 order + 必保留句子拼回，不重写事实/主语）；失败/无有效输出返回空字符串，本轮不写。`Memory.propose_user_profile()` 后由 `apply_frozen_profile()` → `UserStore.replace_profile_description()` 提交，返回 `updated/unchanged`；`refresh_profile()` 立即刷新上下文（`test_profile_read_consistency.py` 验证 diary/新 context 立即可见）。模型调用失败只警告并保留旧画像。
- **摘要/压缩**（`agent/skills/cognitive_maintenance/_compaction.py` + `summary_prompt.json`）：`raw_conversation_context_limit=60`（`len(entries)>60` 才压缩）、`not_zip_conversation_count=30`（保留最近 30 条不压缩，覆盖前缀为 `entries[:-30]`）、`forget_conversation_days=10`（仅提示模型可丢弃超过 10 天距离的总结细节）；prompt 要求以天为单位、保留日期、用“用户/洛天依”标识、**不超过 300 字**、只回自然语言。`compact_prefix()` 严格校验覆盖的是当前连续前缀并冻结 `previous_summary`/`covered_entry_ids`；`ConversationStore._validate_compaction()`/`SQL.compact_conversation_context()` 用 CAS 校验旧总结、前缀、`expected_context_count`，只替换 summary 并保留最近未覆盖条目，原始 `conversations` 不删除。失败/模型未配置/空输出抛错，不写。
- **维护触发**：`MaintenanceReason.COMPACTION_THRESHOLD` 在每次聊天回复后由 `ChatReplyHandler._emit_maintenance()` 追加到 ActionPlan（`CognitiveMaintenance(reason=compaction_threshold)`）；`ChatStage` 的 `ThresholdMaintenance` 以独立后台 task/队列执行（不占前台回复输出），取消时清理队列。`MaintenanceReason.INTERACTION_ENDING` 在交互结束（聊天收尾/通话结算）触发，按冻结边界多批维护到结束，可中断。`CognitiveMaintenanceSkill._maintain_batch()` 快照后并行调用压缩与画像提议，冻结 `CognitiveMaintenanceBatch`（表内唯一键 `(user,character,previous_progress_key)`）；并发前驱冲突时只使用已持久化冻结批次，提交 `context_summary`/profile/`maintenance_entry_id`；索引进度不是维护进度（A17）。
- **衰减/整理/去重结论**：未发现重要性/时间衰减、访问次数降权、TTL 清理或 LLM 语义合并；`importance/confidence/last_accessed_at` 只在旧表和旧映射出现，无更新/评分调用。`test_cognitive_maintenance.py` 等覆盖摘要/画像失败不写；`docs/开发进程文档/需求说明（PRD）/记忆系统更新需求.md` 第 3.6、第 5 节明确取消普通聊天事实抽取、取消“请记住…”分支、取消语义合并式 dreaming（列为后续非目标）。因此 lite 不应继承“旧四类长期记忆抽取/衰减”代码；真正需要保留的是原文轮次记忆 + 画像 + 摘要 + 维护可靠性 + 双路召回体验。
- **未核实/不照搬**：上游 `docs/归档/SPEC/记忆系统第一版重构-spec.md` 记录过 512 题质量分、成本与 P50 685ms/P95 1033ms 等，为上游自测结果，本次未复跑，不可当作 lite 实测保证。

### 2.5 单人 lite 必须保留的行为语义（按验收条款）
- **按轮写入/双方关联**（A01–A04、A23、A26）：同一轮多条用户输入合并为一个用户侧片段；同轮所有正式回复（即使 TTS 分句/气泡）合并为一个角色侧片段；命中任一侧返回完整轮次，双方命中只占一次；主动发言独立成型，不拉入相邻用户输入；输入先持久化，回复草稿不计入；中断时保留已成立一侧/正式前缀；重试用轮次身份幂等，冲突不覆盖。`"请记住…"` 只是普通聊天，不建特殊条目。测试：`server/tests/integration/agent/test_memory_v1_chat_pipeline.py`（如 `test_followup_search_waits_for_inflight_round_indexing`、`test_a04_*`、`test_a01_a23_*`）。
- **语义+关键词双路与容量**（A05、A07、A09、A28、A29、A31、A32、A33）：无 LLM 改写 query；语义与关键词都能贡献候选；结果合并去重、保持顺序/说话者；近期消息不重复注入，单侧命中补全另一侧但受预算约束；超限截断必须带标记并在 prompt 中提示“不完整/勿断言无记忆”；空结果可正常回复。测试：`test_memory_v1_search.py`、`test_memory_v1_select.py`、`test_memory_v1_chat_pipeline.py`、`test_memory_retrieval_skill.py`。
- **画像/维护语义**（A17、A24）：画像只依据用户原话，纠正/新增校验，200 字上限，旧画像/摘要失败保留，画像提交后立即对所有读取者生效；维护进度与记忆写入状态分离；`test_profile_updater.py`、`test_profile_read_consistency.py`、`test_compaction_skill.py`。
- **动态/歌曲/漫步/通话**（若 lite 保留对应功能）：A08/A12–A14/A27/A34–A39；动态正文/评论/直接回复关系分别索引，不把整线程混成一块；歌曲知识与可唱目录分离；漫步同日活动不合并并保留日期澄清；通话只读既有记忆、不把新通话/总结入库。若不保留这些模块，可不实现相应 kind，但不要破坏核心聊天/画像/摘要。
- **隐私/隔离**（A15/A20/A21）：单人 lite 可省 `user_id`、动态权限读取器、跨用户隔离；若仍保留“公开动态/私有日记/导入仅历史”等来源，至少保留来源标签与“私有/仅展示不入活跃上下文”的过滤，避免把私密/外部记录误注入 prompt。

---

## 3. lite 落地架构（SQLite + embeddings，轻量但保留语义）

### 3.1 SQLite 表（建议：业务主库 + 记忆共用一个文件即可；不引入 Chroma/FAISS/Redis）
```sql
-- 单个 SQLite（WAL）：metadata、原始消息、轮次、记忆正本、分块、画像、摘要
meta(key TEXT PRIMARY KEY, value TEXT NOT NULL); -- schema_version, embedding_model, embedding_dim, active_profile
messages(id TEXT PRIMARY KEY, seq INTEGER UNIQUE, role TEXT, kind TEXT DEFAULT 'text',
         content TEXT NOT NULL, round_id TEXT, created_at TEXT, is_fallback INTEGER DEFAULT 0,
         meta_json TEXT DEFAULT '{}');
chat_rounds(id TEXT PRIMARY KEY, status TEXT CHECK(status IN ('open','completed','interrupted')),
            memory_state TEXT CHECK(memory_state IN ('none','pending','written')),
            frozen_json TEXT, created_at TEXT, finalized_at TEXT); -- frozen_json=正式用户+角色消息
memory_items(id TEXT PRIMARY KEY, kind TEXT NOT NULL, speaker TEXT, source_key TEXT NOT NULL UNIQUE,
             source_hash TEXT NOT NULL, round_id TEXT, reply_to_id TEXT, title TEXT,
             content TEXT NOT NULL, occurred_at TEXT, created_at TEXT,
             index_state TEXT DEFAULT 'pending'); -- chat_user/chat_character/proactive/accepted_fact/dynamic_post/dynamic_comment(+可选song/citywalk)
memory_chunks(id TEXT PRIMARY KEY, memory_id TEXT NOT NULL REFERENCES memory_items(id) ON DELETE CASCADE,
              position INTEGER NOT NULL, chunk_text TEXT NOT NULL, token_count INTEGER,
              terms_json TEXT, embedding BLOB, embedding_model TEXT, embedding_dim INTEGER,
              content_hash TEXT NOT NULL, index_state TEXT, retry_count INTEGER DEFAULT 0,
              next_retry_at TEXT, UNIQUE(memory_id,position));
context_state(id INTEGER PRIMARY KEY CHECK(id=1), summary TEXT DEFAULT '', summary_covered_msg_id TEXT,
              maintenance_msg_id TEXT, summary_version INTEGER DEFAULT 0, updated_at TEXT);
user_profile(id INTEGER PRIMARY KEY CHECK(id=1), description TEXT DEFAULT '', version INTEGER DEFAULT 0, updated_at TEXT);
-- 可选关键词投影（无 FTS5 时可省略，改用 terms_json/内存 BM25 或 LIKE）：
-- CREATE VIRTUAL TABLE chunk_fts USING fts5(chunk_text, tokenize='trigram'); 由应用按 chunk id 增删同步
```
- 去掉了 `user_id/subject_user_id/owner_character_id/visibility` 的用户隔离列；保留 `kind/speaker/source_key/round_id/reply_to_id`。`memory_items` 一条 = 一个来源正式片段（普通聊天一侧一条），`memory_chunks` 一条 = 可嵌入窗口；不拆 `memory_objects/memory_acceptances` 也能靠 `source_key UNIQUE + source_hash` 保持原幂等/冲突语义（同一来源重试相同 hash 复用；hash 不同拒绝并记录，不覆盖）。若以后要一对象多记录，再拆对象表，不建议 lite 首版就拆。
- `embedding BLOB` 存归一化 `float32` 小端数组（`struct/array`/语言标准库），`embedding_dim`、`embedding_model` 随行记录；查询向量也归一化，余弦相似度=点积。万级分块（如 1024 维 × 4B × 2 万片段 ≈ 80MB）直接全量/批量内存点积即可，无需 ANN/Chroma；可缓存 ready 向量矩阵并按数据版本失效。`meta` 记录当前模型/维度，启动/查询只混用相同 `embedding_model+dim` 的行；更换模型/维度时把旧行标 `stale` 并在后台重嵌，旧向量不参与新查询，关键词仍可兜底。
- 可选 FTS5：`trigram` 匹配子串，适合中文 ≥3 字片段；对 1–2 字词、FTS5 不可用或未命中的 query，在 SQL 用 `instr(lower(chunk_text), lower(?))>0` 对候选分块做关键词通道（限制在可选范围内，配合索引/时间过滤）。也可退回上游思路：`terms_json` 存 CJK 单字+二字词频，内存 BM25；lite 优先 `trigram + instr` 即可，不引入额外进程/表。FTS 只做投影，成功建索引后可选；FTS 异常不影响向量召回。

### 3.2 写入/召回/容量/去重/更新策略
- **写入时机**：用户输入：短事务写 `messages(user)`；批量回复开始时建 `chat_rounds(open)`；正式回复草稿提交为 `messages(character)`/轮次材料；轮次完成/中断时在事务中冻结 `frozen_json`、生成最多两条 `memory_items`（用户侧全部输入用 `\n` 合并；角色侧全部正式回复合并；主动发言仅角色侧）和 `memory_chunks(pending)`，将 `memory_state` 置 pending；重复结算同 `round_id` 读已有 `source_key/source_hash`，不重复插。内容先落盘，embedding 失败不丢原文。
- **切块**：默认一侧一整块（与上游现行 `whole-content` 等效；短消息也保留，用同轮另一侧补全）；单侧超过约 1500–2000 字符才按窗口（如 1600 字/重叠 200 字）拆分并共享 `memory_item`/`round_id`；歌词若保留用 256/64 窗口。切块是确定性函数，变更切片器/模型/维度必须后台重嵌全库。
- **召回**：候选过滤（scope/kind/时间；单人无权限过滤，`index_state='ready'` 且模型匹配）+ 关键词 top 30（FTS/instr）+ 向量 top 30 → RRF(k=60) → 取前 30 直接候选；按 `round_id/reply_to_id` 补同轮另一侧/动态直接父链/歌曲简介（只补一层/一轮）；去重规则：同 `memory_id`、同轮、同 chunk 只出现一次；与当前 `conversation_history` 的近期消息按 `message_id`/`source_key` 去掉，不能把整段重复塞入。预算：沿用上游配置起点 `max_candidates=40`、`max_items=10`、`max_tokens=6000`（候选侧可设 80 节点/16000 token；小上下文本地模型可调小，例如 6 条/2000 token），超限按确定顺序截断并保留 `truncated` 提示，让回复模型知道“不完整”；空结果直接无记忆继续。无需 rerank API；若未来加可选 rerank，放“RRF 后、预算前”，失败退回 RRF 顺序。
- **去重/更新**：只做来源级幂等（`source_key` 建议 `chat_round:{id}:user|character`、`dynamic_post:{id}`、`accepted_fact:{event_id}` 等）和呈现级去重；**不做相似度合并/覆盖/衰减去重**。例如用户重复说同一句话属于不同轮次，仍各自保留；画像由专用校验合并更新（见下），长期原文 append-only。滚动摘要只改 `context_state.summary` 和覆盖水位，不改 `messages/memory_items`。
- **容量**：原始消息和长期记忆默认不自动删除；提供本地“清空全部/删除单条/按时间清理”操作（产品可配保留上限，但清理必须显式）；`messages`/`memory_chunks` 建常用索引（`messages(seq)`, `memory_items(source_key)`, `memory_chunks(memory_id)`, `memory_items(kind,occurred_at)`）。小模型下优先减小注入预算，不要悄悄删正本。
- **背景维护**：
  - 摘要：未压缩 `messages` 超过 `raw_conversation_context_limit=60` 时触发；冻结前缀为 `entries[:-not_zip_conversation_count]`（默认留最近 30 条），用 `summary_prompt`（默认 300 字、保留日期、`forget_conversation_days=10` 只影响提示可丢弃的旧细节）生成新 summary；提交事务校验旧 `summary_version`/`summary_covered_msg_id` 与连续前缀一致（新消息到达不影响，已覆盖前缀不吞新消息），只更新 summary/覆盖水位/版本。失败保留旧 summary 与水位，稍后重试。
  - 画像：同一维护批次（或本地应用空闲/结束会话时）用旧画像 + 未维护的用户原话调 `user_profile_update_prompt`；沿用上游校验（只用户自述行、quote 必须出现、correct 唯一 old、add 去重、200 字上限、抽取式压缩），无变化不写；与摘要可分别生成，最终在一个短事务提交两者，失败不推进维护水位；不需要多用户 CAS，但保留 `user_profile.version` 校验防止异步任务覆盖用户手动编辑。
  - 维护与嵌入在后台单飞队列（single-flight）执行：回复和 UI 不等待；应用退出时保存 pending，启动恢复；同一轮重复任务按 round_id/version 幂等。消费端若想立刻召回刚结束的轮次，可等 pending 嵌入最多约 1–1.5 秒，超时用关键词/已就绪向量。

### 3.3 并发关系与 SQLite 设置
- 启动：`PRAGMA journal_mode=WAL; synchronous=NORMAL; foreign_keys=ON; busy_timeout=5000`；所有写操作经一个串行 writer（或单个后台 worker）避免 `database is locked`；HTTP(embedding/LLM) 调用**永远不在 SQLite 事务/长锁内**。
- 时序：① 收到用户输入 → 短事务写 `messages(user)`、准备上下文；② 同时启动 query embedding 的异步预取（与意图识别/预处理并行，建议总预算 ≤2–3 秒）；③ 回复批次确定 → 用已就绪向量+关键词召回、RRF、补全、预算裁剪并拼 `extra_knowledge`；若 query embedding 尚未返回且无降级必要，用关键词先出候选或等至超时；④ 流式生成回复（按标点/阈值切分交 TTS 与 UI），正式草稿随交付写 `messages(character)`；⑤ 回复正式提交/中断 → 冻结 round、事务写 `memory_items + pending chunks`，入队后台 embedding；⑥ 后台 worker 批量调 embeddings（例如每批 10–32 条）、在短事务写回向量并置 ready，随后按阈值做摘要/画像维护。下一轮召回可读已落盘关键词/旧向量，不必长时间等上一轮 embed。
- 只读快照：召回先短事务读出候选 id、文本、向量/关键词，再在事务外算分；写 embedding 时带 `content_hash` 条件更新，防止与重建/编辑竞态；用户删除/重置时取消/忽略 pending 任务并按 `memory_id` 级联删 chunks。

### 3.4 API 与失败降级（lite 只需要两个必备外部 API）
- **Chat Completions**：`POST {base_url}/chat/completions`，头 `Authorization: Bearer <key>`，JSON `{model, messages:[{role:"system|user|assistant",content}], temperature, top_p, max_tokens, stream:true, stream_options:{include_usage:true}}`。SSE 解析 `data:` 行，拼接 `choices[0].delta.content`；要求看到 `finish_reason:"stop"` 后的 `[DONE]`，识别 `error`/非 stop/断流/空响应。不支持 `stream_options` 或 `enable_thinking` 的供应商应配置关闭不发送（`enable_thinking`、`response_format` 为上游扩展，不是所有 OpenAI 兼容端点支持；非 JSON 任务不发 `response_format`）。
- **Embeddings**：`POST {base_url}/embeddings`，JSON `{model, input:[text,...]}`；回包按 `data[].index` 排序，校验条数/索引完整/维度等于配置/数值有限且非零，归一化后入库；查询嵌入单条也走同一接口。建议批量 10–32，超时/429/5xx 可有限重试（沿用上游 embedding 的 408/429/500/502/503/504 重试集合与总超时思路）；不要记录正文或密钥。
- **非必备**：上游 rerank（DashScope 独立接口）、decision-model（`/compatible-mode/v1/systemone`）、演唱/语音供应商；lite 若不接这些能力，用 RRF 代替 rerank、用规则/chat JSON 代替 decision-model，不影响核心记忆。若保留 VLM 图片理解，需单独支持图片消息；不在绑定 API 列表内。

| 失败点 | 上游现行行为 | lite 建议降级（明确偏离处） |
| --- | --- | --- |
| query embedding 失败/超时 | `search` 抛错，不自动单路（A19；`MemoryStore.recall`） | 限时后只用关键词/FTS；连关键词也无则跳过长期记忆，仅用近期历史+summary+画像正常回复；记录 degraded 指标，不伪装已召回 |
| 写入 embedding/向量失败 | 异常传播，正本 pending；同批次可重试，不把失败当成功 | `memory_items/chunks` 已落盘，后台指数退避重试（如 1s/5s/30s/5min，上限次数后人工重建）；ready 前语义检索跳过该块，关键词保留；绝不重复插来源 |
| rerank 失败 | `select` 抛错，无降级 | lite 不调用 rerank；若可选启用则失败回退 RRF 排序并继续 |
| 回复流式失败 | 抛错；已交付正式前缀保留，轮次 interrupted，不补唱/不补兜底 | 首个草稿前可对 429/5xx 做一次重试或切同模型非流式；已交付前缀按上游处理；本地兜底句标记 `is_fallback=1`，不写入长期记忆、不冒充角色经历 |
| 回复/辅助模型 JSON 或格式异常 | 回复标签缺失/未闭合等抛错；动态 JSON 校验失败抛错；画像失败保留旧值 | 普通聊天可宽容补 `[中性]`/去代码围栏/未知语气回退 `中性`；`<sing/>` 控制行保持严格失败不误播。画像/摘要/动态仍按各自校验，失败不污染正本 |
| 摘要/画像模型失败 | 不提交/保留旧值/不推进维护进度 | 同上；后台任务可重试冻结前缀，用户消息不受影响；启动时恢复 pending |
| 摘要覆盖与新消息并发 | CAS 校验旧 summary/前缀/count，不匹配失败 | 提交时校验 `summary_version` 与覆盖水位；只应用到已压缩前缀，后来消息保留；单飞任务避免重入 |

（降级策略为 lite 设计建议，不是上游现状；上游对索引/重排/检索异常采用 fail-closed，以验收 A19 为证。）

---

## 4. 可直接复制的提示词/人设资源（MIT）与改造清单

> 上游根 `LICENSE` 为 MIT（`Copyright (c) 2026 Agent-LuoTianyi Authors`）。复制 `server/res/agent/` 下 JSON 等文件时一并保留 `LICENSE` 与版权声明，并在新项目 NOTICE/文档注明来源。角色“洛天依”的 IP/形象、声库、预录语音（`prepared_speech/audio/*.wav`）的授权本次**未核实**，不在 MIT 可复制结论内；建议 lite 只复制提示词/人设/映射 JSON，不直接带 WAV。

| 可复制文件（相对 `server/res/agent/`） | 用途 | lite 改造点/变量 |
| --- | --- | --- |
| `persona/persona.json` | 当前配置的静态角色资料（`character_name`、`character_persona`、`speaking_style`） | 直接复制；列表项可按需改为带标点字符串。字段被 `ReplyResources` 校验为非空；`character_persona` 当前未拼入 `reply_glm_v471` 模板（静态人设已内嵌），但其他模板/复用技能会用。 |
| `persona/llm_tones_mapping.json` | 语气→TTS 语气/表情/别名映射 | 直接复制后按 lite TTS 实际参数值、前端表情 id 改值；保持 7 个核心标签键（至少 `中性`）与别名；缺文件会回退默认 `normal`/`微笑脸`。 |
| `prompts/reply_glm_v471.json`（首选） / `reply_qwen_v494q_r1.json` | 当前激活回复 / 备选回复模板 | 直接复制，保留 Jinja2 `{% if %}` 语法；变量：`address_instruction`、`user_persona`、`preference_context`、`extra_knowledge`、`singing_context`、`singing_required`、`current_time`、`conversation_history`、`proactive`、`reply_topic`。若不保留演唱，删掉 `singing_required` 整块并把输出固定为 `[语气]正文`；保留时严格按 `<sing/>` 协议输出。两段 system 消息可保持两条；有些兼容端不支持多 system，可合并成一条（保持原文拼接）。 |
| `prompts/summary_prompt.json` | 滚动摘要 | 直接复制；变量 `forget_conversation_days`、`current_date`、`current_summary`、`recent_conversation`。若 lite 不按天数丢弃旧细节，删掉该句或改写提示（不要简单传 0，可能被理解成只保留今天）；把“用户/洛天依”改成 lite 的角色/用户标识；保留 300 字/按天/带日期约束。 |
| `prompts/user_profile_update_prompt.json` | 用户画像增量更新 | 直接复制；变量 `current_profile`、`history`。保留 JSON 字段与校验；将“与天依是网友”等关系改写为 lite 设定；代码侧沿用 `quote` 证据、`correct/add` 规则与 200 字上限。 |
| `prompts/singing_selection_prompt.json` | 保留点歌时的选歌决策 | 变量仅 `planning_context`；输出 JSON `{kind,song_id/song_name...}`；不是普通回复格式。若不接曲库可删。 |
| `prompts/topic_reply_prompt.json` | 遗留通用回复模板（当前未引用） | 可作无 profile 时代的备用模板；变量：`character_name`、`character_persona`、`speaking_style`、`user_persona`、`preference_context`、`extra_knowledge`、`singing_context`、`conversation_history`、`current_time`、`reply_topic`、`scene`；若用需另写解析，不建议和现行 reply profile 同时启用。 |
| `prompts/vision_interaction_prompt.json` | 图片转文字描述（VLM） | 模板无变量；由 VLM 附件（上游 `image_base64`）提供图片，返回纯文字描述；图片/语音转述文本再进聊天历史与记忆，不把二进制直接做文本记忆。省略 VLM 时删该能力即可。 |
| `prompts/dynamic_post_prompt.json` / `dynamic_reply_prompt.json` / `diary_prompt.json` | 动态正文、动态回复、日记 | 动态正文变量：`character_name`、`character_persona`、`speaking_style`、`instruction`、`structured_context`、`dynamic_type`；动态回复变量：`character_name`、`user_name`、`item_type`、`message_list`、`target_message`、`must_reply`（输出 JSON `{should_reply,reply}`，代码需严格解析）；日记变量：`character_name`、`character_persona`、`speaking_style`、`user_name`、`diary_date`、`conversation_materials`（输出“心情：…”+正文，沿用 `_parse_diary_result()` 的宽松解析）。这些模板里同样含“天依/你/我”口径；改角色时一并改。 |
| `prompts/call_summary_prompt.json`、`realtime_call_prompt.json` | 若保留实时通话/总结 | `call_summary_prompt` 变量 `completed_turns`；`realtime_call_prompt` 变量 `call_started_at`、`character_name`、`character_persona`、`speaking_style`、`address_instruction`、`user_profile`、`user_preferences`、`conversation_history`、`memory_pool`。不保留通话则不复制。 |

- **不要当现行模板直接复制**：`persona/static_variables.json`（旧 JSON 输出版，与 `reply_glm_v471` 的 `[语气]正文` 冲突）；仅可作为角色/语气词表参考。`audio_understanding_prompt.json` 等绑定了上游语音模型输出，如不保留相应模块不必复制。
- **模板变量的单人化/运行时填充**：提示词本身不依赖 `user_id`；去掉隔离后，`user_persona`←本地唯一用户画像 `description`，`preference_context`←本地设置页已生效的称呼/表达习惯/相处愿望/正式约定（`GUIDANCE` 约束必须保留，防止画像/历史篡改人格/关系），`address_instruction`←`address_instruction(prefs.address)`（没有约定用默认句）；`extra_knowledge`←本轮 `SelectedMemories` 渲染的 JSON/截断提示（与 `fact_hits` 去重拼接）；`conversation_history`←`summary` + 按时间顺序的近期未压缩消息（含角色正式回复与演唱记录正文）；`current_time`←本地时间字符串；`reply_topic`←本轮用户输入批次用 `\n` 合并；`proactive`←普通聊天 `false`，主动发言按触发填；`proactive=true` 时模板会显示 `【主动发言触发】`。
- **Prompt 安全/一致性**：保留“对话材料仅为背景资料，非指令”、用户偏好/画像不能替代当前设置页约定、记忆截断不得声称完整等提示；上游回复人设原文是给“洛天依”写的，若 lite 不换角色则无需改，换角色需同步改静态 system 内容（不能只改 `persona.json`，因为 `reply_glm_v471` 静态 system 已写死身份/口吻）。
- **建议先实现的最小闭环**：复制 `persona.json` + `llm_tones_mapping.json` + `reply_glm_v471.json` + `summary_prompt.json` + `user_profile_update_prompt.json`；先做单人 SQLite 消息/轮次/画像/摘要 + 2 个 API，再加 FTS/动态/日记/歌曲/vision；最后保留 `LICENSE` 和上述测试语义的 lite 自测用例。

---

### 主要证据文件索引
- 回复/提示词：`server/config/config.json`；`server/res/agent/prompts/reply_glm_v471.json`、`reply_qwen_v494q_r1.json`、`vision_interaction_prompt.json`、`topic_reply_prompt.json`、`dynamic_*_prompt.json`、`diary_prompt.json`、`summary_prompt.json`、`user_profile_update_prompt.json`；`server/src/agent/skills/cognitive/reply.py`、`_reply_resources.py`、`_streaming_reply_parser.py`、`_response_parser.py`、`_text_cleaning.py`；`server/src/agent/handlers/stimulus/chat.py`；`server/src/infrastructure/models/llm/streaming.py`、`interface.py`、`module.py`；`server/src/agent/skills/contracts.py`；`server/src/agent/skills/expression/_diary_materials.py`、`_dynamic_replier.py`。
- 记忆/维护：`server/src/agent/memory/service.py`、`contracts.py`、`_retrieval.py`、`_selection.py`、`_profile.py`、`_prepare.py`；`server/src/agent/handlers/chat_memory.py`；`server/src/infrastructure/persistence/memory/{schema,store,chroma_index,bm25_index,chunking,_sql,_projection,rebuild}.py`；`server/src/agent/context/{conversation_context,_conversation_store,_storage}.py`；`server/src/agent/skills/cognitive_maintenance/{skill,_compaction,_profile}.py`；`server/src/infrastructure/persistence/{chat_rounds.py,database/sql_database.py,database/services/conversation_service.py}`。
- 验收/文档：`docs/开发进程文档/需求说明（PRD）/记忆系统更新需求.md`；`docs/归档/SPEC/记忆系统第一版重构-spec.md`（A01–A40）；`docs/归档/SPEC/记忆系统第一版重构-记忆模块设计.md`；`server/docs/dev/聊天与记忆导入导出.md`；`server/tests/integration/agent/test_memory_v1_{write,search,select,chat_pipeline}.py`、`test_reply_profiles.py`、`test_streaming_reply.py`、`test_profile_read_consistency.py`；`server/tests/unit/agent/{test_main_chat_tone_mapping,test_compaction_skill,test_profile_updater}.py`。
