"use strict";

const PROTOCOL = 6;
const byId = id => document.getElementById(id);
const icon = name => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
const escape = value => String(value ?? "").replace(/[&<>"']/g, c => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const disabled = value => value ? " disabled" : "";
const store = {
  get(key) {
    try { return sessionStorage.getItem(key); } catch { return null; }
  },
  set(key, value) {
    try {
      if (value === null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, value);
    } catch { /* The current page still works without storage. */ }
  },
};
const roomPane = byId("room");
const modal = byId("modal");
modal.classList.add("modal");
let catalog, state, auth, lobby, deadlineAt = 0, seats = {min:2,max:8}, roles = {}, identities = {};
let view = "home", busy = false, polling = false, refreshing = false, connection = "";
let compatibility = "checking";
let selected = new Set(), aim = null, toastTimer, preDialogFocus;
let choiceSelected = new Set();
let logOpen = false, paintedMatch = null, justSelected = null, gameFullscreen = false;
let chatOpen = false, chatSeen = 0;

function toast(text) {
  const box = byId("toast");
  box.textContent = text;
  box.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("show"), 3600);
}

async function json(path, params) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(path, {
      cache: "no-store", signal: controller.signal,
      ...(params === undefined ? {} : {
        method: "POST", headers: {"Content-Type": "application/json", "X-Campus-Protocol": String(PROTOCOL)}, body: JSON.stringify(params),
      }),
    });
    const content = await response.json().catch(() => null);
    if (!response.ok || !content) throw Object.assign(new Error(content?.error || "服务器未能完成操作。"),
      {http: response.status, code:content?.code});
    return content;
  } finally {
    clearTimeout(timer);
  }
}

function connectivity(next) {
  if (next === connection) return;
  connection = next;
  byId("network").className = `network ${next}`;
  byId("network-label").textContent = {connected:"局域网已连接", offline:"服务器未连接", incompatible:"版本不一致"}[next];
  document.querySelectorAll(".sync-banner").forEach(el => { el.hidden = next !== "offline"; });
}

function incompatible() {
  compatibility = "mismatch";
  byId("version-notice").hidden = false;
  connectivity("incompatible");
  if (modal.open) modal.close();
  show("home");
}

function updateNav() {
  document.querySelectorAll(".nav-link").forEach(button => {
    if (button.dataset.view === view || (button.dataset.view === "home" && view === "room")) {
      button.setAttribute("aria-current", "page");
    } else {
      button.removeAttribute("aria-current");
    }
  });
  byId("return-seat").hidden = compatibility !== "ready" || !auth || view === "room";
}

function show(next) {
  if (next === "room" && (!auth || compatibility !== "ready")) return;
  const changed = next !== view;
  view = next;
  if (next !== "room") {
    document.body.classList.remove("arena-mode");
    paintedMatch = null;
    if (gameFullscreen && document.fullscreenElement) void document.exitFullscreen().catch(() => {});
  }
  document.querySelectorAll(".view").forEach(section => { section.hidden = section.id !== view; });
  updateNav();
  if (view === "room") paintRoom();
  if (view === "home") {
    paintLobby();
    void refreshLobby();
  }
  if (changed) window.scrollTo(0, 0);
}

function manualButton(text, command, extra = "", style = "subtle") {
  return `<button class="button ${style}" data-game-action data-do="${command}" ${extra}>${text}</button>`;
}

function tableCommand(action, label, caption, color, extra = "", description = label, classes = "") {
  return `<button class="table-command cmd-${color} ${classes}" data-game-action data-do="${action}" aria-label="${escape(description)}" ${extra}>
    <span class="command-label">${escape(label)}</span>${caption ? `<span class="command-caption">${escape(caption)}</span>` : ""}
  </button>`;
}

function clearSeat() {
  auth = null;
  state = null;
  logOpen = false;
  paintedMatch = null;
  clearSelection();
  store.set("campus-seat", null);
  show("home");
}

function clearSelection() {
  selected.clear();
  choiceSelected.clear();
  aim = null;
}

function accept(next) {
  if (!auth || next.code !== auth.code || (state && next.rev < state.rev)) return;
  const signature = s => s && `${s.rev}|${s.startable}|${s.players.map(p => p.online).join(",")}|${s.chat?.length ? s.chat[s.chat.length - 1].id : 0}`;
  const repaint = signature(next) !== signature(state);
  if (!state || state.status !== next.status || state.phase !== next.phase ||
      state.turn !== next.turn || state.actor !== next.actor) {
    clearSelection();
  }
  const choiceSig = o => o?.choice ? `${o.choice.title}|${o.choice.items.map(i => i.value).join(",")}` : "";
  if (choiceSig(next.options) !== choiceSig(state?.options)) choiceSelected.clear();
  if (next.status === "waiting") {
    logOpen = false;
    paintedMatch = null;
  }
  const available = new Set(next.hand.map(c => c.id));
  for (const id of selected) {
    if (!available.has(id)) selected.delete(id);
  }
  const selectedCard = selected.values().next().value;
  if (aim) {
    const targets = aim.action === "skill"
      ? next.options.skills?.find(spec => spec.name === aim.skill)?.targets
      : next.options.plays?.[selectedCard]?.[aim.kind];
    const stale = aim.action === "skill" && !targets;
    if (stale || (aim.action === "play" && !selectedCard) || !targets?.length) aim = null;
    else {
      aim.targets = targets;
      if (aim.chosen) aim.chosen = aim.chosen.filter(pid => targets.includes(pid));
    }
  }
  state = next;
  deadlineAt = performance.now() + next.seconds * 1000;
  if (view === "room" && repaint) paintRoom();
  drawClock();
}

function seat(payload) {
  state = null;
  auth = payload.auth;
  store.set("campus-seat", JSON.stringify(auth));
  if (new URLSearchParams(location.search).has("room")) history.replaceState(null, "", location.pathname);
  accept(payload.state);
  show("room");
}

async function poll() {
  if (compatibility !== "ready" || !auth || polling || busy) return;
  const requested = auth;
  polling = true;
  try {
    const response = await json("/api/state", requested);
    if (auth !== requested || busy) return;
    connectivity("connected");
    accept(response.state);
  } catch (error) {
    if (auth !== requested || busy) return;
    if (error.code === "version_mismatch") {
      incompatible();
    } else if (error.code === "kicked") {
      clearSeat();
      toast(error.message);
    } else if (error.http === 401 || error.http === 404) {
      clearSeat();
      toast("上一间房已关闭或座位已失效，请重新加入。");
    } else {
      connectivity("offline");
    }
  } finally {
    polling = false;
  }
}

async function send(path, fields = {}, keepSelection = false) {
  if (compatibility !== "ready" || !auth || busy) return;
  busy = true;
  const requested = auth;
  roomPane.classList.add("is-busy");
  try {
    const response = await json(`/api/${path}`, {...auth, ...fields});
    connectivity("connected");
    if (auth !== requested) return;
    if (response.left) {
      clearSeat();
      toast("已离开房间。");
    } else {
      if (!keepSelection) clearSelection();
      accept(response.state);
    }
  } catch (error) {
    if (error.code === "version_mismatch") {
      incompatible();
      return;
    }
    if (error.code === "kicked" || error.http === 401 || error.http === 404) clearSeat();
    else if (!error.http) connectivity("offline");
    toast(error.http ? error.message : "连接中断，正在尝试恢复。");
  } finally {
    busy = false;
    roomPane.classList.remove("is-busy");
    void poll();
  }
}

function act(action, fields = {}) {
  if (state) void send("act", {action, rev: state.rev, ...fields});
}

async function refreshLobby(manual = false) {
  if (compatibility !== "ready") {
    if (manual) location.reload();
    return;
  }
  if (refreshing) return;
  refreshing = true;
  try {
    const next = await json("/api/lobby");
    if (next.protocol !== PROTOCOL) {
      incompatible();
      return;
    }
    const changed = JSON.stringify(lobby) !== JSON.stringify(next) || connection !== "connected";
    lobby = next;
    if (!auth || !state) connectivity("connected");
    if (changed && view === "home") paintLobby();
    if (manual) toast("房间列表已刷新。");
  } catch {
    if (!auth || !state) connectivity("offline");
    if (view === "home") paintLobby();
    if (manual) toast("无法刷新，请检查服务器是否运行。");
  } finally {
    refreshing = false;
  }
}

