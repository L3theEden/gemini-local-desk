// Installed only after the user starts a connection. This isolated-world loop
// lives with the chat document, while each RPC can wake a suspended MV3 worker.
(() => {
  if (globalThis.geminiLocalDeskWatcher) return;
  globalThis.geminiLocalDeskWatcher = true;
  const userSelector = "user-query, [data-message-author-role='user']";
  const modelSelector = "model-response, [data-message-author-role='assistant']";
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
  const findVisible = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
  function last(selector) {
    const nodes = document.querySelectorAll(selector);
    for (let i = nodes.length - 1; i >= 0; i--) if (visible(nodes[i])) return nodes[i];
    return null;
  }
  let session;

  function composer() {
    const inputs = findVisible('rich-textarea [role="textbox"][contenteditable="true"], rich-textarea .ql-editor[contenteditable="true"]');
    if (inputs.length !== 1) throw Error("无法识别唯一的 Gemini 输入框，请检查页面。");
    return inputs[0];
  }
  function hasAttachment(editor) {
    const area = editor.closest('input-area-v2, input-area, form, [data-test-id="input-area"]') || editor.parentElement;
    return findVisible('file-preview, uploaded-file, .file-preview, [data-test-id*="file-preview"], [data-test-id*="attachment-chip"], [data-test-id="uploaded-file"], [contenteditable="false"]', area).length > 0 ||
      !!area.querySelector('input[type="file"]')?.files?.length || !!editor.querySelector("img, button");
  }
  function busy() {
    return findVisible('button.stop, gem-icon-button.send-button.stop, gem-icon-button.send-button [data-mat-icon-name="stop_circle"], [aria-label="Stop response" i], [aria-label="Stop generating" i], [aria-label="停止回答"], [aria-label="停止生成"], [aria-label="停止回复"], [data-test-id="stop-button"]').length > 0;
  }
  const sendSelector = 'button.send-button, button[data-test-id="send-button"], button[aria-label="Send message" i], button[aria-label="Send prompt" i], button[aria-label="发送"], button[aria-label="发送消息"], button[aria-label="发送提示"], gem-icon-button.send-button.submit button';
  function sendButton() {
    const buttons = findVisible(sendSelector).filter(el => !el.disabled && el.getAttribute("aria-disabled") !== "true");
    return buttons.length === 1 && !busy() ? buttons[0] : null;
  }
  function clearComposer() {
    const editor = composer();
    return !editor.textContent && !hasAttachment(editor);
  }
  function ensureLive(s) {
    if (session !== s || location.origin !== "https://gemini.google.com") throw Error("连接已停止。");
    if (location.pathname !== s.path) throw Error("聊天地址已变更。");
  }
  function normal(text) {
    return text.replace(/\r\n/g, "\n").replaceAll("\u00a0", " ").replace(/\n$/, "");
  }
  function ownsDraft(editor, text) {
    if (normal(editor.innerText) === normal(text)) return true;
    // Quill creates one paragraph per line. CSS margins sometimes make innerText
    // insert an extra blank line between every pair of paragraphs.
    const rows = [...editor.childNodes];
    return rows.length > 0 && rows.every(row => row.nodeName === "P" || row.nodeName === "DIV") &&
      normal(rows.map(row => normal(row.innerText)).join("\n")) === normal(text);
  }
  async function send(s, text, verifyTurn) {
    ensureLive(s);
    if (!clearComposer() || busy()) return false;
    const editor = composer();
    editor.focus();
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(true);
    selection.removeAllRanges();
    selection.addRange(range);
    if (!document.execCommand("insertText", false, text)) throw Error("无法填入聊天输入框。");
    for (let i = 0; i < 20; i++) {
      ensureLive(s);
      if (composer() !== editor || !verifyTurn()) throw Error("编辑器或聊天轮次已改变，已停止自动发送。");
      if (hasAttachment(editor)) throw Error("发现附件，已停止自动发送。");
      if (!ownsDraft(editor, text)) throw Error("输入框内容有变动，已停止自动发送。");
      const button = sendButton();
      if (button) {
        button.click();
        // Seeing the matching user turn is required before accepting another reply.
        s.echo = {text, until: Date.now() + 30000};
        return true;
      }
      await pause(100);
    }
    throw Error("未找到可用的发送按钮，已保留草稿。");
  }

  async function rpc(s, command, fields = {}) {
    const response = await chrome.runtime.sendMessage({command, bridge: s.id, ...fields});
    if (response?.error || !response?.data) throw Error(response?.error || "工作台连接中断。");
    return response.data;
  }
  function end(s, reason) {
    if (session !== s) return;
    session = null;
    void rpc(s, "end", {reason}).catch(() => {});
  }
  function userText(node) {
    const body = node?.querySelector(".query-text, [data-test-id='user-query-text']") || node;
    if (!body) return "";
    const lines = [...body.querySelectorAll(".query-text-line")];
    if (lines.length) return lines.map(line => line.innerText).join("\n");
    return body.innerText;
  }
  const echoMatches = (el, echo) => userText(el).replace(/\s+/g, " ").trim() === echo.text.replace(/\s+/g, " ").trim();

  // Require the final answer controls as well as a settled, parseable payload.
  // A code example embedded in explanatory prose is not a tool request.
  function requestText(model) {
    if (model.querySelector('[aria-busy="true"]') ||
        !model.querySelector('message-actions, response-footer, .response-footer, [data-test-id="response-footer"], button[aria-label="Good response" i], button[aria-label="回答得好"]')) return null;
    const thoughts = 'model-thoughts, model-thoughts-v2, thoughts-module, [data-test-id="thoughts-container"], [aria-hidden="true"]';
    const finalNodes = selector => findVisible(selector, model).filter(node => !node.closest(thoughts));
    const panels = finalNodes(".markdown-main-panel");
    if (panels.length > 1) return null;
    const body = panels[0] || finalNodes("message-content, .model-response-text, [data-message-content]")[0];
    if (!body) return null;
    const blocks = [...body.querySelectorAll("pre")];
    let text;
    if (blocks.length === 1) {
      const outside = body.cloneNode(true);
      const pre = outside.querySelector("pre");
      (pre.closest("code-block") || pre).remove();
      outside.querySelectorAll('button, [aria-hidden="true"], .cdk-visually-hidden').forEach(el => el.remove());
      if (outside.textContent.trim()) return null;
      text = (blocks[0].querySelector("code") || blocks[0]).textContent.trim();
    } else if (!blocks.length) {
      text = body.innerText.trim();
      const fenced = /^`{3}(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n`{3}$/i.exec(text);
      if (fenced) text = fenced[1].trim();
    }
    if (!text || text.length > 512 * 1024) return null;
    try {
      const obj = JSON.parse(text);
      return obj && Object.keys(obj).length === 2 && typeof obj.tool === "string" &&
        obj.args && typeof obj.args === "object" && !Array.isArray(obj.args) ? text : null;
    } catch { return null; }
  }

  function handshakeTurn(s) {
    // Only examine turns appended after start, stopping at the first old node.
    const users = document.querySelectorAll(userSelector);
    for (let i = users.length - 1; i >= 0; i--) {
      const item = users[i];
      if (s.oldUsers.has(item)) break;
      if (visible(item) && item.textContent.includes(s.marker)) return item;
    }
    return null;
  }

  function checkRoute(s) {
    if (location.pathname === s.path) return true;
    const base = s.path.replace(/\/$/, "");
    if (s.bootstrap && Date.now() < s.bootstrapUntil && /^\/(?:u\/\d+\/)?app$/.test(base) &&
        location.pathname.startsWith(base + "/") && /^[\w-]+$/.test(location.pathname.slice(base.length + 1))) {
      // Gemini assigns a permanent chat URL asynchronously. Its accessible label
      // may abbreviate a long prompt, so bind using the unique nonce in the new
      // user turn. An unrelated conversation cannot satisfy this handshake.
      const handshake = handshakeTurn(s);
      if (!handshake) return false;
      s.path = location.pathname;
      s.bootstrap = false;
      if (s.echo?.first) { s.anchor = handshake; s.echo = null; }
      return true;
    }
    throw Error("聊天已切换，已停止自动往返。");
  }

  function turnPosition(s, user) {
    // Angular can remount the same bubble. Count turns after the witnessed
    // handshake instead of treating a fresh DOM object as a fresh request.
    if (!s.anchor?.isConnected) s.anchor = handshakeTurn(s);
    if (!user || !s.anchor) return -1;
    const turns = [...document.querySelectorAll(userSelector)];
    return turns.indexOf(user) - turns.indexOf(s.anchor);
  }
  function pendingTurn(s, turn) {
    const currentUser = last(userSelector);
    const currentModel = last(modelSelector);
    return currentUser && currentModel && turnPosition(s, currentUser) === turn.position &&
      userText(currentUser) === turn.userText &&
      !!(currentUser.compareDocumentPosition(currentModel) & Node.DOCUMENT_POSITION_FOLLOWING) &&
      requestText(currentModel) === turn.text;
  }
  async function tick(s) {
    const user = last(userSelector);
    if (!checkRoute(s)) return;
    ensureLive(s);
    if (Date.now() >= s.nextPoll || s.pending) {
      s.nextPoll = Date.now() + 3500;
      const state = await rpc(s, "status");
      if (session !== s || !checkRoute(s)) return;
      if (state.state === "stopped") throw Error("本机已停止连接。");
      if (s.pending) {
        const turn = s.pending;
        if (!pendingTurn(s, turn)) throw Error("等待结果时聊天轮次已改变。");
        if (state.state === "pending") return;
        if (state.state !== "done" || state.id !== turn.id || typeof state.reply !== "string") throw Error("工作台返回了不同轮次。");
        const sent = await send(s, state.reply, () => pendingTurn(s, turn));
        if (!sent) return;  // Leave a user-authored draft untouched and try after it is cleared.
        await rpc(s, "ack", {id: turn.id});
        s.pending = null;
        return;
      }
    }
    if (s.echo) {
      const echoed = s.echo.first ? handshakeTurn(s) : user && !s.oldUsers.has(user) && echoMatches(user, s.echo) && user;
      if (!echoed) {
        if (Date.now() >= s.echo.until) throw Error("无法确认消息已发送到原聊天，已停止。");
        return;
      }
      s.echo = null;
      if (!s.anchor) s.anchor = echoed;
    }
    const position = turnPosition(s, user);
    if (position < 0 || position <= s.processed) return;
    const model = last(modelSelector);
    if (!model || s.oldModels.has(model) || busy() ||
        !(user.compareDocumentPosition(model) & Node.DOCUMENT_POSITION_FOLLOWING)) return;
    const text = requestText(model);
    if (!text) { s.candidate = null; return; }
    const now = performance.now();
    if (s.candidate?.model !== model || s.candidate.text !== text) {
      s.candidate = {model, text, since: now};
      return;
    }
    if (now - s.candidate.since < 750) return;
    const id = crypto.randomUUID();
    s.processed = position;
    s.pending = {id, position, userText: userText(user), text};
    await rpc(s, "request", {id, text});
  }

  async function loop(s) {
    try {
      while (session === s) {
        await pause(600);
        if (session === s) await tick(s);
      }
    } catch (error) { end(s, error.message || "自动往返已停止。"); }
  }
  async function command(msg) {
    if (msg.command === "ping") return {ok: session?.id === msg.bridge};
    if (msg.command === "stop") {
      if (session?.id === msg.bridge) session = null;
      return {ok: true};
    }
    if (location.origin !== "https://gemini.google.com" || location.pathname !== msg.path) throw Error("聊天地址已改变。");
    if (!clearComposer()) throw Error("输入框已有草稿或附件，请先处理后连接。");
    if (busy()) throw Error("请等当前回复完成再连接。");
    if (msg.command === "check") return {ok: true};
    if (msg.command !== "start" || session) throw Error("已连接或未知命令。");
    const s = {id: msg.bridge, path: msg.path, bootstrap: true, nextPoll: 0,
      marker: "本次网页连接标识 " + crypto.randomUUID(), bootstrapUntil: Date.now() + 30000,
      oldUsers: new WeakSet(document.querySelectorAll(userSelector)),
      oldModels: new WeakSet(document.querySelectorAll(modelSelector)), processed: -1};
    session = s;
    try {
      const prompt = msg.prompt + "\n" + s.marker + "。";
      if (!await send(s, prompt, () => true)) throw Error("输入框或回复状态已改变。");
      s.echo.first = true;
      void loop(s);
      return {ok: true};
    } catch (error) { end(s, error.message); throw error; }
  }
  chrome.runtime.onMessage.addListener((msg, sender, respond) => {
    if (sender.id !== chrome.runtime.id) return;
    command(msg).then(respond, error => respond({error: error.message}));
    return true;
  });
  // Navigation events fire even if the user leaves and returns between polls.
  window.navigation?.addEventListener("navigate", event => {
    const s = session;
    if (!s) return;
    const dest = new URL(event.destination.url);
    const base = s.path.replace(/\/$/, "");
    const possibleFirstTurn = s.bootstrap && /^\/(?:u\/\d+\/)?app$/.test(base) &&
      dest.pathname.startsWith(base + "/") && /^[\w-]+$/.test(dest.pathname.slice(base.length + 1));
    if (dest.origin !== location.origin || (dest.pathname !== s.path && !possibleFirstTurn)) {
      end(s, "聊天已切换。");
    }
  });
  addEventListener("pagehide", () => { if (session) end(session, "聊天页面已离开。"); });
})();
