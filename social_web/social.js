"use strict";

const root = document.getElementById("app");
const toast = document.getElementById("toast");
const icons = {
  home: '<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1Z"/>',
  chat: '<path d="M21 11a8.8 8.8 0 0 1-9 9 9.6 9.6 0 0 1-3.6-.7L3 21l1.7-5.3A9 9 0 1 1 21 11Z"/>',
  spark: '<path d="M12 2C12 8 16 12 22 12c-6 0-10 4-10 10 0-6-4-10-10-10 6 0 10-4 10-10Z"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="m10 2-1 3-3 .7-2.8 2.6 1.3 2.8-.1 2.7-1.2 2.8 2.8 2.6 3 .7 1 3h4l1-3 3-.7 2.8-2.6-1.3-2.8.1-2.7 1.2-2.8L18 5.7 15 5l-1-3Z"/>',
  send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="m22 2-11 11"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/><path d="M12 14v3"/>',
  people: '<circle cx="9" cy="7" r="4"/><path d="M2 21v-3a7 7 0 0 1 14 0v3M17 3a4 4 0 0 1 0 8M19 14a5 5 0 0 1 3 4v3"/>',
  arrow: '<path d="m9 18 6-6-6-6"/>',
  back: '<path d="m15 18-6-6 6-6"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  logout: '<path d="M10 17l-4 4H3V3h3l4 4m2 5h10m-5-5 5 5-5 5"/>',
  refresh: '<path d="M20 7v5h-5M20 12A8 8 0 1 0 18 18"/>',
  book: '<path d="M3 4c3-1 6-1 9 2 3-3 6-3 9-2v15c-3-1-6-1-9 2-3-3-6-3-9-2Z"/><path d="M12 6v15"/>'
};
const slotLabels = {
  "user.reality.context": "现实背景",
  "user.preference.life": "生活偏好",
  "user.history.significant": "重要经历",
  "user.goal": "目标及进展",
  "user.preference.interaction": "互动偏好",
  "user.preference.experience_focus": "关注主题",
  "user.preference.story": "故事偏好",
  "user.preference.relationship": "关系偏好",
  "user.preference.tension": "关系张力偏好",
  "user.psychology.pattern": "心理模式",
  "user.support.pattern": "有效支持方式",
  "user.self.view": "自我理解"
};
const visibilityLabels = {public: "公开", selected: "指定好友", private: "私密"};
const state = {
  account: null, page: "feed", feed: [], friends: {friends: [], incoming: [], outgoing: []},
  recommendations: [], discoverEnabled: false,
  conversations: [], clone: null, context: null, assistant: null, sharing: null,
  visits: [], cloneEnabled: false, selectedSlot: null, composing: "", sending: false, draft: "",
  authMode: "login", loading: false
};
let sessionGeneration = 0;
let navigationGeneration = 0;
let friendRefreshGeneration = 0;
let toastTimer;

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = String(content);
  return node;
}
function append(parent, ...children) {
  children.flat().filter(Boolean).forEach(child => {
    parent.append(typeof child === "string" ? document.createTextNode(child) : child);
  });
  return parent;
}
function icon(name) {
  const span = element("span", "icon");
  span.setAttribute("aria-hidden", "true");
  span.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + icons[name] + "</svg>";
  return span;
}
function button(label, action, className = "btn", iconName = null) {
  const node = element("button", className);
  node.type = "button";
  if (iconName) node.append(icon(iconName));
  node.append(document.createTextNode(label));
  if (action) node.addEventListener("click", action);
  return node;
}
function avatar(person, size = "") {
  const name = typeof person === "string" ? person : (person?.display_name || person?.username || "用户");
  const tone = Array.from(name).reduce((sum, c) => sum + c.codePointAt(0), 0) % 4;
  const node = element("span", "avatar tone-" + tone + (size ? " " + size : ""), Array.from(name)[0] || "·");
  node.setAttribute("aria-hidden", "true");
  return node;
}
function brand() {
  return append(element("div", "brand"), "livo", element("span", "brand-dot", "."));
}
function badge() { return element("span", "ai-badge", "AI 分身"); }
function timeLabel(date) {
  if (!date) return "";
  const parsed = new Date(date);
  if (Number.isNaN(parsed.getTime())) return "";
  const now = new Date();
  const format = parsed.toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit", hour12: false});
  if (parsed.toDateString() === now.toDateString()) return "今天 " + format;
  return parsed.toLocaleDateString("zh-CN", {month:"numeric", day:"numeric"}) + " " + format;
}
function showToast(message) {
  toast.textContent = message;
  toast.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("visible"), 3500);
}
class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}
async function api(path, payload) {
  const options = {credentials:"same-origin", headers: {"Accept":"application/json"}};
  if (payload !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(payload);
  }
  let response;
  try {
    response = await fetch("/api/" + path, options);
  } catch (error) {
    throw new ApiError("连接暂时不可用，请重试。", 0);
  }
  let data;
  try { data = await response.json(); } catch { data = {}; }
  if (!response.ok) throw new ApiError(data.error || "请求未完成，请重试。", response.status);
  return data;
}
function resetAccount(account) {
  sessionGeneration++;
  navigationGeneration++;
  document.querySelectorAll("dialog").forEach(dialog => dialog.remove());
  Object.assign(state, {
    account, page: "feed", feed: [], friends: {friends: [], incoming: [], outgoing: []},
    recommendations: [], discoverEnabled: false,
    conversations: [], clone: null, context: null, assistant: null, sharing: null,
    visits: [], cloneEnabled: false, selectedSlot: null, composing: "", sending: false, draft: "", loading: false
  });
}
function handleError(error) {
  if (error.status === 401 && state.account) {
    resetAccount(null);
    render();
  }
  showToast(error.message);
}
function asyncAction(action, clicked) {
  return async event => {
    const target = event?.currentTarget || clicked;
    if (target?.disabled) return;
    if (target) target.disabled = true;
    try { await action(); } catch (error) { handleError(error); }
    finally { if (target) target.disabled = false; }
  };
}
function heading(title, description, action) {
  return append(element("div", "topline"),
    append(element("div", "grow"), element("h1", null, title), description ? element("p", null, description) : null), action);
}
function empty(title, description, action, iconName = "spark") {
  return append(element("div", "empty"), icon(iconName), element("h3", null, title),
    element("p", null, description), action);
}
function formField(label, input) {
  const field = element("div", "field");
  const labelNode = element("label", null, label);
  labelNode.htmlFor = input.id;
  return append(field, labelNode, input);
}
function input(id, placeholder, type = "text") {
  const node = element("input", "input");
  node.id = id;
  node.type = type;
  node.placeholder = placeholder;
  node.required = true;
  return node;
}
function submit(label, className = "btn primary full") {
  const node = element("button", className, label);
  node.type = "submit";
  return node;
}
function renderAuth() {
  const signup = state.authMode === "register";
  const username = input("auth-username", "用户名");
  username.autocomplete = "username";
  const password = input("auth-password", "密码（至少 8 个字符）", "password");
  password.autocomplete = signup ? "new-password" : "current-password";
  const display = signup ? input("auth-name", "你的昵称") : null;
  const form = element("form", "stack");
  const submitButton = submit(signup ? "创建账号" : "登录");
  const errorNode = element("small", "error");
  append(form, formField("用户名", username), display ? formField("昵称", display) : null,
    formField("密码", password), errorNode, submitButton);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submitButton.disabled) return;
    submitButton.disabled = true;
    errorNode.textContent = "";
    try {
      const payload = {username:username.value.trim(), password:password.value};
      if (display) payload.display_name = display.value.trim();
      const result = await api(signup ? "register" : "login", payload);
      resetAccount(result.account);
      await navigate("feed");
    } catch (error) { errorNode.textContent = error.message; }
    finally { submitButton.disabled = false; }
  });
  const switchButton = button(signup ? "已有账号？登录" : "还没有账号？注册", () => {
    state.authMode = signup ? "login" : "register";
    render();
  }, "text-btn");
  const intro = append(element("section", "auth-intro"), brand(),
    append(element("div"), element("h1", null, "认识朋友的每一面"), element("p", null, "和你的助手聊天，在你授权的范围内，让好友了解你的近况。")));
  root.replaceChildren(append(element("main", "auth"), append(element("div", "auth-grid"),
    intro, append(element("section", "auth-form"), element("h2", null, signup ? "创建账号" : "欢迎回来"), form, switchButton))));
}
function navigation(mobile) {
  const nav = element("nav", mobile ? "mobile-nav" : "sidebar-nav");
  const items = [
    ["feed", "动态", "home"], ["conversations", "对话", "chat"],
    ["assistant", "我的助手", "spark"], ["settings", "设置", "settings"]
  ];
  for (const [page, label, iconName] of items) {
    if (mobile && page === "settings") continue;
    const selected = state.page === page || (page === "conversations" && state.page === "clone");
    const item = button(label, () => void navigate(page), "nav-btn" + (selected ? " active" : ""), iconName);
    if (selected) item.setAttribute("aria-current", "page");
    nav.append(item);
  }
  return nav;
}
function baseShell() {
  const sidebarAccount = append(button("", () => void navigate("settings"), "account-mini"),
    avatar(state.account), append(element("div", "grow"),
      element("strong", null, state.account.display_name), element("small", null, "@" + state.account.username)));
  const sidebar = append(element("aside", "sidebar"), brand(), navigation(false), sidebarAccount);
  const mobileHead = append(element("header", "mobile-header"), brand(),
    button("设置", () => void navigate("settings"), "icon-btn", "settings"));
  const content = element("section", "content");
  const right = element("aside", "right");
  const main = append(element("main", "main"), content, right);
  root.replaceChildren(append(element("div", "shell"), sidebar, mobileHead, main, navigation(true)));
  return {content, right};
}
function friendProfile(person, action) {
  return append(element("div", "side-person"), avatar(person, "tiny"),
    append(element("div", "grow"), element("strong", null, person.display_name),
      element("small", null, "@" + person.username)), action);
}
async function requestFriend(username) {
  const generation = sessionGeneration;
  const result = await api("friends/request", {username});
  if (generation !== sessionGeneration) return;
  state.recommendations = state.recommendations.filter(person => person.id !== result.account.id);
  showToast(result.status === "accepted" ? "已经是好友" : result.status === "incoming" ? "该用户正在等待你接受申请" : "好友申请已发送");
  await reloadFriends();
}
function renderRecommendations(container, onUpdated) {
  if (!state.recommendations.length) return;
  const section = append(element("section", "section"), element("h3", null, "推荐好友"));
  for (const person of state.recommendations) {
    const add = button("添加", asyncAction(async () => {
      await requestFriend(person.username);
      if (onUpdated) onUpdated();
    }), "btn small");
    section.append(friendProfile(person, add));
  }
  container.append(section);
}
function renderFriendsPanel(container) {
  append(container, append(element("div", "row spread"), element("h2", null, "好友"),
    button("管理", openFriendsDialog, "btn small", "people")));
  if (!state.friends.friends.length) {
    append(container, append(element("div", "section"), element("p", null, "添加好友后，你就可以看到他们授权分享的动态。")));
  } else {
    const list = element("div", "side-list");
    const friends = state.friends.friends.slice(0, 10);
    for (const person of friends) {
      const row = button("", () => void openClone(person.id), "side-person");
      append(row, avatar(person, "tiny"), append(element("div", "grow"),
        element("strong", null, person.display_name), element("small", null, "@" + person.username)), icon("arrow"));
      list.append(row);
    }
    container.append(list);
  }
  if (state.friends.incoming.length) container.append(append(element("p", "section"),
    button(state.friends.incoming.length + " 条好友请求", openFriendsDialog, "btn primary full")));
  renderRecommendations(container);
}
function openDialog(title, fill) {
  const dialog = element("dialog");
  const close = button("关闭", () => dialog.close(), "icon-btn", "close");
  append(dialog, append(element("header", "dialog-head"), element("h2", null, title), close));
  const body = element("div", "stack");
  dialog.append(body);
  fill(body, dialog);
  document.body.append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), {once:true});
  dialog.showModal();
  return dialog;
}
function openFriendsDialog() {
  openDialog("好友", (body, dialog) => {
    function updateBody(preserveDraft = false) {
      const previousUsername = body.querySelector("#friend-username");
      const previousDraft = preserveDraft ? previousUsername?.value : "";
      const restoreFocus = preserveDraft && previousUsername && document.activeElement === previousUsername;
      body.replaceChildren();
      const username = input("friend-username", "输入好友的用户名");
      username.value = previousDraft || "";
      username.setAttribute("aria-label", "好友用户名");
      const form = append(element("form", "friend-form"), username, submit("添加", "btn primary"));
      form.addEventListener("submit", async event => {
        event.preventDefault();
        const action = form.querySelector("button");
        if (action.disabled) return;
        action.disabled = true;
        try {
          await requestFriend(username.value.trim());
          updateBody();
        } catch (error) { handleError(error); } finally { action.disabled = false; }
      });
      append(body, form, element("small", null, "双方互为好友后，可以访问彼此授权的信息。"));
      renderRecommendations(body, updateBody);
      for (const [title, key] of [["收到的申请", "incoming"], ["发出的申请", "outgoing"], ["我的好友", "friends"]]) {
        const group = element("div", "section");
        append(group, element("h3", null, title));
        if (!state.friends[key].length) group.append(element("small", null, "暂无记录"));
        for (const person of state.friends[key]) {
          const actions = element("div", "row");
          if (key === "incoming") {
            for (const [label, accept] of [["接受", true], ["拒绝", false]]) {
              actions.append(button(label, asyncAction(async () => {
                await api("friends/respond", {requester_id:person.id, accept}); await reloadFriends(); updateBody();
              }), "btn small" + (accept ? " primary" : "")));
            }
          } else {
            actions.append(button(key === "outgoing" ? "撤回" : "移除", asyncAction(async () => {
              await api("friends/remove", {other_id:person.id}); await reloadFriends(); updateBody();
            }), "btn small danger"));
          }
          group.append(friendProfile(person, actions));
        }
        body.append(group);
      }
      if (restoreFocus) username.focus();
    }
    updateBody();
    // Opening the dialogue also refreshes pending requests and recommendations.
    const generation = sessionGeneration;
    reloadFriends().then(() => {
      if (generation === sessionGeneration && dialog.open) updateBody(true);
    }).catch(handleError);
  });
}
async function reloadFriends() {
  const generation = sessionGeneration;
  const refresh = ++friendRefreshGeneration;
  const result = await Promise.all([api("friends"), api("feed"), api("recommendations")]);
  if (generation !== sessionGeneration || refresh !== friendRefreshGeneration) return;
  state.friends = result[0];
  state.feed = result[1].updates;
  state.recommendations = result[2].recommendations;
  if (state.page === "conversations") {
    const conversations = await api("conversations");
    if (generation !== sessionGeneration || refresh !== friendRefreshGeneration) return;
    state.conversations = conversations.conversations;
  }
  render();
}
function renderFeed(content, right) {
  const manage = button("好友", openFriendsDialog, "btn", "people");
  append(content, heading("动态", "来自好友的助手", manage));
  if (state.loading) content.append(element("p", "muted", "正在加载动态…"));
  else if (!state.feed.length) content.append(empty("还没有好友动态", "添加好友，或等待好友的助手整理并共享新的自我记忆。",
    button("添加好友", openFriendsDialog, "btn primary"), "home"));
  else {
    const feed = element("div", "feed");
    for (const update of state.feed) {
      const card = element("article", "card feed-card");
      const owner = append(element("div", "grow"), element("strong", null, update.author.display_name),
        element("small", null, " · " + timeLabel(update.created_at)));
      append(card,
        append(element("div", "row author"), avatar(update.author), owner, element("span", "meta", "助手整理 · 已授权分享")),
        element("span", "category", slotLabels[update.slot] || update.key),
        element("p", "feed-text", update.text),
        button("和TA的分身聊聊", () => void openClone(update.author.id, update), "btn ghost", "chat")
      );
      feed.append(card);
    }
    content.append(feed);
  }
  renderFriendsPanel(right);
}
function renderConversations(content, right) {
  append(content, heading("对话", "你的分身聊天", button("好友", openFriendsDialog, "btn", "people")));
  if (state.loading) content.append(element("p", "muted", "正在加载对话…"));
  else if (!state.conversations.length) content.append(empty("还没有分身对话", "从好友动态或好友列表打开已授权的 AI 分身。",
    button("浏览动态", () => void navigate("feed"), "btn primary"), "chat"));
  else {
    const list = element("div", "card stack");
    for (const person of state.conversations) {
      const row = button("", () => void openClone(person.id), "side-person");
      append(row, avatar(person), append(element("div", "grow"),
        append(element("div", "row"), element("strong", null, person.display_name), badge()),
        element("small", null, "最近访问 " + timeLabel(person.last_visit_at))), icon("arrow"));
      list.append(row);
    }
    content.append(list);
  }
  renderFriendsPanel(right);
}
function messageRow(text, mine, person, timestamp) {
  const group = element("div", "message" + (mine ? " mine" : ""));
  if (!mine) group.append(avatar(person, "tiny"));
  append(group, append(element("div", "message-body"), element("div", "bubble", text), timestamp ? element("time", null, timeLabel(timestamp)) : null));
  return group;
}
function renderChat(content, right, cloneMode) {
  const chat = element("div", "chat-layout");
  const model = cloneMode ? state.clone : state.assistant;
  const person = cloneMode ? state.clone?.owner : "AI助手";
  const name = cloneMode ? (person?.display_name || "分身") : "我的助手";
  const back = cloneMode ? button("", () => void navigate("conversations"), "icon-btn", "back") : null;
  if (back) back.setAttribute("aria-label", "返回对话列表");
  const header = append(element("div", "chat-head"),
    back,
    avatar(person || name), append(element("div", "grow"), append(element("div", "row"), element("h1", null, name), cloneMode ? badge() : null),
      element("small", null, cloneMode ? "本人授权的数字分身" : "你的私人 AI 助手")));
  if (cloneMode && state.clone) header.append(button("资料", showCloneProfileDialog, "btn small mobile-only", "book"));
  chat.append(header);
  if (!cloneMode && model) {
    const status = renderWorker(model);
    status.classList.add("mobile-only", "mobile-worker");
    chat.append(status);
  }
  if (cloneMode && state.context) chat.append(append(element("div", "context-strip"), icon("book"), state.context.text));
  const log = element("div", "chat-log");
  const turns = model?.turns || [];
  if (state.loading && !model) log.append(element("p", "muted", "加载对话中…"));
  else if (!turns.length && !state.sending) log.append(empty(
    cloneMode ? "开始聊聊" : "今天想聊些什么？",
    cloneMode ? "你可以了解好友授权的生活近况和兴趣。" : "你的助手会从你们的对话中持续认识你，记忆默认私密。", null, "chat"));
  for (const turn of turns) {
    append(log, messageRow(turn.user_text, true, state.account, turn.created_at),
      messageRow(turn.reply, false, person, turn.created_at));
  }
  if (state.sending) append(log, messageRow(state.composing, true, state.account), messageRow("正在回复…", false, person));
  chat.append(log);
  const composer = element("form", "composer");
  const textarea = element("textarea");
  textarea.rows = 1;
  textarea.value = state.draft;
  textarea.placeholder = model?.model_configured === false ? "聊天模型尚未配置" : "输入消息";
  textarea.maxLength = 4000;
  textarea.required = true;
  textarea.setAttribute("aria-label","输入消息");
  const send = submit("", "btn primary send");
  send.setAttribute("aria-label", "发送");
  send.append(icon("send"));
  send.disabled = state.sending || !model?.model_configured;
  textarea.disabled = state.sending || !model?.model_configured;
  textarea.addEventListener("input", () => { state.draft = textarea.value; });
  append(composer, textarea, send);
  composer.addEventListener("submit", event => {
    event.preventDefault();
    if (textarea.value.trim()) void sendMessage(textarea.value.trim(), cloneMode);
  });
  textarea.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      composer.requestSubmit();
    }
  });
  chat.append(composer);
  content.append(chat);
  requestAnimationFrame(() => { log.scrollTop = log.scrollHeight; });
  if (cloneMode) renderCloneProfile(right);
  else renderAssistantInfo(right, model);
}
function renderCloneProfile(container) {
  if (!state.clone) return;
  const {owner, profile} = state.clone;
  append(container, element("h2", null, owner.display_name + "的分身"),
    append(element("div", "section profile-summary"), avatar(owner, "hero"), element("h2", null, owner.display_name), badge()));
  const section = element("div", "section");
  append(section, element("h3", null, "已授权的自我记忆"));
  if (!profile.length) section.append(element("p", null, "暂时没有获得授权的自我记忆。"));
  else for (const entry of profile) {
    append(section, append(element("div", "memory-detail"), element("strong", null, slotLabels[entry.slot] || entry.key), element("p", null, entry.text)));
  }
  append(container, section, append(element("div", "row section"), icon("lock"), element("small", null, "仅使用好友当前授权的信息。")));
  const notes = state.clone.interaction_memories || [];
  if (notes.length) {
    const privateNotes = element("div", "section");
    append(privateNotes, element("h3", null, "我的交互记忆"),
      element("p", null, "这些记忆仅供你自己查看。"));
    for (const note of notes) {
      append(privateNotes, append(element("div", "memory-detail"),
        element("strong", null, note.slot.startsWith("relationship.") ? "关系记忆" : "他人记忆"),
        element("p", null, note.text)));
    }
    container.append(privateNotes);
  }
}
function showCloneProfileDialog() {
  openDialog("分身资料", body => renderCloneProfile(body));
}
function workerText(worker) {
  if (!worker) return "正在加载";
  if (worker.status === "working" || worker.requested) return "正在整理记忆";
  if (worker.status === "error") return "整理失败";
  return worker.pending_count ? worker.pending_count + " 轮待整理" : "记忆已更新";
}
function requestConsolidationButton(model) {
  const action = button("整理记忆", asyncAction(async () => {
    await api("assistant/consolidate", {});
    if (state.assistant) state.assistant.worker.requested = true;
    showToast("记忆整理请求已提交");
    render();
  }), "btn small", "refresh");
  action.disabled = !model?.model_configured || model?.worker?.status === "working" || model?.worker?.requested;
  return action;
}
function renderWorker(model) {
  const status = append(element("div", "row wrap"), element("span", "status", workerText(model?.worker)), requestConsolidationButton(model));
  if (model?.worker?.error) status.append(element("small", "error", model.worker.error));
  return status;
}
function renderAssistantInfo(container, model) {
  append(container, element("h2", null, "我的助手"),
    append(element("div", "section profile-summary"), avatar("AI", "hero"), element("h3", null, "AI 助手"), element("small", null, "你的对话与自我记忆均由你掌控")));
  append(container, append(element("div", "section stack"), element("h3", null, "记忆状态"),
    renderWorker(model),
    element("small", null, model?.embedding ? ("索引 " + model.embedding.indexed_count + " / " + model.embedding.total_count + " 轮对话") : ""),
    button("查看记忆与隐私", () => void navigate("settings"), "btn", "lock")));
}
function renderSettings(content, right) {
  append(content, heading("设置", "管理你的数字分身与分享权限"));
  const profile = append(element("div", "card row"), avatar(state.account, "large"),
    append(element("div", "grow"), element("h2", null, state.account.display_name + "的分身"), element("small", null, "允许好友与我的分身聊天")));
  const inputNode = element("input", "switch-input");
  inputNode.type = "checkbox";
  inputNode.checked = state.cloneEnabled;
  inputNode.disabled = state.loading;
  inputNode.setAttribute("aria-label", "允许好友与我的分身聊天");
  inputNode.addEventListener("change", async () => {
    const value = inputNode.checked;
    const generation = sessionGeneration;
    inputNode.disabled = true;
    try {
      const result = await api("clone-settings", {enabled:value});
      if (generation !== sessionGeneration) return;
      state.cloneEnabled = result.enabled;
      showToast(value ? "已开启分身访问" : "已关闭分身访问");
    } catch (error) { inputNode.checked = state.cloneEnabled; handleError(error); }
    finally { inputNode.disabled = false; }
  });
  const switchLabel = append(element("label", "switch-group"), inputNode, element("span", "switch"));
  profile.append(switchLabel);
  content.append(profile);
  const discover = append(element("div", "card row section"),
    append(element("div", "grow"), element("h3", null, "允许好友推荐"),
      element("small", null, "开启后，其他用户可能在好友推荐中看到你的昵称与用户名。")));
  const discoverInput = element("input", "switch-input");
  discoverInput.type = "checkbox";
  discoverInput.checked = state.discoverEnabled;
  discoverInput.disabled = state.loading;
  discoverInput.setAttribute("aria-label", "允许好友推荐");
  discoverInput.addEventListener("change", async () => {
    const value = discoverInput.checked;
    const generation = sessionGeneration;
    discoverInput.disabled = true;
    try {
      const result = await api("discover-settings", {enabled:value});
      if (generation !== sessionGeneration) return;
      state.discoverEnabled = result.enabled;
      showToast(result.enabled ? "已开启好友推荐" : "已关闭好友推荐");
    } catch (error) { discoverInput.checked = state.discoverEnabled; handleError(error); }
    finally { discoverInput.disabled = false; }
  });
  discover.append(append(element("label", "switch-group"), discoverInput, element("span", "switch")));
  content.append(discover);
  const memories = append(element("section", "card section"), element("h2", null, "授权的自我记忆"),
    element("small", null, "助手从对话中持续认识你。你可以选择自我记忆类别的可见范围。"));
  const rules = state.sharing?.rules || {};
  const entries = state.sharing?.memories || [];
  if (!state.sharing && state.loading) memories.append(element("p", "muted", "正在读取记忆…"));
  for (const [slot, rule] of Object.entries(rules)) {
    const row = button("", () => selectSlot(slot), "memory-row");
    const list = entries.filter(item => item.slot === slot);
    append(row, append(element("div", "grow"),
      element("div", "memory-title", slotLabels[slot] || slot),
      element("div", "memory-sub", list.length ? list.map(item => item.text).join(" · ") : "暂无记忆")),
      element("span", "pill", visibilityLabels[rule.visibility] || "私密"), icon("arrow"));
    memories.append(row);
  }
  content.append(memories);
  const visits = append(element("section", "card section"), element("h2", null, "分身访问记录"));
  if (!state.visits.length) visits.append(element("small", null, "暂无访问记录。"));
  for (const visit of state.visits) {
    append(visits, append(element("div", "memory-row"),
      avatar(visit, "tiny"), append(element("div", "grow"),
        element("strong", null, visit.display_name),
        element("div", "memory-sub", (visit.direction === "incoming" ? "访问了我的分身" : "我访问了TA的分身") + " · " + (visit.count || 1) + " 次")),
      element("small", null, timeLabel(visit.last_visit_at))));
  }
  append(content, visits, append(element("div", "section row wrap"), button("好友管理", openFriendsDialog, "btn", "people"),
    button("退出登录", asyncAction(async () => {
      await api("logout", {}); resetAccount(null); render();
    }), "btn danger", "logout")));
  if (state.selectedSlot && rules[state.selectedSlot]) renderRuleEditor(right, state.selectedSlot);
  else append(right, element("h2", null, "我的分身与隐私"), append(element("div", "section stack"), icon("lock"),
      element("p", null, "默认私密。未来同类别的自我记忆会遵循这里设置的共享规则。"),
      element("p", null, "只有获得授权的自我记忆可以形成好友动态，或者提供给你的数字分身。")));
}
function selectSlot(slot) {
  state.selectedSlot = slot;
  render();
  if (window.matchMedia("(max-width: 800px)").matches) {
    openDialog(slotLabels[slot] || slot, (body, dialog) => renderRuleEditor(body, slot, () => dialog.close()));
  }
}
function renderRuleEditor(container, slot, onSaved) {
  const rule = state.sharing?.rules?.[slot];
  if (!rule) return;
  append(container, element("h3", null, (slotLabels[slot] || slot) + " · 可见范围"));
  const editor = element("form", "editor section");
  const choices = [["public", "公开给好友"], ["selected", "指定好友"], ["private", "私密"]];
  let selected = rule.visibility;
  const selectedFriends = new Set(rule.allowed_account_ids);
  const selection = element("div", "stack");
  function renderAllowed() {
    selection.hidden = selected !== "selected";
    selection.replaceChildren();
    if (selected !== "selected") return;
    if (!state.friends.friends.length) selection.append(element("small", null, "请先添加好友。"));
    for (const person of state.friends.friends) {
      const check = element("input");
      check.type = "checkbox";
      check.checked = selectedFriends.has(person.id);
      check.addEventListener("change", () => {
        if (check.checked) selectedFriends.add(person.id);
        else selectedFriends.delete(person.id);
      });
      append(selection, append(element("label", "choice"), check, avatar(person, "tiny"), element("span", null, person.display_name)));
    }
  }
  for (const [value, label] of choices) {
    const radio = element("input");
    radio.type = "radio";
    radio.name = "visibility";
    radio.value = value;
    radio.checked = selected === value;
    radio.addEventListener("change", () => { if (radio.checked) { selected = value; renderAllowed(); } });
    editor.append(append(element("label", "choice"), radio, element("span", null, label)));
  }
  renderAllowed();
  const error = element("small", "error");
  const save = submit("保存");
  append(editor, selection, element("small", null, "此设置同时作用于该类别未来产生的自我记忆。"), error, save);
  editor.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    error.textContent = "";
    const generation = sessionGeneration;
    try {
      const allowed = selected === "selected" ? state.friends.friends.filter(friend => selectedFriends.has(friend.id)).map(friend => friend.id) : [];
      if (selected === "selected" && !allowed.length) throw new Error("请至少选择一个好友。");
      const result = await api("sharing", {slot, visibility:selected, allowed_account_ids:allowed});
      if (generation !== sessionGeneration) return;
      state.sharing.rules[slot] = result;
      showToast("可见范围已更新");
      if (onSaved) onSaved();
      render();
    } catch (failure) {
      error.textContent = failure.message;
      if (failure.status === 401) handleError(failure);
    } finally { save.disabled = false; }
  });
  container.append(editor);
  append(container, append(element("div", "section stack"), element("h3", null, "该类别的自我记忆")));
  const list = state.sharing.memories.filter(item => item.slot === slot);
  if (!list.length) container.append(element("small", null, "暂无记忆，继续和我的助手聊天就能建立更多了解。"));
  for (const item of list) {
    const detail = append(element("div", "memory-detail"), element("strong", null, item.key), element("p", null, item.text));
    if (item.version) detail.append(element("small", null, "版本 " + item.version));
    if (item.attribution) detail.append(element("small", null, " · " + ({explicit:"明确陈述", observed:"观察所得", inferred:"推测所得"}[item.attribution] || item.attribution)));
    container.append(detail);
  }
}
function render() {
  if (!state.account) { renderAuth(); return; }
  const {content, right} = baseShell();
  if (state.page === "assistant") renderChat(content, right, false);
  else if (state.page === "clone") renderChat(content, right, true);
  else if (state.page === "conversations") renderConversations(content, right);
  else if (state.page === "settings") renderSettings(content, right);
  else renderFeed(content, right);
}

