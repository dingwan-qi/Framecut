"use strict";

const el = id => document.getElementById(id);
const h = value => String(value ?? "").replace(/[&<>"']/g, c => ({
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;"
})[c]);
const secs = frames => Number((frames / 25).toFixed(2));
const clock = frames => {
  const value = Math.round(frames / 25 * 100);
  return String(Math.floor(value / 6000)).padStart(2, "0") + ":" + String(Math.floor(value / 100) % 60).padStart(2, "0") + (value % 100 ? "."
    + String(value % 100).padStart(2, "0").replace(/0$/, "") : "");
};
const date = stamp => new Date(stamp * 1000).toLocaleString("zh-CN", {
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit"
});
const scenes = {
  auto: "根据素材判断",
  demo: "项目 / 产品演示",
  event: "活动回顾",
  interview: "口播 / 访谈",
  vlog: "生活 / 旅行"
};
const tracks = {
  none: "仅保留原声",
  pulse: "Pulse · 120 BPM",
  drift: "Drift · 96 BPM"
};
const defaults = () => ({
  scene: "auto",
  seconds: 40,
  aspect: "9:16",
  music: "pulse",
  captions: true,
  goal: ""
});
const editDefaults = () => ({
  instruction: "",
  keep_audio: "",
  from: "",
  to: ""
});
const S = {
  pid: null,
  data: null,
  version: null,
  media: null,
  clip: null,
  tab: "plan",
  options: defaults(),
  edit: editDefaults(),
  busy: false,
  pending: null,
  config: null,
  loadingId: 0
};
let flashTimer,
  modalRequired = false;
const watchList = new Set();
const path = (suffix = "", pid = S.pid) => "/api/projects/" + encodeURIComponent(pid) + suffix;
const total = v => v ? v.timeline.clips.reduce((n, c) => n + c.frames, 0) : 0;
const assetBy = id => S.data?.assets.find(a => a.id === id);
const selectedClip = () => S.version?.timeline.clips.find(c => c.id === S.clip);
const go = id => {
  const hash = id ? "#project/" + id : "#projects";
  if (location.hash === hash) route();else location.hash = hash;
};
const opts = (obj, selected) => Object.entries(obj).map(([v, name]) => '<option value="' + h(v) + '"' + (v === selected ? " selected" : "")
  + '>' + h(name) + '</option>').join("");
const thumbnail = a => a?.thumb ? '<img class="thumb" alt="" loading="lazy" src="' + h(a.thumb) + '">' : '<span class="thumb fallback" aria-hidden="true">'
  + (a?.kind === "music" ? "♫" : "▤") + '</span>';
