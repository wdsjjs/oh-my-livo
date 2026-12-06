"use strict";

const element = (id) => document.getElementById(id);
const nodes = {
  identity: element("identity"),
  connection: element("connection"),
  chatTitle: element("chat-title"),
  scrollChat: element("scroll-chat"),
  welcome: element("welcome"),
  messages: element("messages"),
  message: element("message"),
  send: element("send"),
  composer: element("composer"),
  chatAlert: element("chat-alert"),
  setup: element("setup-inline"),
  memoryList: element("memory-list"),
  workerStatus: element("worker-status"),
  workerFeedback: element("worker-feedback"),
  consolidate: element("consolidate"),
  settings: element("settings-dialog"),
  settingsForm: element("settings-form"),
  apiBase: element("api-base"),
  apiKey: element("api-key"),
  model: element("model"),
  settingsError: element("settings-error"),
  saveSettings: element("save-settings"),
  source: element("source-dialog"),
  sourceContent: element("source-content"),
  status: element("status-dialog"),
  statusContent: element("status-content"),
  trace: element("trace-dialog"),
  traceContent: element("trace-content"),
  history: element("history-dialog"),
  historyContent: element("history-content"),
};
const filters = Array.from(document.querySelectorAll("[data-filter]"));
const categories = {
  user: "用户", avatar: "虚构化身", role: "角色", relationship: "双方关系",
  memory: "情绪事件", collective: "群体", storyworld: "故事世界",
};
const statusNames = { active: "有效", resolved: "已完成", retracted: "已撤销" };
const attributionNames = { explicit: "明确陈述", observed: "已观察", inferred: "推断", canon: "原作设定", interpretation: "设定解读", roleplay_design: "扮演设定" };
const expandedSlots = new Set();
const shortDate = new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric" });
const exactDate = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" });
let state;
let selectedFilter = "all";
let pendingMessage = "";
let chatRenderKey;
let memoryRenderKey;
let requestGeneration = 0;
let settingsBusy = false;
let modelWasConfigured;
let sourceRequest = 0;
let historyRequest = 0;
let statusRenderKey;
let online = false;
let consolidationRequest = false;
let requestedPendingCount = null;
const componentNames = { role: "角色回复", mind: "Mind 记忆推理", consolidator: "Consolidator 记忆整理" };
const configurableComponents = ["mind", "consolidator"];

async function api(path, payload) {
  const options = payload === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
  const response = await fetch(path, { ...options, cache: "no-store" }).catch(() => {
    throw new Error("连不上本地应用。");
  });
  const data = await response.json().catch(() => {
    throw new Error("本地应用返回了无法读取的结果。");
  });
  if (!response.ok) throw new Error(data.error || "请求暂时失败。");
  return data;
}

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#i-" + name);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

function alertAt(node, message) {
  node.textContent = message;
  node.hidden = !message;
}