function paintLobby() {
  const target = byId("room-list");
  const tally = byId("room-tally");
  if (compatibility === "mismatch") {
    tally.innerHTML = `<span class="status-dot bad"></span> 需打开新版地址`;
    target.innerHTML = `<div class="empty-rooms"><span class="empty-icon">${icon("wifi")}</span>
      <div><b>已暂停入房和选将</b><p>当前地址不是和本网页配套的游戏服务器。</p>
      <button class="text-button" data-do="retry-version">重新检测 ${icon("refresh")}</button></div></div>`;
    return;
  }
  if (connection === "offline") {
    tally.innerHTML = `<span class="status-dot bad"></span> 连接中断`;
    target.innerHTML = `<div class="empty-rooms"><span class="empty-icon">${icon("wifi")}</span>
      <div><b>尚未连上游戏服务器</b><p>保持运行服务器的窗口打开，再从浏览器访问它。</p>
      <button class="text-button" data-do="refresh">重试 ${icon("refresh")}</button></div></div>`;
    return;
  }
  if (!lobby) return;
  const waiting = lobby.rooms.filter(r => r.count < r.size).length;
  tally.innerHTML = `<span class="status-dot good"></span> ${waiting} 间可加入 · ${lobby.online} 位入席`;
  if (lobby.rooms.length === 0) {
    target.innerHTML = `<div class="empty-rooms">
      <span class="empty-icon">${icon("layers")}</span>
      <div><b>还没有开放房间</b><p>创建房间，把房间号发给同一局域网内的同窗。</p>
      <button class="text-button" data-do="create">创建第一间房 ${icon("arrow")}</button></div></div>`;
    return;
  }
  target.innerHTML = lobby.rooms.map(r => `
    <div class="room-row">
      <span class="empty-icon">${icon("users")}</span>
      <div class="row-title"><b>${escape(r.name)}</b><small><span class="room-code">${escape(r.code)}</span> · ${r.mode === "identity" ? "身份局" : "自由对战"} · 房主 ${escape(r.host)}</small></div>
      <span class="row-count" aria-label="${r.count} 人已入席，共 ${r.size} 席">${r.count} / ${r.size}</span>
      <button class="button subtle small" data-do="join" data-code="${escape(r.code)}"${disabled(r.count >= r.size)}>${r.count >= r.size ? "已满" : "加入"}</button>
    </div>`).join("");
}

function dialog(title, kicker, body, focus = "") {
  if (!modal.open) preDialogFocus = document.activeElement;
  modal.innerHTML = `<div class="modal-body">
    <div class="modal-head">
      <div><div class="eyebrow"><span class="diamond"></span> ${kicker}</div><h2 id="modal-title">${title}</h2></div>
      <button class="icon-button" data-do="close" aria-label="关闭窗口">${icon("close")}</button>
    </div>${body}</div>`;
  if (!modal.open) modal.showModal();
  if (focus) modal.querySelector(focus)?.focus();
}

function entry(mode, code = "") {
  if (compatibility !== "ready") {
    if (compatibility === "mismatch") {
      byId("version-notice").scrollIntoView({block:"center"});
      byId("version-notice").querySelector("button").focus({preventScroll:true});
    } else {
      toast(compatibility === "checking" ? "正在核对服务器版本，请稍候。" : "没有连上游戏服务器，请启动服务后重新检测。");
    }
    return;
  }
  if (auth) {
    show("room");
    toast("你已在房间里，离席后才能加入另一间房。");
    return;
  }
  const joining = mode === "join", practice = mode === "practice";
  const title = joining ? "加入房间" : practice ? "人机练习" : "创建房间";
  const intro = joining ? "和房主连在同一个局域网，再输入对方的四位房间号。"
    : practice ? "身份局可由电脑填满其余席位；也可练习双人自由对战。"
    : "身份局支持 4–8 人；也可创建 2–8 人自由对战。所有武将全场可见，身份仅本人可见。";
  const defaults = `<label for="nickname">玩家昵称</label><input name="name" id="nickname" autocomplete="off" maxlength="12"
        placeholder="${joining ? "留空使用默认昵称" : "例如：一教同窗"}" value="${escape(store.get("campus-name"))}">`;
  dialog(title, practice ? "SOLO TRAINING" : "LOCAL PLAY", `
    <p class="modal-intro">${intro}</p>
    <form id="entry-form" data-entry="${mode}">
      ${joining ? `<label for="invite-code">房间号</label><input id="invite-code" class="code-input" name="code" required maxlength="4"
        autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="例如：K7CT" value="${escape(code)}">` : ""}
      ${defaults}
      ${mode === "create" ? `<label for="room-name">房间名称</label><input name="title" id="room-name" autocomplete="off" maxlength="24" placeholder="默认：蜗壳论剑">
      <label class="kick-option"><input type="checkbox" name="kick" checked>
        <span><strong>允许房主踢人</strong><small>备战阶段房主可将其他真人玩家请出房间</small></span></label>` : ""}
      ${joining ? "" : `<fieldset><legend class="input-label">玩法</legend><div class="size-options">
        <label class="size-option"><input type="radio" name="mode" value="identity" checked>
          <span><strong>身份局</strong><small>4–8 人 · 暗身份</small></span></label>
        <label class="size-option"><input type="radio" name="mode" value="free">
          <span><strong>自由对战</strong><small>2–8 人 · 各自为战</small></span></label></div></fieldset>
        <fieldset><legend class="input-label">${practice ? "电脑对手" : "房间人数"}</legend><div id="entry-sizes" class="size-options many"></div></fieldset>`}
      <div class="form-error" id="entry-error" role="alert"></div>
      <div class="form-actions"><button type="button" class="button subtle" data-do="close">取消</button>
        <button class="button primary" type="submit">${title} ${icon("arrow")}</button></div>
    </form>`, joining && !code ? "#invite-code" : "#nickname");
  if (!joining) sizeChoices(byId("entry-form"));
}

function sizeChoices(form) {
  const gameMode = form.querySelector('[name="mode"]:checked').value;
  const min = gameMode === "identity" ? 4 : seats.min;
  const selectedSize = Number(form.querySelector('[name="size"]:checked')?.value) || (gameMode === "identity" ? 5 : 2);
  const practice = form.dataset.entry === "practice";
  byId("entry-sizes").innerHTML = Array.from({length:seats.max - min + 1}, (_, i) => min + i).map(size => {
    const mix = identities[size]?.map((count, idx) => `${"毕同D摸"[idx]}${count}`).join(" ");
    return `<label class="size-option"><input type="radio" name="size" value="${size}"${size === Math.max(min, selectedSize) ? " checked" : ""}>
      <span><strong>${practice ? `${size - 1} 位对手` : `${size} 人`}</strong><small>${gameMode === "identity" ? mix : size === 2 ? "单挑" : "自由对战"}</small></span></label>`;
  }).join("");
}

function urls() {
  const current = location.origin;
  const runningHere = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
  return [...new Set([...(runningHere ? [] : [current]), ...(lobby?.addresses || [])])];
}

function share(invite) {
  if (invite && !state) return;
  const links = urls();
  dialog(invite ? "邀请同窗" : "局域网联机", "LAN CONNECTION", `
    <p class="modal-intro">让同窗连接到同一个 Wi-Fi 或有线局域网，打开下方地址。<strong>127.0.0.1 只在房主电脑有效。</strong></p>
    ${invite ? `<div class="share-code" aria-label="房间号 ${escape(state.code)}">${escape(state.code)}</div>` : ""}
    ${links.length ? links.map((base, i) => {
      const address = invite ? `${base}/?room=${state.code}` : `${base}/`;
      return `<label for="share-${i}">${links.length > 1 ? `网络 ${i + 1}` : "联机地址"}</label>
        <div class="share-item"><input id="share-${i}" type="text" readonly value="${escape(address)}">
        <button class="button subtle" data-do="copy" data-copy="share-${i}">${icon("copy")} 复制</button></div>`;
    }).join("") : `<p class="modal-intro">暂未检测到网络地址。请在房主电脑的服务器窗口或网络设置里查看 IPv4 地址。</p>`}
    <p id="copy-result" class="modal-intro" role="status">${invite ? "链接会自动填好房间号；也可以在大厅手动输入。" : "若无法访问，检查房主防火墙与网络的设备隔离设置。"}</p>`);
}

async function copy(input) {
  let copied = false;
  input.focus();
  input.select();
  if (navigator.clipboard) {
    try { await navigator.clipboard.writeText(input.value); copied = true; } catch { /* Try the LAN HTTP fallback. */ }
  }
  if (!copied) {
    try { copied = document.execCommand("copy"); } catch { /* The text remains selected for manual copying. */ }
  }
  const result = byId("copy-result");
  if (result) result.textContent = copied ? "已复制联机地址。" : "已选中地址，请手动复制。";
}

function confirmLeave() {
  dialog("确定离席？", "LEAVE ROOM", `<p class="modal-intro">${state?.status === "playing"
    ? "主动离席后，本局会由电脑接管你的武将；原座位不能恢复。仅刷新或暂时断线不会离席。"
    : "离席后，其他同窗可以使用你的座位。若房主离开，房主身份会交给下一位玩家。"}</p>
    <div class="form-actions"><button class="button subtle" data-do="close">继续留在房间</button>
    <button class="button primary" data-do="leave">确认离席</button></div>`);
}