async function navigate(page) {
  const generation = ++navigationGeneration;
  const session = sessionGeneration;
  state.page = page;
  state.loading = true;
  state.sending = false;
  state.composing = "";
  state.draft = "";
  render();
  try {
    let data;
    if (page === "feed") {
      data = await Promise.all([api("feed"), api("friends"), api("recommendations")]);
      if (generation !== navigationGeneration || session !== sessionGeneration) return;
      Object.assign(state, {feed:data[0].updates, friends:data[1], recommendations:data[2].recommendations});
    } else if (page === "conversations") {
      data = await Promise.all([api("conversations"), api("friends"), api("recommendations")]);
      if (generation !== navigationGeneration || session !== sessionGeneration) return;
      Object.assign(state, {conversations:data[0].conversations, friends:data[1], recommendations:data[2].recommendations});
    } else if (page === "assistant") {
      data = await api("assistant");
      if (generation !== navigationGeneration || session !== sessionGeneration) return;
      state.assistant = data;
    } else if (page === "settings") {
      data = await Promise.all([api("sharing"), api("clone-settings"), api("visits"), api("friends"), api("discover-settings"), api("recommendations")]);
      if (generation !== navigationGeneration || session !== sessionGeneration) return;
      Object.assign(state, {sharing:data[0], cloneEnabled:data[1].enabled, visits:data[2].visits, friends:data[3],
        discoverEnabled:data[4].enabled, recommendations:data[5].recommendations});
    }
  } catch (error) {
    if (generation === navigationGeneration && session === sessionGeneration) handleError(error);
  } finally {
    if (generation === navigationGeneration && session === sessionGeneration) { state.loading = false; render(); }
  }
}
async function openClone(ownerId, context = null) {
  const generation = sessionGeneration;
  const navigation = ++navigationGeneration;
  try {
    const result = await api("clone?owner_id=" + encodeURIComponent(ownerId));
    if (generation !== sessionGeneration || navigation !== navigationGeneration) return;
    const matchingContext = context && result.profile.some(entry =>
      context.id === ownerId + ":" + entry.id + ":" + entry.version);
    Object.assign(state, {
      page:"clone", clone:result, context:matchingContext ? context : null,
      sending:false, composing:"", draft:"", loading:false
    });
    render();
  } catch (error) {
    if (generation === sessionGeneration && navigation === navigationGeneration) handleError(error);
  }
}
async function sendMessage(message, cloneMode) {
  if (state.sending) return;
  const session = sessionGeneration;
  const navigation = navigationGeneration;
  const ownerId = state.clone?.owner?.id;
  state.sending = true;
  state.composing = message;
  state.draft = "";
  render();
  try {
    const payload = cloneMode ? {owner_id:ownerId, message} : {message};
    const result = await api(cloneMode ? "clone/chat" : "assistant/chat", payload);
    if (session !== sessionGeneration || navigation !== navigationGeneration) return;
    const model = cloneMode ? state.clone : state.assistant;
    model.turns.push({id:result.episode_id, user_text:message, reply:result.text, created_at:new Date().toISOString()});
    if (result.memory_selection_failed || result.vector_search_failed) {
      showToast("回复成功，部分记忆检索暂时不可用。");
    }
  } catch (error) {
    if (session === sessionGeneration && navigation === navigationGeneration) {
      state.draft = message;
      handleError(error);
      if (cloneMode && (error.status === 403 || error.status === 409)) void navigate("conversations");
    }
  } finally {
    if (session === sessionGeneration && navigation === navigationGeneration) {
      state.sending = false;
      state.composing = "";
      render();
    }
  }
}
async function pollAssistant() {
  if (state.page !== "assistant" || !state.account || state.sending || state.loading) return;
  const generation = navigationGeneration;
  const session = sessionGeneration;
  try {
    const data = await api("assistant");
    if (generation !== navigationGeneration || session !== sessionGeneration || state.sending) return;
    const currentInput = document.querySelector(".composer textarea");
    if (JSON.stringify(data) !== JSON.stringify(state.assistant)) {
      const focused = currentInput && document.activeElement === currentInput;
      const selectionStart = currentInput?.selectionStart;
      const selectionEnd = currentInput?.selectionEnd;
      state.assistant = data;
      render();
      if (focused) {
        const nextInput = document.querySelector(".composer textarea");
        nextInput?.focus();
        nextInput?.setSelectionRange(selectionStart, selectionEnd);
      }
    }
  } catch (error) {
    if (error.status === 401) handleError(error);
  }
}
async function initialize() {
  root.replaceChildren(append(element("main", "auth"), brand(), element("p", "muted", "正在连接…")));
  try {
    const result = await api("session");
    resetAccount(result.account);
    if (result.account) await navigate("feed");
    else render();
  } catch (error) { renderAuth(); handleError(error); }
}
setInterval(pollAssistant, 3000);
initialize();