function actionButton(text, action) {
  const button = make("button", "text-button", text);
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

function sourceButton(id, text) {
  return actionButton(text, () => showSource(id));
}

function messageNode(text, fromUser, ids = [], turn = null) {
  const item = make("div", fromUser ? "message user" : "message");
  item.append(make("span", "message-name", fromUser ? "你" : state.character.name), make("p", "bubble", text));
  if (ids.length || turn) {
    const sources = make("div", "sources");
    if (turn) sources.append(actionButton("记忆路径", () => showTrace(turn)));
    for (const [index, id] of ids.entries()) {
      sources.append(sourceButton(id, ids.length === 1 ? "对话原文" : "对话原文 " + (index + 1)));
    }
    item.append(sources);
  }
  return item;
}

function renderTurns(forceScroll) {
  const key = JSON.stringify([state.turns, pendingMessage]);
  if (key === chatRenderKey) return;
  const nearBottom = nodes.scrollChat.scrollHeight - nodes.scrollChat.clientHeight - nodes.scrollChat.scrollTop < 80;
  const firstRender = chatRenderKey === undefined;
  chatRenderKey = key;
  nodes.welcome.hidden = Boolean(state.turns.length || pendingMessage);
  nodes.messages.hidden = !nodes.welcome.hidden;
  const fragment = document.createDocumentFragment();
  let lastDay = "";
  for (const turn of state.turns) {
    const date = shortDate.format(new Date(turn.created_at));
    if (date !== lastDay) fragment.append(make("p", "day", date));
    lastDay = date;
    fragment.append(messageNode(turn.user_text, true), messageNode(turn.reply, false, turn.evidence_ids, turn));
  }
  if (pendingMessage) {
    fragment.append(messageNode(pendingMessage, true));
    const typing = messageNode(state.character.name + "正在想怎么回你…", false);
    typing.classList.add("typing");
    fragment.append(typing);
  }
  nodes.messages.replaceChildren(fragment);
  if (forceScroll || firstRender || nearBottom) nodes.scrollChat.scrollTop = nodes.scrollChat.scrollHeight;
}

function referenceLink(ref) {
  const value = state.character.sources?.[ref] || ref;
  let url;
  try {
    url = new URL(value);
  } catch {
    return make("span", "memory-source-ref", ref);
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return make("span", "memory-source-ref", ref);
  const anchor = make("a", "text-button", ref === value ? url.hostname + " ↗" : ref + " ↗");
  anchor.href = url.href;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  return anchor;
}

function memoryCard(item, historyLink = false) {
  const card = make("article", "memory-card");
  card.append(
    make("p", "memory-type", `${statusNames[item.status] || item.status} · ${attributionNames[item.attribution] || item.attribution} · v${item.version}`),
    make("h4", "", item.key),
    make("p", "", item.text),
  );
  if (item.temporal_scope) card.append(make("p", "memory-scope", item.temporal_scope));
  const sources = make("div", "sources");
  for (const id of item.source_ids || []) sources.append(sourceButton(id, `对话 #${id} ↗`));
  for (const ref of item.source_refs || []) sources.append(referenceLink(ref));
  if (historyLink && item.id > 0) sources.append(actionButton("版本历史", () => showHistory(item.id, item.key)));
  if (sources.childElementCount) card.append(sources);
  return card;
}

async function showHistory(id, key) {
  const generation = ++historyRequest;
  element("history-title").textContent = `版本历史 · ${key}`;
  nodes.historyContent.replaceChildren(make("p", "muted", "正在读取版本历史…"));
  if (!nodes.history.open) nodes.history.showModal();
  try {
    const result = await api("/api/state-history?id=" + encodeURIComponent(id));
    if (generation !== historyRequest) return;
    const revisions = [...result.revisions].reverse();
    nodes.historyContent.replaceChildren(...revisions.map(item => memoryCard(item)));
    if (!revisions.length) nodes.historyContent.append(make("p", "muted", "暂无已保存版本。"));
  } catch (error) {
    if (generation === historyRequest) nodes.historyContent.replaceChildren(make("p", "alert", error.message));
  }
}

function traceSection(title, description) {
  const section = make("section", "trace-section");
  section.append(make("h3", "detail-heading", title));
  if (description) section.append(make("p", "muted", description));
  return section;
}

function traceSources(title, ids, emptyText) {
  const section = traceSection(`${title} · ${ids.length}`, ids.length ? "" : emptyText);
  const links = make("div", "sources");
  for (const id of ids) links.append(sourceButton(id, `对话 #${id} ↗`));
  if (ids.length) section.append(links);
  return section;
}

function showTrace(turn) {
  const trace = turn.trace;
  const fragment = document.createDocumentFragment();
  fragment.append(make("p", "muted", `对话 #${turn.id} · ${exactDate.format(new Date(turn.created_at))}`));
  if (!trace) {
    fragment.append(make("p", "detail-note", "这轮对话发生在记忆路径记录上线前。"));
    fragment.append(traceSources("已保存的原文证据", turn.evidence_ids || [], "暂无原文证据。"));
  } else {
    const candidateIds = trace.candidate_ids || [];
    const selectedIds = trace.selected_state_ids || [];
    const evidenceIds = trace.evidence_ids || [];
    const candidates = traceSources("候选历史", candidateIds, "本轮没有历史候选。");
    if (trace.vector_search_failed) candidates.append(make("p", "alert", "向量检索失败，本轮使用关键词补充候选。"));
    fragment.append(candidates);
    const mind = traceSection(`Mind 选择 · ${selectedIds.length}`, trace.memory_selection_failed ? "Mind 选择失败，本轮根据近期对话回复。" : "");
    if (trace.intention) mind.append(make("p", "detail-note", trace.intention));
    if (!selectedIds.length && !trace.memory_selection_failed) mind.append(make("p", "muted", "本轮未选中心智状态条目。"));
    const snapshots = new Map((trace.selected_states || []).map(item => [item.id, item]));
    for (const id of selectedIds) {
      const historical = snapshots.get(id);
      const item = historical || state.memories.find(entry => entry.id === id);
      if (item) {
        const card = memoryCard(item, true);
        card.prepend(make("p", "memory-scope", `${state.slots[item.slot] || item.slot}${historical ? " · 当时版本" : " · 当前版本"}`));
        mind.append(card);
      } else {
        const line = make("p", "muted", `记忆 #${id} 已不在当前状态中。`);
        if (id > 0) line.append(actionButton("版本历史", () => showHistory(id, `#${id}`)));
        mind.append(line);
      }
    }
    fragment.append(mind, traceSources("回查的原文证据", evidenceIds, "本轮没有回查历史原文。"));
  }
  nodes.traceContent.replaceChildren(fragment);
  if (!nodes.trace.open) nodes.trace.showModal();
}

function renderMemories() {
  const slots = Object.entries(state.slots || {});
  const bySlot = new Map(slots.map(([slot]) => [slot, []]));
  for (const item of state.memories) bySlot.get(item.slot)?.push(item);
  const key = JSON.stringify([selectedFilter, slots, state.memories]);
  if (key === memoryRenderKey) return;
  memoryRenderKey = key;
  element("memory-coverage").textContent = `${[...bySlot.values()].filter(items => items.length).length}/${slots.length} 个维度已填充 · ${state.memories.length} 条记忆`;
  const fragment = document.createDocumentFragment();
  for (const [family, familyName] of Object.entries(categories)) {
    if (selectedFilter !== "all" && selectedFilter !== family) continue;
    const group = slots.filter(([slot]) => slot.startsWith(family + "."));
    if (!group.length) continue;
    const section = make("section", "memory-family");
    section.append(make("h3", "family-title", `${familyName} · ${group.filter(([slot]) => bySlot.get(slot).length).length}/${group.length}`));
    for (const [slot, label] of group) {
      const items = bySlot.get(slot);
      const details = make("details", "memory-slot");
      details.open = expandedSlots.has(slot);
      details.addEventListener("toggle", () => {
        if (details.open) expandedSlots.add(slot);
        else expandedSlots.delete(slot);
      });
      const summary = make("summary", "slot-title");
      summary.append(make("span", "", label), make("span", "slot-count", `${items.length} 条`));
      details.append(summary);
      if (!items.length) details.append(make("p", "slot-empty", "暂无记忆"));
      for (const item of items) details.append(memoryCard(item, true));
      section.append(details);
    }
    fragment.append(section);
  }
  nodes.memoryList.replaceChildren(fragment);
}

function renderCharacter() {
  const { id, name, identity } = state.character;
  document.title = name + " · 记忆手账";
  element("brand-name").textContent = name;
  element("portrait-name").textContent = name;
  element("portrait-initial").textContent = name.slice(0, 1);
  element("profile").setAttribute("aria-label", name + "的角色介绍");
  document.body.classList.toggle("xiaoman", id === "xiaoman");
  const photo = element("portrait-photo");
  if (id === "xiaoman" && !photo.getAttribute("src")) photo.src = "/xiaoman.webp";
  photo.hidden = id !== "xiaoman";
  element("portrait-initial").hidden = id === "xiaoman";
  nodes.identity.textContent = identity;
  nodes.chatTitle.textContent = "和" + name + "聊聊";
  nodes.message.placeholder = "给" + name + "写一句话…";
  document.querySelector('label[for="message"]').textContent = "给" + name + "写一句话";
}

const pipelineStatus = { idle: "空闲", waiting: "等待处理", working: "处理中", error: "出错", blocked: "待配置" };

function statusCard(title, badge, ready, description, detail = "") {
  const card = make("article", "status-card");
  const header = make("div", "status-card-header");
  header.append(make("h3", "detail-heading", title), make("span", ready ? "status-badge ready" : "status-badge", badge));
  card.append(header, make("p", "", description));
  if (detail) card.append(make("p", "muted", detail));
  return card;
}

function renderPipeline() {
  if (!nodes.status.open) return;
  if (!state) {
    nodes.statusContent.replaceChildren(make("p", "muted", "正在获取后端状态…"));
    return;
  }
  const { components, embedding, worker } = state;
  const key = JSON.stringify([online, components, embedding, worker]);
  if (statusRenderKey === key) return;
  statusRenderKey = key;
  const cards = document.createDocumentFragment();
  cards.append(statusCard("本地服务", online ? "已连接" : "连接中断", online, online ? "对话与记忆 API 已连接" : "正在重试连接本地应用"));
  if (components) {
    for (const [key, name] of Object.entries(componentNames)) {
      const component = components[key];
      if (!component) continue;
      cards.append(statusCard(name, component.configured ? "已配置" : "待配置", component.configured,
        component.model || "未指定模型", component.error || (component.inherit ? "使用聊天模型" : component.api_base || "")));
    }
  }
  if (embedding) {
    const progress = `${embedding.indexed_count}/${embedding.total_count} 轮已入索引 · 待处理 ${embedding.pending_count} 轮`;
    cards.append(statusCard("向量索引", pipelineStatus[embedding.status] || embedding.status, embedding.configured && embedding.status !== "error",
      embedding.model || "BAAI/bge-m3", embedding.error ? `${progress} · ${embedding.error}` : progress));
  }
  cards.append(statusCard("离线整理", pipelineStatus[worker.status] || worker.status, worker.status === "idle" || worker.status === "working" || worker.status === "waiting",
    `${worker.pending_count || 0} 轮待处理 · ${worker.threshold || 10} 轮自动触发`, worker.error || "也可在手账中手动整理"));
  nodes.statusContent.replaceChildren(cards);
}

function renderWorker() {
  const { worker } = state;
  const workerText = {
    idle: "没有待整理的对话",
    waiting: `等待整理 · ${worker.pending_count || 0}/${worker.threshold || 10} 轮，可手动整理`,
    working: "正在整理最近的对话…",
    error: worker.error || "整理遇到问题，稍后重试",
    blocked: worker.error || "先配置整理模型",
  };
  nodes.workerStatus.textContent = workerText[worker.status] || "等待连接";
  const configured = state.components?.consolidator?.configured ?? state.settings.configured;
  nodes.consolidate.disabled = !online || !configured || !worker.pending || worker.status === "working" || consolidationRequest || requestedPendingCount !== null;
  if (requestedPendingCount !== null) {
    if (worker.status === "error" || worker.status === "blocked") {
      alertAt(nodes.workerFeedback, worker.error || "整理未完成。");
      requestedPendingCount = null;
    } else if (worker.status === "idle" || worker.pending_count < requestedPendingCount) {
      alertAt(nodes.workerFeedback, "本批整理完成，手账已刷新。");
      requestedPendingCount = null;
    } else {
      alertAt(nodes.workerFeedback, worker.status === "working" ? "已开始处理请求。" : "已提交整理请求，等待处理。");
    }
    nodes.consolidate.disabled = !online || !configured || !worker.pending || worker.status === "working" || consolidationRequest || requestedPendingCount !== null;
  }
}

function render(forceScroll = false) {
  renderCharacter();
  const configured = state.settings.configured && (state.components?.mind?.configured ?? true);
  nodes.connection.classList.toggle("ready", online && configured);
  nodes.connection.querySelector("p").textContent = online ? configured ? "已配置 · " + state.settings.model : "等待配置聊天模型" : "本地应用连接中断";
  nodes.send.disabled = Boolean(pendingMessage) || !online || !configured;
  nodes.setup.hidden = configured;
  if (modelWasConfigured !== configured) {
    alertAt(nodes.chatAlert, configured ? "" : "先配置聊天与记忆推理模型，就能开始聊天。");
    modelWasConfigured = configured;
  }
  renderWorker();
  renderPipeline();
  renderTurns(forceScroll);
  renderMemories();
}

async function refresh({ forceScroll = false, showError = false } = {}) {
  const generation = ++requestGeneration;
  try {
    const latest = await api("/api/state");
    if (generation !== requestGeneration) return;
    online = true;
    state = latest;
    render(forceScroll);
  } catch (error) {
    if (generation !== requestGeneration) return;
    online = false;
    if (state) render();
    else renderPipeline();
    if (showError || !state) alertAt(nodes.chatAlert, error.message);
  }
}

function resizeComposer() {
  nodes.message.style.height = "auto";
  nodes.message.style.height = Math.min(nodes.message.scrollHeight, 115) + "px";
}

nodes.composer.addEventListener("submit", async (event) => {
  event.preventDefault();
  const draft = nodes.message.value.trim();
  if (!draft || nodes.send.disabled || pendingMessage || !state) return;
  pendingMessage = draft;
  nodes.message.value = "";
  resizeComposer();
  alertAt(nodes.chatAlert, "");
  render(true);
  try {
    const result = await api("/api/chat", { message: draft });
    if (result.memory_selection_failed) alertAt(nodes.chatAlert, "这轮根据近期对话回复，长期记忆暂时没接上。");
    else if (result.vector_search_failed) alertAt(nodes.chatAlert, "向量检索暂时不可用，本轮已使用关键词候选。");
  } catch (error) {
    if (!nodes.message.value) nodes.message.value = draft;
    alertAt(nodes.chatAlert, error.message);
    resizeComposer();
  } finally {
    pendingMessage = "";
    await refresh({ forceScroll: true, showError: true });
    render();
  }
});

nodes.message.addEventListener("input", resizeComposer);
nodes.message.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (!nodes.send.disabled) nodes.composer.requestSubmit();
  }
});

