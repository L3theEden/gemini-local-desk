import {deskPage} from "./pages.js";
const context = document.getElementById("context"), feedback = document.getElementById("feedback"), button = document.getElementById("connect");
let tab, desk, active;
async function pageCall(tabId, func, args) {
  const [frame] = await chrome.scripting.executeScript({target:{tabId},func,args});
  if (!frame?.result || frame.result.error) throw Error(frame?.result?.error || "工作台尚未就绪，请先打开本次启动的工作台。");
  return frame.result;
}
async function initialize() {
  [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  ({desk,active} = await chrome.storage.session.get(["desk","active"]));
  if (active) {context.textContent = "聊天已连接，工具按工作台设置执行。"; button.textContent = "断开自动往返"; button.disabled = false; return;}
  const url = new URL(tab?.url || "about:blank");
  if (url.protocol === "http:" && url.hostname === "127.0.0.1" && url.pathname === "/" && !url.search) {
    await pageCall(tab.id,deskPage,[url.origin,"pair"]);
    desk = {tabId:tab.id,origin:url.origin}; await chrome.storage.session.set({desk});
    context.textContent = "工作台已就绪。在 Gemini 空白聊天页打开扩展即可绑定。"; button.disabled = true; return;
  }
  if (!desk) {context.textContent = "未检测到工作台。请先打开本机工作台标签页。"; button.disabled = true; return;}
  if (url.origin !== "https://gemini.google.com" || !/^\/(?:u\/\d+\/)?(?:app|gem)(?:\/|$)/.test(url.pathname)) {
    context.textContent = "工作台已就绪。请切换到 Gemini 官方普通聊天。"; button.disabled = true; return;
  }
  await pageCall(desk.tabId,deskPage,[desk.origin,"setup"]);
  context.textContent = "工作台已就绪。绑定当前空白聊天后返回工作台提问。"; button.disabled = false;
}
button.onclick = async () => {
  if (button.disabled) return;
  button.disabled = true; feedback.textContent = "";
  try {
    const action = active ? "stop" : "start", url = new URL(tab.url);
    const setup = active ? null : await pageCall(desk.tabId,deskPage,[desk.origin,"setup"]);
    const result = await chrome.runtime.sendMessage({command:action,tabId:tab.id,path:url.pathname,...(setup ? {question:setup.question,desk} : {})});
    if (result?.error || !result?.data?.ok) throw Error(result?.error || "连接未响应。");
    if (action === "start") {
      const target = await chrome.tabs.get(desk.tabId);
      await chrome.tabs.update(target.id,{active:true}); await chrome.windows.update(target.windowId,{focused:true}); window.close();
    } else {await initialize(); feedback.textContent = "已断开自动往返。";}
  } catch (error) {feedback.textContent = error.message; feedback.dataset.error = "true"; button.disabled = false;}
};
initialize().catch(error => {context.textContent = error.message; feedback.dataset.error = "true";});