async function api(url, method = "GET", body, headers = {}) {
  const init = {
    method,
    credentials: "same-origin",
    headers
  };
  if (body instanceof FormData) init.body = body;else if (body !== undefined) {
    init.headers = { ...headers, "Content-Type": "application/json" };
    init.body = JSON.stringify(body);
  }
  const res = await fetch(url, init);
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    if (res.status === 401 && !modalRequired) loginDialog();
    throw new Error(typeof error.detail === "string" ? error.detail : "请求失败（" + res.status + "）");
  }
  return res.json();
}
function flash(msg) {
  const node = el("toast");
  node.textContent = msg;
  node.classList.add("on");
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => node.classList.remove("on"), 3600);
}
const safe = fn => (...args) => {
  try {
    return Promise.resolve(fn(...args)).catch(e => flash(e.message || String(e)));
  } catch (e) {
    flash(e.message || String(e));
  }
};
function on(id, event, fn) {
  const node = el(id);
  if (node) node.addEventListener(event, safe(fn));
}
function dialog(title, body) {
  el("dialog-heading").textContent = title;
  el("dialog-body").innerHTML = body;
  if (!el("modal").open) el("modal").showModal();
}
function closeDialog() {
  if (!modalRequired && el("modal").open) el("modal").close();
}
function loginDialog() {
  modalRequired = true;
  dialog("登录工作台", ('<form id="login-form"><label class="field">访问口令<input type="password" id="token" required autocomplete="current-password"></label>'
    + '<button class="primary">进入工作台</button></form>'));
  on("login-form", "submit", async e => {
    e.preventDefault();
    await api("/api/login", "POST", {
      token: el("token").value
    });
    modalRequired = false;
    closeDialog();
    await initialize();
  });
}
function help() {
  dialog("工作台使用说明", ('<ol class="help-list"><li>新建项目，上传一组原视频。点击素材可以补充场记和带时间的 SRT 字幕。</li><li>填写用途、目标长度和画幅，生成第一版。也可以直接打开首页的内置示例。</li>'
    + '<li>在时间线上选镜头，或在指令里写明秒数。例如“把第 2 到 6 秒换成结果页，保留解说”。有多个匹配时可以试看后挑选。</li><li>比较局部草稿和整片，采用满意的版本，再导出高清 MP4。历史中可以恢复以前采用的版本。</li></ol>'
    + '<p class="helptext">默认剪辑在本机运行。模型、转写和存储配置见项目内的 README。</p>'));
}
async function initialize() {
  S.config = await api("/api/config");
  el("engine").textContent = S.config.models.remote ? "模型接口已配置" : "本地剪辑模式";
  await route();
}
async function route() {
  const id = /^#project\/([a-f0-9]{32})$/.exec(location.hash)?.[1];
  const ticket = ++S.loadingId;
  closeDialog();
  Object.assign(S, {
    pid: id || null,
    data: null,
    version: null,
    media: null,
    clip: null,
    tab: "plan",
    options: defaults(),
    edit: editDefaults(),
    busy: false,
    pending: null
  });
  el("app").innerHTML = '<p class="loader">正在打开工作台…</p>';
  if (id) {
    await refresh(undefined, true, ticket);
    return;
  }
  const list = await api("/api/projects");
  if (ticket !== S.loadingId) return;
  el("app").innerHTML = '<div class="wrap home"><div class="home-head"><div><h1>项目工作台</h1><p>把手机实拍、活动录像和屏幕录制剪成可以发布的短片。</p></div></div>'
    + ('<div class="home-grid"><section class="hero"><img class="hero-image" src="/demo-media/result.jpg" alt=""><div class="hero-shade"></div>'
    + '<div class="hero-copy"><small>内置剪辑示例</small><h2>潮汐实验 · 动态海报</h2><p>三段原片，一支 18 秒短片。试着替换交互画面，保留原来的解说。</p><div class="hero-actions">'
    + '<button class="primary busy-button" id="demo">打开示例项目 →</button></div></div></section>')
    + '<button class="new-card" id="new-card"><span class="plus" aria-hidden="true">＋</span><strong>从自己的素材开始</strong><small>创建项目，导入视频和配乐</small></button></div>'
    + '<div class="section-title"><h2>我的项目</h2><span class="count">' + list.length + '</span></div>' + (list.length ? '<div class="project-list">'
    + list.map(p => '<button class="project-card" data-project="' + h(p.id)
    + '"><span class="folder" aria-hidden="true">▧</span><span class="truncate"><b class="truncate">' + h(p.name) + '</b><small>' + h(date(p.created))
    + ' · ' + (p.head ? "已采用版本" : "编辑中") + '</small></span></button>').join("") + '</div>' : '<p class="empty-projects">创建项目后，你可以在这里继续上一次的剪辑。</p>')
    + '</div>';
  on("demo", "click", async () => {
    const b = el("demo");
    b.disabled = true;
    b.textContent = "正在创建示例…";
    try {
      const v = await api("/api/demo", "POST", {});
      go(v.id);
    } catch (e) {
      b.disabled = false;
      b.textContent = "打开示例项目 →";
      throw e;
    }
  });
  on("new-card", "click", createDialog);
  document.querySelectorAll("[data-project]").forEach(b => b.onclick = () => go(b.dataset.project));
}
function createDialog() {
  dialog("新建剪辑项目", ('<form id="create-form"><label class="field">项目名称'
    + '<input id="project-name" name="name" required maxlength="100" placeholder="例如：校园科技节回顾" autofocus></label><button class="primary warm">创建项目'
    + '</button></form>'));
  el("project-name").focus();
  on("create-form", "submit", async e => {
    e.preventDefault();
    const p = await api("/api/projects", "POST", {
      name: el("project-name").value.trim()
    });
    closeDialog();
    go(p.id);
  });
}
function jobPreview(jobs, vid) {
  const found = jobs.find(j => j.status === "done" && j.result?.version === vid && j.result?.media?.profile === "preview");
  return found?.result.media || null;
}
async function refresh(wanted, initial = false, ticket = S.loadingId) {
  const pid = S.pid;
  const data = await api(path("", pid));
  if (ticket !== S.loadingId) return;
  const newest = data.versions.find(v => !v.accepted && v.base_revision === data.project.revision);
  const id = wanted || S.version?.id || newest?.id || data.project.head || data.versions[0]?.id;
  const v = id ? await api(path("/versions/" + id, pid)) : null;
  if (ticket !== S.loadingId) return;
  const switched = v?.id !== S.version?.id;
  S.data = data;
  S.version = v;
  if (switched || !S.media) S.media = jobPreview(data.jobs, id);
  if (!v?.timeline.clips.some(c => c.id === S.clip)) S.clip = v?.timeline.clips[0]?.id || null;
  if (v && (initial || switched && data.jobs.some(j => j.kind === "demo" && j.result?.version === id))) {
    S.tab = "edit";
    S.options = {
      ...S.options,
      scene: v.timeline.scene,
      seconds: secs(total(v)),
      aspect: v.timeline.aspect,
      music: v.timeline.music,
      goal: v.timeline.goal,
      captions: v.timeline.captions
    };
  }
  const active = data.jobs.filter(j => ["queued", "running"].includes(j.status));
  S.busy = active.length > 0;
  const lastEdit = data.jobs.find(j => j.kind === "edit" && j.result?.request?.version === id);
  if (lastEdit && (lastEdit.result.needs_choice || lastEdit.result.needs_length) && !data.jobs.some(j => j.kind === "edit" && j.created > lastEdit.created)) S.pending = lastEdit.result;else S.pending = null;
  drawEditor();
  active.forEach(j => watch(pid, j.id, ticket));
}
const pendingPlan = () => {
  const job = S.data.jobs.find(j => j.kind === "plan");
  return job?.result?.needs_plan_confirmation ? job : null;
};
function drawEditor() {
  const {
      data,
      version: v,
      media: m
    } = S,
    p = data.project;
  const assets = data.assets,
    clips = v?.timeline.clips || [];
  const current = v && p.head === v.id,
    stale = v && !current && (v.accepted || v.base_revision !== p.revision);
  const use = v && !current && !stale;
  const exported = data.jobs.find(j => j.status === "done" && j.result?.version === v?.id && j.result?.media?.profile === "export");
  const ready = assets.filter(a => a.status === "ready" && a.kind === "video").length;
  const status = pendingPlan() ? "初剪待确认" : current ? "采用中" : stale ? "历史版本" : v ? "待采用草稿" : "尚未生成初剪";
  const low = m?.range?.[0] || 0,
    high = m?.range?.[1] || 0;
  const partial = m && (low !== 0 || high !== total(v));
  el("app").innerHTML = '<div class="wrap"><button class="crumb" id="back">‹ 全部项目</button><div class="editor-head"><div><h1>' + h(p.name)
    + '</h1><div class="project-sub"><span>' + assets.length + ' 份素材</span><span>' + h(status) + '</span>' + (v ? '<span>' + secs(total(v))
    + ' 秒 · ' + h(v.timeline.aspect) + '</span>' : '') + '</div></div>' + '<div class="title-actions"><button class="secondary" id="history" '
    + (!data.versions.length ? "disabled" : "") + '>版本历史</button>' + (use ? '<button class="primary warm" id="accept">采用草稿</button>' : '')
    + (stale && v.accepted ? '<button class="secondary" id="restore">恢复此版</button>' : '') + '<button class="' + (current ? "primary warm" : "secondary")
    + '" id="export" ' + (!v?.accepted || S.busy ? "disabled" : "") + '>导出高清 MP4</button></div></div>'
    + '<div id="job-strip" class="job-strip" hidden></div><div class="editor-grid"><section class="panel library"><div class="panel-head"><h2>素材库</h2><span class="count">'
    + assets.length + '</span></div>' + '<div class="asset-list">' + assets.map(a => '<button class="asset" data-asset="' + h(a.id) + '">'
    + thumbnail(a) + '<span class="truncate"><b class="truncate">' + h(a.name) + '</b><small>' + secs(a.info.frames) + ' 秒 · '
    + (a.kind === "music" ? "配乐" : a.status === "ready" ? a.samples + " 帧索引" : a.status === "failed" ? "分析失败" : "分析中") + '</small></span></button>').join("")
    + '</div>' + ('<button class="drop" id="drop">＋ 导入视频或配乐</button>' + '<input id="file-input" type="file" multiple accept="video/*,audio/*,.mov,.mkv,.m4a,.wav,.mp3" hidden><p class="hint">支持多选、拖入文件。点击素材可添加场记或字幕。'
    + '</p><div id="upload-progress" class="upload-progress"></div></section>')
    + '<section class="mid"><div class="panel player"><div class="player-head"><h2>画面预览</h2><span class="pill ' + (partial ? "accent" : "")
    + '">' + (partial ? "局部草稿" : m ? "整片预览" : "待生成") + '</span></div><div class="screen">' + (m ? '<video id="player" controls playsinline preload="auto" src="'
    + h(m.url) + '"></video>' : '<div class="blank"><b>等待初剪</b><small>' + (ready ? "设定剪辑目标，生成预览" : "上传素材或等待素材分析") + '</small></div>')
    + '</div>' + '<div class="player-foot"><span>' + (m ? clock(low) + ' – ' + clock(high) + ' · ' + m.size.join(' × ') : 'MP4 · H.264 / AAC')
    + '</span><div class="inline">' + (exported ? '<a class="export-link" href="' + h(path("/jobs/" + exported.id + "/download")) + '">下载成片 ↓</a>' : '')
    + (partial || v && !m ? '<button class="small-button" id="full-preview">预览整片</button>' : '') + '</div></div></div>'
    + '<div class="panel"><div class="timeline-head"><h2>镜头时间线</h2><span class="pill">' + clips.length + ' 个镜头</span></div>'
    + (clips.length ? '<div id="cuts" class="timeline-scroll">' + clipHTML(clips)
    + '</div><p id="track-note" class="track-note"></p>' : '<p class="no-timeline">生成初剪后，可以选中镜头做局部修改。</p>') + '</div></section>'
    + '<aside class="panel inspector"><div class="tabs" role="tablist" aria-label="剪辑操作"><button role="tab" id="tab-plan" aria-selected="'
    + (S.tab === "plan") + '">自动初剪</button><button role="tab" id="tab-edit" aria-selected="' + (S.tab === "edit") + '" ' + (!v ? "disabled" : "")
    + '>局部重剪</button></div><div id="inspector"></div></aside></div></div>';
  drawInspector();
  trackNote();
  on("back", "click", () => go());
  on("history", "click", historyDialog);
  on("accept", "click", () => applyVersion(false));
  on("restore", "click", () => applyVersion(true));
  on("export", "click", () => submitJob("/render", {
    version: v.id,
    profile: "export"
  }));
  on("full-preview", "click", () => submitJob("/render", {
    version: v.id,
    profile: "preview"
  }));
  on("tab-edit", "click", () => setTab("edit"));
  on("tab-plan", "click", () => setTab("plan"));
  on("drop", "click", () => el("file-input").click());
  on("file-input", "change", e => uploadFiles([...e.target.files]));
  const d = el("drop");
  d.ondragover = e => {
    e.preventDefault();
    d.classList.add("over");
  };
  d.ondragleave = () => d.classList.remove("over");
  d.ondrop = safe(e => {
    e.preventDefault();
    d.classList.remove("over");
    return uploadFiles([...e.dataTransfer.files]);
  });
  document.querySelectorAll("[data-asset]").forEach(b => b.onclick = () => assetDialog(b.dataset.asset));
  document.querySelectorAll("[data-cut]").forEach(b => b.onclick = () => selectCut(b));
  const running = data.jobs.find(j => ["queued", "running"].includes(j.status));
  if (running) showJob(running);else if (data.jobs[0]?.status === "failed") showJob(data.jobs[0]);
}
function clipHTML(clips) {
  let at = 0;
  return clips.map((c, i) => {
    const a = assetBy(c.video),
      start = at;
    at += c.frames;
    return '<button data-cut="' + h(c.id) + '" data-time="' + start + '" class="cut' + (c.id === S.clip ? " active" : "") + '" aria-pressed="'
      + (c.id === S.clip) + '" title="' + h(c.label) + '">' + (a?.thumb ? '<img alt="" src="' + h(a.thumb) + '">' : '<span class="frame"></span>')
      + '<b>' + String(i + 1).padStart(2, "0") + ' · ' + h(a?.name || c.label) + '</b><small>' + secs(start) + '–' + secs(at) + ' s</small></button>';
  }).join("");
}
function selectCut(b) {
  S.clip = b.dataset.cut;
  document.querySelectorAll("[data-cut]").forEach(n => {
    const active = n === b;
    n.classList.toggle("active", active);
    n.setAttribute("aria-pressed", String(active));
  });
  const player = el("player"),
    time = Number(b.dataset.time),
    m = S.media;
  if (player && m && time >= m.range[0] && time < m.range[1]) player.currentTime = secs(time - m.range[0]);
  setTab("edit");
  trackNote();
}
function trackNote() {
  const c = selectedClip(),
    node = el("track-note");
  if (!c || !node) return;
  node.textContent = "画面取自 " + (assetBy(c.video)?.name || "") + " " + secs(c.vin) + " s · 原声" + (c.audio ? "取自 " + (assetBy(c.audio)?.name || "")
    + " " + secs(c.ain) + " s" : "已静音") + (c.music_level !== undefined ? " · 本段配乐 " + Math.round(c.music_level * 100) + "%" : "");
}
function setTab(tab) {
  S.tab = tab;
  el("tab-plan").setAttribute("aria-selected", String(tab === "plan"));
  el("tab-edit").setAttribute("aria-selected", String(tab === "edit"));
  drawInspector();
}
function drawInspector() {
  const node = el("inspector"),
    v = S.version;
  if (!node) return;
  const warnings = v?.timeline.warnings || [];
  if (S.tab === "plan" || !v) {
    const o = S.options,
      music = {
        ...tracks
      };
    S.data.assets.filter(a => a.kind === "music" && a.status === "ready").forEach(a => music[a.id] = a.name);
    node.innerHTML = '<form id="plan-form"><label class="field">剪辑目标<textarea id="goal" maxlength="1200" placeholder="例如：活动回顾，开场带到观众，片尾留给舞台谢幕。">'
      + h(o.goal) + '</textarea></label>' + '<label class="field">影片用途<select id="scene">' + opts(scenes, o.scene)
      + '</select></label><div class="fields2"><label class="field">时长（秒）<input id="seconds" type="number" min="1" max="60" required value="'
      + h(o.seconds) + '"></label><label class="field">成片画幅<select id="aspect">' + opts({
      "9:16": "9:16 竖屏",
      "16:9": "16:9 横屏",
      "1:1": "1:1 方形"
    }, o.aspect) + '</select></label></div>' + '<label class="field">配乐<select id="music">' + opts(music, o.music)
      + '</select></label><label class="checkbox"><input type="checkbox" id="captions" ' + (o.captions ? "checked" : "")
      + '>叠加已有字幕或转写</label><button class="primary warm wide" ' + (S.busy || !S.data.assets.some(a => a.kind === "video" && a.status === "ready") ? "disabled" : "")
      + '>生成初剪</button></form>';
    ["goal", "scene", "seconds", "aspect", "music", "captions"].forEach(id => on(id, "input", () => S.options[id] = id === "captions" ? el(id).checked : id === "seconds" ? Number(el(id).value) : el(id).value));
    on("plan-form", "submit", e => {
      e.preventDefault();
      return submitJob("/plan", S.options);
    });
  } else {
    const cmd = S.edit,
      c = selectedClip(),
      stale = v.id !== S.data.project.head && (v.accepted || v.base_revision !== S.data.project.revision);
    node.innerHTML = '<form id="edit-form"><label class="field">修改意见<textarea id="instruction" maxlength="1200" required placeholder="把第 2 到 6 秒换成结果页，保留原来的解说。">'
      + h(cmd.instruction) + '</textarea></label>' + '<p class="helptext">' + (c ? '已选镜头 · ' + h(assetBy(c.video)?.name) + '（' + secs(c.frames)
      + ' 秒）' : '在时间线上选择镜头') + '</p>' + '<label class="field">换画面时的原声<select id="keep-audio">' + opts({
      "": "按修改意见判断",
      "true": "保留原来的解说 / 现场声",
      "false": "采用替换素材的原声"
    }, cmd.keep_audio) + '</select></label>' + '<details class="edit-range" ' + (cmd.from !== "" || cmd.to !== "" ? "open" : "")
      + '><summary>指定成片起止秒数</summary><div class="fields2"><label class="field">开始<input id="range-from" type="number" min="0" step=".04" placeholder="秒" value="'
      + h(cmd.from) + '"></label><label class="field">结束<input id="range-to" type="number" min="0" step=".04" placeholder="秒" value="' + h(cmd.to)
      + '"></label></div></details>' + '<button class="primary warm wide" ' + (S.busy || stale ? "disabled" : "") + '>生成局部草稿</button></form>'
      + (stale ? '<p class="helptext">打开当前采用版，或先恢复这个历史版本。</p>' : '') + (S.pending ? '<button class="secondary wide form-action" id="choose-again">继续确认替换素材</button>' : '');
    on("instruction", "input", () => S.edit.instruction = el("instruction").value);
    on("keep-audio", "change", () => S.edit.keep_audio = el("keep-audio").value);
    on("range-from", "input", () => S.edit.from = el("range-from").value);
    on("range-to", "input", () => S.edit.to = el("range-to").value);
    on("choose-again", "click", () => choiceDialog(S.pending));
    on("edit-form", "submit", e => {
      e.preventDefault();
      const body = {
        version: v.id,
        clip: S.clip,
        instruction: S.edit.instruction,
        keep_audio: S.edit.keep_audio === "" ? null : S.edit.keep_audio === "true"
      };
      if (cmd.from !== "" || cmd.to !== "") {
        if (cmd.from === "" || cmd.to === "") throw new Error("请同时填写开始和结束秒数");
        body.range = [Number(cmd.from), Number(cmd.to)];
      }
      return submitJob("/edit", body);
    });
  }
  const awaiting = pendingPlan();
  if (awaiting) {
    node.insertAdjacentHTML("beforeend", '<button class="secondary wide form-action" id="review-plan" '
      + (S.busy ? "disabled" : "") + '>查看待确认的初剪</button>');
    on("review-plan", "click", () => planConfirmation(awaiting));
  }
  if (warnings.length) node.insertAdjacentHTML("beforeend", warnings.map(x => '<p class="warn">' + h(x) + '</p>').join(""));
}
function showJob(j) {
  const bar = el("job-strip");
  if (!bar) return;
  bar.hidden = false;
  bar.classList.toggle("error", j.status === "failed");
  if (j.status === "failed") {
    bar.innerHTML = '<b>任务失败</b><span>' + h(j.error) + '</span><button id="retry" class="small-button">重试</button>';
    on("retry", "click", () => submitJob("/jobs/" + j.id + "/retry", {}));
    return;
  }
  bar.innerHTML = '<progress max="100" value="' + Number(j.percent) + '"></progress><span>' + h(j.stage) + ' · ' + Number(j.percent) + '%</span>';
}
async function submitJob(suffix, body) {
  const pid = S.pid,
    ticket = S.loadingId;
  if (S.busy) {
    flash("当前任务正在处理");
    return;
  }
  S.busy = true;
  drawInspector();
  if (el("export")) el("export").disabled = true;
  try {
    const keyed = suffix === "/plan" || suffix === "/render" && body.profile === "export";
    const slot = "framecut:request:" + pid + suffix;
    const signature = JSON.stringify(body);
    let headers = {};
    if (keyed) {
      const saved = JSON.parse(sessionStorage.getItem(slot));
      const key = saved?.signature === signature ? saved.key
        : Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("");
      sessionStorage.setItem(slot, JSON.stringify({ signature, key }));
      headers = { "Idempotency-Key": key };
    }
    const { job } = await api(path(suffix, pid), "POST", body, headers);
    if (keyed) sessionStorage.removeItem(slot);
    if (ticket !== S.loadingId) return;
    showJob({
      status: "queued",
      stage: "已加入后台队列",
      percent: 0
    });
    await watch(pid, job, ticket, body);
  } catch (e) {
    if (ticket === S.loadingId) await refresh();
    throw e;
  }
}
async function watch(pid, jid, ticket, request) {
  const key = jid + ":" + ticket;
  if (watchList.has(key)) return;
  watchList.add(key);
  try {
    while (ticket === S.loadingId) {
      const j = await api(path("/jobs/" + jid, pid));
      if (ticket !== S.loadingId) return;
      if (j.status === "failed") {
        await refresh();
        flash(j.error);
        return;
      }
      if (j.status === "done") {
        const r = j.result || {};
        if ((r.needs_choice || r.needs_length) && !r.request) r.request = request;
        if (r.version && (j.kind === "demo" || j.kind === "plan" || j.kind === "edit")) S.tab = "edit";
        if (r.media?.profile === "preview") S.media = r.media;
        await refresh(r.version);
        if (ticket !== S.loadingId) return;
        if (r.needs_plan_confirmation) {
          planConfirmation(j);
        } else if (r.needs_choice || r.needs_length) {
          S.pending = r;
          drawInspector();
          choiceDialog(r);
        } else if (r.media?.profile === "export") downloadDialog(j);else if (j.kind === "edit") flash("局部草稿已生成");
        return;
      }
      showJob(j);
      await new Promise(resolve => setTimeout(resolve, 650));
    }
  } catch (e) {
    if (ticket === S.loadingId) {
      S.busy = false;
      flash(e.message);
      drawInspector();
    }
  } finally {
    watchList.delete(key);
  }
}
async function applyVersion(restore) {
  const v = S.version;
  await api(path(restore ? "/restore" : "/accept"), "POST", {
    version: v.id,
    revision: restore ? S.data.project.revision : v.base_revision
  });
  closeDialog();
  await refresh(v.id);
  flash(restore ? "已恢复历史版本" : "已采用，可以导出高清成片");
}
function historyDialog() {
  dialog("版本历史", S.data.versions.map(v => '<div class="history-row"><b>' + h(v.label) + '</b><small>' + h(date(v.created)) + '</small><span class="pill">'
    + (S.data.project.head === v.id ? "采用中" : v.accepted ? "曾采用" : "草稿") + '</span><button class="small-button" data-version="' + h(v.id)
    + '">打开</button></div>').join(""));
  document.querySelectorAll("[data-version]").forEach(b => b.onclick = safe(async () => {
    closeDialog();
    await refresh(b.dataset.version);
  }));
}
function downloadDialog(j) {
  const m = j.result.media;
  dialog("高清成片已就绪", '<video class="modal-media" controls playsinline preload="metadata" src="' + h(m.url) + '"></video><p class="dialog-text">'
    + m.size.join(" × ") + ' · ' + secs(m.frames) + ' 秒 · H.264 / AAC</p><a class="action primary" id="download-film" href="' + h(path("/jobs/"
    + j.id + "/download")) + '">下载 MP4 ↓</a>');
}
async function uploadFiles(files) {
  const pid = S.pid,
    ticket = S.loadingId;
  if (!files.length) return;
  let success = 0;
  const failures = [];
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    if (ticket !== S.loadingId) return;
    if (el("upload-progress")) el("upload-progress").textContent = "正在上传 " + (i + 1) + "/" + files.length + " · " + f.name;
    try {
      if (f.size > S.config.max_upload_mb * 1024 * 1024) throw new Error("单文件上限 " + S.config.max_upload_mb + " MB");
      const form = new FormData();
      form.append("file", f);
      form.append("kind", f.type.startsWith("audio/") || /\.(mp3|wav|m4a|aac|flac|ogg|opus)$/i.test(f.name) ? "music" : "video");
      await api(path("/assets", pid), "POST", form);
      success++;
    } catch (e) {
      failures.push(f.name + " · " + e.message);
    }
  }
  if (ticket !== S.loadingId) return;
  await refresh();
  if (failures.length) dialog("上传结果", '<p class="dialog-text">已导入 ' + success + ' 份素材。</p>' + failures.map(x => '<p>' + h(x)
    + '</p>').join(""));else flash("已导入 " + success + " 份，正在建立素材索引");
}
function assetDialog(id) {
  const a = assetBy(id),
    src = h(path("/assets/" + a.id + "/source"));
  dialog(a.name, (a.kind === "music" ? '<audio class="wide" controls src="' + src + '"></audio>' : '<video class="modal-media" controls playsinline src="'
    + src + '"></video>') + '<p class="helptext">' + secs(a.info.frames) + ' 秒 · ' + (a.kind === "video" ? a.info.width + ' × ' + a.info.height : '音频')
    + ' · ' + h(a.methods.join(" / ") || "正在建立索引") + '</p>' + a.warnings.map(w => '<p class="warn">' + h(w) + '</p>').join("")
    + '<form id="annotate-form"><label class="field">素材场记<textarea id="asset-note" maxlength="600" placeholder="例如：第一个是展台全景，后半段有观众鼓掌。">'
    + h(a.note) + '</textarea></label>' + (a.kind === "video" ? '<label class="field">导入 SRT 字幕<input id="srt" type="file" accept=".srt,text/plain"><small>此原片已有 '
    + a.cues.length + ' 条字幕。选新文件可替换。</small></label>' : '') + '<button class="primary">保存</button></form>');
  on("annotate-form", "submit", async e => {
    e.preventDefault();
    const body = {
      note: el("asset-note").value
    };
    const srt = el("srt")?.files[0];
    if (srt) body.srt = await srt.text();
    await api(path("/assets/" + id), "PATCH", body);
    closeDialog();
    await refresh();
    flash("已保存素材信息");
  });
}
function planConfirmation(job) {
  const sections = job.result.unmatched.map(section => '<p class="dialog-text"><b>'
    + secs(section.start) + '–' + secs(section.end) + ' 秒 · ' + h(section.query)
    + '</b><br>拟用素材：' + h(section.sources.join("、")) + '</p>').join("");
  dialog("确认初剪素材", '<p class="dialog-text">以下时间段没有找到明确匹配的画面。'
    + '可以使用下方素材渲染，也可以返回修改目标或上传素材。</p>' + sections
    + '<div class="btnrow"><button class="primary warm" id="confirm-plan">用这些素材渲染</button>'
    + '<button class="secondary" id="back-to-plan">返回修改</button></div>');
  on("confirm-plan", "click", () => {
    closeDialog();
    return submitJob("/plan/" + job.id + "/confirm", {});
  });
  on("back-to-plan", "click", () => {
    closeDialog();
    setTab("plan");
  });
}
function choiceDialog(r) {
  if (!r || !r.request) return;
  const body = {
    ...r.request,
    range: r.range,
    keep_audio: r.keep_audio
  };
  if (r.needs_length) {
    dialog("替换素材偏短", '<p class="dialog-text">选区需要 ' + h(r.needed) + ' 秒，候选从选定入点起有 ' + h(r.available)
      + ' 秒可用。</p><div class="btnrow"><button class="primary" id="keep-tail">用原镜头尾部补齐</button><button class="secondary" id="shorten">相应缩短成片</button></div>');
    [["keep-tail", "keep_tail"], ["shorten", "shorten"]].forEach(([id, policy]) => on(id, "click", () => {
      closeDialog();
      return submitJob("/edit", {
        ...body,
        candidate: r.candidate,
        short_policy: policy
      });
    }));
    return;
  }
  dialog("选择替换画面", '<p class="dialog-text">为成片第 ' + h(r.range[0]) + '–' + h(r.range[1])
    + ' 秒挑选画面。可以先播放原片，核对候选入点。</p><form id="search-form" class="candidate-search"><input id="search" aria-label="搜索素材" value="' + h(r.query)
    + '"><button class="secondary">搜索</button></form><div id="candidate-player"></div><div id="choices"></div>');
  const draw = list => {
    el("choices").innerHTML = list.length ? list.map((v, i) => '<div class="candidate">' + (v.thumb ? '<img alt="" src="/media/' + h(v.thumb)
      + '">' : '') + '<div><b class="truncate">' + h(v.name) + '</b><small>原片 ' + secs(v.start) + ' 秒起 · 可用 ' + secs(v.available)
      + ' 秒</small></div><button class="small-button" data-play="' + i + '">试看</button><button class="small-button" data-use="' + i
      + '">选用</button></div>').join("") : '<p class="helptext">没有可用镜头。可先为素材补充场记，再搜索。</p>';
    document.querySelectorAll("[data-play]").forEach(b => b.onclick = () => {
      const v = list[Number(b.dataset.play)];
      el("candidate-player").innerHTML = '<video class="modal-media" controls playsinline autoplay src="' + h(path("/assets/" + v.asset
        + "/source")) + '#t=' + secs(v.start) + ',' + secs(v.start + Math.min(v.available, Math.round((r.range[1] - r.range[0]) * 25))) + '"></video>';
    });
    document.querySelectorAll("[data-use]").forEach(b => b.onclick = safe(() => {
      const c = list[Number(b.dataset.use)];
      closeDialog();
      return submitJob("/edit", {
        ...body,
        candidate: {
          asset: c.asset,
          start: c.start
        }
      });
    }));
  };
  draw(r.choices || []);
  on("search-form", "submit", async e => {
    e.preventDefault();
    draw(await api(path("/candidates?q=" + encodeURIComponent(el("search").value) + "&seconds=" + encodeURIComponent(r.range[1] - r.range[0]))));
  });
}
on("brand", "click", () => go());
on("nav-home", "click", () => go());
on("new-project", "click", createDialog);
on("help", "click", help);
on("close-modal", "click", closeDialog);
el("modal").addEventListener("cancel", e => {
  if (modalRequired) e.preventDefault();
});
el("modal").addEventListener("close", () => {
  el("dialog-body").replaceChildren();
});
window.addEventListener("hashchange", safe(route));
safe(initialize)();