function openSettings() {
  if (settingsBusy || nodes.settings.open) return;
  nodes.apiBase.value = state?.settings.api_base || "https://new-api.uda.cn/v1";
  nodes.model.value = state?.settings.model || "";
  nodes.apiKey.value = "";
  for (const name of configurableComponents) {
    const config = state?.components?.[name];
    element(`${name}-inherit`).checked = config?.inherit ?? true;
    element(`${name}-api-base`).value = config?.api_base || nodes.apiBase.value;
    element(`${name}-model`).value = config?.model || nodes.model.value;
    element(`${name}-api-key`).value = "";
    toggleOverride(name);
  }
  element("component-settings").open = configurableComponents.some(name => !element(`${name}-inherit`).checked);
  alertAt(nodes.settingsError, "");
  nodes.settings.showModal();
}

function toggleOverride(name) {
  const inherit = element(`${name}-inherit`).checked;
  element(`${name}-override`).hidden = inherit;
  for (const field of ["api-base", "model", "api-key"]) {
    const input = element(`${name}-${field}`);
    input.disabled = inherit;
    input.required = !inherit && field !== "api-key";
  }
}

for (const name of configurableComponents) element(`${name}-inherit`).addEventListener("change", () => toggleOverride(name));
element("open-status").addEventListener("click", () => {
  statusRenderKey = undefined;
  nodes.status.showModal();
  renderPipeline();
});

