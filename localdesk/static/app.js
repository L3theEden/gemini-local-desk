"use strict";

const $ = id => document.getElementById(id);
const field = $("opening-question");
const request = $("desk-request");
const review = $("review");
const fallback = $("fallback-zone");
const scroller = $("scroller");
const stateNames = {connecting:"正在连接",sending:"正在发送",generating:"正在生成",waiting_user:"等待处理原聊天",
  approval:"待批准",running:"正在执行",returning:"正在回传",ready:"已连接",stopped:"已断开",error:"连接中断"};
const sourceNames = {mac:"Gemini Mac App",web:"Gemini 网页"};
const media = matchMedia("(max-width:1023px)");
let ready = false, task = "", changingPolicy = false, localOffline = false;
let mode = "ask", source = null, macAvailable = false, paired = false, bridge = null;
let allowlist = [], allowlistBusy = false;
let allowlistLoaded = false, allowlistWorkspace = null, allowlistWorkspaceRevision = 0;
let discoveredCommands = [], expandedPresets = false, discoverySerial = 0;
let gitAuto = false, gitPolicy = "off", changingGitAuto = false;
let resumableMac = null, uncertainResume = null;
let historyData = {revision:0,state:"disconnected",messages:[],can_send:false};
let ticket = null, ticketSource = null, lastNotification = null, lastError = "";
let lastSend = null, uncertainStart = false, noticeTimer, fetching = false, again = false, generation = 0;
let activeCommand = null, stoppingId = null, recoveringManual = false, renderedManualId = null, endedCommand = null;
let submittedManualDraft = null, noticeCommandId = null;
let manualBatchSnapshot = "", manualBatchActive = false;
let newSessionRequested = false, pendingReverts = 0;
let policyConfirmation = false, confirmedAuto = false;

const browserEventLimit = 48;
const browserEvents = [];
const apiOperations = new Set([
  "session","overview","preview","execute","cancel","policy","git-auto","git-policy",
  "allowlist/add","allowlist/remove","trusted/discover","chat/history","chat/send",
  "bridge/start","bridge/stop","bridge/resume","bridge/pair/begin","bridge/pair/finish",
  "bridge/classify","bridge/request","bridge/status","bridge/ack","bridge/delivered",
  "bridge/answer","bridge/activity","command/result","command/stop","questions/pending",
  "questions/submit","exports/source","exports/markdown","diagnostics/export","diagnostics/event",
  "workspaces","workspaces/forget","workspace/switch","workspace/complete","sessions/history",
  "sessions/rename","sessions/delete","workspace/suggest","handoff/preview","handoff/prepare",
  "checkpoints","checkpoints/undo","checkpoints/undo_all"
]);
const workbenchScripts = new Set(["/app.js","/chat.js","/pairing.js","/questions.js"]);
let workbenchVersion = null, extensionReady = null;

function browserEvent(code, operation, status, position) {
  const now = performance.now();
  const last = browserEvents.at(-1);
  if (last?.code === code && last.operation === operation && last.status === status &&
      last.script === position?.script && last.line === position?.line && last.column === position?.column &&
      now - last.at < 1000) return;
  const event = {source:"workbench",code,at:now,...position};
  if (apiOperations.has(operation)) event.operation = operation;
  if (Number.isInteger(status) && status >= 100 && status <= 599) event.status = status;
  if (browserEvents.length === browserEventLimit) browserEvents.shift();
  browserEvents.push(event);
}
function recentBrowserEvents() {
  const now = performance.now();
  return browserEvents.map(({at,...fields}) => ({...fields,age_ms:Math.min(86400000,Math.round(now - at))}));
}
browserEvent("page_opened");
window.addEventListener("error",event => {
  let spot;
  const {filename,lineno,colno} = event;
  if (typeof filename === "string" && filename.length <= 512 && filename.startsWith(window.location.origin + "/")) {
    const path = new URL(filename).pathname;
    if (workbenchScripts.has(path) && Number.isInteger(lineno) && lineno >= 1 && lineno <= 200000) {
      spot = {script:path.slice(1),line:lineno};
      if (Number.isInteger(colno) && colno >= 0 && colno <= 200000) spot.column = colno;
    }
  }
  browserEvent("javascript_error",undefined,undefined,spot);
});
window.addEventListener("unhandledrejection",() => browserEvent("unhandled_rejection"));

const tokenFragment = /^[A-Za-z0-9_-]{43}$/; // secrets.token_urlsafe(32)
function takeSessionToken() {
  const key = "gemini-local-desk.token";
  const fragment = location.hash.slice(1);
  if (tokenFragment.test(fragment)) {
    history.replaceState(null,"",location.pathname + location.search);
    try {
      if (sessionStorage.getItem(key) !== fragment) {
        QuestionForm.retain([]);
        sessionStorage.removeItem("gemini-local-desk.manual-question");
      }
      sessionStorage.setItem(key,fragment);
    } catch { /* Storage may be unavailable. */ }
    return fragment;
  }
  try { return sessionStorage.getItem(key); } catch { return null; }
}
const token = takeSessionToken();
window.addEventListener("hashchange",() => {
  const incoming = location.hash.slice(1);
  if (!tokenFragment.test(incoming)) return;
  if (incoming !== token) location.reload();
  else history.replaceState(null,"",location.pathname + location.search);
});
const manualQuestionKey = "gemini-local-desk.manual-question";
let manualQuestionId, shownQuestionResult = null, checkingQuestion = false, nextQuestionCheck = 0;
let uncertainQuestionId = null, questionInput = null;
try {manualQuestionId = sessionStorage.getItem(manualQuestionKey);} catch { /* Optional storage. */ }
function rememberManualQuestion(id) {
  if (manualQuestionId && id !== manualQuestionId) QuestionForm.forget(manualQuestionId);
  manualQuestionId = id; shownQuestionResult = null; nextQuestionCheck = 0;
  questionInput = id ? request.value : null;
  try {
    if (id) sessionStorage.setItem(manualQuestionKey,id);
    else sessionStorage.removeItem(manualQuestionKey);
  } catch { /* The active tab can still complete the questionnaire. */ }
}
const manualCommandKey = "gemini-local-desk.manual-command";
let manualCommandId;
try {manualCommandId = sessionStorage.getItem(manualCommandKey);} catch { /* Memory still works. */ }
function rememberManualCommand(id) {
  manualCommandId = id; renderedManualId = null; submittedManualDraft = null;
  try {
    if (id) sessionStorage.setItem(manualCommandKey,id);
    else sessionStorage.removeItem(manualCommandKey);
  } catch { /* The current page can still receive the result. */ }
}
async function api(action, body={}, signal) {
  const recordError = !localOffline || !["overview","chat/history"].includes(action);
  let response;
  try {
    response = await fetch("/api/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-Desk-Token":token},
      credentials:"omit",cache:"no-store",redirect:"error",body:JSON.stringify(body),signal});
  } catch {
    if (recordError) browserEvent("api_network_error",action);
    throw new Error("无法连接本机工作台，请检查启动终端。");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    if (recordError) browserEvent(response.ok ? "api_invalid_response" : "api_http_error",action,response.status);
    const e = new Error(data?.error || "工作台响应异常（HTTP " + response.status + "）。");
    e.status = response.status; throw e;
  }
  return data;
}
async function diagnosticsApi(action, body, deadline) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(),deadline);
  try {return await api("diagnostics/"+action,body,controller.signal);}
  finally {clearTimeout(timeout);}
}

const exportButtons = Array.from(document.querySelectorAll("[data-export-diagnostics]"));
let diagnosticUrl = null, diagnosticUrlTimer;
function downloadDiagnostics(report) {
  if (diagnosticUrl) URL.revokeObjectURL(diagnosticUrl);
  clearTimeout(diagnosticUrlTimer);
  const file = new Blob([JSON.stringify(report,null,2) + "\n"],{type:"application/json"});
  const link = document.createElement("a");
  diagnosticUrl = link.href = URL.createObjectURL(file);
  diagnosticUrlTimer = setTimeout(() => {
    URL.revokeObjectURL(diagnosticUrl);
    diagnosticUrl = null;
  },1000);
  link.download = "gemini-local-desk-diagnostics-" + new Date().toISOString().slice(0,19).replaceAll(":","-") + "Z.json";
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
}
async function exportDiagnostics() {
  if (exportButtons.some(button=>button.disabled)) return;
  exportButtons.forEach(button => {button.disabled = true;});
  try {
    let report;
    try {
      report = await diagnosticsApi("export",{events:recentBrowserEvents()},3500);
      if (report.schema_version !== 1 || report.scope !== "session") throw new Error();
    } catch {
      browserEvent("report_export_failed");
      report = {schema_version:1,scope:"browser_only",exported_at:new Date().toISOString(),
        workbench:{version:workbenchVersion},limits:{browser_events:browserEventLimit},
        browser_events:recentBrowserEvents()};
    }
    downloadDiagnostics(report);
    feedback(report.scope === "session" ? "已下载诊断报告" : "本机记录暂不可用，已下载浏览器诊断报告");
  } catch {
    feedback("未能下载诊断报告，请检查浏览器的下载设置后重试");
  } finally {
    exportButtons.forEach(button => {button.disabled = false;});
  }
}
for (const button of exportButtons) button.onclick = () => void exportDiagnostics();

function notice(text="", action="", commandId=null) {
  noticeCommandId = commandId;
  $("notice-text").textContent = text;
  $("retry").hidden = action !== "retry";
  $("fix-connection").hidden = action !== "connection";
  $("notice-diagnostics").hidden = action !== "retry";
  $("notice").hidden = !text;
  $("bridge-error").hidden = !!text || !(lastError || historyData.error);
  if (text) $("notice").scrollIntoView({block:"nearest"});
}
function feedback(text) {
  clearTimeout(noticeTimer);
  $("feedback").textContent = text; $("feedback").hidden = false;
  noticeTimer = setTimeout(() => { $("feedback").hidden = true; },2400);
}
function connection(state,text) { $("connection").dataset.state = state; $("connection-label").textContent = text; }
function report(error, prefix="", action="", commandId=null) {
  if ([401,403].includes(error.status)) {
    ready = false; bridge = null; resumableMac = null; activeCommand = null; lastError = "";
    gitAuto = false;
    rememberManualCommand(null);
    rememberManualQuestion(null);
    historyData = {revision:0,state:"disconnected",messages:[],can_send:false};
    setTicket(null); clearManualResult();
    $("desk-prompt").textContent = ""; $("prompt-details").hidden = true;
    renderChat(); connection("error","链接已失效");
    notice("请从启动终端重新打开带令牌的完整工作台链接。");
  }
  else notice(prefix + error.message,action,commandId);
}
const reducedMotion = matchMedia("(prefers-reduced-motion:reduce)");
const dialogClosures = new WeakMap();
let panelRequest = 0, backdropTimer;
function motionDuration() {
  const value = getComputedStyle(document.documentElement).getPropertyValue("--dur-base").trim();
  return reducedMotion.matches ? 0 : Math.min(400,parseFloat(value) * (value.endsWith("ms") ? 1 : 1000) || 210);
}
function showDialog(dialog) {
  if (dialogClosures.has(dialog)) return dialogClosures.get(dialog).then(() => showDialog(dialog));
  if (!dialog.open) {dialog.inert = false; delete dialog.dataset.motion; dialog.showModal();}
  return Promise.resolve();
}
function closeDialog(dialog) {
  if (dialogClosures.has(dialog)) return dialogClosures.get(dialog);
  if (!dialog.open) return Promise.resolve();
  const duration = motionDuration();
  const surface = getComputedStyle(dialog), backdrop = getComputedStyle(dialog,"::backdrop");
  dialog.style.setProperty("--motion-opacity",surface.opacity);
  dialog.style.setProperty("--motion-transform",surface.transform);
  dialog.style.setProperty("--motion-backdrop-opacity",backdrop.opacity);
  dialog.dataset.motion = "closing";
  dialog.inert = true;
  let finish, timer, finalize;
  const closed = new Promise(resolve => {finalize = () => {
    clearTimeout(timer);
    if (dialogClosures.get(dialog) !== closed) return;
    dialogClosures.delete(dialog);
    dialog.inert = false; delete dialog.dataset.motion;
    for (const property of ["--motion-opacity","--motion-transform","--motion-backdrop-opacity"]) dialog.style.removeProperty(property);
    resolve();
  };
  finish = () => {
    clearTimeout(timer);
    if (dialogClosures.get(dialog) !== closed) return;
    if (dialog.open) dialog.close(); else finalize();
  };});
  dialogClosures.set(dialog,closed);
  dialog.addEventListener("close",finalize,{once:true});
  if (!duration) finish();
  else {
    const animations = dialog.getAnimations({subtree:false}).filter(animation => animation.playState !== "finished");
    timer = setTimeout(finish,duration + 50);
    if (animations.length) void Promise.allSettled(animations.map(animation => animation.finished)).then(finish);
    else finish();
  }
  return closed;
}
function updateDrawer(open, focus) {
  const mobile = media.matches;
  if (!open && $("sidebar").contains(document.activeElement)) focus ||= $("toggle-menu");
  clearTimeout(backdropTimer);
  const backdrop = $("drawer-backdrop");
  if (mobile && open && backdrop.hidden) {
    backdrop.hidden = false;
    // Establish the transparent starting frame before adding the open class.
    void backdrop.offsetWidth;
  }
  document.body.classList.toggle("drawer-open",mobile && open);
  document.body.classList.toggle("sidebar-collapsed",!mobile && !open);
  if (!mobile) backdrop.hidden = true;
  else if (!open) backdropTimer = setTimeout(() => {backdrop.hidden = true;},motionDuration());
  $("main").inert = mobile && open;
  document.querySelector(".conversation-bar").inert = mobile && open;
  $("sidebar").inert = !open;
  $("toggle-menu").setAttribute("aria-expanded",String(open));
  if (focus) focus.focus();
}
async function openPanel(id) {
  // A conflict ticket must be explicitly accepted or cancelled first.
  if ($("undo-dialog").open && undoPreview && id !== "undo-dialog") return false;
  const request = ++panelRequest;
  closeDrawer();
  // Inspector panels share one place; never stack modal drawers.
  const previous = [...document.querySelectorAll("dialog[open]")].filter(dialog => dialog.id !== id);
  const waiting = previous.map(closeDialog);
  const targetClosing = dialogClosures.get($(id));
  if (targetClosing) waiting.push(targetClosing);
  if (waiting.length) await Promise.all(waiting);
  if (request !== panelRequest) return false;
  await showDialog($(id));
  return request === panelRequest;
}
function dismissDialog(dialog) {
  if (dialogClosures.has(dialog)) return;
  // Let each workflow cancel its own ticket or reject dismissal while busy.
  if (dialog.dispatchEvent(new Event("cancel",{cancelable:true}))) void closeDialog(dialog);
}
function bindDialogDismissal() {
  for (const dialog of document.querySelectorAll("dialog")) {
    let outsidePointer = null;
    const outside = event => {
      const box = dialog.getBoundingClientRect();
      return event.target === dialog && (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom);
    };
    dialog.addEventListener("pointerdown",event => {outsidePointer = event.button === 0 && outside(event) ? event.pointerId : null;});
    dialog.addEventListener("pointerup",event => {
      const dismiss = outsidePointer === event.pointerId && outside(event);
      outsidePointer = null;
      if (dismiss) dismissDialog(dialog);
    });
    dialog.addEventListener("pointercancel",() => {outsidePointer = null;});
    dialog.addEventListener("cancel",event => {
      if (event.defaultPrevented) return;
      if (dialogClosures.has(dialog)) ++panelRequest;
      event.preventDefault(); void closeDialog(dialog);
    });
  }
  for (const form of document.querySelectorAll('form[method="dialog"]')) form.addEventListener("submit",event => {
    event.preventDefault(); void closeDialog(form.closest("dialog"));
  });
}
function openConnection() {
  $("connection-title").textContent = newSessionRequested ? "连接新的空白聊天" : "连接 Gemini 聊天";
  void openPanel("connection-dialog").then(opened => {if (opened) (bridge ? $("bridge-stop") : $("source-"+(source || "web"))).focus();});
}
function closeDrawer() { if (media.matches) updateDrawer(false,$("toggle-menu")); }
$("toggle-menu").onclick = () => updateDrawer($("toggle-menu").getAttribute("aria-expanded") !== "true",media.matches ? $("close-menu") : null);
$("close-menu").onclick = closeDrawer; $("drawer-backdrop").onclick = closeDrawer;
$("model-chip").onclick = openConnection; $("fix-connection").onclick = openConnection;
$("view-connection").onclick = openConnection;
$("connection-dialog").addEventListener("close",() => {newSessionRequested = false; controls();});
$("workspace-chip").onclick = () => { field.focus(); const at = field.selectionStart; field.setRangeText((at && !/\s/.test(field.value[at-1]) ? " " : "") + "@",at,field.selectionEnd,"end"); field.dispatchEvent(new Event("input")); };
$("chat-nav").onclick = () => { closeDrawer(); field.focus(); };
media.addEventListener("change",() => updateDrawer(!media.matches));
// Both policy controls are generated from one list so the mobile select can
// never drift from the desktop radios when the mode changes elsewhere.
const POLICY_MODES = [["ask","询问"],["read","只读"],["write","读写"],["all","全自动"]];
for (const [value,label] of POLICY_MODES) {
  const wrap = document.createElement("label");
  const radio = document.createElement("input");
  radio.type = "radio"; radio.name = "policy"; radio.value = value; radio.checked = value === "ask";
  const text = document.createElement("span"); text.textContent = label;
  wrap.append(radio,text); $("policy-options").append(wrap);
  const option = document.createElement("option"); option.value = value; option.textContent = label;
  $("policy-mobile").append(option);
}

