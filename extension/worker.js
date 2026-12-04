import { bridgePage, deskPage } from "./pages.js";

const store = chrome.storage.session;
const chatPath = /^\/(?:u\/\d+\/)?(?:app|gem)(?:\/|$)/;
const popupURL = chrome.runtime.getURL("popup.html");
let starting = false;

async function deskCall(desk, action, body) {
  const [frame] = await chrome.scripting.executeScript({
    target: {tabId: desk.tabId}, func: bridgePage, args: [desk.origin, action, body]
  });
  if (!frame?.result || frame.result.error) throw Error(frame?.result?.error || "工作台未响应。");
  return frame.result.data;
}

async function stop(id, reason, manual = false) {
  const {active} = await store.get("active");
  if (!active || active.bridge !== id) return;
  await store.remove("active");
  await store.set({lastStop: reason});
  await Promise.allSettled([
    chrome.tabs.sendMessage(active.tabId, {command: "stop", bridge: id}),
    deskCall(active.desk, "stop", manual ? {bridge: id} : {bridge: id, reason}),
    chrome.action.setBadgeText({text: "", tabId: active.tabId})
  ]);
}

async function start(tabId, expectedPath, question, expectedDesk) {
  if (starting) throw Error("正在启动连接。");
  starting = true;
  let active;
  try {
    const {desk, active: previous} = await store.get(["desk", "active"]);
    if (previous) throw Error("已有聊天连接，请先停止。");
    if (!desk || desk.tabId !== expectedDesk?.tabId || desk.origin !== expectedDesk?.origin) {
      throw Error("工作台配对已变更，请重新打开扩展。");
    }
    if (typeof question !== "string" || [...question].length > 2000) throw Error("第一个问题最多可写 2,000 个字符。");
    const tab = await chrome.tabs.get(tabId);
    const url = new URL(tab.url);
    if (url.origin !== "https://gemini.google.com" || url.pathname !== expectedPath ||
        !chatPath.test(url.pathname)) throw Error("请从目标 Gemini 聊天页启动。");
    await chrome.scripting.executeScript({target: {tabId}, files: ["watcher.js"]});
    const ready = await chrome.tabs.sendMessage(tabId, {command: "check", path: expectedPath});
    if (!ready?.ok) throw Error(ready?.error || "无法识别聊天编辑器。");
    const opened = await deskCall(desk, "start", question ? {kind: "web", question} : {kind: "web"});
    active = {tabId, desk, bridge: opened.id};
    await store.set({active, pairedChat: {tabId, path:expectedPath, desk}, lastStop: ""});
    const response = await chrome.tabs.sendMessage(tabId, {
      command: "start", bridge: opened.id, path: expectedPath, prompt: opened.prompt, questionId: opened.question_id
    });
    if (!response?.ok) throw Error(response?.error || "聊天未能启动。");
    await chrome.action.setBadgeText({text: "ON", tabId});
    return {ok: true};
  } catch (error) {
    if (active) await stop(active.bridge, error.message);
    throw error;
  } finally { starting = false; }
}

async function handle(message, sender) {
  if (sender.id !== chrome.runtime.id) throw Error("未知消息来源。");
  const {active, desk, pairedChat} = await store.get(["active", "desk", "pairedChat"]);
  if (message.command === "desk-control") {
    if (sender.tab?.id !== desk?.tabId || sender.frameId !== 0 || new URL(sender.url).origin !== desk.origin ||
        new URL(sender.url).pathname !== "/" || new URL(sender.url).search) throw Error("工作台配对已失效。");
    const tab = pairedChat && await chrome.tabs.get(pairedChat.tabId).catch(() => null);
    const url = new URL(tab?.url || "about:blank");
    const paired = !!pairedChat && pairedChat.desk.tabId === desk.tabId && pairedChat.desk.origin === desk.origin &&
      url.origin === "https://gemini.google.com" && url.pathname === pairedChat.path;
    if (message.action === "availability") return {paired};
    if (message.action !== "start" || !paired) throw Error("请在目标 Gemini 聊天页点扩展并配对此聊天。");
    return start(tab.id, url.pathname, message.question, desk);
  }
  if (sender.url === popupURL) {
    if (message.command === "start") return start(message.tabId, message.path, message.question, message.desk);
    if (message.command === "stop" && active) await stop(active.bridge, "已手动停止。", true);
    return {ok: true};
  }
  if (!active || active.tabId !== sender.tab?.id || active.bridge !== message.bridge ||
      sender.frameId !== 0 || new URL(sender.url).origin !== "https://gemini.google.com") {
    throw Error("连接已结束。");
  }
  if (message.command === "bound") {
    const url = new URL(sender.url);
    if (chatPath.test(message.path) && url.origin === "https://gemini.google.com" && (await chrome.tabs.get(active.tabId)).url?.split(/[?#]/)[0] === url.origin + message.path) {
      await store.set({pairedChat: {tabId:active.tabId, path:message.path, desk:active.desk}});
    }
    return {ok: true};
  }
  if (message.command === "end") {
    await stop(active.bridge, message.reason || "聊天观察已停止。");
    return {ok: true};
  }
  const body = {bridge: active.bridge};
  switch (message.command) {
    case "classify": body.text = message.text; break;
    case "answer":
      body.id = message.id; body.text = message.text;
      if (message.command_candidate === true) body.command_candidate = true;
      if (message.tool_candidate === true) body.tool_candidate = true;
      break;
    case "request": body.id = message.id; body.text = message.text; break;
    case "delivered":
    case "ack": body.id = message.id; break;
    case "activity":
      body.state = message.state;
      if (message.id) body.id = message.id;
      if (message.text) body.text = message.text;
      break;
    case "status": break;
    default: throw Error("未知操作。");
  }
  return deskCall(active.desk, message.command, body);
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  handle(message, sender).then(data => respond({data}), error => respond({error: error.message}));
  return true;
});
chrome.tabs.onRemoved.addListener(async tabId => {
  const {active, desk, pairedChat} = await store.get(["active", "desk", "pairedChat"]);
  if (active && [active.tabId, active.desk.tabId].includes(tabId)) {
    await stop(active.bridge, "聊天或工作台已关闭。");
  }
  if (desk?.tabId === tabId) await store.remove("desk");
  if (pairedChat?.tabId === tabId || pairedChat?.desk.tabId === tabId) await store.remove("pairedChat");
});
chrome.tabs.onUpdated.addListener(async (tabId, change) => {
  if (change.status !== "complete" || starting) return;
  const {active, desk} = await store.get(["active", "desk"]);
  if (desk?.tabId === tabId) {
    await chrome.scripting.executeScript({target:{tabId}, func:deskPage, args:[desk.origin, "restore"]}).catch(() => {});
  }
  if (active?.tabId !== tabId) return;
  const live = await chrome.tabs.sendMessage(tabId, {command: "ping", bridge: active.bridge}).catch(() => null);
  if (!live?.ok) await stop(active.bridge, "聊天页面已重新加载。");
});
