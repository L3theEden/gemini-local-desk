// Chrome serializes each of these functions into the top frame's isolated world.
// Keep the location checks inside them as the tab can navigate after a click.
export function deskPage(expectedOrigin, action, requestText) {
  if (location.origin !== expectedOrigin || location.protocol !== "http:" ||
      location.hostname !== "127.0.0.1" || location.pathname !== "/" ||
      location.search || document.documentElement.dataset.localdesk !== "1") {
    return { error: "工作台页面已更换，请重新配对。" };
  }

  const prompt = document.getElementById("desk-prompt")?.textContent;
  if (action !== "restore" && !prompt?.trim()) return { error: "工作台尚未就绪，请从终端打开本次启动的工作台。" };
  if (action === "pair" || action === "restore") {
    if (!globalThis.localDeskPairedControls) {
      globalThis.localDeskPairedControls = true;
      document.addEventListener("localdesk-web-control", async event => {
        let nonce;
        let response;
        try {
          const request = JSON.parse(event.detail);
          nonce = request.nonce;
          if (typeof nonce !== "string" || !nonce || nonce.length > 128 ||
              !["availability", "start"].includes(request.action)) return;
          response = await chrome.runtime.sendMessage({
            command:"desk-control", action:request.action, question:request.question || ""
          });
        } catch (error) { response = {error: error.message}; }
        document.dispatchEvent(new CustomEvent("localdesk-web-control-result",
          {detail: JSON.stringify({nonce, ...response})}));
      });
    }
    document.dispatchEvent(new Event("localdesk-web-control-ready"));
    return { ok: true };
  }
  if (action === "setup") {
    const field = document.getElementById("opening-question");
    if (!(field instanceof HTMLTextAreaElement)) return {error: "请将工作台升级到与扩展匹配的版本后重新配对。"};
    return {question: field.value, policyHint: document.getElementById("question-help")?.textContent || ""};
  }
  if (action === "prompt") return { text: prompt };
  if (action === "result") {
    const result = document.getElementById("desk-result")?.textContent;
    return result?.trim() ? { text: result } : { error: "工作台还没有执行结果。" };
  }

  const input = document.getElementById("desk-request");
  const preview = document.getElementById("desk-preview");
  if (action !== "preview" || !(input instanceof HTMLTextAreaElement) ||
      !(preview instanceof HTMLButtonElement)) return { error: "工作台版本与扩展不匹配。" };
  if (input.readOnly || input.disabled || input.value) {
    return { error: "工作台已有草稿或待处理的请求，请先处理后再送审。" };
  }
  input.value = requestText;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  if (preview.disabled) return { error: "请求已填入，请在工作台查看当前状态。" };
  preview.click();
  return { ok: true };
}

export function geminiPage(expectedPath, action, text) {
  if (location.origin !== "https://gemini.google.com" || location.pathname !== expectedPath ||
      !/^\/(?:u\/\d+\/)?(?:app|gem)(?:\/|$)/.test(location.pathname)) {
    return { error: "请在 Gemini 聊天页面重新打开扩展。" };
  }
  if (action === "pair") return {ok:true};
  if (action === "selection") {
    const selection = window.getSelection()?.toString();
    if (!selection?.trim()) return { error: "请先选中 Gemini 回复中的完整工具请求。" };
    if (selection.length > 512 * 1024) return { error: "所选文本过长，请缩小选择范围。" };
    return { text: selection };
  }

  const inputs = Array.from(document.querySelectorAll(
    'rich-textarea [contenteditable="true"][role="textbox"], rich-textarea .ql-editor[contenteditable="true"]'
  )).filter(el => el.getClientRects().length && getComputedStyle(el).visibility === "visible");
  if (inputs.length !== 1) {
    return { error: "未找到唯一的聊天输入框，请在工作台复制文本后手动粘贴。" };
  }
  const editor = inputs[0];
  if (editor.textContent || editor.querySelector('img,button,[contenteditable="false"]')) {
    return { error: "输入框已有草稿，请先处理草稿，或在工作台复制后自行合并。" };
  }
  // insertText uses the normal editor input path and preserves Gemini's undo stack.
  editor.focus();
  const range = document.createRange();
  range.selectNodeContents(editor);
  range.collapse(true);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  if (!document.execCommand("insertText", false, text)) {
    return { error: "浏览器未能插入文本，请核对草稿并从工作台手动复制。" };
  }
  return { ok: true };
}

// Only the paired desk page owns the localhost credential. The isolated script
// passes messages through DOM events and returns a single matching reply.
export async function bridgePage(origin, action, body) {
  if (location.origin !== origin || location.hostname !== "127.0.0.1" ||
      location.protocol !== "http:" || location.pathname !== "/" || location.search ||
      document.documentElement.dataset.localdesk !== "1") return {error: "配对的工作台已关闭或更换。"};
  const nonce = crypto.randomUUID();
  return new Promise(resolve => {
    const finish = result => {
      clearTimeout(timer);
      document.removeEventListener("localdesk-web-response", receive);
      resolve(result);
    };
    const receive = event => {
      if (typeof event.detail !== "string") return;
      let result;
      try { result = JSON.parse(event.detail); } catch { return; }
      if (result.nonce === nonce) finish(result.error ? {error: result.error} : {data: result.data});
    };
    const deadline = action === "diagnostic" ? 1500 : 42000;
    const timer = setTimeout(() => finish({error: "工作台响应超时，请检查工作台版本和运行状态。"}), deadline);
    document.addEventListener("localdesk-web-response", receive);
    document.dispatchEvent(new CustomEvent("localdesk-web-request", {detail: JSON.stringify({nonce, action, body})}));
  });
}