document.addEventListener("keydown", e => {
  if (!document.body.classList.contains("drawer-open") || document.querySelector("dialog[open]")) return;
  if (e.key === "Escape") {e.preventDefault(); closeDrawer(); return;}
  if (e.key !== "Tab") return;
  const targets = [...$("sidebar").querySelectorAll("button,summary,a[href],input,textarea")].filter(el => !el.disabled && el.tabIndex >= 0 && (el.checkVisibility ? el.checkVisibility({visibilityProperty:true}) : el.getClientRects().length && getComputedStyle(el).visibility !== "hidden"));
  if (!targets.length) return;
  if (e.shiftKey && document.activeElement === targets[0]) { e.preventDefault(); targets.at(-1).focus(); }
  else if (!e.shiftKey && document.activeElement === targets.at(-1)) { e.preventDefault(); targets[0].focus(); }
});
updateDrawer(!media.matches);

function resizeField() { field.style.height = "auto"; field.style.height = Math.min(field.scrollHeight,144) + "px"; }
function clearFieldIf(text) {
  if (field.value === text) {field.value = ""; resizeField();}
}
function currentErrorReply(history, bridgeId, messageId) {
  const latest = history.messages.at(-1);
  if (bridgeId && history.bridge?.id === bridgeId && history.can_send && latest?.role === "assistant" &&
      latest.id === messageId && (latest.tool_error || latest.command_error)) return latest;
  return null;
}
function controls() {
  const current = bridge?.kind || source || "web";
  const active = !!bridge, phase = historyData.state;
  const input = field.value, locked = !ready || localOffline;
  const updating = ["connect","stop","resume"].includes(task), continueMac = !active && resumableMac && current === "mac" && !newSessionRequested;
  const busy = !!task || changingPolicy;
  const undoLocked = !!archivedSession || locked || busy || !!ticket || !!activeCommand || active && phase !== "ready";
  $("undo-all").disabled = undoLocked;
  for (const button of $("changed-files").querySelectorAll("[data-undo-checkpoint]")) button.disabled = undoLocked;
  for (const button of $("checkpoint-steps").querySelectorAll("[data-undo-checkpoint]")) button.disabled = undoLocked || button.dataset.undone === "true";
  $("open-handoff").disabled = locked || busy || !!ticket || !!activeCommand;
  $("new-session").disabled = locked || busy || !!ticket || !!activeCommand || manualBatchActive || active && phase !== "ready";
  field.disabled = !ready;
  field.setCustomValidity(!active && [...input].length > 2000 ? "第一个问题最多可写 2,000 个字符。"
    : active && new TextEncoder().encode(input).length > 32768 ? "这条消息超过了 32 KiB。" : "");
  $("send-message").disabled = !!archivedSession || locked || busy || !input.trim() || (active ? !historyData.can_send || bridge.id !== historyData.bridge?.id : !!ticket || uncertainStart || continueMac);
  $("send-message").title = active ? "发送消息" : continueMac ? "请先接回原聊天" : "连接并发送";
  for (const button of $("messages").querySelectorAll("[data-resend-request]")) {
    button.parentElement.hidden = locked || !currentErrorReply(historyData,bridge?.id,button.dataset.resendRequest);
    button.disabled = busy || !!ticket || button.parentElement.hidden;
  }
  const phaseLabel = phase === "approval" && ticket?.tool === "ask_user" ? "等待回答" : stateNames[phase];
  $("compose-status").textContent = updating ? "连接处理中…" : continueMac ? "先接回原聊天，再发送消息" : active && !historyData.can_send ? phaseLabel || "" : "";
  const badge = active ? sourceNames[current] : "Gemini";
  $("model-label").textContent = localOffline ? "本机离线" : active ? (phaseLabel || "已连接") + " · " + (current === "mac" ? "Mac App" : "网页版") : "尚未连接";
  $("model-chip").dataset.connected = String(active); $("model-chip").dataset.busy = String(active && !["ready","approval"].includes(phase)); $("model-chip").dataset.error = String(localOffline || !!lastError);
  $("composer-source").textContent = active ? badge + " · 普通聊天" : "通过" + sourceNames[current] + "发送";
  $("bridge-state").textContent = active ? phaseLabel || "已连接" : updating ? "连接处理中…" : "尚未连接";
  $("bridge-setup").hidden = active;
  $("bridge-live").hidden = !active;
  $("mac-resume-panel").hidden = !continueMac && !(current === "mac" && !active && $("resume-panel-status").textContent);
  $("mac-resume").hidden = !continueMac;
  $("resume-banner-help").hidden = $("error-resume").hidden = active || !resumableMac;
  $("error-resume").disabled = $("mac-resume").disabled = locked || busy;
  $("error-resume").setAttribute("aria-busy",String(task === "resume"));
  $("mac-resume").setAttribute("aria-busy",String(task === "resume"));
  $("mac-pair").hidden = current !== "mac" || !macAvailable;
  $("error-pair").hidden = active || !macAvailable || !(resumableMac || (historyData.bridge?.kind || current) === "mac");
  $("error-pair").disabled = $("mac-pair").disabled = locked || busy;
  for (const el of document.querySelectorAll("[data-source]")) {
    el.setAttribute("aria-pressed",String(current === el.dataset.source));
    el.disabled = locked || active || busy || (el.dataset.source === "mac" && !macAvailable);
    el.title = el.dataset.source === "mac" && !macAvailable ? "本机未检测到可用的 Gemini Mac App" : "";
  }
  $("source-help").textContent = continueMac ? "如要从头开始，请在 App 中打开空白聊天。" : current === "mac" ? "已有 Mac App 聊天可用配对码接入。新对话请先打开空白普通聊天。"
    : paired ? "已配对 Gemini 标签页。请打开一条空白聊天。" : "在 Gemini 空白聊天中点扩展，选择「绑定当前 Gemini 聊天并返回工作台」。";
  $("mac-start").hidden = current !== "mac"; $("web-connect").hidden = current !== "web";
  $("pair-check").hidden = current !== "web"; $("pair-check").disabled = locked || busy;
  const start = $(current === "mac" ? "mac-start" : "web-connect");
  start.disabled = locked || busy || !!ticket || uncertainStart;
  start.textContent = continueMac ? (input ? "在新的空白聊天中发送草稿" : "连接新的空白聊天") : (input ? "连接并提问" : "连接") + (current === "mac" ? " · Mac App" : " · Gemini 网页");
  $("bridge-stop").disabled = locked || updating || task === "submit";
  $("policy-options").disabled = $("policy-mobile").disabled = locked || changingPolicy;
  $("composer").dataset.policy = mode;
  $("policy-banner").hidden = mode !== "all";
  $("policy-banner-text").textContent = "全自动：自动读写文件；已授权命令自动执行，其余命令仍需审批。";
  $("policy-reset").disabled = locked || changingPolicy;
  $("policy-confirm").hidden = !policyConfirmation;
  $("policy-confirm-accept").disabled = $("policy-confirm-cancel").disabled = locked || changingPolicy;
  $("undo-sync-banner").hidden = !pendingReverts;
  $("undo-sync-banner").textContent = pendingReverts ? `下一条消息将附带 ${pendingReverts} 个文件的回退记录。` : "";
  if (!changingPolicy) $("policy-mobile").value = mode;
  const gitOption = $("git-policy");
  if (!changingGitAuto) gitOption.value = gitPolicy;
  gitOption.disabled = locked || changingGitAuto || changingPolicy || (mode !== "all" && gitPolicy === "off");
  const automatic = mode === "all", policyName = {ask:"询问",read:"只读",write:"读写",all:"全自动"}[mode];
  for (const option of gitOption.options) option.disabled = !automatic && option.value !== "off";
  $("allowlist-mode-bar").dataset.active = String(automatic);
  $("allowlist-mode-bar").textContent = automatic
    ? "全自动模式已启用：已连接聊天的规则匹配时自动执行，单次最长 30 秒。"
    : `当前为「${policyName}」模式，规则暂不自动放行；切至「全自动」后生效。`;
  const gitHelp = $("git-policy-help");
  gitHelp.dataset.level = gitPolicy;
  gitHelp.textContent = {
    off:"关闭 Git 专项放行；已信任的精确命令仍按白名单处理。",
    read:"仅自动放行只读检查（如 status、diff、log），拦截越界读取与写入远端操作；精确白名单另行生效。",
    write:"放开全部常用 Git 写入与远端操作（含提交、变基、推送及仓库钩子），请审慎使用。重启或切换项目后重置。"
  }[gitPolicy];
  const gitLock = $("git-policy-lock-hint");
  gitLock.hidden = automatic;
  gitLock.textContent = gitPolicy === "off" ? "需先在底部输入区切至「全自动」模式后才能开启。"
    : "当前模式暂停 Git 自动放行；已选权限保留，可在此关闭。切回「全自动」后生效。";
  const allowlistLocked = locked || allowlistBusy;
  $("allowlist-entry").disabled = $("allowlist-cwd").disabled = $("allowlist-alias").disabled = allowlistLocked;
  $("allowlist-add").disabled = allowlistLocked || !$("allowlist-entry").value.trim();
  for (const button of $("allowlist-list").querySelectorAll("button")) button.disabled = allowlistLocked || button.dataset.legacyTask === "true";
  for (const button of $("allowlist-preset-list").querySelectorAll("[data-add-preset]")) button.disabled = allowlistLocked;
  $("question-help").textContent = {
    ask:"每次批准后才读取、修改项目或运行命令。",
    read:"自动读取项目文件。修改文件和运行命令前逐条确认。",
    write:"自动读写项目文件。运行命令和删除文件前逐条确认。",
    all:"自动读写项目，受信任命令及已授权 Git 自动执行，其余命令逐条批准。"
  }[mode];
  if (!changingPolicy) {
    for (const radio of document.querySelectorAll("input[name=policy]")) radio.checked = mode === radio.value;
    $("policy-mobile").value = mode;
  }
  request.disabled = locked || active || busy || !!ticket;
  $("desk-preview").disabled = request.disabled || !request.value.trim();
  $("desk-preview").textContent = mode === "ask" ? "预览请求" : "处理请求";
  $("prepare-intro").disabled = request.disabled || !!request.value;
  $("copy-prompt").disabled = !$("desk-prompt").textContent;
  $("execute").disabled = $("cancel").disabled = locked || !!task || !ticket;
  QuestionForm.lock(locked || !!task || (!!ticket && ticket.id === uncertainQuestionId));
  $("execute").textContent = task === "approve" ? "正在执行…" : "确认执行";
  $("cancel").textContent = $("reject-feedback").value.trim() ? "拒绝并发送意见" : "拒绝";
  $("reject-feedback-row").hidden = !ticket || ticket.tool === "ask_user";
  $("reject-feedback").disabled = locked || !!task;
  if (ticket?.tool === "command" && activeCommand && activeCommand.id !== ticket.id) {
    $("execute").disabled = true;
    $("execute").textContent = "等待上一条命令结束";
  }
  for (const suggestion of document.querySelectorAll("[data-prompt]")) suggestion.disabled = !ready;
  review.hidden = !!archivedSession || !ticket || (ticket.tool === "command" && activeCommand?.id === ticket.id);
  $("command-active").hidden = !activeCommand;
  const stopping = !!activeCommand && (activeCommand.stopping || stoppingId === activeCommand.id);
  const elapsedLabel = Number.isInteger(activeCommand?.elapsed_ms) && activeCommand.elapsed_ms >= 500
    ? ` · ${(activeCommand.elapsed_ms / 1000).toFixed(1)}s` : "";
  const commandLabel = activeCommand?.authorization === "git" ? "正在自动执行 Git 命令…"
    : activeCommand?.authorization === "allowlist" ? "正在按白名单执行临时命令…" : "临时命令已批准，等待执行结果…";
  $("command-progress").textContent = (stopping ? "正在中止临时命令…" : commandLabel) + elapsedLabel;
  $("command-stop").disabled = locked || !activeCommand || stopping;
  const liveOutput = $("command-live-output");
  if (liveOutput) {
    const chunk = activeCommand?.output || "";
    const stickBottom = liveOutput.hidden || (liveOutput.scrollHeight - liveOutput.scrollTop - liveOutput.clientHeight < 24);
    liveOutput.hidden = !chunk;
    if (chunk && liveOutput.textContent !== chunk) {
      liveOutput.textContent = chunk;
      if (stickBottom) liveOutput.scrollTop = liveOutput.scrollHeight;
    } else if (!chunk) liveOutput.textContent = "";
  }
}
function notifyApproval() {
  if (!document.hidden || !$("notify-pending").checked || !("Notification" in window) || Notification.permission !== "granted") return;
  try {
    lastNotification?.close();
    lastNotification = new Notification("Gemini Local Desk",{body:"一条本机操作正在等待批准。",tag:"localdesk-review"});
    lastNotification.onclick = () => { window.focus(); $("review-heading").focus(); };
  } catch { /* The approval stays on the page. */ }
}
function notifyCommandEnd() {
  // Called after the poll that observed the running command disappear; the
  // same poll carries the finished tool row, so the outcome is already local.
  const ended = endedCommand; endedCommand = null;
  if (!ended || !ready) return;
  if (!document.hidden || !$("notify-pending").checked || !("Notification" in window) || Notification.permission !== "granted") return;
  const row = ended.manual ? null
    : [...historyData.messages].reverse().find(m => m.role === "tool" && m.tool === "command"
                                                  && !["running","pending","queued"].includes(m.state));
  const body = !row ? "一条临时命令已结束，请回工作台查看结果。"
    : row.state === "error" ? "一条临时命令失败，请回工作台查看。"
    : row.state === "interrupted" ? "一条临时命令被中止。"
    : row.state === "expired" ? "一条临时命令的批准已过期。"
    : "一条临时命令已完成。";
  try {
    lastNotification?.close();
    lastNotification = new Notification("Gemini Local Desk",{body,tag:"localdesk-command"});
    lastNotification.onclick = () => window.focus();
  } catch { /* The result stays on the page. */ }
}
function clearManualResult() {
  $("result-panel").hidden = true; $("desk-result").textContent = ""; $("intro-text").textContent = "";
  $("manual-directory-result").replaceChildren(); $("manual-directory-result").hidden = true;
  $("manual-command-result").replaceChildren(); $("manual-command-result").hidden = true;
  $("manual-answers").replaceChildren(); $("manual-answers").hidden = true;
}
function setTicket(next,origin) {
  if (ticket?.id === next?.id) return;
  ticket = next; ticketSource = next ? origin : null;
  const questionnaire = next?.tool === "ask_user";
  review.toggleAttribute("data-questionnaire",questionnaire);
  QuestionForm.open(questionnaire ? next : null);
  $("tool-actions").hidden = $("review-detail").hidden = !!questionnaire;
  if (next) {
    if (origin === "manual") clearManualResult();
    $("reject-feedback").value = "";
    $("review-heading").textContent = questionnaire ? "Gemini 想向你提问" : next.tool === "command" ? "运行本机命令" :
      next.tool === "run" ? "允许运行这个命名任务？" : origin === "manual" ? "确认手动请求" : "允许此次操作？";
    $("command-review-note").hidden = next.tool !== "command";
    $("recoverable-note").hidden = !next.recoverable;
    $("command-allow-row").hidden = !(next.tool === "command" && next.whitelistable);
    $("allow-on-execute").checked = false;
    $("command-allow-program").textContent = next.program ? "勾选后将直接运行 " + next.program + " · 工作目录 " + next.cwd : "";
    $("review-title").textContent = ChatView.reviewText(next.title);
    $("tool-label").textContent = next.index && next.total ? next.tool + " · 第 " + next.index + "/" + next.total + " 项" : next.tool;
    if (questionnaire && origin === "manual" && manualQuestionId !== next.id) rememberManualQuestion(next.id);
    if (!questionnaire) ChatView.detail($("review-detail"),next.tool,next.detail,next.hunks);
    if (origin === "bridge") notifyApproval();
  } else { lastNotification?.close(); lastNotification = null; $("command-allow-row").hidden = true; $("recoverable-note").hidden = true; }
}
function mountReview() {
  const target = ticket && ticketSource === "bridge" && [...$("messages").children].find(el => el.dataset.previewId === ticket.id);
  const parent = target || fallback;
  if (review.parentNode !== parent) {
    if (target) parent.append(review);
    else parent.prepend(review);
  }
  $("review-title").hidden = !!target || ticket?.tool === "ask_user";
}
function applyOverview(data) {
  if (data.bridge && data.bridge.id !== bridge?.id && ticketSource !== "manual" && !resumableMac && !uncertainResume) {
    rememberManualCommand(null);
    rememberManualQuestion(null);
    clearManualResult();
  }
  if (activeCommand && !data.command) endedCommand = {id: activeCommand.id, manual: !bridge};
  activeCommand = data.command || null;
  pendingReverts = Number.isInteger(data.pending_reverts) ? data.pending_reverts : 0;
  bridge = data.bridge;
  if (bridge) newSessionRequested = false;
  resumableMac = data.resumable_mac?.id || null;
  // A successful resume rotates the transport ID. The overview is the source
  // of truth when the original HTTP reply was lost.
  if (bridge) {uncertainResume = null; $("resume-banner-status").textContent = $("resume-panel-status").textContent = "";}
  if (!changingPolicy && data.mode) mode = data.mode;
  if (!changingGitAuto) {gitAuto = data.git_auto === true; gitPolicy = data.git_policy || "off";}
  // Rebuild rows only when the list actually changed so the 1.2 s poll
  // never steals focus from the add form.
  if (!allowlistBusy && Array.isArray(data.allowlist) && (!allowlistLoaded || JSON.stringify(data.allowlist) !== JSON.stringify(allowlist))) {
    allowlistLoaded = true; allowlist = data.allowlist; renderAllowlist(); renderAllowlistPresets();
  }
  const allowlistWarning = $("allowlist-warning");
  allowlistWarning.textContent = data.allowlist_warning || "";
  allowlistWarning.hidden = !data.allowlist_warning;
  if (data.manual_batch && !["approve","deny"].includes(task)) handleManualBatch(data.manual_batch,false);
  macAvailable = !!data.mac_available;
  source ??= macAvailable ? "mac" : "web";
  if (bridge) source = bridge.kind;
  if (bridge) uncertainStart = false;
  const pending = bridge?.status?.preview;
  if (uncertainQuestionId && ticketSource === "bridge" && task !== "answer") {
    notice(pending?.id === uncertainQuestionId ? "问卷仍待确认，可以核对后再次提交。" : "");
    uncertainQuestionId = null;
  }
  if (ticketSource !== "manual" && !["approve","deny","answer"].includes(task)) setTicket(pending || null,"bridge");
  const last = bridge?.status?.last;
  $("bridge-last").textContent = last ? ChatView.reviewText(last.title || last.tool) : "";
  lastError = data.bridge_error || "";
  document.title = (pending?.tool === "ask_user" ? "待回答 · " : pending ? "待批准 · " : "") + "Gemini Local Desk · 项目对话";
}
function renderAllowlist() {
  const box = $("allowlist-list");
  box.replaceChildren();
  const legacyCount = allowlist.filter(item => item.source === "legacy_task").length;
  const count = $("allowlist-count");
  count.textContent = `${allowlist.length - legacyCount} / 64`;
  count.title = "持久保存的精确规则最多 64 条；启动任务仅在本次工作台生效，不占该上限。";
  if (legacyCount) {
    const legacy = document.createElement("span"); legacy.className = "allowlist-source";
    legacy.textContent = ` · ${legacyCount} 项启动任务`; count.append(legacy);
  }
  if (!allowlist.length) {
    const empty = document.createElement("div"), title = document.createElement("strong"), hint = document.createElement("span");
    empty.className = "allowlist-empty"; title.textContent = "尚未添加受信任命令";
    hint.textContent = "可从下方项目推荐中一键信任，或手动登记精确命令。";
    empty.append(title,hint); box.append(empty); return;
  }
  for (const {command,cwd,program,alias,source} of allowlist) {
    const row = document.createElement("div"); row.className = "allowlist-row";
    const rule = document.createElement("div"); rule.className = "allowlist-rule";
    const code = document.createElement("code"); code.className = "allowlist-cmd"; code.textContent = command;
    const metadata = document.createElement("span"); metadata.className = "allowlist-meta";
    metadata.textContent = "工作目录 " + cwd + " · 程序 " + program;
    metadata.title = metadata.textContent;
    const sourceLabel = {user:"",discovered:"项目推荐",legacy_task:"启动任务"}[source] || "";
    if (alias && alias !== command || sourceLabel) {
      const head = document.createElement("div"); head.className = "allowlist-rule-head";
      if (alias && alias !== command) {const title = document.createElement("strong"); title.textContent = alias; head.append(title);}
      if (sourceLabel) {const label = document.createElement("span"); label.className = "allowlist-source"; label.textContent = sourceLabel; head.append(label);}
      rule.append(head);
    }
    rule.append(code,metadata); row.append(rule);
    const remove = document.createElement("button");
    remove.type = "button"; remove.className = "quiet"; remove.textContent = "移除";
    remove.setAttribute("aria-label","移除白名单命令 " + command + "，工作目录 " + cwd);
    remove.onclick = () => {void mutateAllowlist("remove",{entry:command,cwd});};
    remove.dataset.legacyTask = String(source === "legacy_task");
    if (source === "legacy_task") {remove.disabled = true; remove.textContent = "启动任务"; remove.title = "会话级命令，重启时移除 --tasks 配置即可取消";}
    row.append(remove); box.append(row);
  }
}
function renderAllowlistPresets(commands = discoveredCommands) {
  discoveredCommands = commands;
  const box = $("allowlist-preset-list"); box.replaceChildren();
  const candidates = discoveredCommands.filter(({command,cwd}) => !allowlist.some(item => item.command === command && item.cwd === cwd));
  const visible = expandedPresets ? candidates : candidates.slice(0,4);
  for (const {command,cwd,alias} of visible) {
    const row = document.createElement("div"); row.className = "allowlist-preset";
    const info = document.createElement("div"); info.className = "allowlist-preset-info";
    if (alias && alias !== command) {const title = document.createElement("strong"); title.textContent = alias; info.append(title);}
    const code = document.createElement("code"), add = document.createElement("button"); code.textContent = command; info.append(code);
    if (cwd && cwd !== ".") {const location = document.createElement("span"); location.className = "allowlist-meta"; location.textContent = "工作目录 " + cwd; info.append(location);}
    add.type = "button"; add.className = "secondary"; add.dataset.addPreset = ""; add.textContent = "信任";
    add.onclick = () => void mutateAllowlist("add",{entry:command,cwd,alias,source:"discovered"});
    row.append(info,add); box.append(row);
  }
  $("allowlist-preset-count").textContent = `${candidates.length} 条可添加`;
  const more = $("allowlist-presets-more");
  more.hidden = candidates.length <= 4;
  more.textContent = expandedPresets ? "收起推荐" : `查看全部 ${candidates.length} 条推荐`;
  more.setAttribute("aria-expanded",String(expandedPresets));
  $("allowlist-presets").hidden = !candidates.length;
}
function resetAllowlistDiscovery() {
  ++allowlistWorkspaceRevision; ++discoverySerial;
  discoveredCommands = []; expandedPresets = false; renderAllowlistPresets();
  $("allowlist-presets-disclosure").open = true;
  setRuleStatus("allowlist-status",""); setRuleStatus("git-policy-status","");
}
function setRuleStatus(id,message,kind = "error") {
  const status = $(id); status.textContent = message; status.dataset.kind = kind; status.hidden = !message;
}
$("allowlist-presets-more").onclick = () => {expandedPresets = !expandedPresets; renderAllowlistPresets(); controls();};
async function mutateAllowlist(action,body) {
  if (allowlistBusy || !ready || localOffline) return;
  const workspace = allowlistWorkspaceRevision;
  allowlistBusy = true; ++generation; setRuleStatus("allowlist-status",""); controls();
  try {
    const reply = await api("allowlist/" + action,body);
    if (workspace !== allowlistWorkspaceRevision) return;
    allowlist = reply.allowlist; allowlistLoaded = true; renderAllowlist(); renderAllowlistPresets();
    if (action === "add") {
      if (body.source !== "discovered") {
        $("allowlist-entry").value = "";
        $("allowlist-cwd").value = "";
        $("allowlist-alias").value = "";
      }
    }
    const message = action === "add" ? "已加入受信任命令" : "已移除受信任命令";
    setRuleStatus("allowlist-status",message,"success"); feedback(message);
  } catch (err) {
    if (workspace !== allowlistWorkspaceRevision) return;
    setRuleStatus("allowlist-status",err.message || "白名单更新失败，请稍后重试。");
    $("allowlist-status").scrollIntoView({block:"nearest"});
  } finally {allowlistBusy = false; ++generation; controls(); void refresh();}
}
$("allowlist-add").onclick = () => {
  if (!$("allowlist-add").disabled) {
    void mutateAllowlist("add",{entry:$("allowlist-entry").value,cwd:$("allowlist-cwd").value.trim() || ".",alias:$("allowlist-alias").value.trim()});
  }
};
for (const input of [$("allowlist-entry"),$("allowlist-cwd"),$("allowlist-alias")]) {
  input.addEventListener("input",() => {setRuleStatus("allowlist-status",""); controls();});
  input.addEventListener("keydown",e => {
    if (e.key === "Enter" && !e.isComposing && !$("allowlist-add").disabled) {e.preventDefault(); $("allowlist-add").click();}
  });
}
function renderChat(redraw=true) {
  const h = historyData;
  const err = lastError || h.error || "", e = $("bridge-error");
  if (redraw || e.dataset.reason !== err) {
    const last = h.messages.at(-1);
    const inBanner = err && last?.role === "system" && last.state === "error" && last.text === err;
    ChatView.render(inBanner ? h.messages.slice(0,-1) : h.messages,h.bridge,(bridge,id)=>api("exports/source",{bridge,id}));
  }
  mountReview();
  $("history-truncated").hidden = !h.truncated;
  $("connect-guide").hidden = !!bridge;
  $("welcome").hidden = !!h.messages.length || !!bridge && h.state !== "ready";
  const status = ({
    connecting:"正在等待 Gemini 建立普通聊天…",sending:"正在向 Gemini 发送消息…",
    generating:"Gemini 正在生成回复…",running:"正在本机执行工具…",returning:"正在把结果送回 Gemini…",
    waiting_user:"请在原聊天中处理草稿或弹窗，工作台会继续同步。"
  })[h.state];
  const activity = $("activity");
  activity.hidden = !bridge || !status;
  $("activity-label").textContent = status || "";
  $("activity-text").textContent = h.draft || "";
  $("activity-text").hidden = !h.draft;
  $("activity-stop").disabled = $("bridge-stop").disabled;
  activity.dataset.state = h.state;
  e.hidden = !err || !$("notice").hidden;
  if (e.dataset.reason !== err) {
    e.dataset.reason = err; $("bridge-reason").textContent = err;
  }
  if (!$("manual-recovery").hidden) updateManualRecovery();
  controls();
}
function nearEnd() { return scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 110; }
async function refresh() {
  if (!ready) return;
  if (fetching) { again = true; return; }
  fetching = true;
  const gen = generation;
  try {
    const cursor = historyData.bridge ? {bridge:historyData.bridge.id,after:historyData.revision} : {};
    const [overview,h] = await Promise.all([api("overview"),api("chat/history",cursor)]);
    if (gen !== generation || !ready) {again = true; return;}
    const follow = nearEnd();
    const previousCount = historyData.messages.length;
    applyOverview(overview);
    // Only the full overview identifies the current bridge ticket. Session
    // bootstrap omits its preview, and manual tickets are recovered separately.
    QuestionForm.retain([overview.bridge?.status?.preview?.id,manualQuestionId]);
    if (!h.unchanged && !archivedSession) historyData = h;
    notifyCommandEnd();
    if (localOffline) {localOffline = false; browserEvent("local_recovered"); notice();}
    connection("ok","本机已连接");
    renderChat(!h.unchanged);
    void recoverManualCommand();
    void recoverQuestion();
    void refreshWorkspaceViews();
    if (follow && (previousCount !== historyData.messages.length || !h.unchanged && historyData.draft)) scroller.scrollTop = scroller.scrollHeight;
  } catch (err) {
    if (ready && !localOffline) {
      localOffline = true; browserEvent("local_unreachable"); connection("error","连接中断"); report(err,"","retry"); controls();
    }
  } finally {
    fetching = false;
    if (again) {again = false; void refresh();}
  }
}
async function connect() {
  if (!token) {connection("error","未连接"); notice("请从启动终端打开带令牌的完整工作台链接。"); return;}
  try {
    const data = await api("session");
    if (allowlistWorkspace !== data.workspace) {allowlistWorkspace = data.workspace; resetAllowlistDiscovery();}
    const name = data.workspace.split(/[\\/]/).filter(Boolean).at(-1) || data.workspace;
    $("workspace").textContent = name;
    $("workspace-path").textContent = data.workspace;
    $("project-picker-label").textContent = name;
    $("project-picker").title = data.workspace;
    $("version").textContent = "v" + data.version;
    if (typeof data.version === "string" && /^\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(data.version)) workbenchVersion = data.version;
    $("desk-prompt").textContent = data.prompt; $("prompt-details").hidden = false;
    ready = true; localOffline = false; uncertainStart = false; notice(); applyOverview(data);
    connection("ok","本机已连接"); controls(); await refresh();
    void availability();
  } catch (err) { ready = false; connection("error","未连接"); report(err,"","retry"); controls(); }
}

