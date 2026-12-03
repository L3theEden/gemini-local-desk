"use strict";

const byId = (id) => document.getElementById(id);
const requestText = byId("desk-request");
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

function setPhase(next) {
  phase = next;
  const reviewing = ["review", "executing", "cancelling"].includes(phase);
  const busy = ["connecting", "previewing", "executing", "cancelling"].includes(phase);
  requestText.disabled = phase !== "editing";
  previewButton.disabled = requestText.disabled || !requestText.value.trim();
  previewButton.firstChild.textContent = phase === "previewing" ? "正在预览…" : "预览请求 ";
  byId("editor").hidden = reviewing;
  byId("editor").setAttribute("aria-busy", String(phase === "previewing"));
  reviewPanel.hidden = !reviewing;
  reviewPanel.setAttribute("aria-busy", String(reviewing && busy));
  byId("execute").disabled = phase !== "review";
  byId("execute").textContent = phase === "executing" ? "正在执行…" : "确认执行";
  byId("cancel").disabled = phase !== "review";
  byId("cancel").textContent = phase === "cancelling" ? "正在取消…" : "取消";
  byId("copy-prompt").disabled = !promptText.textContent;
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
    previewId = null;
    promptText.textContent = "";
    resultText.textContent = "";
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
    setPhase("editing");
  } catch (error) {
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
  if (tool !== "write" || detail.length > 80000 || detail.split("\n", 1201).length > 1200) {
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
  if (phase !== "editing" || !requestText.value.trim()) return;
  notice();
  setPhase("previewing");
  try {
    const draft = await api("preview", {text: requestText.value});
    previewId = draft.id;
    byId("tool-label").textContent = draft.tool;
    byId("review-title").textContent = reviewText(draft.title);
    showDetail(draft.tool, reviewText(draft.detail || ""));
    resultText.textContent = "";
    byId("result-panel").hidden = true;
    setPhase("review");
    byId("review-heading").focus();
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
    resultText.textContent = JSON.stringify(response, null, 2);
    byId("result-panel").hidden = false;
    requestText.value = "";
    setPhase("editing");
    byId("result-heading").focus();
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
    requestText.focus();
    feedback("已取消，可编辑请求");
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

byId("shortcut").textContent = /Mac/.test(navigator.platform) ? "⌘ + Enter 预览" : "Ctrl + Enter 预览";
requestText.addEventListener("input", () => {
  previewButton.disabled = phase !== "editing" || !requestText.value.trim();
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
byId("copy-dialog").addEventListener("close", () => { byId("copy-text").value = ""; });
connect();