function confirmKick(pid) {
  const p = player(pid);
  if (!p) return;
  dialog("请出房间？", "KICK PLAYER", `<p class="modal-intro">确定将 <strong>${escape(p.name)}</strong> 请出房间？对方会收到提示并返回大厅；空出的座位可重新加入，开局后不能再请出玩家。</p>
    <div class="form-actions"><button class="button subtle" data-do="close">取消</button>
    <button class="button primary" data-do="kick" data-player="${escape(pid)}">确认请出</button></div>`);
}

function credits() {
  dialog("项目与素材", "PROJECT CREDITS", `
    <p class="modal-intro">《蜗壳杀 · 科大风云》是课程实践作品，采用原创界面与《蜗壳杀 v0.9》规则，不代表中国科学技术大学，也不含任何商业发行版本素材。</p>
    <ul class="credits-list">
      <li>老北门照片：<a href="https://commons.wikimedia.org/wiki/File:Gate_of_USTC.JPG" target="_blank" rel="noopener noreferrer">Ryanli</a>，<a href="https://creativecommons.org/licenses/by-sa/3.0/" target="_blank" rel="noopener noreferrer">CC BY-SA 3.0</a>，已缩放，首页版调色。</li>
      <li>东区图书馆照片：同学实拍提供，已裁剪缩放。</li>
      <li>界面、牌桌、印章头像与卡面为本项目原创，26 名武将均为校园生活原型的虚构角色。字体采用 Noto Sans SC、Noto Serif SC 与马善政楷书。</li>
    </ul>`);
}

function portrait(hero) {
  const spec = catalog.heroes[hero];
  return `<span class="portrait hero-seal ${spec.tone}" aria-hidden="true"><small>${spec.camp}</small><b>${spec.name.at(-1)}</b></span>`;
}

function renderGuide() {
  const addCards = (id, group) => {
    byId(id).innerHTML = Object.entries(catalog.cards).filter(([, c]) => c.group === group).map(([, c]) =>
      `<article class="index-card paper tone-${c.tone}"><span class="index-mark" aria-hidden="true">${c.icon ? icon(c.icon) : c.mark}</span>
        <div><h3>${c.name}</h3><small>${c.group} · ${c.count} 张${c.range ? ` · 范围 ${c.range}` : ""}</small><p>${c.description}</p></div></article>`
    ).join("");
  };
  byId("card-index").innerHTML = Object.entries(catalog.cards).filter(([, c]) => c.group === "基本牌").map(([, c]) =>
    `<article class="index-card paper tone-${c.tone}"><span class="index-mark" aria-hidden="true">${c.icon ? icon(c.icon) : c.mark}</span>
      <div><h3>${c.name}</h3><small>基本牌 · ${c.count} 张</small><p>${c.description}</p></div></article>`).join("");
  addCards("trick-index", "锦囊牌");
  addCards("delay-index", "延时锦囊");
  addCards("gear-index", "装备牌");
  byId("role-table").innerHTML = Object.entries(identities).map(([size, mix]) => `<tr><th scope="row">${size} 人</th>${mix.map(n => `<td>${n}</td>`).join("")}</tr>`).join("");
  byId("hero-index").innerHTML = Object.entries(catalog.heroes).map(([key, h]) =>
    `<article class="hero-entry paper">${portrait(key)}
      <div><h3>${h.name}</h3><small>${h.camp} · ${h.title}</small><p><b>${h.skill}</b> · ${h.hp} 点能量上限</p>
        <p>${h.description}</p></div></article>`
  ).join("");
}

function heroInfo(id, owner) {
  const h = catalog.heroes[id];
  if (!h) return;
  const p = player(owner);
  dialog(h.name, "WOKESHA HERO", `<div class="hero-profile">
    ${portrait(id)}<div><div class="eyebrow section-index">${escape(h.camp)} · ${p ? `${p.hp} / ${p.maxHp}` : h.hp} 能量</div>
    <h3>${h.skill}</h3><p>${h.description}</p></div></div>
    ${p ? `<div class="profile-campus">${roleBadge(p, false)} <b>距离 ${p.distance ?? "—"} · 攻击范围 ${p.range}</b>
      ${p.id === state.me && p.role ? `<p>${roleGoal(p.role)}</p>` : ""}
      <p>装备：${Object.values(p.gear).map(c => catalog.cards[c.kind].name).join("、") || "无"}</p>
      <p>判定区：${Object.keys(p.judging).map(k => catalog.cards[k].name).join("、") || "空"}</p></div>` : ""}`);
}

function player(id) {
  return state.players.find(p => p.id === id);
}

function playerName(id) {
  return player(id)?.name ?? "—";
}

function roleGoal(role) {
  return {
    lord:"带领同门熬过所有 DDL：让全部 DDL 与摸鱼王出局，自己活到最后。",
    loyal:"保护毕业生，与毕业生一起让全部 DDL 与摸鱼王出局。",
    rebel:"让毕业生过劳出局；若摸鱼王此时是唯一生还者，则由摸鱼王获胜。",
    spy:"先帮毕业生压制 DDL，再清除同门，最终亲手让毕业生出局而自己独存。",
  }[role] || "";
}

function roleBadge(p, compact = false) {
  if (state.mode !== "identity" || !state.rolesAssigned) return "";
  const label = p.role ? roles[p.role] : "暗置";
  return `<span class="role-tag role-${p.role || "hidden"}" title="${label}" aria-label="身份：${label}">${compact ? label[0] : label}</span>`;
}

function roomTitle(label) {
  const s = state;
  return `<div class="room-top">
    <div><div class="eyebrow"><span class="diamond"></span> ${label}${s.practice ? "" : ` <span class="eyebrow-divider"></span> <span class="room-code">${escape(s.code)}</span>`}</div>
      <h1>${escape(s.name)}</h1></div>
    <div class="room-top-actions">
      ${s.practice ? "" : `<button class="button subtle small" data-do="share">${icon("copy")} 邀请同窗</button>`}
      <button class="button subtle small" data-view="rules">${icon("help")} 玩法</button>
      <button class="button subtle small" data-do="confirm-leave">离席</button>
    </div></div>
    <p class="sync-banner"${connection === "offline" ? "" : " hidden"} role="status">连接中断，正在尝试恢复。请保持页面打开。</p>`;
}