function controlExtension(action,extra={},timeout=900) {
  const nonce = crypto.randomUUID();
  return new Promise((resolve,reject) => {
    const finish = () => {clearTimeout(timer);document.removeEventListener("localdesk-web-control-result",reply);};
    const reply = event => {
      let data;
      try {data = JSON.parse(event.detail);} catch {return;}
      if (data.nonce !== nonce) return;
      finish();
      if (data.error) reject(new Error(data.error)); else resolve(data.data);
    };
    const timer = setTimeout(() => {finish();reject(new Error("扩展未响应。请先检查 Gemini 标签页和本机工作台是否都已配对。"));},timeout);
    document.addEventListener("localdesk-web-control-result",reply);
    document.dispatchEvent(new CustomEvent("localdesk-web-control",{detail:JSON.stringify({nonce,action,...extra})}));
  });
}
async function availability(announce=false) {
  try {paired = !!(await controlExtension("availability")).paired;} catch {paired = false;}
  if (extensionReady !== paired) {
    extensionReady = paired;
    browserEvent(paired ? "extension_ready" : "extension_unavailable");
  }
  controls();
  if (announce) feedback(paired ? "已配对，可连接 Gemini 网页" : "在 Gemini 聊天页点扩展即可绑定");
  return paired;
}
document.addEventListener("localdesk-web-control-ready",() => {void availability();});
$("pair-check").onclick = () => availability(true);
for (const button of document.querySelectorAll("[data-source]")) button.onclick = () => {
  source = button.dataset.source; notice(); controls();
  if (source === "web") void availability();
};
document.addEventListener("localdesk-web-request",async event => {
  let nonce, response;
  try {
    const r = JSON.parse(event.detail); nonce = r.nonce;
    if (typeof nonce !== "string" || !nonce || nonce.length > 128) return;
    if (!ready) throw new Error("工作台未连接。");
    if (r.action === "diagnostic") {
      response = {nonce,data:await diagnosticsApi("event",{code:r.body?.code},1200)};
    } else {
      if (!["start","classify","request","status","stop","ack","delivered","answer","activity"].includes(r.action)) throw new Error("工作台操作无效。");
      if (r.action === "start" && r.body?.kind !== "web") throw new Error("仅限网页聊天连接。");
      if (r.action === "start" && outgoingReferences(r.body.question || "").length) r.body.refs = outgoingReferences(r.body.question || "");
      response = {nonce,data:await api("bridge/"+r.action,r.body)};
      if (r.action === "start") {clearReferences(); if ($("connection-dialog").open) closeDialog($("connection-dialog"));}
      if (r.action === "start" && r.body.question) clearFieldIf(r.body.question);
      if (r.action !== "status" && r.action !== "classify") void refresh();
    }
  } catch (error) { response = {nonce,error:error.message}; }
  document.dispatchEvent(new CustomEvent("localdesk-web-response",{detail:JSON.stringify(response)}));
});
async function start() {
  if (!ready || task || bridge || ticket || !field.reportValidity() || uncertainStart) return;
  const question = field.value.trim() ? field.value : "";
  task = "connect"; ++generation; notice(); controls();
  let attempted = false;
  try {
    if (source === "mac") {attempted = true; await api("bridge/start",{kind:"mac",question,...(outgoingReferences(question).length ? {refs:outgoingReferences(question)} : {})});}
    else {
      if (!await availability()) { notice("请在 Gemini 空白聊天点扩展并绑定，即可返回工作台提问。","connection"); openConnection(); return; }
      attempted = true; await controlExtension("start",{question},35000);
    }
    clearFieldIf(question); clearReferences(); closeDrawer(); closeDialog($("connection-dialog"));
  } catch (err) {
    if (attempted && !err.status && source === "mac") {
      uncertainStart = true;
      report(err,"连接是否已建立尚不明确，请先核对原聊天，再用新链接重开工作台。","retry");
    } else report(err,"","connection");
  } finally {task = ""; ++generation; controls(); await refresh();}
}
async function stop() {
  if (!bridge || task === "stop" || task === "connect") return;
  const id = bridge.id; const ownTask = !task;
  if (ownTask) task = "stop";
  ++generation; controls();
  try { await api("bridge/stop",{bridge:id}); feedback("已断开本机连接"); closeDrawer(); }
  catch (err) { report(err,"","connection"); }
  finally {if (ownTask) task = ""; ++generation; await refresh(); controls();}
}
async function resumeMac(event) {
  if (!ready || localOffline || !resumableMac || bridge || task || changingPolicy) return;
  const id = resumableMac;
  const status = $(event.currentTarget.id === "error-resume" ? "resume-banner-status" : "resume-panel-status");
  $("resume-banner-status").textContent = $("resume-panel-status").textContent = "";
  status.textContent = "正在核对原聊天窗口和最后一轮回复…";
  task = "resume"; uncertainResume = null; ++generation; controls();
  try {
    await api("bridge/resume",{bridge:id});
    source = "mac"; status.textContent = "已接回原聊天。"; closeDrawer();
  } catch (err) {
    if (!err.status) uncertainResume = id;
    if ([401,403].includes(err.status)) report(err);
    else status.textContent = err.message + (err.status ? " 核对原 App 的聊天和生成状态后再试。找不到首条消息时，可用配对码连接。" : " 接回状态尚未确认，请核对本机连接后再试。");
  } finally {++generation; await refresh(); task = ""; controls();}
}
$("mac-resume").onclick = $("error-resume").onclick = resumeMac;
const openPairDialog = createMacPairing(api,async () => {
  source = "mac"; uncertainStart = false; ++generation; await refresh(); closeDrawer(); closeDialog($("connection-dialog")); feedback("已配对当前 Mac 聊天");
},{open:dialog=>openPanel(dialog.id),close:closeDialog});
$("mac-pair").onclick = $("error-pair").onclick = () => {if (ready && !bridge && !localOffline) openPairDialog();};
$("mac-start").onclick = start; $("web-connect").onclick = start; $("bridge-stop").onclick = stop; $("activity-stop").onclick = stop;
function correctionPrompt(reply) {
  if (reply.command_error || reply.tool_name === "command") return "请用三行重发紧邻本消息的上一条命令。第一行只写 LOCALDESK_COMMAND_V1。第二行写 JSON 对象，只放原请求的 cwd 和 timeout_seconds，默认值可写 {}。第三行逐字照抄原来的单行命令，保留引号、反斜杠和空格。直接回复这三行。若上一条回复不是命令请求，请告诉我。等待我在本机核对并批准后再继续。";
  return "请依据工作台的错误说明修正紧邻本消息的上一个工具请求。保留原目的，按工具协议单独发送一个完整的 JSON 请求，并等待实际工具结果。\n\n" + reply.tool_error;
}
async function send(retryMessage = null) {
  const retry = retryMessage && currentErrorReply(historyData,bridge?.id,retryMessage);
  if (retryMessage !== null) {
    if (!retry || !ready || localOffline || task || changingPolicy || ticket) return;
  } else {
    if ($("send-message").disabled || !field.reportValidity()) return;
    if (!bridge) {await start(); return;}
  }
  const bridgeId = bridge.id;
  const text = retry ? correctionPrompt(retry) : field.value;
  const id = retry ? "resend-request-" + retryMessage :
    lastSend?.text === text && lastSend.bridge === bridgeId ? lastSend.id : crypto.randomUUID();
  const outgoing = {id,text,bridge:bridgeId};
  if (!retry && outgoingReferences(text).length) outgoing.refs = outgoingReferences(text);
  if (retry) outgoing.after_message = retryMessage;
  else lastSend = outgoing;
  task = "submit"; ++generation; controls(); notice();
  try {
    await api("chat/send",outgoing);
    if (!retry) {clearFieldIf(text); clearReferences(); lastSend = null;}
    scroller.scrollTop = scroller.scrollHeight;
  } catch (err) {
    report(err,!err.status ? retry ? "重发请求状态未确认，请先核对原聊天和本页记录。" :
      "提交状态未确认。请先核对原聊天和本页记录。再次发送相同草稿会沿用同一消息标识。" : "");
  } finally {task = ""; ++generation; await refresh(); controls();}
}
$("composer").addEventListener("submit",e => {e.preventDefault(); void send();});
$("messages").addEventListener("click",event => {
  const button = event.target.closest("[data-resend-request]");
  if (button && !button.disabled && !button.parentElement.hidden) void send(button.dataset.resendRequest);
  const copy = event.target.closest("[data-copy-request-raw]");
  if (copy && !copy.disabled && !copy.hidden) {
    const original = copy.closest("article").querySelector(".answer-raw");
    if (original) void copyText(original.textContent);
  }
  const previewTool = event.target.closest("[data-preview-tool-json]");
  if (previewTool && !previewTool.disabled) {
    if (!ready || localOffline || task || ticket || activeCommand || manualBatchActive || archivedSession || (bridge && historyData.state !== "ready")) {
      feedback("请先完成当前操作后再预览工具请求"); return;
    }
    if (request.value.trim()) {feedback("手动传递输入框中已有草稿，请先清空后再预览"); return;}
    request.value = previewTool.dataset.previewToolJson;
    void preview(true);
  }
});
field.addEventListener("keydown",e => {
  if (e.key === "Enter" && (!e.shiftKey || e.metaKey || e.ctrlKey) && !e.isComposing && e.keyCode !== 229) {e.preventDefault(); void send();}
});
field.addEventListener("input",() => {resizeField(); controls();});
$("messages").addEventListener("click",e => {
  const button = e.target.closest("[data-restore]");
  if (!button) return;
  if (field.value.trim()) {feedback("输入框中已有草稿"); field.focus(); return;}
  const row = historyData.messages.find(m => m.id === button.dataset.restore && m.role === "user");
  if (row) {field.value = row.text; field.dispatchEvent(new Event("input")); field.focus(); feedback("已取回草稿，请先核对原聊天");}
});
for (const suggestion of document.querySelectorAll("[data-prompt]")) suggestion.onclick = () => {
  if (field.value.trim()) {field.focus(); feedback("输入框中已有草稿"); return;}
  field.value = suggestion.dataset.prompt; field.dispatchEvent(new Event("input")); field.focus();
};
async function setPolicy(requested) {
  if (!ready || changingPolicy) return;
  policyConfirmation = false;
  changingPolicy = true; ++generation; controls();
  try {mode = (await api("policy",{mode:requested})).mode; feedback("工具权限已更新");}
  catch (err) {report(err);}
  finally {changingPolicy = false; ++generation; controls(); await refresh();}
}
async function changePolicy(e) {
  if (e.target.value === "all" && mode !== "all" && !confirmedAuto) {
    policyConfirmation = true; controls(); $("policy-confirm-accept").focus(); return;
  }
  await setPolicy(e.target.value);
}
$("policy-confirm-accept").onclick = () => {confirmedAuto = true; void setPolicy("all");};
$("policy-confirm-cancel").onclick = () => {
  policyConfirmation = false; controls();
  const mobile = $("policy-mobile");
  (mobile.getClientRects().length ? mobile : document.querySelector("input[name=policy]:checked")).focus();
};
$("policy-reset").onclick = () => void setPolicy("ask");
$("policy-options").addEventListener("change",changePolicy); $("policy-mobile").addEventListener("change",changePolicy);
$("git-policy").addEventListener("change",async e => {
  if (!ready || localOffline || changingGitAuto || changingPolicy) return;
  const workspace = allowlistWorkspaceRevision;
  changingGitAuto = true; ++generation; setRuleStatus("git-policy-status",""); controls();
  try {
    const result = await api("git-policy",{level:e.target.value});
    if (workspace !== allowlistWorkspaceRevision) return;
    gitPolicy = result.git_policy; gitAuto = gitPolicy !== "off";
    setRuleStatus("git-policy-status","Git 权限已更新","success"); feedback("Git 权限已更新");
  }
  catch (err) {if (workspace === allowlistWorkspaceRevision) setRuleStatus("git-policy-status",err.message);}
  finally {changingGitAuto = false; ++generation; controls(); await refresh();}
});
async function copyText(text) {
  if (!text) return;
  try {await navigator.clipboard.writeText(text); feedback("已复制");}
  catch {const t = $("copy-text"); t.value = text; if (await openPanel("copy-dialog")) {t.focus(); t.select();}}
}
$("copy-prompt").onclick = () => copyText($("desk-prompt").textContent);
$("copy-result").onclick = () => copyText($("desk-result").textContent);
$("copy-intro").onclick = () => copyText($("intro-text").textContent);
$("copy-dialog").addEventListener("close",() => {$("copy-text").value = "";});

