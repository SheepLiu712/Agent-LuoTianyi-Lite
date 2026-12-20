"use strict";

const $ = (id) => document.getElementById(id);
let bridge = null;
let pending = new Map();
let requestSeq = 0;
let state = { config: {}, history: [], moments: [], currentRound: null, thinking: false, call: null, callTimer: null, callStartedAt: 0, importPreview: null, world: null, memory: null, singing: null, settingsLoaded: false };

function toast(message, kind) {
  const el = document.createElement("div");
  el.className = "toast" + (kind === "error" ? " error" : "");
  el.textContent = message;
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

function call(method, params) {
  return new Promise((resolve, reject) => {
    if (!bridge) { reject(new Error("bridge 未就绪")); return; }
    const id = "r" + (++requestSeq);
    pending.set(id, { resolve, reject });
    bridge.request(id, method, JSON.stringify(params || {}));
  });
}

function escapeHtml(text) {
  return String(text == null ? "" : text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fileUrl(path) {
  if (!path) return "";
  let p = String(path).replace(/\\/g, "/");
  if (!p.startsWith("/")) p = "/" + p;
  return "file://" + encodeURI(p);
}

function mediaUrl(media) {
  if (!media) return "";
  if (media.url) return media.url;
  if (media.path) return fileUrl(media.path);
  return "";
}

function showView(name) {
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  if (name === "moments") { loadMoments(); }
  if (name === "world") { loadWorld(); }
  if (name === "memory") { loadMemory(); }
  if (name === "singing") { loadSinging(); }
  if (name === "settings") { loadSettings(); }
  if (name === "data") { loadData(); }
}

function applyTheme(config) {
  const ui = (config && config.ui) || {};
  document.documentElement.dataset.theme = ui.theme || "system";
  document.documentElement.style.setProperty("--base-font", (ui.font_size || 14) + "px");
  document.body.style.fontSize = (ui.font_size || 14) + "px";
}

// ------------------------------------------------------------------ 聊天
function renderMessages() {
  const box = $("chat-messages");
  box.innerHTML = "";
  for (const m of state.history) box.appendChild(messageElement(m));
  box.scrollTop = box.scrollHeight;
}

function messageElement(m) {
  const el = document.createElement("div");
  el.className = "msg " + (m.role === "user" ? "user" : "agent");
  el.dataset.id = m.id;
  const avatar = document.createElement("div");
  avatar.className = "avatar";
  const av = state.avatar;
  if (m.role === "assistant") {
    if (av && av.url) { const img = document.createElement("img"); img.src = av.url; avatar.appendChild(img); } else avatar.textContent = "♪";
  } else {
    if (av && av.url) { const img = document.createElement("img"); img.src = av.url; avatar.appendChild(img); } else avatar.textContent = "👤";
  }
  const body = document.createElement("div");
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (m.kind === "image" && m.media_id) {
    const img = document.createElement("img");
    img.className = "attached";
    const url = mediaUrl(m._media);
    if (url) img.src = url;
    img.alt = "[图片]";
    img.onerror = () => { img.replaceWith(document.createTextNode("🖼 [图片]")); };
    bubble.appendChild(img);
  }
  if (m.kind === "voice" && m.media_id) {
    const tag = document.createElement("div");
    tag.className = "small muted";
    tag.textContent = "🎤 语音消息";
    bubble.appendChild(tag);
  }
  const text = document.createElement("span");
  text.textContent = m.content || "";
  bubble.appendChild(text);
  body.appendChild(bubble);
  const meta = document.createElement("div");
  meta.className = "meta";
  const time = document.createElement("span");
  time.textContent = (m.local_time || m.created_at || "").toString().slice(11, 16) || "";
  meta.appendChild(time);
  if (m.role === "assistant" && m.kind !== "call") {
    if (m.expression) { const e = document.createElement("span"); e.textContent = m.expression; meta.appendChild(e); }
    if (m.audio_error) {
      const retry = document.createElement("button");
      retry.className = "retry"; retry.textContent = "语音失败，重试";
      retry.onclick = async () => { try { await call("chat.retry_tts", { message_id: m.id }); } catch (e) { toast(e.message, "error"); } };
      meta.appendChild(retry);
    }
  }
  if (m.kind === "call") bubble.style.opacity = "0.85";
  body.appendChild(meta);
  el.appendChild(avatar); el.appendChild(body);
  return el;
}

function appendMessage(m, scroll = true) {
  if (!m || !m.id) return;
  if (state.history.some((x) => x.id === m.id)) return;
  state.history.push(m);
  const box = $("chat-messages");
  box.appendChild(messageElement(m));
  if (scroll) box.scrollTop = box.scrollHeight;
  const mid = extractMediaId(m);
  if (mid && !m._media) {
    call("media.info", { media_id: mid }).then((info) => { m._media = info; const el = box.querySelector('[data-id="' + m.id + '"]'); if (el) { const fresh = messageElement(m); el.replaceWith(fresh); } }).catch(() => {});
  }
}

function extractMediaId(m) {
  return m && (m.media_id || (m.meta && m.meta.media_id));
}

async function sendText() {
  const text = $("chat-input").value.trim();
  if (!text) return;
  $("chat-input").value = "";
  try {
    await call("chat.send_text", { text });
  } catch (e) { toast("发送失败：" + e.message, "error"); }
}

async function loadHistory() {
  try {
    const res = await call("chat.history", { limit: 100 });
    state.history = res.messages || [];
    for (const m of state.history) {
      const mid = extractMediaId(m);
      if (mid) { try { const info = await call("media.info", { media_id: mid }); m._media = info; } catch (e) {} }
    }
    renderMessages();
  } catch (e) { toast("加载聊天记录失败：" + e.message, "error"); }
}

async function sendImageFile(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const res = await call("chat.send_image", { data_base64: String(reader.result), filename: file.name });
      if (res && res.media) appendMessage({ id: res.user_message_id, role: "user", kind: "image", content: "[图片]", media_id: res.media.id, _media: res.media, created_at: new Date().toISOString(), local_time: new Date().toISOString() });
    } catch (e) { toast("发送图片失败：" + e.message, "error"); }
  };
  reader.readAsDataURL(file);
}

async function sendVoiceData(res) {
  if (!res || !res.ok) { toast((res && res.error) || "录音失败", "error"); return; }
  try {
    const result = await call("chat.send_voice", { data_base64: res.data_base64, duration_ms: res.duration_ms, mime_type: res.mime_type });
    if (result && result.media) appendMessage({ id: result.user_message_id, role: "user", kind: "voice", content: "[语音消息]", media_id: result.media.id, _media: result.media, created_at: new Date().toISOString(), local_time: new Date().toISOString() });
  } catch (e) { toast("发送语音失败：" + e.message, "error"); }
}

// ------------------------------------------------------------------ 引擎事件
function handleEvent(event) {
  const type = event.type;
  if (type === "engine.ready") { $("engine-state").textContent = "● 本地引擎已就绪"; return; }
  if (type === "engine.failed") { $("engine-state").textContent = "● 引擎启动失败"; toast(event.error || "引擎启动失败", "error"); return; }
  if (type === "chat.user_message") {
    const m = event.message;
    if (m.kind === "image" || m.kind === "voice") { /* 已在发送时乐观追加；若重复则由 appendMessage 去重 */ if (!state.history.some((x) => x.id === m.id)) appendMessage(m); }
    else appendMessage(m);
    return;
  }
  if (type === "chat.message") { appendMessage(event.message); return; }
  if (type === "chat.state") {
    state.thinking = event.state === "thinking";
    $("typing-indicator").classList.toggle("hidden", !state.thinking);
    return;
  }
  if (type === "chat.round_done") { state.thinking = false; $("typing-indicator").classList.add("hidden"); return; }
  if (type === "chat.error") { toast("回复出错了：" + (event.error || "未知错误"), "error"); return; }
  if (type === "tts.error") {
    const row = state.history.find((m) => m.id === event.message_id);
    if (row) { row.audio_error = event.error || "TTS 失败"; }
    return;
  }
  if (type === "tts.ready") {
    const row = state.history.find((m) => m.id === event.message_id);
    if (row) row.audio_error = null;
    return;
  }
  if (type === "moments.updated") { refreshUnread(); if (document.querySelector("#nav button.active")?.dataset.view === "moments") loadMoments(); return; }
  if (type === "world.task_started" || type === "world.task_finished") {
    if (document.querySelector("#nav button.active")?.dataset.view === "world") loadWorld();
    if (type === "world.task_finished") { const t = (event.detail && event.detail.places) || null; toast("世界任务「" + event.task_key + "」" + (event.status === "success" ? (event.outcome === "skipped" ? "跳过" : "完成") : "失败：" + (event.message || "")), event.status === "failed" ? "error" : ""); }
    return;
  }
  if (type === "settings.updated") { state.config = event.config || state.config; applyTheme(state.config); return; }
  if (type === "call.started") { openCallOverlay(event.call_id); return; }
  if (type === "call.ended") { closeCallOverlay(event); return; }
  if (type === "call.message") { addCallLine("天依", event.text || ""); return; }
  if (type === "call.transcript") { addCallLine("你", event.text || ""); return; }
  if (type === "call.warning") { toast(event.text || "通话时间快到了"); return; }
  if (type === "call.error") { toast("通话错误：" + (event.error || ""), "error"); return; }
  if (type === "audio.failed") { toast("播放失败：" + (event.error || ""), "error"); return; }
  if (type === "avatar.react") { if (event.text) { state._touchText = event.text; } return; }
  if (type === "memory.profile_updated") { if (document.querySelector("#nav button.active")?.dataset.view === "memory") loadMemory(); return; }
  if (type === "data.imported" || type === "data.reset") { loadHistory(); refreshUnread(); return; }
}

async function refreshUnread() {
  try { const res = await call("moments.list", { limit: 1 }); const n = res.unread || 0; const b = $("unread-badge"); b.textContent = n; b.classList.toggle("hidden", n === 0); } catch (e) {}
}

// ------------------------------------------------------------------ 动态
async function loadMoments() {
  try {
    const res = await call("moments.list", { limit: 50 });
    state.moments = res.posts || [];
    const box = $("moments-list");
    box.innerHTML = "";
    for (const p of state.moments) {
      const el = document.createElement("div");
      el.className = "list-item";
      const who = p.author_type === "agent" ? "洛天依" : "你";
      const title = document.createElement("div");
      title.className = "title";
      title.innerHTML = "<span>" + (p.author_type === "agent" ? "♪ " : "") + who + (p.visibility === "private" ? " <span class='pill'>私密</span>" : "") + (p.source_type !== "user_post" && p.source_type !== "system" ? " <span class='pill'>" + escapeHtml(p.source_type) + "</span>" : "") + "</span><span class='muted small'>" + escapeHtml((p.created_at || "").slice(0, 16).replace("T", " ")) + "</span>";
      const body = document.createElement("div");
      body.className = "body";
      body.textContent = p.content || "";
      el.appendChild(title); el.appendChild(body);
      if (p.allow_comment) {
        const row = document.createElement("div");
        row.className = "comment-input";
        const input = document.createElement("input");
        input.placeholder = "写评论…";
        const btn = document.createElement("button");
        btn.className = "primary small-btn"; btn.textContent = "评论";
        btn.onclick = async () => { const text = input.value.trim(); if (!text) return; try { await call("moments.comment", { post_id: p.id, content: text }); input.value = ""; loadMoments(); } catch (e) { toast(e.message, "error"); } };
        row.appendChild(input); row.appendChild(btn); el.appendChild(row);
        input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") btn.click(); });
      }
      const comments = document.createElement("div");
      comments.className = "comments hidden";
      comments.dataset.post = p.id;
      el.appendChild(comments);
      box.appendChild(el);
    }
    if (state.moments.length === 0) box.innerHTML = "<div class='card muted'>还没有动态呢～发布第一条或者等天依分享她的日常吧。</div>";
    const n = res.unread || 0; const b = $("unread-badge"); b.textContent = n; b.classList.toggle("hidden", n === 0);
  } catch (e) { toast("加载动态失败：" + e.message, "error"); }
}

async function publishMoment() {
  const text = $("moment-input").value.trim();
  if (!text) { toast("先写点什么吧～"); return; }
  try { await call("moments.publish", { content: text }); $("moment-input").value = ""; loadMoments(); } catch (e) { toast(e.message, "error"); }
}

// ------------------------------------------------------------------ 世界任务
const WORLD_TITLES = { bili_dynamic_fetcher: "B站官方动态同步", dynamic_interaction: "动态互动", diary: "每日日记", citywalk: "城市漫步", song_knowledge: "VCPedia 新歌知识", auto_song_learner: "自动学歌", qq_music_credential_refresh: "QQ 音乐凭据刷新", expired_event_cleanup: "过期事件清理" };
async function loadWorld() {
  try {
    const res = await call("world.status", {});
    state.world = res;
    const box = $("world-list");
    box.innerHTML = "";
    const note = document.createElement("div"); note.className = "muted small"; note.textContent = "今日：" + res.local_date + " · 仅在启动时检查一次，不设定时器"; box.appendChild(note);
    for (const t of res.tasks || []) {
      const el = document.createElement("div"); el.className = "list-item";
      const pillClass = t.running ? "running" : t.status;
      const statusText = t.running ? "执行中" : t.status === "success" ? (t.outcome === "skipped" ? "已跳过" : "已完成") : t.status === "failed" ? "失败（下次启动重试）" : t.status === "disabled" ? "已禁用" : "今日未运行";
      const counts = t.detail && Object.keys(t.detail).length ? "<div class='sub'>" + escapeHtml(JSON.stringify(t.detail)) + "</div>" : "";
      el.innerHTML = "<div class='title'><span>" + (WORLD_TITLES[t.key] || t.title || t.key) + "</span><span><span class='pill " + pillClass + "'>" + statusText + "</span> <button class='ghost small-btn' " + (t.running || !t.enabled ? "disabled" : "") + ">立即刷新</button></span></div>" +
        "<div class='sub'>尝试次数：" + t.attempts + (t.finished_at ? " · 完成于 " + escapeHtml((t.finished_at || "").slice(11, 19)) : "") + "</div>" +
        (t.last_error ? "<div class='sub' style='color:var(--danger)'>最近错误：" + escapeHtml(t.last_error) + "</div>" : "") + counts;
      el.querySelector("button").onclick = async () => { try { toast("正在运行： " + t.key); await call("world.run", { task_key: t.key }); loadWorld(); } catch (e) { toast("运行失败：" + e.message, "error"); } };
      box.appendChild(el);
    }
  } catch (e) { toast("读取世界任务失败：" + e.message, "error"); }
}

// ------------------------------------------------------------------ 记忆
async function loadMemory() {
  try {
    const res = await call("memory.list", { limit: 150 });
    state.memory = res;
    const p = res.profile || {};
    $("profile-input").value = p.description || "";
    $("summary-text").textContent = p.summary || "（还没有生成摘要）";
    const s = res.stats || {};
    $("memory-stats").textContent = "长期记忆 " + (s.items || 0) + " 条 · 分块 " + (s.chunks || 0) + "（已索引 " + (s.ready || 0) + "，待索引 " + (s.pending || 0) + "）· 向量模型：" + (s.embedding_model || "未配置");
    const box = $("memory-list"); box.innerHTML = "";
    for (const item of res.items || []) {
      const el = document.createElement("div"); el.className = "list-item";
      const del = document.createElement("button"); del.className = "ghost small-btn"; del.textContent = "删除"; del.onclick = async () => { if (!confirm("确定删除这条长期记忆？")) return; try { await call("memory.delete", { id: item.id }); loadMemory(); } catch (e) { toast(e.message, "error"); } };
      const title = document.createElement("div"); title.className = "title"; title.innerHTML = "<span><span class='pill'>" + escapeHtml(item.kind) + "</span> " + escapeHtml(item.title || "") + "</span>";
      title.appendChild(del);
      const sub = document.createElement("div"); sub.className = "sub"; sub.textContent = (item.local_time || "") + " · " + (item.speaker || "");
      const body = document.createElement("div"); body.className = "body"; body.textContent = item.content;
      el.appendChild(title); el.appendChild(sub); el.appendChild(body); box.appendChild(el);
    }
    const pref = await call("preferences.get", {});
    const eff = pref.effective || {};
    $("pref-address").value = eff.address || ""; $("pref-expression").value = eff.expression || ""; $("pref-wish").value = eff.wish || ""; $("pref-proposal").value = eff.agreement || "";
    const pend = pref.pending || {};
    $("pref-pending").textContent = pend.proposal ? "待审核提议：" + pend.proposal + "（" + (pend.reason || "") + "）" : "";
  } catch (e) { toast("加载记忆失败：" + e.message, "error"); }
}

// ------------------------------------------------------------------ 歌曲
async function loadSinging() {
  try {
    const res = await call("singing.catalog", {});
    state.singing = res;
    $("singing-path").textContent = "曲库目录：" + res.path + " · 已发现 " + (res.songs || []).length + " 首可唱歌曲";
    const box = $("singing-list"); box.innerHTML = "";
    for (const song of res.songs || []) {
      const el = document.createElement("div"); el.className = "list-item";
      el.innerHTML = "<div class='title'><span>♪ " + escapeHtml(song.title) + "</span><button class='primary small-btn'>唱一段</button></div><div class='sub'>" + escapeHtml((song.aliases || []).join(" / ") || "无别名") + " · " + song.segment_count + " 个唱段" + (song.emotion_tags && song.emotion_tags.length ? " · " + escapeHtml(song.emotion_tags.join("、")) : "") + "</div>";
      el.querySelector("button").onclick = async () => { try { const r = await call("singing.play", { song_id: song.song_id }); toast("正在演唱《" + r.title + "》· " + r.segment_name); } catch (e) { toast("演唱失败：" + e.message, "error"); } };
      box.appendChild(el);
    }
    if (!(res.songs || []).length) box.innerHTML = "<div class='card muted'>曲库还是空的。把兼容格式的歌曲目录（songs/歌名/歌名.json + mp3）放到上面的曲库目录后点刷新即可。</div>";
    const wished = res.wished_songs || {};
    const names = Object.keys(wished);
    $("wish-list").textContent = names.length ? names.map((n) => n + "（" + (wished[n].status || "pending") + "）").join("、") : "愿望清单是空的。在聊天里说「/唱 歌名」就可以登记愿望。";
  } catch (e) { toast("加载曲库失败：" + e.message, "error"); }
}

// ------------------------------------------------------------------ 设置
const PROVIDERS = [
  ["chat", "主对话模型"], ["assist", "辅助模型（规划/摘要/动态/日记）"], ["embedding", "Embedding 向量模型"],
  ["vision", "视觉模型（图片理解）"], ["audio", "音频模型（语音理解）"], ["realtime", "实时通话（Qwen Realtime）"],
];
function buildProviders(config) {
  const box = $("providers"); box.innerHTML = "";
  const providers = (config && config.providers) || {};
  const setSecrets = new Set((config && config._secrets_set) || []);
  for (const [key, label] of PROVIDERS) {
    const p = providers[key] || {};
    const card = document.createElement("div"); card.className = "subcard";
    const hasKey = setSecrets.has("providers." + key + ".api_key") || !!p.api_key;
    const fields = key === "realtime"
      ? [["endpoint", "WSS Endpoint"], ["model", "模型名（含 realtime）"], ["api_key", "API Key"], ["max_sentence_silence", "静音判定毫秒"]]
      : [["base_url", "Base URL"], ["model", "模型名"], ["api_key", "API Key"], ["timeout_seconds", "超时秒数"]];
    card.innerHTML = "<h4>" + label + "</h4><div class='form-grid'>" + fields.map(([f, l]) => {
      const v = f === "api_key" ? "" : (p[f] == null ? "" : String(p[f]));
      const placeholder = f === "api_key" ? (hasKey ? "已设置（留空保持不变）" : "未设置") : "";
      return "<label>" + l + "<input data-provider='" + key + "' data-field='" + f + "' type='" + (f === "api_key" ? "password" : "text") + "' value='" + escapeHtml(v) + "' placeholder='" + placeholder + "'></label>";
    }).join("") + "</div>" + (key === "assist" || key === "embedding" || key === "vision" || key === "audio" || key === "realtime" ? "<div class='muted small'>未填写的 Base URL / API Key 会继承主对话设置。</div>" : "");
    box.appendChild(card);
  }
}

async function loadSettings() {
  try {
    const res = await call("settings.get", {});
    state.config = res.config; state.paths = res.paths; state.settingsLoaded = true;
    const c = res.config; const ui = c.ui || {};
    applyTheme(c);
    $("cfg-theme").value = ui.theme || "system"; $("cfg-font").value = ui.font_size || 14;
    $("cfg-volume").value = ui.tts_volume == null ? 1 : ui.tts_volume; $("cfg-speed").value = ui.tts_speed == null ? 1 : ui.tts_speed;
    $("cfg-live2d").checked = ui.live2d_enabled !== false; $("cfg-autoplay").checked = ui.auto_play_tts !== false; $("cfg-tray").checked = ui.close_to_tray !== false;
    buildProviders(c);
    const tts = c.tts || {};
    $("cfg-tts-provider").value = tts.provider || "openai"; $("cfg-tts-concurrency").value = tts.concurrency || 2;
    const oa = tts.openai || {}; const gsv = tts.gpt_sovits || {};
    $("tts-openai-url").value = oa.base_url || ""; $("tts-openai-key").value = ""; $("tts-openai-key").placeholder = (c._secrets_set || []).includes("tts.openai.api_key") ? "已设置（留空保持不变）" : "未设置";
    $("tts-openai-model").value = oa.model || ""; $("tts-openai-voice").value = oa.voice || ""; $("tts-openai-format").value = oa.response_format || "mp3";
    $("tts-gsv-version").value = gsv.api_version || "v2"; $("tts-gsv-url").value = gsv.base_url || ""; $("tts-gsv-ref").value = gsv.ref_audio_path || ""; $("tts-gsv-prompt").value = gsv.prompt_text || ""; $("tts-gsv-lang").value = gsv.text_lang || "zh"; $("tts-gsv-split").value = gsv.text_split_method || "cut5";
    $("tts-openai").classList.toggle("hidden", (tts.provider || "openai") !== "openai");
    $("tts-gsv").classList.toggle("hidden", tts.provider !== "gpt_sovits");
    $("tts-line").textContent = "TTS：" + ((c.tts || {}).provider || "none") + (((c._secrets_set || []).length || true) ? "" : "");
    const wt = ((c.world || {}).tasks || {});
    const cw = wt.citywalk || {}, bi = wt.bili_dynamic_fetcher || {}, sl = wt.auto_song_learner || {}, qq = wt.qq_music_credential_refresh || {};
    $("adv-amap-key").value = ""; $("adv-amap-key").placeholder = (c._secrets_set || []).includes("world.tasks.citywalk.amap_key") ? "已设置（留空保持不变）" : "未设置";
    $("adv-city").value = cw.city || "上海市"; $("adv-prob").value = cw.daily_run_probability == null ? 0.5 : cw.daily_run_probability;
    $("adv-bili-uid").value = bi.bilibili_uid || "36081646"; $("adv-bili-cookie").value = bi.cookie_file || "";
    $("adv-singing-path").value = (c.singing || {}).resource_path || "";
    $("adv-learner-res").value = sl.resource_dir || ""; $("adv-learner-dir").value = sl.song_learner_dir || "";
    $("adv-qq-cred").value = sl.credential_file || qq.credential_file || "";
  } catch (e) { toast("读取设置失败：" + e.message, "error"); }
}

async function saveAdvanced() {
  const patch = {
    world: { tasks: {
      citywalk: { amap_key: $("adv-amap-key").value.trim(), city: $("adv-city").value.trim() || "上海市", daily_run_probability: parseFloat($("adv-prob").value || "0.5") },
      bili_dynamic_fetcher: { bilibili_uid: $("adv-bili-uid").value.trim() || "36081646", cookie_file: $("adv-bili-cookie").value.trim() },
      auto_song_learner: { resource_dir: $("adv-learner-res").value.trim(), song_learner_dir: $("adv-learner-dir").value.trim(), credential_file: $("adv-qq-cred").value.trim() },
      qq_music_credential_refresh: { credential_file: $("adv-qq-cred").value.trim() },
    } },
    singing: { resource_path: $("adv-singing-path").value.trim() },
  };
  try { await call("settings.save", { patch }); toast("高级设置已保存"); await loadSettings(); } catch (e) { toast("保存失败：" + e.message, "error"); }
}

async function saveModels() {
  const patch = { providers: {} };
  document.querySelectorAll("#providers input").forEach((inp) => {
    const p = inp.dataset.provider, f = inp.dataset.field;
    patch.providers[p] = patch.providers[p] || {};
    let v = inp.value.trim();
    if (f === "max_sentence_silence") patch.providers[p][f] = parseInt(v || "500", 10);
    else if (f === "timeout_seconds") patch.providers[p][f] = parseFloat(v || "120");
    else patch.providers[p][f] = v;
  });
  try { await call("settings.save", { patch }); toast("模型设置已保存"); await loadSettings(); } catch (e) { toast("保存失败：" + e.message, "error"); }
}

async function saveUi() {
  const patch = { ui: {
    theme: $("cfg-theme").value, font_size: parseInt($("cfg-font").value || "14", 10),
    tts_volume: parseFloat($("cfg-volume").value), tts_speed: parseFloat($("cfg-speed").value),
    live2d_enabled: $("cfg-live2d").checked, auto_play_tts: $("cfg-autoplay").checked, close_to_tray: $("cfg-tray").checked,
  } };
  try { await call("settings.save", { patch }); toast("界面设置已保存"); } catch (e) { toast("保存失败：" + e.message, "error"); }
}

async function saveTts() {
  const provider = $("cfg-tts-provider").value;
  const patch = { tts: { provider, concurrency: parseInt($("cfg-tts-concurrency").value || "2", 10), openai: {
    base_url: $("tts-openai-url").value.trim(), api_key: $("tts-openai-key").value.trim(), model: $("tts-openai-model").value.trim(),
    voice: $("tts-openai-voice").value.trim(), response_format: $("tts-openai-format").value,
  }, gpt_sovits: {
    api_version: $("tts-gsv-version").value, base_url: $("tts-gsv-url").value.trim(), ref_audio_path: $("tts-gsv-ref").value.trim(),
    prompt_text: $("tts-gsv-prompt").value, text_lang: $("tts-gsv-lang").value.trim() || "zh", text_split_method: $("tts-gsv-split").value.trim() || "cut5",
    legacy: { path: "/api/tts", refer_wav_path: $("tts-gsv-ref").value.trim(), prompt_text: $("tts-gsv-prompt").value, text_language: $("tts-gsv-lang").value.trim() || "zh", prompt_language: $("tts-gsv-lang").value.trim() || "zh", cut_punc: "" },
  } } };
  // gsv legacy 使用 refer_wav_path；v2 使用 ref_audio_path
  try { await call("settings.save", { patch }); toast("TTS 设置已保存"); await loadSettings(); } catch (e) { toast("保存失败：" + e.message, "error"); }
}

// ------------------------------------------------------------------ 数据
async function loadData() {
  try {
    const res = await call("settings.get", {});
    const p = res.paths || {};
    $("paths-box").innerHTML = "数据目录：" + escapeHtml(p.data || "") + "<br>备份目录：" + escapeHtml(p.backups || "") + "<br>日志目录：" + escapeHtml(p.logs || "") + "<br>曲库目录：" + escapeHtml(p.singing || "");
    state.paths = p;
  } catch (e) {}
  try { const logs = await call("logs.list", { limit: 1 }); } catch (e) {}
}

// ------------------------------------------------------------------ 通话
function openCallOverlay(callId) {
  state.call = { id: callId };
  $("call-overlay").classList.remove("hidden");
  $("call-status").textContent = "通话中 · 说话就会自动识别并回应";
  $("call-lines").innerHTML = ""; $("call-timer").textContent = "00:00";
  state.callStartedAt = Date.now();
  clearInterval(state.callTimer);
  state.callTimer = setInterval(() => { const s = Math.floor((Date.now() - state.callStartedAt) / 1000); $("call-timer").textContent = String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0"); }, 500);
  $("btn-mute").textContent = "静音";
}
function addCallLine(who, text) { const el = document.createElement("div"); el.textContent = who + "：" + text; $("call-lines").appendChild(el); $("call-lines").scrollTop = $("call-lines").scrollHeight; }
function closeCallOverlay(event) {
  clearInterval(state.callTimer); state.call = null; $("call-overlay").classList.add("hidden");
  if (event && event.error) toast("通话结束：" + event.error, "error"); else if (event && event.summary) toast("通话结束 · " + event.summary); else toast("通话已结束");
  setTimeout(loadHistory, 300);
}

async function startCall() {
  try {
    const cap = await call("call.capability", {});
    if (!cap.available) { toast("无法通话：" + (cap.reasons || []).join("；"), "error"); return; }
    $("call-overlay").classList.remove("hidden"); $("call-status").textContent = "正在连接实时语音服务…";
    await call("call.start", {});
  } catch (e) { $("call-overlay").classList.add("hidden"); toast("发起通话失败：" + e.message, "error"); }
}

// ------------------------------------------------------------------ 初始化
function bind() {
  document.querySelectorAll("#nav button").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));
  $("btn-send").onclick = sendText;
  $("chat-input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendText(); } });
  $("btn-stop").onclick = async () => { try { await call("chat.cancel", {}); } catch (e) { toast(e.message, "error"); } };
  $("btn-image").onclick = () => $("file-image").click();
  $("file-image").onchange = (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) sendImageFile(f); };
  $("btn-voice").onclick = async () => {
    const btn = $("btn-voice");
    if (!btn.dataset.recording) { try { const r = await call("voice.start_record", {}); if (!r.ok) { toast(r.error || "无法开始录音", "error"); return; } btn.dataset.recording = "1"; btn.textContent = "🔴 点击结束录音"; } catch (e) { toast(e.message, "error"); } }
    else { btn.dataset.recording = ""; btn.textContent = "🎤 语音"; try { const r = await call("voice.stop_record", {}); await sendVoiceData(r); } catch (e) { toast(e.message, "error"); } }
  };
  $("btn-touch-head").onclick = async () => { try { const r = await call("chat.touch", { area: "头" }); if (r.text) toast("天依：" + r.text); } catch (e) {} };
  $("btn-live2d").onclick = () => { state.live2dHidden = !state.live2dHidden; call("window.live2d_visible", { visible: !state.live2dHidden }).catch(() => {}); };
  $("btn-call").onclick = startCall;
  $("btn-hangup").onclick = async () => { try { await call("call.hangup", {}); } catch (e) { toast(e.message, "error"); } };
  $("btn-mute").onclick = async () => { const muted = $("btn-mute").textContent !== "静音"; try { await call("call.set_muted", { muted: !muted }); $("btn-mute").textContent = !muted ? "取消静音" : "静音"; } catch (e) {} };
  $("btn-moments-refresh").onclick = loadMoments; $("btn-moment-publish").onclick = publishMoment;
  $("btn-world-refresh").onclick = loadWorld;
  $("btn-memory-refresh").onclick = loadMemory;
  $("btn-profile-save").onclick = async () => { try { await call("memory.update_profile", { description: $("profile-input").value }); toast("画像已保存"); loadMemory(); } catch (e) { toast(e.message, "error"); } };
  $("btn-maintain").onclick = async () => { try { toast("正在整理摘要与画像…"); await call("memory.maintain_now", {}); loadMemory(); toast("整理完成"); } catch (e) { toast(e.message, "error"); } };
  $("btn-rebuild").onclick = async () => { if (!confirm("将为所有记忆切片重新生成向量索引（需要配置 Embedding 模型），继续吗？")) return; try { await call("memory.rebuild_index", {}); toast("已加入重建队列"); } catch (e) { toast(e.message, "error"); } };
  $("btn-pref-save").onclick = async () => { try { const r = await call("preferences.submit", { patch: { address: $("pref-address").value, expression: $("pref-expression").value, wish: $("pref-wish").value, proposal: $("pref-proposal").value } }); toast(r.decisions && r.decisions.proposal === "rejected" ? "已保存；提议未通过：" + (r.reason || "") : "偏好已保存"); loadMemory(); } catch (e) { toast(e.message, "error"); } };
  $("btn-singing-refresh").onclick = loadSinging;
  $("btn-settings-reload").onclick = loadSettings;
  $("cfg-tts-provider").onchange = () => { const v = $("cfg-tts-provider").value; $("tts-openai").classList.toggle("hidden", v !== "openai"); $("tts-gsv").classList.toggle("hidden", v !== "gpt_sovits"); };
  $("btn-save-models").onclick = saveModels;
  $("btn-save-tts").onclick = saveTts;
  $("btn-save-advanced").onclick = saveAdvanced;
  ["cfg-theme", "cfg-font", "cfg-volume", "cfg-speed", "cfg-live2d", "cfg-autoplay", "cfg-tray"].forEach((id) => $(id).addEventListener("change", saveUi));
  $("btn-test-chat").onclick = async () => { const r = await call("settings.test_model", { purpose: "chat" }); toast((r.ok ? "✓ " : "✗ ") + r.message, r.ok ? "" : "error"); };
  $("btn-test-embedding").onclick = async () => { const r = await call("settings.test_model", { purpose: "embedding" }); toast((r.ok ? "✓ " : "✗ ") + r.message, r.ok ? "" : "error"); };
  $("btn-test-tts").onclick = async () => { toast("正在生成试听音频…"); try { const r = await call("settings.test_tts", {}); toast((r.ok ? "✓ " : "✗ ") + r.message, r.ok ? "" : "error"); } catch (e) { toast(e.message, "error"); } };
  $("btn-export-zip").onclick = async () => { const scope = $("export-scope").value; const r = await call("dialog.save_file", { title: "导出备份", default_name: "agentluo-lite-backup-" + new Date().toISOString().slice(0, 10) + ".zip", filters: "ZIP 备份 (*.zip)" }); if (!r.path) return; try { const res = await call("data.export", { target_path: r.path, scope, format: "zip" }); toast("已导出到：" + res.path); } catch (e) { toast("导出失败：" + e.message, "error"); } };
  $("btn-export-md").onclick = async () => { const scope = $("export-scope").value; const r = await call("dialog.save_file", { title: "导出 Markdown 阅读副本", default_name: "agentluo-lite-阅读副本.md", filters: "Markdown (*.md)" }); if (!r.path) return; try { await call("data.export", { target_path: r.path, scope, format: "markdown" }); toast("已导出阅读副本"); } catch (e) { toast("导出失败：" + e.message, "error"); } };
  $("btn-export-txt").onclick = async () => { const scope = $("export-scope").value; const r = await call("dialog.save_file", { title: "导出 TXT 阅读副本", default_name: "agentluo-lite-阅读副本.txt", filters: "文本 (*.txt)" }); if (!r.path) return; try { await call("data.export", { target_path: r.path, scope, format: "txt" }); toast("已导出阅读副本"); } catch (e) { toast("导出失败：" + e.message, "error"); } };
  $("btn-import-pick").onclick = async () => { const r = await call("dialog.open_file", { title: "选择 ZIP 备份", filters: "ZIP 备份 (*.zip)" }); if (!r.path) return; try { const prev = await call("data.preview_import", { path: r.path, scope: null }); state.importPreview = prev; $("import-preview").textContent = "备份时间：" + (prev.exported_at || "") + " · 范围：" + prev.scope + " · 媒体 " + prev.media_count + " 个 · 记录统计：" + JSON.stringify(prev.counts) + (prev.warnings && prev.warnings.length ? " · 警告：" + prev.warnings.join("；") : ""); $("import-actions").classList.remove("hidden"); } catch (e) { $("import-actions").classList.add("hidden"); toast("预览失败：" + e.message, "error"); } };
  $("btn-import-merge").onclick = async () => { if (!state.importPreview) return; try { const res = await call("data.commit_import", { preview_id: state.importPreview.preview_id, mode: "merge" }); toast("合并导入完成，新增 " + res.imported + " 条记录"); $("import-actions").classList.add("hidden"); loadHistory(); } catch (e) { toast("导入失败：" + e.message, "error"); } };
  $("btn-import-replace").onclick = async () => { if (!state.importPreview) return; if (!confirm("替换导入会先自动备份现有数据，然后用备份内容替换当前数据，继续吗？")) return; try { const res = await call("data.commit_import", { preview_id: state.importPreview.preview_id, mode: "replace", confirm_replace: true }); toast("替换完成，旧数据已备份到：" + (res.backup_path || "")); $("import-actions").classList.add("hidden"); loadHistory(); } catch (e) { toast("导入失败：" + e.message, "error"); } };
  $("btn-open-data").onclick = () => call("shell.open_path", { path: (state.paths && state.paths.data) || (state.bootstrap && state.bootstrap.paths.data) || "" });
  $("btn-open-logs").onclick = () => call("shell.open_path", { path: (state.paths && state.paths.logs) || (state.bootstrap && state.bootstrap.paths.logs) || "" });
  $("btn-reset").onclick = async () => { if (!confirm("将先自动备份，再清空全部聊天、记忆、动态、事件等个人数据。确定继续吗？")) return; try { const res = await call("data.reset", { confirm: true }); toast("已清空；备份保存在：" + res.backup_path); loadHistory(); } catch (e) { toast("重置失败：" + e.message, "error"); } };
}

async function init() {
  if (typeof qt === "undefined" || !qt.webChannelTransport) { setTimeout(init, 50); return; }
  if (window.__initStarted) return;
  window.__initStarted = true;
  bind();
  bridge = new QWebChannel(qt.webChannelTransport, async (channel) => {
    bridge = channel.objects.bridge;
    pending = new Map();
    bridge.response.connect((id, ok, payload) => {
      const item = pending.get(id); if (!item) return; pending.delete(id);
      let data = null; try { data = JSON.parse(payload); } catch (e) { data = null; }
      if (ok) item.resolve(data); else item.reject(new Error((data && data.error) || "请求失败"));
    });
    bridge.event.connect((raw) => { try { handleEvent(JSON.parse(raw)); } catch (e) { console.error(e); } });
    try {
      const boot = await call("app.bootstrap", {});
      state.bootstrap = boot; state.avatar = boot.avatar || {};
      state.history = (boot.history && boot.history.messages) || [];
      state.config = boot.config || {}; applyTheme(state.config);
      $("engine-state").textContent = "● 本地引擎已就绪";
      $("tts-line").textContent = "TTS：" + ((boot.tts && boot.tts.provider) || "none") + ((boot.tts && boot.tts.configured) ? "（已配置）" : "（未配置）");
      const n = boot.moments_unread || 0; $("unread-badge").textContent = n; $("unread-badge").classList.toggle("hidden", n === 0);
      for (const m of state.history) { const mid = extractMediaId(m); if (mid) { try { m._media = await call("media.info", { media_id: mid }); } catch (e) {} } }
      renderMessages();
      window.__bridgeReady = true;
    } catch (e) { $("engine-state").textContent = "● 初始化失败"; toast("初始化失败：" + e.message, "error"); }
  });
}

init();