function prep() {
  const s = state, me = player(s.me), host = s.me === s.host;
  const h = catalog.heroes[me.hero];
  const needsRoles = s.mode === "identity" && !s.rolesAssigned;
  const heroButtons = Object.entries(catalog.heroes).map(([id, spec]) => {
    const taken = s.players.some(p => p.id !== me.id && !p.bot && p.hero === id);
    const mine = me.hero === id;
    return `<button class="hero-pick${mine ? " chosen" : ""}" data-game-action data-do="hero" data-hero="${id}" data-focus="hero-${id}"
        aria-pressed="${mine}"${disabled(taken || needsRoles)} title="${escape(spec.description)}">
      ${portrait(id)}<span><strong>${spec.name}</strong><small>${spec.camp} · ${spec.skill.split(" · ")[0]}</small><em>${mine ? "当前武将" : taken ? "已被选中" : `${spec.hp} 点能量 · ${spec.title}`}</em></span>
      </button>`;
  }).join("");
  const bySeat = new Map(s.players.map(p => [p.seat, p]));
  const members = Array.from({length: s.size}, (_, i) => {
    const n = i + 1, p = bySeat.get(n);
    if (!p) return `<button class="seat empty seat-pick" data-game-action data-do="seat" data-seat="${n}" data-focus="seat-${n}" title="坐到第 ${n} 席">${icon("users")}<span>第 ${n} 席 · 空位，点击入座</span></button>`;
    return `<div class="seat"><span class="seat-num" aria-hidden="true">${n}</span>${portrait(p.hero)}<div class="seat-person">
      <b>${escape(p.name)}${p.id === s.me ? "（你）" : ""} ${roleBadge(p)}</b><small>${catalog.heroes[p.hero].name}${p.id === s.host ? " · 房主" : p.bot ? " · 电脑" : ""}</small></div>
      <span class="seat-ready${p.online && p.ready ? " good" : ""}">${!p.online ? "已断线" : p.ready ? "已准备" : "未准备"}</span>
      ${host && p.bot ? `<button class="seat-remove" data-game-action data-do="removebot" data-player="${escape(p.id)}" data-focus="removebot-${escape(p.id)}" aria-label="移除人机 ${escape(p.name)}" title="移除人机">${icon("close")}</button>` : ""}
      ${host && s.kick && !p.bot && p.id !== s.me ? `<button class="seat-remove" data-game-action data-do="confirm-kick" data-player="${escape(p.id)}" data-focus="kick-${escape(p.id)}" aria-label="请出 ${escape(p.name)}" title="请出房间">${icon("close")}</button>` : ""}</div>`;
  }).join("");
  const summary = needsRoles ? (s.assignable ? "所有席位在线。请先随机分配身份，再选择武将。" : "等席位坐满、玩家在线后才能发身份牌。")
    : s.startable ? "武将就位，可以开局。"
    : s.players.length < s.size ? `还差 ${s.size - s.players.length} 位玩家；可添加人机补位，满员且准备后开局。`
      : s.players.some(p => !p.online) ? "等断线同窗回到房间后再开局。" : "等待所有玩家准备就绪。";
  return `${roomTitle("READY ROOM")}
    <div class="prep">
      <section class="prep-main paper"><h2>挑选武将</h2><p>26 名同窗任选其一，同场不重复。点选查看技能与能量上限。</p>
        ${s.mode === "identity" ? `<div class="identity-panel ${me.role ? "id-" + me.role : ""}">
          <span class="identity-seal">${me.role ? roles[me.role][0] : "？"}</span>
          <div><b>${me.role ? `你的身份：${roles[me.role]}` : "身份牌尚未发放"}</b>
          <p>${me.role ? roleGoal(me.role) : "满员后由房主发牌。毕业生公开，其余身份仅本人可见。"}</p>
          ${me.role === "lord" ? `<small>毕业生：能量上限 +1，初始能量同时 +1，并首先行动。</small>` : ""}</div></div>` : ""}
        <h3 class="pick-label"><span class="diamond"></span> 同窗名录 <small>26 位 · 可滚动</small></h3>
        <div class="hero-picks catalog-scroll">${heroButtons}</div>
        <div class="pick-detail" aria-live="polite"><strong>${h.name} · ${h.skill.split(" · ")[0]}</strong> ${h.description}<small>${h.camp} · ${h.title} · ${me.maxHp} 点能量上限${me.maxHp > h.hp ? "（含毕业生 +1）" : ""}</small></div>
      </section>
      <section class="prep-sidebar paper"><h2>入席 ${s.players.length} / ${s.size}</h2><div class="seat-list">${members}</div>
        <p class="seat-hint">点击空位即可换座；座位顺序决定行动次序与彼此距离。</p>
        ${host && s.players.length < s.size ? manualButton(`添加人机 ${icon("users")}`, "addbot", 'data-focus="addbot"', "subtle") : ""}
        ${host ? (needsRoles ? manualButton(`发身份牌 ${icon("arrow")}`, "assign", `data-focus="assign"${disabled(!s.assignable)}`, "primary")
          : manualButton(`开始对局 ${icon("arrow")}`, "start", `data-focus="start"${disabled(!s.startable)}`, "primary"))
          : needsRoles ? ""
          : manualButton(me.ready ? "取消准备" : `准备就绪 ${icon("check")}`, "ready", 'data-focus="ready"', me.ready ? "subtle" : "primary")}
        <p>${host || needsRoles ? summary : me.ready ? "已准备，等待房主开始。" : "选好武将后，点击准备就绪。"}</p>
      </section>
    </div>
    <p class="room-hint">${icon("help")} ${s.mode === "identity" ? "标准身份分配 · 毕业生先手 · 暗身份不公开" : "自由对战 · 最后在场者获胜"} · 最多 ${s.maxRounds} 轮${s.practice ? " · 电脑自动操作" : ""}${s.kick && !s.practice ? " · 房主可请出玩家" : ""} </p>`;
}

function hp(player_) {
  const max = player_.maxHp;
  return `<span class="seat-vital${player_.hp <= 1 ? " low" : ""}" aria-label="能量 ${player_.hp} / ${max}">
    ${Array.from({length:max}, (_, i) => `<svg class="gouyu${i < player_.hp ? " filled" : ""}" aria-hidden="true"><use href="#i-gouyu"></use></svg>`).join("")}
    <b class="vital-num" aria-hidden="true">${player_.hp}</b>
  </span>`;
}

function fighter(p, seat) {
  const spec = catalog.heroes[p.hero];
  const mine = p.id === state.me, actor = p.id === state.actor;
  const targetable = !!aim?.targets.includes(p.id);
  const classes = `pf-crest${actor ? " live-turn" : ""}${!p.alive ? " fallen" : ""}${targetable ? " aimed" : ""}`;
  const title = `${spec.name} · ${spec.skill}：${spec.description}`;
  const status = targetable ? "可选目标" : !p.online ? "断线"
    : !p.alive ? "出局" : actor ? (state.phase === "response" ? "响应中" : "操作中") : "";
  const info = `<span class="pf-avatar-line"><span class="avatar-frame">${portrait(p.hero)}
    <span class="seat-mark">${mine ? "我" : sSeat(p)}</span>
    </span>${hp(p)}</span>
    <span class="seat-nick" title="${escape(p.name)}">${roleBadge(p, true)}${escape(p.name)}</span>
    <span class="seat-title" title="${spec.name} · ${spec.skill}">${spec.name} · ${spec.skill}</span>
    ${status ? `<span class="avatar-status">${status}</span>` : ""}`;
  return targetable
    ? `<button class="${classes}${aim.chosen?.includes(p.id) ? " locked" : ""}" title="${escape(title)}" data-game-action data-do="target" data-target="${escape(p.id)}"
        data-focus="target-${escape(p.id)}" aria-label="指定目标：${escape(p.name)}，${spec.name}">${info}</button>`
    : `<button class="${classes}" title="${escape(title)}" data-do="hero-info" data-hero="${p.hero}" data-owner="${escape(p.id)}"
        data-focus="info-${escape(p.id)}" aria-label="${seat} ${escape(p.name)}，${spec.name}，查看武将技能">${info}</button>`;
}

const sSeat = p => String(p.seat).padStart(2, "0");

function face(c, interact = false) {
  const shown = c.as || c.kind;
  const spec = catalog.cards[shown];
  const options = state?.options || {};
  const usable = interact && (options.pick || options.plays?.[c.id] || options.skills?.some(s => s.cards.includes(c.id)) || options.response?.cards.includes(c.id));
  const picked = interact && selected.has(c.id);
  const classes = `game-card tone-${spec.tone}${usable ? " usable" : ""}${picked ? " selected" : ""}${picked && justSelected === c.id ? " lifted" : ""}`;
  const label = `${c.suit}${c.rank} ${spec.name}：${spec.description}`;
  const kindIcon = spec.icon ? icon(spec.icon) : spec.mark;
  const inner = `<span class="card-suit${"♥♦红".includes(c.suit) ? " red" : ""}">${c.suit}${c.rank}</span>
    <span class="card-mark" aria-hidden="true">${kindIcon}</span><span class="card-name">${spec.name}</span><span class="card-group">${spec.group}</span>`;
  return interact ? `<button class="${classes}" title="${escape(label)}" aria-label="${escape(label)}" aria-pressed="${picked}"
        data-do="select-card" data-card="${c.id}" data-focus="card-${c.id}">${inner}</button>`
    : `<div class="${classes}" title="${escape(label)}" aria-label="${escape(label)}">${inner}</div>`;
}