function lastTool() {
  return historyData.messages.findLast(row => row.role === "tool");
}
function completeResult(row) {
  if (!row?.result || row.result_truncated) return "";
  try {return JSON.parse(row.result)?.result ? row.result : "";} catch {return "";}
}
function updateManualRecovery() {
  const row = lastTool(), result = completeResult(row);
  const title = row ? "上条工具记录：“" + ChatView.reviewText(row.title || row.tool) + "”。" : "";
  const summary = !row ? "工作台没有上条工具记录，请先核对原聊天和本机。" :
    row.delivery === "delivered" ? "结果已送达原聊天，可以先核对该条回复。" :
    result ? "工作台保留了已有结果，可复制回原聊天。" :
    row.result_truncated ? "这里只保留了部分结果，请先核对原聊天和本机。" : "尚无完整结果，请先核对这次操作的状态。";
  $("manual-recovery-note").textContent = title + summary;
  $("manual-last-tool").hidden = !row; $("manual-last-result").hidden = !result;
  $("manual-go-review").hidden = !ticket || ticketSource !== "manual";
}
async function openManualRecovery() {
  $("manual-recovery").hidden = false;
  await openRecovery("manual"); updateManualRecovery(); $("manual-recovery-note").focus();
  $("manual-recovery").scrollIntoView({block:"nearest"});
}
$("setup-manual").onclick = $("error-manual").onclick = openManualRecovery;
$("manual-last-result").onclick = () => copyText(completeResult(lastTool()));
$("manual-last-tool").onclick = async () => {
  const id = lastTool()?.id;
  const row = [...$("messages").querySelectorAll("[data-message-id]")].find(el => el.dataset.messageId === id);
  const card = row?.querySelector(".tool-card");
  if (!card) {feedback("这条工具记录已移出工作台，请核对原聊天。"); return;}
  await closeDialog($("recovery-dialog"));
  closeDrawer(); card.open = true; card.querySelector("summary").focus(); card.scrollIntoView({block:"nearest"});
};
$("manual-go-review").onclick = async () => {
  await closeDialog($("recovery-dialog"));
  closeDrawer(); $("review-heading").focus(); review.scrollIntoView({block:"nearest"});
};

