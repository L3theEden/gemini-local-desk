import { deskPage, geminiPage } from "./pages.js";

const context = document.getElementById("context");
const feedback = document.getElementById("feedback");
const buttons = [...document.querySelectorAll("button[data-action]")];
const question = document.getElementById("question");
const example = document.getElementById("example");

function updateQuestion() {
  const value = question.value.trim();
  question.setCustomValidity([...value].length > 2000 ? "第一个问题最多可写 2,000 个字符。" : "");
  example.hidden = !!value;
  document.getElementById("start").textContent = value ? "连接并提问" : "连接聊天";
}
question.addEventListener("input", updateQuestion);
example.addEventListener("click", () => {
  question.value = example.textContent;
  updateQuestion();
  question.focus();
});
let tab;
let pageUrl;
let desk;

function tell(message, error = false) {
  feedback.textContent = message;
  feedback.toggleAttribute("data-error", error);
}

async function pageCall(tabId, func, args) {
  let frames;
  try {
    frames = await chrome.scripting.executeScript({ target: { tabId }, func, args });
  } catch {
    throw new Error("页面已关闭、切换或未授权。请在已打开的工作台重新配对，然后在 Gemini 聊天页打开扩展。");
  }
  const message = frames[0]?.result;
  if (!message || message.error) throw new Error(message?.error || "页面未响应，请重新打开扩展。");
  return message;
}

async function initialize() {
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  pageUrl = new URL(tab?.url || "about:blank");
  const state = await chrome.storage.session.get(["desk", "active", "lastStop"]);
  desk = state.desk;
  document.getElementById("stop").hidden = !state.active;
  if (state.active) {
    const live = await chrome.tabs.sendMessage(state.active.tabId, {command:"ping", bridge:state.active.bridge}).catch(() => null);
    if (live?.modalWaiting) context.textContent = "Gemini 有弹窗待处理。关闭弹窗后会继续当前轮次，最多等待两分钟。";
    else context.textContent = state.active.tabId === tab.id
      ? "本聊天已连接。工具按工作台设置执行，结果会自动发回这里。"
      : "已有聊天正在自动往返。";
    document.getElementById("desk").hidden = true;
    document.getElementById("chat").hidden = true;
    return;
  }
  if (state.lastStop) tell(state.lastStop);
  if (pageUrl.protocol === "http:" && pageUrl.hostname === "127.0.0.1" &&
      pageUrl.pathname === "/" && !pageUrl.search) {
    document.getElementById("desk").hidden = false;
    context.textContent = desk?.tabId === tab.id && desk.origin === pageUrl.origin
      ? "此工作台已配对。可在 Gemini 聊天页打开扩展。" : "将当前标签页用于接收工具请求。";
  } else if (pageUrl.origin === "https://gemini.google.com" &&
      /^\/(?:u\/\d+\/)?(?:app|gem)(?:\/|$)/.test(pageUrl.pathname)) {
    context.textContent = desk ? "已配对 " + desk.origin : "请先在本机工作台打开扩展并配对。";
    if (desk) {
      const setup = await pageCall(desk.tabId, deskPage, [desk.origin, "setup"]);
      question.value = setup.question;
      document.getElementById("project-info").textContent = setup.policyHint;
      updateQuestion();
    }
    document.getElementById("chat").hidden = !desk;
  } else {
    context.textContent = "请在本机工作台或 Gemini 官方聊天页面打开扩展。";
  }
}

async function act(action) {
  if (action === "start" || action === "stop") {
    if (action === "start" && !question.reportValidity()) return;
    const result = await chrome.runtime.sendMessage({
      command: action, tabId: tab.id, path: pageUrl.pathname,
      ...(action === "start" ? {question: question.value.trim(), desk} : {})
    });
    if (result?.error || !result?.data?.ok) throw Error(result?.error || "连接未响应。");
    await initialize();
    tell(action === "start"
      ? (question.value.trim() ? "问题已随连接发送，自动往返已开启。" : "自动往返已开启，可直接在聊天中提问。")
      : "已停止自动往返。");
    return;
  }
  if (action === "pair") {
    await pageCall(tab.id, deskPage, [pageUrl.origin, "pair"]);
    desk = { tabId: tab.id, origin: pageUrl.origin };
    await chrome.storage.session.set({ desk });
    context.textContent = "已配对 " + desk.origin;
    tell("请在 Gemini 聊天页面打开扩展。");
    return;
  }
  if (!desk) throw new Error("请先配对工作台。");
  if (action === "pair-chat") {
    await pageCall(tab.id, geminiPage, [pageUrl.pathname, "pair"]);
    await chrome.storage.session.set({pairedChat:{tabId:tab.id, path:pageUrl.pathname, desk}});
    await pageCall(desk.tabId, deskPage, [desk.origin, "pair"]);
    tell("已配对此聊天，可返回工作台连接。");
    return;
  }
  if (action === "request") {
    const { text } = await pageCall(tab.id, geminiPage, [pageUrl.pathname, "selection"]);
    await pageCall(desk.tabId, deskPage, [desk.origin, "preview", text]);
    const target = await chrome.tabs.get(desk.tabId);
    await Promise.all([
      chrome.tabs.update(target.id, { active: true }),
      chrome.windows.update(target.windowId, { focused: true })
    ]);
    return;
  }
  const { text } = await pageCall(desk.tabId, deskPage, [desk.origin, action]);
  await pageCall(tab.id, geminiPage, [pageUrl.pathname, "insert", text]);
  tell("已插入聊天草稿，请检查后发送。");
}

buttons.forEach(button => button.addEventListener("click", async () => {
  buttons.forEach(item => { item.disabled = true; });
  tell("");
  try {
    await act(button.dataset.action);
  } catch (error) {
    tell(error.message, true);
  } finally {
    buttons.forEach(item => { item.disabled = false; });
  }
}));
initialize().catch(error => tell(error.message || "浏览器未能读取当前页面。", true));