function prompt() {
  const s = state, me = player(s.me), o = s.options, myAction = s.me === s.actor;
  const current = s.hand.find(c => selected.has(c.id));
  const picked = current && catalog.cards[current.kind];
  if (s.status === "done") return {key:"done", tag:"牌局结束", title:"本局已结束", detail:"可查看本局战报，或由房主开启下一局。", controls:""};
  if (o.choice) {
    const c = o.choice;
    return {key:"pick", tag:"结算选择", title:escape(c.title),
      detail:`已选 ${choiceSelected.size} / ${c.count}；可在桌面中央点选。`, controls:
      tableCommand("confirm-choice","确认",`${choiceSelected.size} / ${c.count}`,"red",
        `data-focus="confirm-choice"${disabled(choiceSelected.size !== c.count)}`) +
      (c.skip ? tableCommand("skip-choice","跳过","不发动","slate",'data-focus="skip-choice"') : "")};
  }
  if (o.response) {
    const required = catalog.cards[o.response.kind].name;
    const canRespond = current && o.response.cards.includes(current.id);
    const rescue = s.effect?.kind === "rescue";
    const title = o.response.title ? escape(o.response.title) : `请打出「${required}」`;
    let conversion = "";
    if (canRespond && current.kind !== o.response.kind) {
      conversion = rescue && current.kind === "wine" ? "用「红牛」自救。"
        : `通过「${catalog.heroes[me.hero].skill.split(" · ")[0]}」当作「${required}」打出。`;
    }
    const detail = o.response.cards.length
      ? (conversion || (picked && !canRespond ? `已选「${picked.name}」，请改选亮边手牌。`
        : `点亮边手牌，再确认；也可以跳过。`))
      : `没有能打出的「${required}」，可直接${rescue ? "放弃救援" : "跳过响应"}。`;
    const labels = {dodge:"打摆", slash:"出卷", nullify:"申诉", peach:"咖啡"};
    return {key:"response", tag:rescue ? "濒过劳救援" : "等待你的响应", title, detail, controls:
      tableCommand("respond", rescue ? "救援" : labels[o.response.kind] || "打出", `打出「${required}」`, "red",
        `data-focus="respond"${disabled(!canRespond)}`, rescue ? "使用咖啡救援" : `打出${required}`) +
      tableCommand("pass", "跳过", rescue ? "放弃救援" : `不出${required}`, "slate", 'data-focus="pass"', rescue ? "放弃救援" : `不出${required}`)};
  }
  if (o.pick) {
    return {key:"pick", tag:"整理手牌", title:`请弃置 ${o.pick.count} 张手牌`,
      detail:`已选 ${selected.size} / ${o.pick.count} 张，弃牌后进入下一回合。`, controls:
      tableCommand("pick", "弃牌", `${selected.size} / ${o.pick.count} 张`, "red",
        `data-focus="pick"${disabled(selected.size !== o.pick.count)}`, "确认弃牌")};
  }
  if (!myAction || !o.end) {
    const title = !me.alive ? "你已出局，可以观战" : `等待 ${escape(playerName(s.actor))} 操作`;
    return {key:"watch", tag:"观战", title, detail:picked ? `${picked.name} · ${picked.description}` : "点选你的手牌可查看效果。", controls:""};
  }

  const actions = current && o.plays?.[current.id];
  let controls = "";
  if (actions) {
    const variants = Object.entries(actions);
    controls = variants.filter(([kind]) => !(aim?.action === "play" && aim.kind === kind)).map(([kind, targets]) => {
      const labels = {slash: current.kind === "slash" ? "出卷" : "全才", meeting:"组会", insight:"灵感", answer:"答疑",
        notes:"借笔记", blackout:"开黑", final:"期末", drop:"退课", plagiarism:"查重", cleanup:"清理",
        delay:"延毕", offline:"断网", virus:"病毒", peach:"咖啡", wine:"红牛"};
      const slot = catalog.cards[kind].slot;
      const label = labels[kind] || (slot ? "装备" : catalog.cards[kind].name);
      const caption = kind === "meeting" ? "选 1–3 人" : targets.length ? "选择目标" : catalog.cards[kind].name;
      return tableCommand("play-option", label, caption,
        aim ? "slate" : kind === "slash" ? "red" : "amber", `data-kind="${kind}" data-focus="play-${kind}"`,
        `${targets.length ? "指定" : "使用"} · ${catalog.cards[kind].name}`);
    }).join("");
  }
  if (o.skills?.length) controls += o.skills.map((spec, i) =>
    tableCommand("skill-option", spec.name, spec.cards.length ? "需手牌" : spec.targets.length ? "选目标" : "发动", "violet",
      `data-skill="${escape(spec.name)}" data-focus="skill-${i}"`, `技能 · ${spec.name}`)).join("");
  if (aim) controls = aim.targets.map(pid => {
    const name = pid === s.me ? "自己" : playerName(pid);
    const locked = aim.chosen?.includes(pid);
    return tableCommand("target", locked ? "已选" : "选定", name, locked ? "red" : "amber", `data-target="${escape(pid)}" data-target-name="${escape(playerName(pid))}" data-focus="quick-${escape(pid)}"`,
      `选 ${name} 为目标`, "quick-target");
  }).join("") + controls;
  if (aim?.chosen) controls += tableCommand("confirm-targets", "组会", `${aim.chosen.length} / 3 目标`, "red",
    `data-focus="confirm-targets"${disabled(!aim.chosen.length)}`);
  if (current) controls += `<button class="cancel-command" data-do="cancel-selection" data-focus="cancel-selection" aria-label="取消选择" title="取消选择">${icon("close")}</button>`;
  controls += tableCommand("end", "结束", "出牌阶段", "slate", 'data-focus="end"', "结束出牌");
  const conversion = aim?.action === "play" && current && current.kind !== aim.kind
    ? `用「${catalog.heroes[me.hero].skill.split(" · ")[0]}」将「${picked.name}」当作「${catalog.cards[aim.kind].name}」使用。` : "";
  const detail = aim ? (aim.chosen ? "组会：可选一至三名目标，再确认。"
    : aim.action === "skill" ? `发动「${aim.skill}」，点亮席位确认目标。`
    : `${conversion}点亮框席位或姓名按钮确认。`)
    : picked ? picked.description : "点亮边手牌查看可用方式，或直接结束出牌。";
  const aimName = aim ? (aim.action === "skill" ? aim.skill : catalog.cards[aim.kind].name) : "";
  return {key:aim ? "aim" : "play", tag:aim ? "选择目标" : "你的回合", title: aim ? `指定 · ${aimName}` : picked ? `已选 · ${picked.name}` : "轮到你出牌",
    detail, controls};
}

function tableNote() {
  const {effect, active, phase, me} = state;
  if (aim) return "请选择亮起的目标席位";
  if (effect?.kind === "slash") return `${escape(playerName(effect.source))} 出「卷」 · 等待 ${escape(playerName(effect.actor))} 出「摆」`;
  if (effect?.kind === "meeting") return `组会进行中 · ${escape(playerName(effect.actor))} 请出「卷」`;
  if (effect?.kind === "rescue") return `${escape(playerName(effect.target))} 正在求「咖啡」`;
  if (phase === "response") return `${escape(playerName(effect?.actor ?? state.actor))} 正在结算`;
  if (phase === "discard") return `${escape(playerName(active))} 正在弃牌`;
  return active === me ? "轮到你了，请选择手牌" : `${escape(playerName(active))} 正在出牌`;
}

function fieldTools(done) {
  const s = state;
  const phase = {play:"出牌", response:"响应", discard:"弃牌", done:"结算"}[s.phase] || "准备";
  return `<div class="pf-room-label">
    <span class="pf-emblem" aria-hidden="true">${icon("gate")}</span><div><small>${s.players.length} 人 · ${s.mode === "identity" ? "身份局" : "自由对战"} · ${s.practice ? "练习" : escape(s.code)}</small>
    <h1>${escape(s.practice ? "东区 · 老北门" : s.name)}</h1></div></div>
  <div class="pf-round"><span>${done ? "对局结束" : `第 <b>${s.round}</b> / ${s.maxRounds} 轮 · 第 <b>${s.turn}</b> 回合`}</span><em>${phase}</em></div>
  <div class="pf-tools" aria-label="牌桌工具">
    <button class="pf-tool${logOpen ? " on" : ""}" data-do="log" data-focus="log" aria-expanded="${logOpen}" aria-controls="arena-log">${icon("log")}<span>战报</span></button>
    <button class="pf-tool" data-do="table-guide" data-focus="table-guide">${icon("help")}<span>规则</span></button>
    ${document.fullscreenEnabled ? `<button class="pf-tool full-tool" data-do="fullscreen" data-focus="fullscreen" aria-pressed="${!!document.fullscreenElement}">${icon("expand")}<span>${document.fullscreenElement ? "还原" : "全屏"}</span></button>` : ""}
    ${!done && s.players.filter(p => !p.bot).length === 1 ? `<button class="pf-tool${s.paused ? " on" : ""}" data-do="pause" data-focus="pause" aria-pressed="${s.paused}">${icon("clock")}<span>${s.paused ? "继续" : "暂停"}</span></button>` : ""}
    <button class="pf-tool leave-tool" data-do="confirm-leave" data-focus="leave">${icon("enter")}<span>离席</span></button>
  </div>
  <p class="sync-banner pf-sync"${connection === "offline" ? "" : " hidden"} role="status">连接中断，正在重连。</p>
  ${s.paused ? '<p class="pause-banner" role="status">牌局已暂停 · 点击「继续」恢复</p>' : ""}`;
}

function arenaLog() {
  return `<aside class="log-box pf-log" id="arena-log" aria-labelledby="log-title"${logOpen ? "" : " hidden"}>
    <div class="log-head"><div><h2 id="log-title">对局战报</h2><small>MATCH LOG</small></div>
      <button class="icon-button" data-do="log" aria-label="收起战报">${icon("close")}</button></div>
    <ol class="timeline" aria-label="最近的对局动作">${[...state.logs].reverse().map(row => `<li class="${row.tone}">${escape(row.text)}</li>`).join("")}</ol></aside>`;
}