element("open-settings").addEventListener("click", openSettings);
nodes.setup.addEventListener("click", openSettings);
nodes.settingsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (settingsBusy) return;
  nodes.saveSettings.disabled = settingsBusy = true;
  alertAt(nodes.settingsError, "");
  try {
    const components = {};
    for (const name of configurableComponents) {
      const inherit = element(`${name}-inherit`).checked;
      components[name] = inherit ? { inherit } : {
        inherit,
        api_base: element(`${name}-api-base`).value.trim(),
        model: element(`${name}-model`).value.trim(),
        api_key: element(`${name}-api-key`).value.trim(),
      };
    }
    const settings = await api("/api/settings", {
      api_base: nodes.apiBase.value.trim(),
      model: nodes.model.value.trim(),
      api_key: nodes.apiKey.value.trim(),
      components,
    });
    if (state) {
      state.settings = settings;
      if (settings.components) state.components = settings.components;
    }
    nodes.apiKey.value = "";
    for (const name of configurableComponents) element(`${name}-api-key`).value = "";
    nodes.settings.close();
    await refresh({ showError: true });
    nodes.message.focus();
  } catch (error) {
    alertAt(nodes.settingsError, error.message);
  } finally {
    nodes.saveSettings.disabled = settingsBusy = false;
  }
});