$("messages").addEventListener("click",async event => {
  const button = event.target.closest("button[data-copy-answer]");
  if (!button || button.disabled || !historyData.bridge) return;
  const status = button.closest(".answer-actions").querySelector(".copy-answer-status");
  const bridge = historyData.bridge.id, id = button.closest("[data-message-id]").dataset.messageId;
  button.disabled = true;
  const source = api("exports/source",{bridge,id}).then(reply => {
    if (typeof reply.text !== "string" || !button.isConnected) throw new Error("这条回答已不可用。");
    return reply.text;
  });
  try {
    const clipboard = navigator.clipboard;
    let copied = false;
    if (clipboard?.write && window.ClipboardItem && (!ClipboardItem.supports || ClipboardItem.supports("text/html"))) {
      const plain = source.then(text => new Blob([text],{type:"text/plain"}));
      const html = source.then(ChatView.clipboardContent).then(result => new Blob([result.html],{type:"text/html"}));
      void Promise.allSettled([plain,html]);
      try {await clipboard.write([new ClipboardItem({"text/plain":plain,"text/html":html})]); copied = true;} catch { /* Fall back to plaintext or a selected manual copy. */ }
    }
    if (!copied) {
      const text = await source;
      try {await clipboard.writeText(text);} catch {const field = $("copy-text"); field.value = text; if (await openPanel("copy-dialog")) {field.focus(); field.select();} button.textContent = "手动复制"; return;}
    }
    button.textContent = "✓ 已复制"; status.textContent = "";
    setTimeout(() => {if (button.isConnected) button.textContent = "复制";},1800);
  } catch (error) {status.textContent = error.message;}
  finally {button.disabled = false;}
});