function tableGuide() {
  const me = player(state.me);
  dialog("牌桌速查", "PLAYING GUIDE", `<p class="modal-intro">${state.mode === "identity" ? `本局为身份局。你是<b>${roles[me.role]}</b>：${roleGoal(me.role)}` : "自由对战：最后在场者获胜。"} 查规则时倒计时照常进行。</p>
    <div class="table-help">
      <p><b>牌怎么用：</b>点亮边手牌，再选用法；武将技按钮也在出牌区，有的需要先选手牌或再点目标。「组会」可选 1 至 3 名角色后确认。</p>
      <p><b>怎样响应：</b>「卷」用「摆」抵消；「开黑」「期末」「组会」也要求出「摆」或「卷」。濒过劳时从本人开始逆时针求「咖啡」，本人可用「红牛」自救。「申诉」可令一张锦囊对一名角色无效。</p>
      <p><b>距离与范围：</b>无武器时「卷」的范围为 1。实际距离＝座位距离＋对方防御坐骑与技能加成−你的进攻坐骑加成，最低为 1；只数存活角色。</p>
      <p><b>牌桌怎么看：</b>头像旁勾玉与数字是当前能量，能量可以为负。中央是剩余牌堆；装备区、判定区和「牌迹」公开。点头像能查距离、技能与区域。</p>
      <p><b>何时换人：</b>回合开始先判延时锦囊，再摸两张；出牌后弃到上限（通常等于能量）。满 ${state.maxRounds} 轮仍未决胜判和局。</p>
    </div><p class="modal-intro">完整教程、牌表与武将技能见大厅的「玩法指南」。</p>`);
}

function showRiver(owner) {
  const p = player(owner);
  if (!p) return;
  const items = [...p.river].reverse();
  dialog(`${escape(p.name)}的牌迹`, "PUBLIC CARD TRAIL", `<p class="modal-intro">本局打出 ${p.played} 张牌${p.played > items.length ? `，保留最近 ${items.length} 张` : ""}。这里只记录公开出牌和响应。</p>
    <div class="river-history">${items.map(move => {
      const effective = catalog.cards[move.as || move.kind].name;
      const original = catalog.cards[move.kind].name;
      const reveal = move.revealed && `${move.revealed.suit}${move.revealed.rank} · ${catalog.cards[move.revealed.kind].name}`;
      return `<article>${face(move)}<div><b>第 ${move.turn} 回合 · ${move.response ? "响应" : "出牌"}「${effective}」</b>
        ${move.as !== move.kind ? `<p>由「${original}」转化</p>` : ""}
        ${move.to ? `<p>目标：${escape(move.to)}</p>` : ""}${reveal ? `<p>公开牌面：${reveal}</p>` : ""}</div></article>`;
    }).join("") || "<p>还没有公开出牌。</p>"}</div>`);
}

async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else {
      await document.documentElement.requestFullscreen();
      gameFullscreen = true;
    }
  } catch { toast("当前浏览器不支持切换全屏。"); }
}

function riverView(p, self = false) {
  const limit = self ? 6 : 4;
  const shown = p.river.slice(-limit);
  const older = p.played - shown.length;
  return `<div class="pf-river" data-river-seat="${p.id}">
    <button class="river-link" data-do="river" data-owner="${p.id}" data-focus="river-${p.id}" aria-label="查看${escape(p.name)}的牌迹：${p.played} 张"${disabled(!p.played)}>牌迹 <b>${p.played}</b></button>
    <div class="river-row">${shown.map(move => `<span class="river-tile" data-move="${move.seq}">${face(move)}</span>`).join("")}
      ${older ? `<span class="river-extra" aria-label="另有 ${older} 张较早记录">+${older}</span>` : ""}
      ${!shown.length ? '<span class="river-empty">—</span>' : ""}</div>
  </div>`;
}

function handBacks(p) {
  const backs = '<i class="pf-back" aria-hidden="true"></i>'.repeat(Math.min(p.count, 6));
  return `<div class="pf-backs" data-hand-seat="${p.id}" aria-label="${escape(p.name)}的手牌：${p.count} 张，牌面隐藏">
    <span>${backs || '<i class="pf-back-empty" aria-hidden="true"></i>'}</span><small>手牌 <b>${p.count}</b></small></div>`;
}

function zoneStrip(p) {
  const symbols = {weapon:"武", armor:"防", plus:"+1", minus:"−1"};
  const short = (c, key, label) => {
    const name = catalog.cards[c.as || c.kind].name;
    return `<button class="zone-chip zone-${key}" data-do="card-ref" data-kind="${c.as || c.kind}" title="${name}" aria-label="${label}：${name}">${label}<span> ${name}</span></button>`;
  };
  const gear = Object.entries(p.gear).map(([slot, c]) => short(c, "gear", symbols[slot])).join("");
  const judge = Object.entries(p.judging).map(([, c]) => short(c, "judge", "判")).join("");
  if (!gear && !judge) return "";
  return `<div class="pf-zones">${gear}${judge}</div>`;
}

function cardRef(kind) {
  const c = catalog.cards[kind];
  if (!c) return;
  dialog(c.name, c.group, `<div class="atlas-effect tone-${c.tone}"><b>${c.group}${c.range ? ` · 攻击范围 ${c.range}` : ""}</b><p>${c.description}</p></div>`);
}

function fieldChoice() {
  const c = state.options.choice;
  if (!c) return "";
  return `<div class="pf-choice" aria-label="结算选项"><b>${escape(c.title)}</b><div class="choice-row">
    ${c.items.map(item => `<button class="choice-tile${choiceSelected.has(item.value) ? " chosen" : ""}" data-do="choose-item"
      data-choice="${escape(item.value)}" data-focus="choice-${escape(item.value)}" aria-pressed="${choiceSelected.has(item.value)}">
      ${item.card ? face(item.card) : ""}<small>${escape(item.label)}</small></button>`).join("")}
    </div><small>${c.count === 1 ? "点一个选项，再点确认" : `选择 ${c.count} 项，再点确认`}</small></div>`;
}

function opponents() {
  const s = state, idx = s.players.findIndex(p => p.id === s.me);
  const others = s.players.slice(idx + 1).concat(s.players.slice(0, idx));
  const locations = {
    1:["north"], 2:["northwest", "northeast"], 3:["west", "north", "east"],
    4:["west", "northwest", "northeast", "east"], 5:["west", "northwest", "north", "northeast", "east"],
    6:["west-lower", "west-upper", "northwest", "northeast", "east-upper", "east-lower"],
    7:["west-lower", "west-upper", "northwest", "north", "northeast", "east-upper", "east-lower"],
  };
  const order = locations[others.length] || [];
  return `<div class="pf-opponents count-${others.length}">${others.map((p, i) =>
    `<article class="pf-seat pf-at-${order[i]}" aria-label="${escape(p.name)}的席位">
       ${fighter(p, `第 ${sSeat(p)} 席`)}${handBacks(p)}${zoneStrip(p)}${riverView(p)}
     </article>`).join("")}</div>`;
}

function fieldCenter(done) {
  const s = state, latest = s.logs.at(-1);
  const resultTitle = s.winners.includes(s.me) ? "你赢了"
    : s.winnerName ? (s.winners.length ? `${escape(s.winnerName)} 获胜` : `${escape(s.winnerName)} 达成胜利`) : "本局平局";
  return `<div class="pf-center">
    <div class="pf-counter"><span class="counter-kicker">USTC · 1958</span>
      <span class="counter-label">牌堆剩余</span><strong data-deck-count="${s.deck}">${String(s.deck).padStart(2, "0")}</strong>
      <span class="counter-bottom">${icon("layers")} 弃牌 ${s.discard}</span></div>
    ${done ? `<div class="pf-result"><h2>${resultTitle}</h2><p>${escape(s.result)}</p>
      ${s.me === s.host ? tableCommand("reset","再战","返回备战","amber",'data-focus="reset"',"返回备战") : "<p>等待房主开启下一局。</p>"}</div>`
      : `<div class="pf-feedback"><b class="${s.actor === s.me ? "mine" : ""}">${icon(s.phase === "response" ? "shield" : "flag")} ${tableNote()}</b>
        ${latest ? `<span class="feed-${latest.tone}" title="${escape(latest.text)}">${escape(latest.text)}</span>` : ""}</div>`}
  </div>`;
}

function selfField() {
  const s = state, me = player(s.me), p = prompt();
  const groups = {"基本牌":0, "锦囊牌":1, "延时锦囊":2, "装备牌":3};
  const cards = [...s.hand].sort((a,b) => (groups[catalog.cards[a.kind].group] ?? 4) - (groups[catalog.cards[b.kind].group] ?? 4));
  const modeIcon = {response:"shield", pick:"layers", aim:"swords", play:"flag", watch:"clock", done:"check"}[p.key];
  return `<section class="pf-self" aria-label="本席">
    <div class="pf-self-crest">${fighter(me, "本席")}${zoneStrip(me)}</div>
    ${riverView(me, true)}
    <div class="pf-action ${p.key}">
      <div class="action-desc"><span class="action-glyph" aria-hidden="true">${icon(modeIcon)}</span>
        <div><small>${p.tag}</small><b>${p.title}</b><p>${p.detail}</p></div>
      </div>
      ${p.controls ? `<div class="action-controls">${p.controls}</div>` : ""}
      ${s.status === "playing" ? `<div class="pf-clock${s.actor === s.me ? " mine" : ""}" id="clock">
        <span><b id="timer"></b><small>秒</small></span>
        <progress id="clock-progress" max="${s.phaseSeconds}" value="${s.seconds}" aria-label="剩余时间"></progress></div>` : ""}
    </div>
    <div class="pf-own-hand">
      <div class="hand-title"><h2>我的手牌</h2>
        <span class="rack-help">范围 ${me.range} · 亮边可用</span>
        ${s.phase === "play" && s.active === s.me ? `<span class="slash-badge">余卷 <b>${s.slashLeft === null ? "∞" : s.slashLeft}</b></span>` : ""}
        <span class="status-badge${s.actor === me.id ? " now" : ""}">${me.count} 张 / 上限 ${s.limit}</span>
      </div>
      <div class="hand-tray" data-hand-seat="${me.id}">${cards.length ? cards.map(c => face(c, true)).join("") : '<p class="hand-empty">手中没有牌。</p>'}</div>
    </div>
  </section>`;
}

