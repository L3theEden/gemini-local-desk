"use strict";

function createMacPairing(api, connected, view={open:dialog=>dialog.showModal(),close:dialog=>dialog.close()}) {
  const get = id => document.getElementById("mac-pair-" + id);
  const dialog = get("dialog"), prompt = get("prompt"), status = get("status"), finish = get("finish");
  const copy = get("copy"), renew = get("renew"), close = get("close"), deadline = get("deadline");
  let id = null, expires = 0, timer, busy = false, uncertain = false, generation = 0;
  function controls() {
    const expired = !!id && Date.now() >= expires;
    copy.disabled = busy || !id || expired;
    finish.disabled = busy || !id || (expired && !uncertain);
    renew.hidden = busy;
    renew.textContent = id && !expired ? "换一条配对消息" : "获取配对消息";
  }
  function expire() {
    if (!busy && !uncertain) status.textContent = "配对码已过期。请获取新的配对消息，再发到原聊天。";
    controls();
  }
  async function begin(replace=null) {
    if (busy) return;
    const current = generation;
    busy = true; id = null; uncertain = false; clearTimeout(timer);
    prompt.value = ""; deadline.textContent = ""; status.textContent = "正在获取配对消息…"; controls();
    try {
      const data = await api("bridge/pair/begin",replace ? {replace} : {});
      if (current !== generation) return;
      id = data.id; prompt.value = data.prompt; expires = Date.now() + data.expires_in * 1000;
      deadline.textContent = "有效至 " + new Date(expires).toLocaleTimeString();
      status.textContent = replace ? "请将这条新的配对消息在目标 App 聊天中发送一次，等 Gemini 回显新码。" : "";
      timer = setTimeout(expire,Math.max(0,expires - Date.now()));
    } catch (error) {if (current === generation) status.textContent = error.message + " 可以再次获取配对消息。";}
    finally {if (current === generation) {busy = false; controls();}}
  }
  copy.onclick = async () => {
    try {await navigator.clipboard.writeText(prompt.value); status.textContent = "已复制。请在原 App 聊天中手动粘贴并发送。";}
    catch {prompt.focus(); prompt.select(); status.textContent = "请手动复制已选中的消息，在原 App 聊天中粘贴并发送。";}
  };
  finish.onclick = async () => {
    if (busy || !id || finish.disabled) return;
    const current = generation;
    busy = true; controls(); status.textContent = "正在核对 Mac App 中的配对码…";
    let result;
    try {result = await api("bridge/pair/finish",{id});}
    catch (error) {
      if (current !== generation) return;
      uncertain = !error.status || error.status >= 500;
      if (error.status === 410) expires = 0;
      const duplicate = /重复|唯一|多组/.test(error.message);
      const next = error.status === 410 ? "请获取新的配对消息并在原聊天中发送。" :
        uncertain ? "可再点“完成配对”核对同一次连接。" :
        duplicate ? "如果同一条配对消息发过多次，请点“换一条配对消息”，把新消息发送一次。" :
        "请切回目标聊天，核对最新回复是否只有本次验证码。等回复完整后再点“完成配对”，也可以换一条配对消息。";
      status.textContent = error.message + " " + next;
    } finally {if (current === generation) {busy = false; controls();}}
    if (result && current === generation) {await view.close(dialog); await connected(result);}
  };
  function dismiss() {generation++; void view.close(dialog);}
  close.onclick = dismiss;
  dialog.oncancel = event => {event.preventDefault(); dismiss();};
  dialog.onclose = () => {
    generation++; clearTimeout(timer); id = null; expires = 0; uncertain = busy = false;
    prompt.value = ""; status.textContent = ""; deadline.textContent = "";
  };
  renew.onclick = () => begin(id && Date.now() < expires ? id : null);
  return async () => {
    if (dialog.open) return;
    const shown = await view.open(dialog);
    if (shown !== false && dialog.open) void begin();
  };
}
