"use strict";

const byId = (id) => document.getElementById(id);
const requestText = byId("desk-request");
const openingQuestion = byId("opening-question");
const previewButton = byId("desk-preview");
const promptText = byId("desk-prompt");
const resultText = byId("desk-result");
const reviewPanel = byId("review");

function takeSessionToken() {
  const key = "gemini-local-desk.token";
  const fragment = location.hash.slice(1);
  if (fragment) {
    history.replaceState(null, "", location.pathname + location.search);
    try { sessionStorage.setItem(key, fragment); } catch { /* Private browsing may restrict storage. */ }
    return fragment;
  }
  try { return sessionStorage.getItem(key); } catch { return null; }
}

const token = takeSessionToken();
let phase = "connecting";
let previewId = null;
let feedbackTimer;
let reviewSource = null;
let bridge = null;
let mode = "ask";
let ready = false;
let policyBusy = false;
let bridgeBusy = false;
let refreshBusy = false;
let revision = 0;
const normalTitle = document.title;
let lastNotification = null;


function setPhase(next) {
  phase = next;
  const reviewing = ["review", "executing", "cancelling"].includes(phase);
  const busy = ["connecting", "previewing", "executing", "cancelling"].includes(phase);
  requestText.disabled = phase !== "editing" || !!bridge || policyBusy;
  previewButton.disabled = requestText.disabled || !requestText.value.trim();
  byId("prepare-intro").disabled = requestText.disabled || !!requestText.value || bridgeBusy;
  previewButton.firstChild.textContent = phase === "previewing" ? "正在处理…" : (mode === "ask" ? "预览请求 " : "处理请求 ");
  byId("shortcut").textContent = (/Mac/.test(navigator.platform) ? "⌘" : "Ctrl") + " + Enter " + (mode === "ask" ? "预览" : "处理");
  byId("editor").hidden = reviewing;
  byId("editor").setAttribute("aria-busy", String(phase === "previewing"));
  reviewPanel.hidden = !reviewing;
  reviewPanel.setAttribute("aria-busy", String(reviewing && busy));
  byId("execute").disabled = phase !== "review";
  byId("execute").textContent = phase === "executing" ? "正在执行…" : "确认执行";
  byId("cancel").disabled = phase !== "review";
  byId("cancel").textContent = phase === "cancelling" ? "正在取消…" : (reviewSource === "bridge" ? "拒绝" : "取消");
  byId("copy-prompt").disabled = !promptText.textContent;
  byId("policy-options").disabled = !ready || policyBusy;
  byId("mac-start").disabled = !ready || bridgeBusy || policyBusy || reviewing || busy;
  openingQuestion.disabled = !ready || bridgeBusy || !!bridge;
  byId("question-example").disabled = openingQuestion.disabled;
  byId("question-help").textContent = mode === "ask"
    ? "当前为每次批准。Gemini 需要项目概况时，你可以在工作台审核读取请求。"
    : "当前模式允许读取。连接时会发送项目顶层目录清单，以及可读取的 README 摘录或项目清单简介。";
  byId("bridge-stop").disabled = !ready || bridgeBusy;
}

function connection(state, label) {
  byId("connection").dataset.state = state;
  byId("connection-label").textContent = label;
}

function notice(message = "", retry = false) {
  byId("notice-text").textContent = message;
  byId("retry").hidden = !retry;
  byId("notice").hidden = !message;
  if (message) byId("notice").scrollIntoView({block: "nearest"});
}

function feedback(message) {
  clearTimeout(feedbackTimer);
  byId("feedback").textContent = message;
  byId("feedback").hidden = false;
  feedbackTimer = setTimeout(() => { byId("feedback").hidden = true; }, 2600);
}