function table() {
  const done = state.status === "done";
  return `<section class="playfield seats-${state.players.length}${done ? " completed" : ""}${state.paused ? " paused" : ""}" aria-label="对战牌桌">
    <div class="pf-cloth" aria-hidden="true"></div><div class="pf-engraving" aria-hidden="true"></div>
    ${fieldTools(done)}${opponents()}${fieldCenter(done)}${selfField()}${fieldChoice()}${arenaLog()}
    <span class="pf-inscription" aria-hidden="true">红专并进 <i></i> 理实交融</span>
  </section>`;
}

function drawClock() {
  const timer = byId("timer");
  if (!timer) return;
  const paused = !!state?.paused;
  const seconds = paused ? Math.ceil(state.seconds) : Math.max(0, Math.ceil((deadlineAt - performance.now()) / 1000));
  const value = String(seconds).padStart(2, "0");
  if (timer.textContent !== value) timer.textContent = value;
  byId("clock").classList.toggle("urgent", !paused && seconds <= 7);
  byId("clock-progress").value = paused ? state.seconds : Math.max(0, (deadlineAt - performance.now()) / 1000);
}

function incomingFlights() {
  if (!paintedMatch || !state || !["playing", "done"].includes(state.status) ||
      paintedMatch.key !== `${state.code}/${state.match}` ||
      matchMedia("(prefers-reduced-motion: reduce)").matches || document.hidden) return [];
  const upcoming = state.players.flatMap(p => p.river.filter(move => move.seq > paintedMatch.seq)
    .map(move => ({owner:p.id, move}))).sort((a,b) => a.move.seq - b.move.seq).slice(-4);
  return upcoming.map(({owner, move}) => {
    const hand = roomPane.querySelector(`[data-hand-seat="${owner}"]`);
    const card = hand?.querySelector(owner === state.me ? `[data-card="${move.id}"]` : ".pf-back:last-child");
    let rect = card?.getBoundingClientRect();
    const parent = hand?.getBoundingClientRect();
    if (!rect?.width || (parent && (rect.right <= parent.left || rect.left >= parent.right))) rect = parent;
    return {seq:move.seq, rect};
  }).filter(event => event.rect?.width && event.rect.height);
}

function animateFlights(flights) {
  for (const {seq, rect} of flights) {
    const tile = roomPane.querySelector(`[data-move="${seq}"]`);
    const card = tile?.querySelector(".game-card");
    if (!card) continue;
    const end = tile.getBoundingClientRect();
    if (!end.width || !end.height) continue;
    const flight = document.createElement("div");
    flight.className = "pf-flight";
    flight.dataset.flight = String(seq);
    flight.setAttribute("aria-hidden", "true");
    flight.style.width = `${end.width}px`;
    flight.style.height = `${end.height}px`;
    flight.append(card.cloneNode(true));
    document.body.append(flight);
    if (!flight.animate) { flight.remove(); continue; }
    tile.classList.add("in-flight");
    const fromX = rect.left + (rect.width - end.width) / 2;
    const fromY = rect.top + (rect.height - end.height) / 2;
    const liftX = (fromX + end.left) / 2, liftY = (fromY + end.top) / 2 - 22;
    const animation = flight.animate([
      {transform:`translate(${fromX}px, ${fromY}px) rotate(-11deg) scale(1.25)`, opacity:.8},
      {transform:`translate(${liftX}px, ${liftY}px) rotate(7deg) scale(1.45)`, opacity:1, offset:.55},
      {transform:`translate(${end.left}px, ${end.top}px) rotate(0deg) scale(1)`, opacity:1},
    ], {duration:430, easing:"cubic-bezier(.18,.64,.29,1)", fill:"forwards"});
    const cleanup = () => { flight.remove(); tile.classList.remove("in-flight"); };
    animation.onfinish = cleanup;
    animation.oncancel = cleanup;
  }
}

function chatBox() {
  const messages = state.chat || [];
  const last = messages.length ? messages[messages.length - 1].id : 0;
  const unread = chatOpen ? 0 : messages.filter(m => m.id > chatSeen).length;
  if (chatOpen) chatSeen = last;
  const mine = player(state.me)?.name;
  const rows = messages.map(m =>
    `<p class="chat-row${m.name === mine ? " mine" : ""}"><b>${escape(m.name)}</b>${escape(m.text)}</p>`).join("");
  return `<section class="chat-panel${chatOpen ? " open" : ""}" aria-label="房间聊天">
    <button class="chat-head" data-do="chat-toggle" data-focus="chat-toggle" aria-expanded="${chatOpen}">
      ${icon("users")}<span>房间聊天</span>${unread ? `<i class="chat-badge">${unread > 99 ? "99+" : unread}</i>` : ""}<span class="chat-caret">${chatOpen ? "−" : "+"}</span>
    </button>
    ${chatOpen ? `<div class="chat-log">${rows || '<p class="chat-empty">还没有消息，说点什么吧。</p>'}</div>
    <form class="chat-form" data-chat>
      <input class="chat-input" data-focus="chat-input" maxlength="120" placeholder="文字消息，回车发送" autocomplete="off" aria-label="聊天输入">
      <button class="chat-send" type="submit">发送</button>
    </form>` : ""}
  </section>`;
}

function sendChat() {
  const input = roomPane.querySelector(".chat-input");
  const text = input?.value.trim();
  if (!text || busy) return;
  input.value = "";
  void send("chat", {text}, true);
}

function paintRoom() {
  const playing = view === "room" && !!state && state.status !== "waiting";
  document.body.classList.toggle("arena-mode", playing);
  if (!playing && gameFullscreen && document.fullscreenElement) void document.exitFullscreen().catch(() => {});
  if (!state || !catalog) {
    roomPane.innerHTML = '<p class="guide-note">正在恢复房间座位…</p>';
    return;
  }
  const focus = roomPane.contains(document.activeElement) ? document.activeElement.dataset.focus : "";
  const trayOffset = roomPane.querySelector(".hand-tray")?.scrollLeft ?? 0;
  const logOffset = roomPane.querySelector(".timeline")?.scrollTop ?? 0;
  const rosterOffset = roomPane.querySelector(".catalog-scroll")?.scrollTop ?? 0;
  const chatDraft = roomPane.querySelector(".chat-input")?.value ?? "";
  const chatLog = roomPane.querySelector(".chat-log");
  const chatStick = !chatLog || chatLog.scrollHeight - chatLog.scrollTop - chatLog.clientHeight < 30;
  const chatOffset = chatLog?.scrollTop ?? 0;
  const flights = playing ? incomingFlights() : [];
  roomPane.innerHTML = state.status === "waiting" ? prep() : table();
  roomPane.insertAdjacentHTML("beforeend", chatBox());
  paintedMatch = playing ? {key:`${state.code}/${state.match}`, seq:state.moveSeq} : null;
  justSelected = null;
  const tray = roomPane.querySelector(".hand-tray");
  const log = roomPane.querySelector(".timeline");
  if (tray) tray.scrollLeft = trayOffset;
  if (log) log.scrollTop = logOffset;
  const roster = roomPane.querySelector(".catalog-scroll");
  if (roster) roster.scrollTop = rosterOffset;
  const chatInput = roomPane.querySelector(".chat-input");
  if (chatInput) chatInput.value = chatDraft;
  const chatEl = roomPane.querySelector(".chat-log");
  if (chatEl) chatEl.scrollTop = chatStick ? chatEl.scrollHeight : chatOffset;
  if (focus) roomPane.querySelector(`[data-focus="${CSS.escape(focus)}"]`)?.focus({preventScroll:true});
  drawClock();
  if (flights.length) animateFlights(flights);
}

function setAim(action, kind, targets, extra = {}) {
  aim = {action, kind, targets, ...extra};
}