for (const button of document.querySelectorAll(".close-dialog")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}

function toggleJournal(open) {
  document.body.classList.toggle("journal-open", open);
  element("open-journal").setAttribute("aria-expanded", String(open));
  (open ? element("close-journal") : element("open-journal")).focus();
}

element("open-journal").addEventListener("click", () => {
  toggleJournal(!document.body.classList.contains("journal-open"));
});
element("close-journal").addEventListener("click", () => toggleJournal(false));
for (const button of filters) {
  button.addEventListener("click", () => {
    selectedFilter = button.dataset.filter;
    for (const filter of filters) filter.setAttribute("aria-pressed", String(filter === button));
    if (state) renderMemories();
  });
}

async function showSource(id) {
  const generation = ++sourceRequest;
  nodes.sourceContent.replaceChildren(make("p", "", "正在打开原文…"));
  if (!nodes.source.open) nodes.source.showModal();
  try {
    const episode = await api("/api/source?id=" + encodeURIComponent(id));
    if (generation !== sourceRequest) return;
    nodes.sourceContent.replaceChildren(
      make("p", "day", exactDate.format(new Date(episode.created_at))),
      messageNode(episode.user_text, true),
      messageNode(episode.reply, false),
    );
  } catch (error) {
    if (generation === sourceRequest) nodes.sourceContent.replaceChildren(make("p", "alert", error.message));
  }
}

nodes.consolidate.addEventListener("click", async () => {
  if (nodes.consolidate.disabled || !state) return;
  consolidationRequest = true;
  nodes.consolidate.disabled = true;
  alertAt(nodes.workerFeedback, "正在提交整理请求…");
  const pendingCount = state.worker.pending_count;
  try {
    await api("/api/consolidate", {});
    requestedPendingCount = pendingCount;
    alertAt(nodes.workerFeedback, "已提交整理请求，等待处理。");
    await refresh({ showError: true });
  } catch (error) {
    alertAt(nodes.workerFeedback, error.message);
  } finally {
    consolidationRequest = false;
    renderWorker();
  }
});

refresh({ showError: true });
window.setInterval(() => {
  if (!document.hidden && !pendingMessage && !settingsBusy) refresh();
}, 2500);