// Saving a finished reply is a local action. Its ticket stays separate from
// requests awaiting approval in the conversation and in the manual panel.
{
  const dialog = $("markdown-dialog"), form = $("markdown-form"), path = $("markdown-path");
  const status = $("markdown-status"), diff = $("markdown-diff"), preview = $("markdown-preview");
  const confirm = $("markdown-confirm"), close = $("markdown-close");
  let source, pending, busy = false, saved = false;
  function controls() {
    path.readOnly = busy || !!pending || saved;
    preview.hidden = !!pending || saved; confirm.hidden = !pending;
    close.disabled = preview.disabled = confirm.disabled = busy;
    close.textContent = saved ? "完成" : "取消";
  }
  $("messages").addEventListener("click",event => {
    const button = event.target.closest("button[data-save-markdown]");
    if (!button || dialog.open || !historyData.bridge) return;
    source = {bridge:historyData.bridge.id,id:button.dataset.saveMarkdown};
    path.value = "Gemini-回复-" + source.id + ".md";
    path.setCustomValidity(""); pending = null; saved = false;
    status.textContent = ""; diff.replaceChildren(); diff.hidden = true;
    controls(); void openPanel(dialog.id).then(opened => {if (opened) {path.focus(); path.setSelectionRange(0,path.value.length-3);}});
  });
  path.oninput = () => {path.setCustomValidity(""); status.textContent = "";};
  form.onsubmit = async event => {
    event.preventDefault();
    if (busy || pending || saved || !source) return;
    if (!/\.md$/i.test(path.value)) {path.setCustomValidity("请输入以 .md 结尾的文件路径。"); path.reportValidity(); return;}
    busy = true; controls(); status.textContent = "正在准备文件预览…";
    try {
      const ticket = await api("exports/markdown",{...source,path:path.value});
      pending = ticket.id; status.textContent = ChatView.reviewText(ticket.title);
      ChatView.detail(diff,"write",ticket.detail);
    } catch (error) {status.textContent = error.message;}
    finally {busy = false; controls(); (pending ? close : path).focus();}
  };
  confirm.onclick = async () => {
    if (busy || !pending) return;
    busy = true; controls(); status.textContent = "正在保存…";
    try {
      const {result} = await api("execute",{id:pending});
      if (result.error) throw new Error(result.error);
      saved = true; status.textContent = "已保存到 " + ChatView.reviewText(result.path);
    } catch (error) {
      status.textContent = error.status ? error.message : "保存状态尚未确认，请先核对项目文件。" + error.message;
    } finally {
      pending = null; busy = false; diff.replaceChildren(); diff.hidden = true;
      controls(); (saved ? close : path).focus();
    }
  };
  async function dismiss() {
    if (busy) return;
    if (pending) {
      busy = true; controls();
      try {await api("cancel",{id:pending});} catch (error) {if (error.status !== 409) feedback("预览将在本机到期。");}
      finally {busy = false; pending = null;}
    }
    await closeDialog(dialog);
    source = null; path.value = ""; status.textContent = ""; diff.replaceChildren();
  }
  close.onclick = dismiss;
  dialog.oncancel = event => {event.preventDefault(); void dismiss();};
}
function projectQuestion(info) {
  const paths = info.entries.map(e => e.name + (e.type === "dir" ? "/" : ""));
  const parts = ["这是我选定的项目。请根据这些资料回答问题，并注明依据的文件。",
    "根目录" + (info.entries_truncated ? "（部分条目）" : "") + "\n" + (paths.join("、") || "未列出条目")];
  if (info.readme) parts.push(info.readme.path + (info.readme.truncated ? "（节选）" : "") + "\n" + info.readme.text);
  else if (info.manifest) parts.push([info.manifest.path,info.manifest.name,info.manifest.description].filter(Boolean).join("\n"));
  return [...parts,...info.warnings,field.value.trim() || $("question-example").dataset.prompt].join("\n\n");
}
// A path in an assistant message is data. Only an explicit click can open
// an earlier result or ask the local service for a new directory listing.
document.querySelector(".conversation").addEventListener("click",async event => {
  const button = event.target.closest("button[data-directory-path]");
  if (!button || button.disabled) return;
  const box = button.parentElement, path = button.dataset.directoryPath;
  for (let row = button.closest("[data-message-id]")?.previousElementSibling; row?.dataset.role === "tool"; row = row.previousElementSibling) {
    const card = row.querySelector(".tool-card");
    if (card?.dataset.listedPath !== path) continue;
    const summary = card.querySelector("summary");
    if (!card.open) summary.click();
    summary.focus(); card.scrollIntoView({block:"nearest"});
    return;
  }
  const message = document.createElement("p");
  message.className = "directory-notice"; message.setAttribute("role","status");
  box.replaceChildren(button,message);
  button.disabled = true; message.textContent = "正在查看本机目录…";
  function show(listing) {
    if (listing?.error) {failed(new Error(listing.error)); return;}
    box.replaceChildren(ChatView.directoryView(listing));
  }
  function failed(error) {
    box.replaceChildren(button,message); button.disabled = false;
    message.textContent = error.message || "读取目录失败。";
  }
  try {
    const next = await api("preview",{text:JSON.stringify({tool:"list",args:{path}})});
    if (next.result) {show(next.result); return;}
    if (!box.isConnected) {await api("cancel",{id:next.id}); return;}
    message.textContent = "允许在本机读取此目录的名称和类型？ " + ChatView.reviewText(path);
    const approve = document.createElement("button"), cancel = document.createElement("button");
    approve.type = cancel.type = "button"; approve.className = "primary"; cancel.className = "secondary";
    approve.textContent = "确认读取"; cancel.textContent = "取消";
    box.replaceChildren(message,approve,cancel);
    const finish = async allowed => {
      if (approve.disabled) return;
      approve.disabled = cancel.disabled = true;
      try {
        const reply = await api(allowed ? "execute" : "cancel",{id:next.id});
        if (allowed) show(reply.result);
        else {button.disabled = false; box.replaceChildren(button); button.focus();}
      } catch (error) {failed(error);}
    };
    approve.onclick = () => finish(true); cancel.onclick = () => finish(false); approve.focus();
  } catch (error) {failed(error);}
});
function showResult(response, focus=true) {
  const dismissed = closeDialog($("recovery-dialog"));
  $("desk-result").textContent = JSON.stringify(response,null,2);
  const directory = (response.result?.tool === "list" && !response.result.error && !response.result.cancelled) ||
    (response.result?.tool === "context" && Array.isArray(response.result.entries));
  const listing = $("manual-directory-result");
  const discovery = Array.isArray(response.result?.matches) || Array.isArray(response.result?.files);
  listing.replaceChildren();
  if (directory) listing.append(ChatView.directoryView(response.result));
  if (discovery) listing.append(ChatView.discoveryView(response.result));
  listing.hidden = !directory && !discovery;
  const info = response.result;
  const command = info?.tool === "command" || info?.tool === "run";
  const terminal = $("manual-command-result");
  terminal.replaceChildren(); terminal.hidden = !command;
  if (command) {
    const status = info.cancelled ? "cancelled" : info.error ? "error" : "executed";
    const title = document.createElement("strong");
    title.textContent = (info.tool === "command" ? "临时命令" : "命名任务") + " · " + ChatView.commandStatus(info,status);
    terminal.append(title,ChatView.commandView(info));
  }
  const answerBox = $("manual-answers");
  const questionResult = info?.tool === "ask_user" && (info.answers || info.cancelled);
  answerBox.replaceChildren(); answerBox.hidden = !questionResult;
  if (info?.tool === "ask_user" && info.answers) answerBox.append(QuestionForm.resultView(info));
  else if (questionResult) answerBox.textContent = info.message || "已取消这份问卷。";
  $("desk-result").hidden = (directory && info.tool === "list") || discovery || command || !!questionResult;
  $("plain-intro").hidden = response.result?.tool !== "context";
  $("intro-text").textContent = response.result?.tool === "context" ? projectQuestion(response.result) : "";
  $("result-panel").hidden = false;
  if (focus) {closeDrawer(); void dismissed.then(() => {if (!document.querySelector("dialog[open]")) $("result-heading").focus();});}
}
async function recoverManualCommand() {
  const id = manualCommandId;
  if (!id || renderedManualId === id || recoveringManual || activeCommand?.id === id || task || archivedSession || ticket) return;
  recoveringManual = true;
  try {
    const reply = await api("command/result",{id});
    if (id === manualCommandId && !archivedSession && !ticket && !task && reply.state === "done") {
      renderedManualId = id;
      if (request.value === submittedManualDraft) request.value = "";
      submittedManualDraft = null;
      if (noticeCommandId === id) notice();
      const follow = nearEnd();
      showResult({result:reply.result},false);
      controls();
      if (follow) $("result-heading").scrollIntoView({block:"nearest"});
    }
  } catch (err) {
    if (err.status === 409 && manualCommandId === id) {
      rememberManualCommand(null);
      if (!archivedSession && !ticket && !task) notice("未能恢复这次手动命令的结果。请先核对工作区，再决定是否重新执行。");
    }
  } finally {recoveringManual = false;}
}
async function recoverQuestion() {
  const id = manualQuestionId;
  if (!id || id === shownQuestionResult || checkingQuestion || task || bridge || (ticket && ticket.id !== id) ||
      Date.now() < nextQuestionCheck) return;
  const gen = generation;
  checkingQuestion = true; nextQuestionCheck = Date.now() + 3000;
  try {
    const saved = await api("questions/pending",{id});
    if (manualQuestionId !== id || shownQuestionResult === id || generation !== gen || task || bridge || !ready) return;
    if (saved.preview) {
      setTicket(saved.preview,"manual");
    } else if (saved.result) {
      setTicket(null); shownQuestionResult = id; showResult({result:saved.result},false);
      QuestionForm.forget(id);
      if (request.value === questionInput) request.value = "";
    }
    if (uncertainQuestionId === id) {uncertainQuestionId = null; notice(saved.preview ? "问卷仍待确认，可以核对后再次提交。" : "");}
    mountReview(); controls();
  } catch (error) {
    if (error.status === 409 && manualQuestionId === id && generation === gen && !task && !bridge) {
      if (ticket?.id === id) setTicket(null);
      if (uncertainQuestionId === id) uncertainQuestionId = null;
      rememberManualQuestion(null); notice("这份问卷已失效，可重新粘贴请求。"); controls();
    }
  } finally {checkingQuestion = false;}
}
async function finishQuestion(answers) {
  if (task || !ready || localOffline || ticket?.tool !== "ask_user") return;
  const id = ticket.id, manual = ticketSource === "manual";
  task = "answer"; ++generation; controls(); notice();
  try {
    const reply = answers ? await api("questions/submit",{id,answers}) : await api("cancel",{id});
    if (ticket?.id !== id) return;
    setTicket(null); mountReview();
    if (manual) {
      shownQuestionResult = id; if (request.value === questionInput) request.value = "";
      showResult({result:reply.result});
    } else feedback(answers ? "已提交整组回答" : "已取消问卷");
  } catch (error) {
    nextQuestionCheck = 0;
    if (!error.status || error.status >= 500 || error.status === 409) uncertainQuestionId = id;
    report(error,!error.status ? "请核对本机连接与问卷状态。" : "");
  } finally {task = ""; ++generation; controls(); await refresh();}
}
QuestionForm.actions(answers => finishQuestion(answers),() => finishQuestion(null));
function handleManualBatch(response, focus = true) {
  const signature = JSON.stringify(response); if (signature === manualBatchSnapshot) return;
  manualBatchSnapshot = signature; manualBatchActive = response.state === "pending";
  if (response.preview) {
    const dismissed = closeDialog($("recovery-dialog"));
    setTicket(response.preview,"manual"); mountReview(); controls();
    if (focus) {closeDrawer(); void dismissed.then(() => {if (ticket?.id === response.preview.id && !document.querySelector("dialog[open]")) $("review-heading").focus();});}
  } else if (response.state === "done") {
    setTicket(null); request.value = ""; showResult({results:response.results},focus); controls();
  }
}
async function preview(rerun = false) {
  const localRerun = rerun === true && ready && !localOffline && !task && !ticket && !activeCommand && !manualBatchActive
    && !archivedSession && (!bridge || historyData.state === "ready");
  if ((request.disabled && !localRerun) || !request.value.trim()) return;
  task = "preview"; ++generation; controls(); notice(); rememberManualCommand(null); rememberManualQuestion(null); clearManualResult();
  try {
    const next = await api("preview",{text:request.value});
    if (next.manual_batch) {handleManualBatch(next);}
    else if ("result" in next) {request.value = ""; showResult(next);}
    else {setTicket(next,"manual"); mountReview(); closeDrawer(); controls(); await closeDialog($("recovery-dialog")); $("review-heading").focus();}
  } catch (err) {report(err,mode !== "ask" && !err.status ? "请求状态未确认，请先查看工作区再重新提交。" : "");}
  finally {task = ""; ++generation; controls(); await refresh();}
}
request.addEventListener("input",controls);
request.addEventListener("keydown",e => {
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !e.isComposing) {e.preventDefault(); void preview();}
});
$("desk-preview").onclick = preview;
$("prepare-intro").onclick = () => {if (!request.disabled && !request.value) {request.value = '{"tool":"context","args":{}}'; void preview();}};
document.addEventListener("desk:rerun",e => {
  // A local re-run goes through the manual console so the normal review,
  // stop and receipt machinery all apply without a Gemini round trip.
  if (!ready || task || archivedSession || localOffline || ticket || activeCommand || manualBatchActive || bridge && historyData.state !== "ready") {
    feedback("请先完成当前操作，再重跑命令"); return;
  }
  if (request.value.trim()) {feedback("手动传递中已有草稿，请先处理后再重跑"); return;}
  request.value = e.detail.text;
  void preview(true);
});
async function resolveTicket(approve) {
  if (!ticket || task || ticket.tool === "ask_user") return;
  const id = ticket.id, manual = ticketSource === "manual", command = ticket.tool === "command";
  const saveAllowlist = approve && command && ticket.whitelistable && $("allow-on-execute").checked && !!ticket.command;
  task = approve ? "approve" : "deny"; ++generation; controls(); notice();
  if (manual && command && approve && !manualBatchActive) {
    rememberManualCommand(id);
    submittedManualDraft = request.value;
  }
  try {
    const body = saveAllowlist ? {id,remember:true} : {id};
    if (!approve && $("reject-feedback").value.trim()) body.user_feedback = $("reject-feedback").value.trim();
    const response = await api(approve ? "execute" : "cancel",body);
    if (response.manual_batch) {handleManualBatch(response); return;}
    if (manual && (approve || (command && response.result))) {
      if (!command || !approve || manualCommandId === id) {
        if (command && approve) {renderedManualId = id; submittedManualDraft = null;}
        request.value = ""; showResult({result:response.result});
      }
    }
    else feedback(response.result?.allowlist_saved ? "已批准并记住这条命令" : approve ? "已批准" : "已拒绝");
    if (manual && response.result?.allowlist_saved) feedback("已记住这条命令");
    if (response.result?.allowlist_warning) notice(response.result.allowlist_warning);
  } catch (err) {
    const uncertain = approve && (!err.status || err.status >= 500);
    if (manual && command && approve && !uncertain && manualCommandId === id) rememberManualCommand(null);
    report(err,uncertain ? "执行状态尚未确认，请先核对工作区。" : "","",uncertain && manual && command ? id : null);
  }
  finally {if (ticket?.id === id) setTicket(null); mountReview(); task = ""; ++generation; controls(); await refresh();}
}
$("execute").onclick = () => resolveTicket(true); $("cancel").onclick = () => resolveTicket(false);
$("command-stop").onclick = async () => {
  const id = activeCommand?.id;
  if (!id || $("command-stop").disabled) return;
  stoppingId = id; controls();
  try {await api("command/stop",{id}); feedback("已请求中止本次命令");}
  catch (err) {
    if (stoppingId === id) stoppingId = null;
    if (err.status === 409) feedback("这次执行已结束，请查看结果");
    else report(err);
  } finally {await refresh(); controls();}
};
$("retry").onclick = async () => {await connect();};
if ("Notification" in window) {
  $("notify-option").hidden = false;
  $("notify-pending").onchange = async e => {
    const box = e.target;
    if (!box.checked) return;
    try {box.checked = (await Notification.requestPermission()) === "granted";} catch {box.checked = false;}
    if (!box.checked) feedback("审批提醒将显示在工作台中");
  };
}
document.addEventListener("visibilitychange",() => {if (!document.hidden) void refresh();});
// Local session controls never revive old transport IDs or approval tickets.
let archivedSession = null, workspaceRefreshAt = 0, workspaceRefreshing = false;
let historyViewGeneration = 0, historyPageLoading = false;
let selectedReferences = [], referenceTimer, referenceMatches = [], referenceIndex = 0, referenceRange = null, referenceGeneration = 0;
let undoPreview = null;
function openRecovery(tab = "manual") {
  const opened = openPanel("recovery-dialog");
  const manual = tab === "manual";
  $("manual-panel").hidden = !manual; $("diagnostics-panel").hidden = manual;
  $("recovery-manual-tab").setAttribute("aria-selected",String(manual));
  $("recovery-diagnostics-tab").setAttribute("aria-selected",String(!manual));
  return opened;
}
$("recovery-manual-tab").onclick = () => openRecovery("manual");
$("recovery-diagnostics-tab").onclick = () => openRecovery("diagnostics");
$("open-recovery").onclick = () => openRecovery();
$("open-diagnostics").onclick = () => openRecovery("diagnostics");
$("project-picker").onclick = () => {
  openPanel("workspace-dialog"); $("path-details").open = true;
  $("workspace-entry").value = $("workspace-path").textContent;
  $("workspace-switch-status").textContent = "";
  void refreshWorkspaceViews(true);
};
let switchConfirmed = null;
function confirmLossDialog({title, hint, proceed = "仍然继续", stay = "取消", reopen = null} = {}) {
  $("switch-confirm-title").textContent = title;
  $("switch-confirm-hint").textContent = hint;
  $("switch-confirm-continue").textContent = proceed;
  $("switch-confirm-cancel").textContent = stay;
  switchConfirmedReopen = reopen;
  openPanel("switch-confirm-dialog");
  return new Promise(resolve => {switchConfirmed = resolve;});
}
let switchConfirmedReopen = null;
function confirmSwitchLoss() {
  // Switching replaces the engine and every in-memory snapshot. Ask once
  // when pending changes would be lost; a failed check never blocks switching.
  return api("checkpoints").then(info => {
    const pending = (info.changes || []).length;
    if (!pending) return true;
    return confirmLossDialog({title: "切换项目将清空撤销快照",
      hint: "当前项目有 " + pending + " 处未撤销修改。切换后本会话的文件快照与变更记录会全部清空，且不能恢复。",
      proceed: "仍然切换", stay: "留在当前项目", reopen: "workspace-dialog"});
  }).catch(() => true);
}
function settleSwitchConfirmed(proceed) {
  const done = switchConfirmed, reopen = switchConfirmedReopen;
  switchConfirmed = null; switchConfirmedReopen = null;
  closeDialog($("switch-confirm-dialog"));
  done?.(proceed);
  if (!proceed && reopen) openPanel(reopen);
}
$("switch-confirm-continue").onclick = () => settleSwitchConfirmed(true);
$("switch-confirm-cancel").onclick = () => settleSwitchConfirmed(false);
$("switch-confirm-dialog").addEventListener("close",() => {switchConfirmed?.(false); switchConfirmed = null;});
$("workspace-switch").onclick = async () => {
  const path = $("workspace-entry").value.trim();
  if (!path || $("workspace-switch").disabled) return;
  if (!await confirmSwitchLoss()) return;
  $("workspace-switch").disabled = true; $("workspace-switch-status").textContent = "正在切换项目…";
  try {
    resetAllowlistDiscovery();
    await api("workspace/switch",{path});
    ++historyViewGeneration; archivedSession = null; newSessionRequested = false; confirmedAuto = false; policyConfirmation = false;
    historyData = {revision:0,state:"disconnected",messages:[],can_send:false};
    clearReferences(); await connect(); closeDialog($("workspace-dialog"));
  } catch (error) {$("workspace-switch-status").textContent = error.message;}
  finally {$("workspace-switch").disabled = false;}
};
$("workspace-entry").addEventListener("keydown",event => {
  if (event.key === "Enter" && !event.isComposing) {event.preventDefault(); clearWorkspaceCompletions(); $("workspace-switch").click();}
});
let workspaceCompleteTimer = null, workspaceCompleteGeneration = 0;
function clearWorkspaceCompletions() {
  clearTimeout(workspaceCompleteTimer); ++workspaceCompleteGeneration;
  $("workspace-suggestions").hidden = true; $("workspace-suggestions").replaceChildren();
}
$("workspace-dialog").addEventListener("close",clearWorkspaceCompletions);
$("workspace-entry").addEventListener("input",() => {
  clearWorkspaceCompletions();
  const gen = workspaceCompleteGeneration;
  const prefix = $("workspace-entry").value.trim(), box = $("workspace-suggestions");
  if (!prefix.startsWith("/") && !prefix.startsWith("~") && !/^[A-Za-z]:[\\/]/.test(prefix) && !prefix.startsWith("\\\\")) return;
  workspaceCompleteTimer = setTimeout(async () => {
    try {
      const reply = await api("workspace/complete",{prefix});
      if (gen !== workspaceCompleteGeneration) return;
      box.replaceChildren();
      for (const path of reply.completions || []) {
        const item = document.createElement("button");
        item.type = "button"; item.textContent = path; item.setAttribute("role","option");
        item.onclick = () => {$("workspace-entry").value = path; clearWorkspaceCompletions(); $("workspace-switch").focus();};
        box.append(item);
      }
      box.hidden = !box.childElementCount;
    } catch {if (gen === workspaceCompleteGeneration) box.hidden = true;}
  }, 140);
},false);
$("open-checkpoints").onclick = () => {openPanel("checkpoints-dialog"); void refreshWorkspaceViews(true);};
$("new-session").onclick = async () => {
  if ($("new-session").disabled) return;
  if (bridge) await stop();
  if (bridge) return;
  ++historyViewGeneration; archivedSession = null; $("return-live").hidden = true;
  newSessionRequested = true; controls(); openConnection();
};
$("guide-connect").onclick = openConnection;
$("open-trusted").onclick = async () => {
  openPanel("trusted-dialog");
  const serial = ++discoverySerial, workspace = allowlistWorkspaceRevision;
  expandedPresets = false; renderAllowlistPresets();
  try {
    const reply = await api("trusted/discover");
    if (serial !== discoverySerial || workspace !== allowlistWorkspaceRevision) return;
    renderAllowlistPresets(reply.discovered_commands || []); controls();
  } catch (error) {
    if (serial === discoverySerial && workspace === allowlistWorkspaceRevision) setRuleStatus("allowlist-status",error.message);
  }
};
for (const button of document.querySelectorAll("[data-close-dialog]")) button.onclick = () => closeDialog(button.closest("dialog"));
$("reject-feedback").addEventListener("input",controls);
document.addEventListener("keydown",event => {
  if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || event.isComposing || event.repeat || !ticket) return;
  if (ticket.tool === "remove" || ticket.destructive) {event.preventDefault(); return;}
  if (ticket.tool === "ask_user" || $("execute").disabled) return;
  const target = event.target;
  if (document.querySelector("dialog[open]") || target.matches("input,textarea,[contenteditable=true]") && !review.contains(target)) return;
  event.preventDefault(); void resolveTicket(true);
});
document.addEventListener("keydown",event => {
  if (event.isComposing || event.defaultPrevented || event.repeat) return;
  const mod = event.metaKey || event.ctrlKey;
  if (mod && event.key === "\\") {
    if (document.querySelector("dialog[open]")) return;
    event.preventDefault(); $("toggle-menu").click(); return;
  }
  if (mod && event.key.toLowerCase() === "k") {
    event.preventDefault();
    if ($("quick-dialog").open) closeDialog($("quick-dialog"));
    else if (!document.querySelector("dialog[open]")) showDialog($("quick-dialog"));
    return;
  }
  if (event.key !== "Escape" || document.querySelector("dialog[open]") || document.body.classList.contains("drawer-open")) return;
  if (policyConfirmation) {event.preventDefault(); policyConfirmation = false; controls(); field.focus(); return;}
  if (!ticket || ticket.tool === "ask_user" || $("cancel").disabled) return;
  const target = event.target;
  if (target.matches("input,textarea,[contenteditable=true]") && !review.contains(target)) return;
  event.preventDefault();
  if (target === $("cancel")) void resolveTicket(false);
  else {$("cancel").focus(); feedback("再按 Esc 拒绝此次操作");}
});
for (const button of document.querySelectorAll("[data-quick-action]")) button.onclick = async () => {
  await closeDialog($("quick-dialog"));
  const actions = {workspace:"project-picker",session:"new-session",theme:"theme-toggle",connection:"model-chip"};
  $(actions[button.dataset.quickAction])?.click();
};
let inspectorText = "";
document.addEventListener("desk:inspect",event => {
  const data = event.detail;
  if (!data || typeof data.text !== "string") return;
  inspectorText = data.text; $("inspector-title").textContent = data.title || "完整内容";
  // One plain-text node keeps a large diff readable without thousands of DOM rows.
  $("inspector-content").textContent = ChatView.reviewText(inspectorText);
  openPanel("inspector-dialog");
});
$("inspector-copy").onclick = () => void copyText(inspectorText);
$("inspector-dialog").addEventListener("close",() => {inspectorText = ""; $("inspector-content").textContent = "";});
document.addEventListener("desk:investigate",event => {
  const text = event.detail?.text;
  if (typeof text !== "string" || !text) return;
  if (archivedSession) {feedback("请先返回当前对话，再追查报错"); return;}
  if (field.value.trim()) {feedback("输入框中已有草稿，请先处理后再追查"); field.focus(); return;}
  field.value = text; field.dispatchEvent(new Event("input")); field.focus();
  feedback("已填入真实命令和报错，核对后发送给 Gemini");
});
let theme = "dark";
try {const saved = localStorage.getItem("gemini-local-desk.theme"); if (["system","light","dark"].includes(saved)) theme = saved;} catch {}
function applyTheme() {
  if (theme === "system") document.documentElement.removeAttribute("data-theme"); else document.documentElement.dataset.theme = theme;
  $("theme-toggle").textContent = {system:"跟随系统",light:"浅色模式",dark:"深色模式"}[theme];
}
$("theme-toggle").onclick = () => {
  const dark = theme === "dark" || theme === "system" && matchMedia("(prefers-color-scheme:dark)").matches;
  theme = dark ? "light" : "dark";
  try {localStorage.setItem("gemini-local-desk.theme",theme);} catch {}
  applyTheme();
};
applyTheme();
function railButton(label, subtitle, action) {
  const button = document.createElement("button"), text = document.createElement("span"); button.type = "button"; text.textContent = label; button.append(text);
  if (subtitle) {const hint = document.createElement("small"); hint.textContent = subtitle; button.append(hint);}
  button.onclick = action; return button;
}