function chooseCard(id) {
  if (!state || busy) return;
  const action = state.options;
  const has = selected.has(id);
  const count = action.pick?.count || 1;
  if (count === 1) selected.clear();
  if (has) {
    selected.delete(id);
  } else if (selected.size >= count) {
    toast(`已经选够 ${count} 张牌。`);
    return;
  } else {
    selected.add(id);
    justSelected = id;
  }
  aim = null;
  const moves = Object.entries(action.plays?.[id] || {});
  if (!has && moves.length === 1 && moves[0][1].length) {
    const [kind, targets] = moves[0];
    setAim("play", kind, targets, kind === "meeting" ? {chosen: []} : {});
  }
  paintRoom();
}

document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button || button.disabled) return;
  if (button.dataset.view) {
    show(button.dataset.view);
    return;
  }
  const action = button.dataset.do;
  const id = selected.values().next().value;
  switch (action) {
    case "create": case "join": case "practice":
      entry(action, button.dataset.code);
      break;
    case "close": modal.close(); break;
    case "refresh": void refreshLobby(true); break;
    case "retry-version": location.reload(); break;
    case "network": if (compatibility === "mismatch") incompatible(); else share(false); break;
    case "share": share(true); break;
    case "table-guide": tableGuide(); break;
    case "card-ref": cardRef(button.dataset.kind); break;
    case "river": showRiver(button.dataset.owner); break;
    case "fullscreen": void toggleFullscreen(); break;
    case "hero-info": heroInfo(button.dataset.hero, button.dataset.owner); break;
    case "log": logOpen = !logOpen; paintRoom(); if (!logOpen) roomPane.querySelector('[data-focus="log"]')?.focus(); break;
    case "chat-toggle": chatOpen = !chatOpen; paintRoom(); if (chatOpen) roomPane.querySelector(".chat-input")?.focus(); break;
    case "credits": credits(); break;
    case "copy": void copy(byId(button.dataset.copy)); break;
    case "return": show("room"); break;
    case "confirm-leave": confirmLeave(); break;
    case "leave": modal.close(); void send("leave"); break;
    case "hero": void send("hero", {hero:button.dataset.hero}); break;
    case "assign": void send("assign"); break;
    case "ready": void send("ready", {ready:!player(state.me).ready}); break;
    case "addbot": void send("addbot"); break;
    case "removebot": void send("removebot", {player:button.dataset.player}); break;
    case "confirm-kick": confirmKick(button.dataset.player); break;
    case "kick": modal.close(); void send("kick", {player:button.dataset.player}); break;
    case "seat": void send("seat", {seat:Number(button.dataset.seat)}); break;
    case "start": void send("start"); break;
    case "reset": void send("reset"); break;
    case "pause": void send("pause"); break;
    case "select-card": chooseCard(Number(button.dataset.card)); break;
    case "cancel-selection": clearSelection(); paintRoom(); break;
    case "choose-item": {
      const count = state.options.choice.count, key = button.dataset.choice;
      if (choiceSelected.has(key)) choiceSelected.delete(key);
      else {
        if (count === 1) choiceSelected.clear();
        if (choiceSelected.size < count) choiceSelected.add(key);
      }
      paintRoom();
      break;
    }
    case "confirm-choice": act("choice", {choices:[...choiceSelected]}); break;
    case "skip-choice": act("choice", {choices:[]}); break;
    case "play-option": {
      if (busy) break;
      const kind = button.dataset.kind;
      const targets = state.options.plays?.[id]?.[kind];
      if (!targets) break;
      if (targets.length) {
        setAim("play", kind, targets, kind === "meeting" ? {chosen: []} : {});
        paintRoom();
      } else {
        act("play", {card:id, kind});
      }
      break;
    }
    case "skill-option": {
      if (busy) break;
      const spec = state.options.skills?.find(s => s.name === button.dataset.skill);
      if (!spec) break;
      let card = null;
      if (spec.cards.length) {
        card = spec.cards.length === 1 ? spec.cards[0]
          : selected.size === 1 && spec.cards.includes(id) ? id : null;
        if (card === null) {
          toast(`请先选择一张可用于「${spec.name}」的手牌。`);
          break;
        }
      }
      if (spec.targets.length) {
        setAim("skill", null, spec.targets, {skill:spec.name, card});
        paintRoom();
      } else {
        act("skill", {skill:spec.name, ...(card === null ? {} : {card})});
      }
      break;
    }
    case "target": {
      const target = button.dataset.target;
      if (!aim?.targets.includes(target)) break;
      if (aim.chosen) {
        if (aim.chosen.includes(target)) aim.chosen = aim.chosen.filter(pid => pid !== target);
        else if (aim.chosen.length < 3) aim.chosen.push(target);
        paintRoom();
      } else if (aim.action === "skill") {
        act("skill", {skill:aim.skill, ...(aim.card === null ? {} : {card:aim.card}), target});
      } else {
        act("play", {card:id, kind:aim.kind, target});
      }
      break;
    }
    case "confirm-targets":
      if (aim?.chosen?.length) act("play", {card:id, kind:aim.kind, targets:aim.chosen});
      break;
    case "end": act("end"); break;
    case "pass": act("respond"); break;
    case "respond": act("respond", {card:id}); break;
    case "pick": act("pick", {ids:[...selected]}); break;
    default: break;
  }
});

document.addEventListener("change", event => {
  if (event.target.matches('#entry-form [name="mode"]')) sizeChoices(event.target.form);
});

modal.addEventListener("close", () => {
  if (preDialogFocus?.isConnected) preDialogFocus.focus({preventScroll:true});
});
modal.addEventListener("cancel", e => { if (busy) e.preventDefault(); });
document.addEventListener("fullscreenchange", () => {
  if (!document.fullscreenElement) gameFullscreen = false;
  if (view === "room" && state) paintRoom();
});

document.addEventListener("submit", async event => {
  const form = event.target;
  if (form.matches("[data-chat]")) {
    event.preventDefault();
    sendChat();
    return;
  }
  if (form.id !== "entry-form") return;
  event.preventDefault();
  if (busy || compatibility !== "ready") {
    byId("entry-error").textContent = "正在准备游戏，请稍后重试。";
    return;
  }
  const mode = form.dataset.entry, fields = new FormData(form);
  const name = fields.get("name").trim();
  const code = (fields.get("code") || "").trim().toUpperCase();
  if (mode === "join" && !/^[2-9A-HJ-NP-Z]{4}$/.test(code)) {
    byId("entry-error").textContent = "请输入四位房间号（不含 0、1、I、O）。";
    byId("invite-code").focus();
    return;
  }
  const data = mode === "join" ? {name, code} :
    {name, title:fields.get("title") || "", size:Number(fields.get("size")), mode:fields.get("mode"), practice:mode === "practice", kick:fields.get("kick") === "on"};
  busy = true;
  form.querySelectorAll("button").forEach(b => { b.disabled = true; });
  const close = modal.querySelector(".icon-button");
  close.disabled = true;
  try {
    const response = await json(`/api/${mode === "join" ? "join" : "create"}`, data);
    connectivity("connected");
    store.set("campus-name", name);
    modal.close();
    seat(response);
  } catch (error) {
    if (error.code === "version_mismatch") {
      incompatible();
      return;
    }
    byId("entry-error").textContent = error.http ? error.message : "连不上服务器，请确认服务器已启动。";
    if (!error.http) connectivity("offline");
  } finally {
    busy = false;
    form.querySelectorAll("button").forEach(b => { b.disabled = false; });
    close.disabled = false;
  }
});

async function boot() {
  try {
    const greeting = await json("/api/catalog");
    if (greeting.protocol !== PROTOCOL || !greeting.catalog?.heroes || !greeting.catalog.cards) {
      incompatible();
      return;
    }
    catalog = greeting.catalog;
    seats = greeting.seats;
    roles = greeting.roles;
    identities = greeting.identities;
    renderGuide();
  } catch (error) {
    if (error.http === 404 || error.http === 200 || error.code === "version_mismatch") {
      incompatible();
    } else {
      compatibility = "offline";
      connectivity("offline");
      paintLobby();
    }
    return;
  }
  compatibility = "ready";
  connectivity("connected");
  void refreshLobby();
  try { auth = JSON.parse(store.get("campus-seat")); } catch { auth = null; }
  if (auth && typeof auth.code === "string" && typeof auth.token === "string") {
    show("room");
    void poll();
  } else {
    auth = null;
    const code = new URLSearchParams(location.search).get("room")?.toUpperCase();
    if (code && /^[2-9A-HJ-NP-Z]{4}$/.test(code)) entry("join", code);
    else if (location.hash === "#rules" || /^#guide-[a-z]+$/.test(location.hash)) {
      show("rules");
      if (location.hash !== "#rules") byId(location.hash.slice(1))?.scrollIntoView();
    }
  }
  setInterval(() => void poll(), 720);
  setInterval(() => { if (view === "home") void refreshLobby(); }, 3400);
  setInterval(drawClock, 200);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void poll(); });
}

void boot();