async function api(action, body) {
  let response;
  try {
    response = await fetch("/api/" + action, {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Desk-Token": token},
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("无法连接本地工作台，请检查启动它的终端是否还在运行。");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const error = new Error(data?.error || "本地服务返回了异常响应（HTTP " + response.status + "）。");
    error.status = response.status;
    throw error;
  }
  return data;
}

function reportError(error, prefix = "") {
  if ([401, 403].includes(error.status)) {
    ready = false;
    previewId = null;
    promptText.textContent = "";
    resultText.textContent = "";
    byId("intro-text").textContent = "";
    byId("result-panel").hidden = true;
    byId("prompt-details").hidden = true;
    setPhase("disconnected");
    connection("error", "会话已失效");
    notice("请从启动终端重新打开完整的工作台链接。");
    return;
  }
  notice(prefix + error.message);
}

async function connect() {
  notice();
  setPhase("connecting");
  connection("waiting", "正在连接");
  if (!token) {
    setPhase("disconnected");
    connection("error", "未连接");
    byId("workspace").textContent = "等待会话";
    notice("请打开启动终端中带会话令牌的完整工作台链接。");
    return;
  }
  try {
    const session = await api("session", {});
    const parts = session.workspace.split(/[\\/]/).filter(Boolean);
    byId("workspace").textContent = parts[parts.length - 1] || session.workspace;
    byId("workspace-path").textContent = session.workspace;
    byId("path-details").hidden = false;
    promptText.textContent = session.prompt;
    byId("prompt-details").hidden = false;
    byId("version").textContent = "Gemini Local Desk · " + session.version;
    const taskList = byId("task-list");
    taskList.replaceChildren();
    for (const taskName of session.tasks) {
      const entry = document.createElement("code");
      entry.textContent = taskName;
      taskList.append(entry);
    }
    if (!session.tasks.length) taskList.textContent = "未配置";
    connection("ok", "本地已连接");
    ready = true;
    setPhase("editing");
    applyOverview(session);
    refreshOverview();
  } catch (error) {
    ready = false;
    setPhase("disconnected");
    byId("workspace").textContent = "等待会话";
    connection("error", "未连接");
    if ([401, 403].includes(error.status)) reportError(error);
    else notice(error.message, true);
  }
}

// Keep control characters visible in an approval, including directional overrides.
function reviewText(text) {
  return text.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/gu,
    char => "⟨U+" + char.codePointAt(0).toString(16).padStart(4, "0").toUpperCase() + "⟩");
}

function showDetail(tool, detail) {
  const output = byId("review-detail");
  output.hidden = !detail;
  if ((tool !== "write" && tool !== "edit") || detail.length > 80000 || detail.split("\n", 1201).length > 1200) {
    output.textContent = detail;
    return;
  }
  const lines = document.createDocumentFragment();
  for (const text of detail.split("\n")) {
    const line = document.createElement("span");
    line.textContent = text;
    if (text.startsWith("+")) line.className = "addition";
    if (text.startsWith("-")) line.className = "deletion";
    lines.append(line);
  }
  output.replaceChildren(lines);
}

async function preview() {
  if (phase !== "editing" || bridge || !requestText.value.trim()) return;
  notice();
  setPhase("previewing");
  try {
    const draft = await api("preview", {text: requestText.value});
    if ("result" in draft) {
      showResult(draft);
      requestText.value = "";
      setPhase("editing");
    } else {
      showPreview(draft, "manual");
    }
  } catch (error) {
    setPhase("editing");
    reportError(error);
  }
}

async function confirmPreview() {
  if (phase !== "review") return;
  const id = previewId;
  previewId = null;
  notice();
  setPhase("executing");
  try {
    const response = await api("execute", {id});
    if (reviewSource === "manual") {
      showResult(response);
      requestText.value = "";
    } else {
      feedback("已批准，结果将自动发回原聊天");
    }
    reviewSource = null;
    setPhase("editing");
    refreshOverview();
  } catch (error) {
    setPhase("editing");
    const unknownOutcome = !error.status || error.status >= 500;
    reportError(error, unknownOutcome ? "执行状态未知，请先检查工作区，再决定是否重新预览。" : "");
  }
}

async function cancelPreview() {
  if (phase !== "review") return;
  const id = previewId;
  previewId = null;
  notice();
  setPhase("cancelling");
  try {
    await api("cancel", {id});
    setPhase("editing");
    if (reviewSource === "manual") requestText.focus();
    feedback(reviewSource === "bridge" ? "已拒绝，将告知原聊天" : "已取消，可编辑请求");
    reviewSource = null;
    refreshOverview();
  } catch (error) {
    setPhase("editing");
    reportError(error, "已关闭本页预览。");
  }
}

async function copyText(text) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    feedback("已复制，可粘贴到 Gemini");
  } catch {
    const field = byId("copy-text");
    field.value = text;
    byId("copy-dialog").showModal();
    field.focus();
    field.select();
  }
}