let sessionFilter = "", lastSessionList = [], lastCurrentSession = null, renameTarget = null, renaming = false;
function renderSessions() {
  const sessions = $("session-list"); sessions.replaceChildren();
  const needle = sessionFilter.toLowerCase();
  const listed = lastSessionList.filter(item => !needle || (item.title || "").toLowerCase().includes(needle));
  for (const item of listed) {
    const current = item.id === lastCurrentSession;
    const origin = {mac:"Mac App",web:"网页扩展",manual:"手动传递"}[item.kind] || "本机会话";
    const subtitle = origin + (current ? " · 当前会话" : " · 已保存在本机") + (item.parent_id ? " · 续接" : "");
    const row = document.createElement("div"); row.className = "rail-row";
    const button = railButton(item.title || "项目会话",subtitle,async () => {
      if (current) {await $("return-live").onclick(); closeDrawer(); return;}
      const view = ++historyViewGeneration;
      try {
        const history = await api("sessions/history",{id:item.id,before:0});
        if (view !== historyViewGeneration) return;
        archivedSession = item.id; historyPageLoading = false; $("session-earlier").disabled = false;
        historyData = {...history,can_send:false,state:"archived"}; $("return-live").hidden = false; $("export-session").hidden = false; $("session-earlier").hidden = history.next_before == null; renderChat(); closeDrawer();
      }
      catch (error) {feedback(error.message);}
    });
    button.setAttribute("aria-current",String(item.id === archivedSession));
    const rename = document.createElement("button");
    rename.type = "button"; rename.className = "quiet rail-actions"; rename.textContent = "重命名";
    rename.setAttribute("aria-label","重命名会话 " + (item.title || ""));
    rename.onclick = () => {renameTarget = item; $("rename-input").value = item.title || ""; $("rename-status").textContent = ""; openPanel("rename-dialog");};
    row.append(button, rename);
    if (!current) {
      const remove = document.createElement("button");
      remove.type = "button"; remove.className = "quiet rail-actions"; remove.textContent = "删除";
      remove.setAttribute("aria-label","删除会话 " + (item.title || ""));
      remove.onclick = async () => {
        if (!await confirmLossDialog({title: "删除这份会话",
          hint: "将删除「" + (item.title || "项目会话") + "」的本机记录，且不能恢复。",
          proceed: "删除", stay: "取消", reopen: null})) return;
        try {await api("sessions/delete",{id:item.id}); if (archivedSession === item.id) await $("return-live").onclick(); feedback("已删除会话"); await refreshWorkspaceViews(true);}
        catch (error) {feedback(error.message);}
      };
      row.append(remove);
    }
    sessions.append(row);
  }
  if (!sessions.childElementCount) {
    const hint = document.createElement("p"); hint.className = "side-hint";
    hint.textContent = sessionFilter ? "没有匹配的会话" : "暂无历史会话";
    sessions.append(hint);
  }
}
$("session-filter").addEventListener("input",e => {sessionFilter = e.target.value.trim(); renderSessions();});
async function submitRename() {
  if (!renameTarget || renaming) return;
  const target = renameTarget;
  const title = $("rename-input").value.trim();
  $("rename-status").textContent = "";
  renaming = true; $("rename-confirm").disabled = $("rename-cancel").disabled = $("rename-input").disabled = true;
  try {
    await api("sessions/rename",{id:target.id,title});
    if (archivedSession === target.id && historyData.session) historyData.session.title = title;
    feedback("已重命名会话"); renameTarget = null;
    await closeDialog($("rename-dialog")); await refreshWorkspaceViews(true);
  } catch (error) {$("rename-status").textContent = error.message;}
  finally {renaming = false; $("rename-confirm").disabled = $("rename-cancel").disabled = $("rename-input").disabled = false;}
}
$("rename-confirm").onclick = () => {void submitRename();};
$("rename-cancel").onclick = () => {renameTarget = null; closeDialog($("rename-dialog"));};
$("rename-dialog").addEventListener("cancel",event => {if (renaming) event.preventDefault(); else renameTarget = null;});
$("rename-input").addEventListener("keydown",e => {
  if (e.key === "Enter" && !e.isComposing && !$("rename-confirm").disabled) {e.preventDefault(); void submitRename();}
});
$("export-session").onclick = async () => {
  if (!archivedSession || $("export-session").disabled) return;
  const id = archivedSession, view = historyViewGeneration;
  $("export-session").disabled = true;
  try {
    const history = await api("sessions/history",{id});
    if (archivedSession !== id || view !== historyViewGeneration) return;
    const lines = [];
    if (history.truncated) lines.push("> 本机记录已达到保存上限；以下为实际保留的内容。");
    for (const row of history.messages || []) {
      if (row.role === "user") lines.push("### 我\n\n" + row.text);
      else if (row.role === "assistant") lines.push("### Gemini\n\n" + row.text);
      else if (row.role === "tool") lines.push("**工具 " + (row.tool || "") + (row.title ? " · " + row.title : "") + "**"
        + (row.result ? "\n\n```json\n" + row.result + "\n```" : ""));
      else if (row.role === "system") lines.push("> " + row.text);
    }
    await copyText("# " + (history.session?.title || "项目会话") + "\n\n" + lines.join("\n\n---\n\n"));
  } catch (error) {feedback(error.message);}
  finally {$("export-session").disabled = false;}
};