requestText.addEventListener("input", () => setPhase(phase));
byId("prepare-intro").addEventListener("click", () => {
  if (requestText.disabled || requestText.value || !openingQuestion.reportValidity()) return;
  requestText.value = JSON.stringify({tool:"context", args:{}});
  preview();
});
requestText.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && !event.isComposing) {
    event.preventDefault();
    preview();
  }
});
previewButton.addEventListener("click", preview);
byId("execute").addEventListener("click", confirmPreview);
byId("cancel").addEventListener("click", cancelPreview);
byId("retry").addEventListener("click", connect);
byId("copy-prompt").addEventListener("click", () => copyText(promptText.textContent));
byId("copy-result").addEventListener("click", () => copyText(resultText.textContent));
byId("copy-intro").addEventListener("click", () => copyText(byId("intro-text").textContent));
byId("copy-dialog").addEventListener("close", () => { byId("copy-text").value = ""; });
function showResult(response) {
  resultText.textContent = JSON.stringify(response, null, 2);
  const info = response.result;
  byId("plain-intro").hidden = info?.tool !== "context";
  byId("intro-text").textContent = info?.tool === "context" ? formatProjectQuestion(info) : "";
  byId("result-panel").hidden = false;
  byId("result-heading").focus();
}

function formatProjectQuestion(info) {
  const parts = ["这是我选定的项目。下面是本机工作台读取的资料，请据此回答并注明依据的文件。如果资料不足，请指出还需查看哪个文件。"];
  const paths = info.entries.map(e => e.name + (e.type === "dir" ? "/" : ""));
  parts.push("根目录" + (info.entries_truncated ? "（部分条目）" : "") + "\n" + (paths.join("、") || "未列出条目"));
  if (info.readme) {
    const {path, text, truncated} = info.readme;
    parts.push(path + (truncated ? "（节选）" : "") + "\n" + text);
  } else if (info.manifest) {
    const {path, name, description} = info.manifest;
    parts.push([path, name, description].filter(Boolean).join("\n"));
  }
  parts.push(...info.warnings, openingQuestion.value.trim() || byId("question-example").textContent.trim());
  return parts.join("\n\n");
}

function showPreview(draft, source) {
  previewId = draft.id;
  reviewSource = source;
  byId("review-heading").textContent = source === "manual" ? "确认手动请求" : "确认聊天请求";
  byId("tool-label").textContent = draft.tool;
  byId("review-title").textContent = reviewText(draft.title);
  showDetail(draft.tool, reviewText(draft.detail || ""));
  if (source === "bridge" && document.hidden && byId("notify-pending").checked
      && "Notification" in window && Notification.permission === "granted") {
    try {
      lastNotification?.close();
      // Keep filenames and workspace data out of the system notification center.
      lastNotification = new Notification("Gemini Local Desk", {body:"一条本机操作正在等待批准。", tag:"localdesk-review"});
      lastNotification.onclick = () => { window.focus(); byId("review-heading").focus(); };
    } catch { /* The approval is also visible in the Desk tab. */ }
  }
  byId("result-panel").hidden = true;
  resultText.textContent = "";
  byId("intro-text").textContent = "";
  setPhase("review");
  byId("review-heading").focus();
}

function applyOverview(data) {
  const prior = bridge?.id;
  bridge = data.bridge;
  if (!policyBusy && data.mode) {
    mode = data.mode;
    for (const input of document.querySelectorAll("input[name=policy]")) input.checked = input.value === mode;
  }
  byId("mac-setup").hidden = !data.mac_available;
  byId("bridge-setup").hidden = !!bridge;
  byId("bridge-live").hidden = !bridge;
  byId("bridge-error").textContent = data.bridge_error || "";
  byId("bridge-error").hidden = !data.bridge_error;
  const status = bridge?.status;
  const pending = status?.state === "pending" && status.preview;
  if (bridge) {
    const name = bridge.kind === "mac" ? "Gemini Mac App" : "Gemini 网页";
    byId("bridge-state").textContent = name + " · " + (pending ? "待批准" : "已连接");
    const waiting = reviewSource === "manual" && phase === "review"
      ? "请先处理当前的手动预览，随后可审批聊天请求。" : "原聊天正在等待你批准下方请求。";
    byId("bridge-help").textContent = pending ? waiting
      : (status?.running ? "本机正在执行请求。" : "继续在已连接的聊天中提问。工具结果会自动发回。");
  } else {
    byId("bridge-state").textContent = bridgeBusy ? "连接处理中…" : "尚未连接";
  }
  const last = status?.last;
  byId("bridge-last").hidden = !last;
  if (last) {
    const outcomes = {executed:"已执行",cancelled:"已拒绝",error:"未成功",expired:"已过期"};
    const toolNames = {context:"获取项目概况", list:"列出目录", find:"查找文件", grep:"搜索正文",
      read:"读取文件", mkdir:"创建目录", edit:"局部编辑", write:"写入文件", run:"运行命名任务"};
    byId("bridge-last").textContent = "最近操作 · " + (outcomes[last.outcome] || "") + " " +
      reviewText(last.title || toolNames[last.tool] || last.tool);
  }
  if (reviewSource === "bridge" && phase === "review" && (!pending || prior !== bridge?.id || pending.id !== previewId)) {
    previewId = null;
    reviewSource = null;
    setPhase("editing");
  }
  if (!pending && lastNotification) {
    lastNotification.close();
    lastNotification = null;
  }
  if (pending && phase === "editing") showPreview(pending, "bridge");
  else setPhase(phase);
  document.title = (pending ? "待批准 · " : "") + normalTitle;
}

async function refreshOverview() {
  if (!ready || refreshBusy || bridgeBusy) return;
  refreshBusy = true;
  const started = revision;
  try {
    const data = await api("overview", {});
    if (started === revision && ready) {
      applyOverview(data);
      connection("ok", "本地已连接");
    }
  } catch (error) {
    connection("error", "连接中断");
    if (error.status === 403) reportError(error);
  } finally {
    refreshBusy = false;
  }
}

byId("policy-options").addEventListener("change", async event => {
  if (!ready || policyBusy || event.target.name !== "policy") return;
  policyBusy = true;
  revision++;
  setPhase(phase);
  try {
    const response = await api("policy", {mode:event.target.value});
    mode = response.mode;
    feedback("本次会话的批准方式已更新");
  } catch (error) {
    reportError(error);
  } finally {
    revision++;
    policyBusy = false;
    for (const input of document.querySelectorAll("input[name=policy]")) input.checked = input.value === mode;
    setPhase(phase);
    refreshOverview();
  }
});

async function changeBridge(start) {
  if (!ready || bridgeBusy) return;
  bridgeBusy = true;
  revision++;
  notice();
  setPhase(phase);
  byId("bridge-state").textContent = start ? "正在连接 Mac App…" : "正在停止…";
  try {
    if (start) {
      const question = openingQuestion.value.trim();
      await api("bridge/start", question ? {kind:"mac", question} : {kind:"mac"});
    }
    else if (bridge) await api("bridge/stop", {bridge:bridge.id});
  } catch (error) {
    reportError(error);
  } finally {
    revision++;
    bridgeBusy = false;
    setPhase(phase);
    refreshOverview();
  }
}

function updateQuestion() {
  const question = openingQuestion.value.trim();
  openingQuestion.setCustomValidity([...question].length > 2000 ? "第一个问题最多可写 2,000 个字符。" : "");
  byId("question-example").hidden = !!question;
  byId("mac-start").textContent = question ? "连接 Mac App 并提问" : "连接 Gemini Mac App";
}
openingQuestion.addEventListener("input", updateQuestion);
byId("question-example").addEventListener("click", event => {
  openingQuestion.value = event.currentTarget.textContent;
  updateQuestion();
  openingQuestion.focus();
});
byId("mac-start").addEventListener("click", () => {
  if (openingQuestion.reportValidity()) changeBridge(true);
});
byId("bridge-stop").addEventListener("click", () => changeBridge(false));

// The paired extension asks this authenticated Desk tab to transport chat messages.
// Approval and policy changes remain available only through the local review controls.
document.addEventListener("localdesk-web-request", async event => {
  let nonce;
  let response;
  try {
    const request = JSON.parse(event.detail);
    nonce = request.nonce;
    if (typeof nonce !== "string" || !nonce || nonce.length > 128) return;
    if (!ready) throw new Error("请先打开工作台并等待连接。");
    if (!["start", "request", "status", "stop", "ack"].includes(request.action)) throw new Error("未知连接操作。");
    if (request.action === "start" && request.body?.kind !== "web") throw new Error("仅限网页聊天连接。");
    const data = await api("bridge/" + request.action, request.body);
    response = {nonce, data};
    if (request.action !== "status") refreshOverview();
  } catch (error) {
    response = {nonce, error:error.message};
  }
  document.dispatchEvent(new CustomEvent("localdesk-web-response", {detail: JSON.stringify(response)}));
});

if ("Notification" in window) {
  byId("notify-option").hidden = false;
  byId("notify-pending").addEventListener("change", async event => {
    const checkbox = event.target;
    if (!checkbox.checked) return;
    try {
      const permission = await Notification.requestPermission();
      checkbox.checked = permission === "granted";
    } catch { checkbox.checked = false; }
    if (!checkbox.checked) feedback("桌面提醒未开启，待审请求仍会显示在本页");
  });
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshOverview(); });
setInterval(refreshOverview, 1200);
connect();