async function refreshWorkspaceViews(force = false) {
  if (!ready || workspaceRefreshing || !force && Date.now() < workspaceRefreshAt) return;
  const workspaceRevision = allowlistWorkspaceRevision;
  workspaceRefreshing = true; workspaceRefreshAt = Date.now() + 4000;
  const results = await Promise.allSettled([api("workspaces"),api("checkpoints")]);
  try {
    if (workspaceRevision !== allowlistWorkspaceRevision) return;
    if (results[0].status === "fulfilled") {
      const info = results[0].value, workspaces = $("recent-workspaces"), sessions = $("session-list");
      const signature = JSON.stringify(info);
      if (workspaces.dataset.signature !== signature) {
        workspaces.dataset.signature = signature; workspaces.replaceChildren(); sessions.replaceChildren();
        for (const item of info.workspaces || []) {
          if (item.current) continue;
          const row = document.createElement("div"); row.className = "rail-row";
          const forget = document.createElement("button");
          forget.type = "button"; forget.className = "quiet rail-actions"; forget.textContent = "移除记录";
          forget.setAttribute("aria-label","移除 " + item.name + " 的本机记录");
          forget.onclick = async () => {
            if (!await confirmLossDialog({title: "移除项目本机记录",
              hint: "将删除 " + item.name + " 保存的全部本机会话记录，且不能恢复。项目文件不受影响。",
              proceed: "移除记录", stay: "保留", reopen: "workspace-dialog"})) return;
            try {await api("workspaces/forget",{path:item.path}); feedback("已移除该项目的本机记录"); await refreshWorkspaceViews(true);}
            catch (error) {feedback(error.message);}
          };
          row.append(railButton(item.name,item.path,async () => {
            if (!await confirmSwitchLoss()) return;
            try {resetAllowlistDiscovery(); await api("workspace/switch",{path:item.path}); ++historyViewGeneration; archivedSession = null; confirmedAuto = false; policyConfirmation = false; newSessionRequested = false; historyData = {revision:0,state:"disconnected",messages:[],can_send:false}; selectedReferences = []; renderReferences(); await connect(); closeDialog($("workspace-dialog"));}
            catch (error) {feedback(error.message);}
          }), forget);
          workspaces.append(row);
        }
        lastSessionList = info.sessions || [];
        lastCurrentSession = info.current_session;
        renderSessions();
        if (info.warning) feedback(info.warning);
      }
    }
    if (results[1].status === "fulfilled") {
      const info = results[1].value, box = $("changed-files"), signature = JSON.stringify(info);
      if (info.usage) {
        const mib = value => (value / (1024 * 1024)).toFixed(1);
        const meter = $("checkpoint-usage");
        meter.hidden = !(info.usage.count || info.usage.used_bytes);
        meter.textContent = "快照用量 " + mib(info.usage.used_bytes) + " / " + mib(info.usage.budget_bytes)
          + " MiB · " + info.usage.count + " / " + info.usage.max_count + " 项，用完后本会话不能再修改文件。";
      }
      const steps = info.checkpoints || [], timeline = $("checkpoint-timeline");
      timeline.hidden = !steps.length;
      const stepBox = $("checkpoint-steps"), stepSignature = JSON.stringify(steps);
      if (stepBox.dataset.signature !== stepSignature) {
        stepBox.dataset.signature = stepSignature; stepBox.replaceChildren();
        const labels = {write: "写入", edit: "编辑", move: "移动", remove: "删除"};
        [...steps].reverse().forEach((step, at) => {
          const number = steps.length - at;
          const button = railButton("第 " + number + " 步 · " + (labels[step.tool] || step.tool),
            (step.paths || []).join("、") + (step.undone ? " · 已撤销" : ""),
            () => {void undoChange(step.id);});
          button.dataset.undoCheckpoint = step.id;
          button.dataset.undone = String(!!step.undone);
          button.disabled = !!step.undone || !!archivedSession;
          stepBox.append(button);
        });
      }
      if (box.dataset.signature !== signature) {
        box.dataset.signature = signature; box.replaceChildren();
        for (const change of info.changes || []) {
          const entry = document.createElement("div"); entry.className = "checkpoint-row";
          const button = railButton(change.path,`+${change.added || 0} −${change.removed || 0}`,async () => {
            const findRow = () => [...$("messages").querySelectorAll("[data-undo-checkpoint]")].find(button => button.dataset.undoCheckpoint === change.checkpoint_id)?.closest("article");
            if (!findRow() && !archivedSession) await refresh();
            await closeDialog($("checkpoints-dialog"));
            const row = findRow();
            if (row) {const group = row.closest(".readonly-group"); if (group) group.open = true; row.querySelector("details").open = true; row.scrollIntoView({block:"center"}); row.querySelector("summary")?.focus({preventScroll:true}); closeDrawer();}
            else feedback("这项变更的时间线记录暂不可用。回退请在快照面板中明确选择。");
          });
          const undo = document.createElement("button"); undo.type = "button"; undo.className = "quiet"; undo.textContent = "回退此步";
          undo.dataset.undoCheckpoint = change.checkpoint_id; undo.disabled = !!archivedSession;
          undo.setAttribute("aria-label","回退 " + change.path + " 的这次修改"); undo.onclick = () => {if (!undo.disabled) void undoChange(change.checkpoint_id);};
          entry.append(button,undo); box.append(entry);
        }
        if (!box.childElementCount) {const hint = document.createElement("p"); hint.className = "side-hint"; hint.textContent = "本轮没有未撤销的文件修改"; box.append(hint);}
        const pending = (info.checkpoints || []).filter(item => !item.undone);
        $("undo-all").hidden = !pending.length;
        $("undo-all").disabled = !!archivedSession;
        $("undo-all").onclick = () => undoChange(null);
        const undone = new Set((info.checkpoints || []).filter(item => item.undone).map(item => item.id));
        for (const button of $("messages").querySelectorAll("[data-undo-checkpoint]")) {button.disabled = undone.has(button.dataset.undoCheckpoint); if (button.disabled) button.textContent = "✓ 已撤销";}
      }
    }
  } finally {workspaceRefreshing = false; controls();}
}
$("return-live").onclick = async () => {++historyViewGeneration; archivedSession = null; historyPageLoading = false; $("session-earlier").disabled = false; $("return-live").hidden = true; $("export-session").hidden = true; $("session-earlier").hidden = true; historyData = {revision:0,state:"disconnected",messages:[],can_send:false}; renderChat(); await refresh();};
$("session-earlier").onclick = async () => {
  if (!archivedSession || historyData.next_before == null || historyPageLoading) return;
  const id = archivedSession, view = historyViewGeneration;
  historyPageLoading = true; $("session-earlier").disabled = true;
  try {
    const page = await api("sessions/history",{id,before:historyData.next_before});
    if (id !== archivedSession || view !== historyViewGeneration) return;
    historyData.messages = [...page.messages, ...historyData.messages];
    historyData.next_before = page.next_before ?? null;
    $("session-earlier").hidden = historyData.next_before == null;
    renderChat();
  } catch (error) {if (view === historyViewGeneration) feedback(error.message);}
  finally {if (view === historyViewGeneration) {historyPageLoading = false; $("session-earlier").disabled = false;}}
};
async function undoChange(id) {
  if (archivedSession) {feedback("请先返回当前对话，再撤销修改"); return false;}
  try {
    const result = await api(id ? "checkpoints/undo" : "checkpoints/undo_all",id ? {id} : {});
    if (result.status === "conflict") {
      undoPreview = result.preview_id; $("undo-title").textContent = result.title || "文件已有新改动";
      ChatView.detail($("undo-preview"),"edit",result.detail,result.hunks); $("undo-status").textContent = ""; $("undo-apply-remaining").checked = false; openPanel("undo-dialog"); return false;
    }
    feedback("已撤销修改，下次提问会同步本机状态"); void refreshWorkspaceViews(true); return true;
  } catch (error) {feedback(error.message); return false;}
}
$("messages").addEventListener("click",event => {const button = event.target.closest("[data-undo-checkpoint]"); if (button && !button.disabled) void undoChange(button.dataset.undoCheckpoint);});
$("undo-confirm").onclick = async () => {
  if (!undoPreview || $("undo-confirm").disabled) return; $("undo-confirm").disabled = $("undo-cancel").disabled = $("undo-close").disabled = true;
  try {let result = await api("execute",{id:undoPreview});
    // One explicit approval may settle the whole remaining chain on request;
    // each step still goes through the same server-side review.
    while (result.status === "conflict" && $("undo-apply-remaining").checked) {
      result = await api("execute",{id:result.preview_id});
    }
    if (result.status === "conflict") {undoPreview = result.preview_id; $("undo-title").textContent = result.title || "下一处文件已有新改动"; ChatView.detail($("undo-preview"),"edit",result.detail,result.hunks); $("undo-status").textContent = "已撤销前面已确认的修改，请继续核对这一处。";}
    else {if (result.result?.error) throw new Error(result.result.error); undoPreview = null; $("undo-apply-remaining").checked = false; closeDialog($("undo-dialog")); feedback("已按预览回退文件"); void refreshWorkspaceViews(true);}}
  catch (error) {$("undo-status").textContent = error.message; undoPreview = null;}
  finally {$("undo-confirm").disabled = $("undo-cancel").disabled = $("undo-close").disabled = false;}
};
async function cancelUndo() {
  if ($("undo-confirm").disabled) return;
  $("undo-confirm").disabled = $("undo-cancel").disabled = $("undo-close").disabled = true;
  try {
    if (undoPreview) {try {await api("cancel",{id:undoPreview});} catch {} undoPreview = null;}
    $("undo-apply-remaining").checked = false;
    await closeDialog($("undo-dialog"));
  } finally {$("undo-confirm").disabled = $("undo-cancel").disabled = $("undo-close").disabled = false;}
}
$("undo-cancel").onclick = $("undo-close").onclick = cancelUndo; $("undo-dialog").oncancel = event => {event.preventDefault(); void cancelUndo();};
function renderReferences() {
  const box = $("reference-chips"); box.replaceChildren();
  for (const path of selectedReferences) {
    const chip = document.createElement("span"), label = document.createElement("span"), remove = document.createElement("button");
    chip.className = "reference-chip"; chip.dataset.path = path; label.textContent = path; remove.type = "button"; remove.textContent = "×"; remove.setAttribute("aria-label","移除引用 " + path);
    remove.onclick = () => {selectedReferences = selectedReferences.filter(item => item !== path); renderReferences(); field.focus();}; chip.append(label,remove); box.append(chip);
  }
}
function closeReferences() {$("reference-suggestions").hidden = true; referenceMatches = []; field.removeAttribute("aria-activedescendant"); field.setAttribute("aria-expanded","false");}
function chooseReference(index) {
  const entry = referenceMatches[index]; if (!entry || !referenceRange) return;
  if (selectedReferences.length >= 5 && !selectedReferences.includes(entry.path)) {feedback("每条消息最多引用 5 项"); return;}
  if (!selectedReferences.includes(entry.path)) selectedReferences.push(entry.path);
  field.setRangeText("",referenceRange.start,referenceRange.end,"end"); closeReferences(); renderReferences(); resizeField(); field.focus();
}
function drawSuggestions() {
  const box = $("reference-suggestions"); box.replaceChildren();
  for (const [index,entry] of referenceMatches.entries()) {
    const button = document.createElement("button"); button.type = "button"; button.id = "reference-option-" + index; button.setAttribute("role","option"); button.setAttribute("aria-selected",String(index === referenceIndex)); button.textContent = (entry.type === "dir" ? "▸ " : "") + entry.path; button.onclick = () => chooseReference(index); box.append(button);
  }
  box.hidden = !referenceMatches.length; field.setAttribute("aria-expanded",String(!box.hidden));
  if (!box.hidden) {field.setAttribute("aria-controls",box.id); field.setAttribute("aria-activedescendant","reference-option-" + referenceIndex);}
}
field.addEventListener("input",() => {
  clearTimeout(referenceTimer); const cursor = field.selectionStart, prefix = field.value.slice(0,cursor), match = /(?:^|\s)@([^\s@]*)$/.exec(prefix), gen = ++referenceGeneration;
  if (!match) {closeReferences(); return;}
  referenceRange = {start:cursor - match[1].length - 1,end:cursor};
  referenceTimer = setTimeout(async () => {
    try {const result = await api("workspace/suggest",{query:match[1]}); if (gen !== referenceGeneration) return; referenceMatches = (result.entries || []).slice(0,8); referenceIndex = 0; drawSuggestions();}
    catch {if (gen === referenceGeneration) closeReferences();}
  },120);
});
field.addEventListener("keydown",event => {
  if ($("reference-suggestions").hidden || event.isComposing) return;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {event.preventDefault(); event.stopImmediatePropagation(); referenceIndex = (referenceIndex + (event.key === "ArrowDown" ? 1 : -1) + referenceMatches.length) % referenceMatches.length; drawSuggestions();}
  else if (["Enter","Tab"].includes(event.key)) {event.preventDefault(); event.stopImmediatePropagation(); chooseReference(referenceIndex);}
  else if (event.key === "Escape") {event.preventDefault(); closeReferences();}
},true);
function outgoingReferences() {return [...new Set(selectedReferences)];}
function clearReferences() {selectedReferences = []; renderReferences(); closeReferences();}
async function previewHandoff() {
  $("handoff-status").textContent = "正在核对本机会话…";
  const body = {next_goal:$("handoff-goal").value};
  if (archivedSession) body.session_id = archivedSession;
  try {const result = await api("handoff/preview",body); $("handoff-preview").textContent = typeof result.summary === "string" ? result.summary : JSON.stringify(result.summary || result,null,2); $("handoff-status").textContent = "";}
  catch (error) {$("handoff-status").textContent = error.message;}
}
$("open-handoff").onclick = () => {void openPanel("handoff-dialog"); void previewHandoff();};
$("handoff-refresh").onclick = previewHandoff;
$("handoff-confirm").onclick = async () => {
  $("handoff-confirm").disabled = true;
  const body = {next_goal:$("handoff-goal").value};
  if (archivedSession) body.session_id = archivedSession;
  try {await api("handoff/prepare",body); ++historyViewGeneration; archivedSession = null; closeDialog($("handoff-dialog")); await refresh(); openConnection(); feedback("交接摘要已准备，请先打开新的空白 Gemini 聊天再连接");}
  catch (error) {$("handoff-status").textContent = error.message;}
  finally {$("handoff-confirm").disabled = false;}
};

const conversationBar = document.querySelector(".conversation-bar");
if (conversationBar) {
  const syncHeaderScroll = () => conversationBar.classList.toggle("is-scrolled", scroller.scrollTop > 4);
  scroller.addEventListener("scroll", syncHeaderScroll, {passive: true});
  syncHeaderScroll();
}

bindDialogDismissal();
let pollTimer = null, sseConnected = false, sseController = null, sseRetryTimer = null, sseRefreshTimer = null;
function scheduleRefresh() {
  clearTimeout(pollTimer);
  const delay = activeCommand ? (sseConnected ? 900 : 450)
    : (sseConnected ? (document.hidden && !bridge ? 12000 : 5000)
      : (document.hidden && !bridge ? 4000 : 1200));
  pollTimer = setTimeout(async () => {
    try {await refresh();}
    finally {scheduleRefresh();}
  }, delay);
}
function triggerSseRefresh() {
  if (sseRefreshTimer) return;
  sseRefreshTimer = setTimeout(() => {
    sseRefreshTimer = null;
    if (ready) void refresh();
  }, 100);
}
async function startEventStream(backoff = 3000) {
  if (!token || sseController) return;
  const controller = sseController = new AbortController();
  try {
    const response = await fetch("/api/events", {
      method: "GET",
      headers: {"X-Desk-Token": token},
      cache: "no-store",
      signal: controller.signal
    });
    if (!response.ok || !response.body) throw new Error("SSE unavailable");
    sseConnected = true;
    backoff = 3000;
    scheduleRefresh();
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      if (buffer.includes("\n\n")) {
        const chunks = buffer.split("\n\n");
        buffer = chunks.pop() || "";
        if (chunks.some(chunk => chunk.includes("data:"))) triggerSseRefresh();
      }
    }
  } catch { /* Adaptive polling continues seamlessly while SSE reconnects. */ }
  finally {
    if (sseController === controller) sseController = null;
    sseConnected = false;
    scheduleRefresh();
    if (token && !sseRetryTimer) {
      sseRetryTimer = setTimeout(() => {
        sseRetryTimer = null;
        void startEventStream(Math.min(backoff * 2, 15000));
      }, backoff);
    }
  }
}
window.addEventListener("pagehide", () => { sseController?.abort(); });
document.addEventListener("visibilitychange",() => {if (!document.hidden) {scheduleRefresh(); if (ready) void refresh();}});
scheduleRefresh();
void connect().then(() => {if (ready) void startEventStream();});
