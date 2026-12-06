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
  const failure = (code, message) => Object.assign(Error(message), {code});

  function composer() {
    const inputs = findVisible('rich-textarea [role="textbox"][contenteditable="true"], rich-textarea .ql-editor[contenteditable="true"]');
    if (inputs.length !== 1) throw failure("web_editor_unavailable", "无法识别唯一的 Gemini 输入框，请检查页面。");
    return inputs[0];
  }
  function hasAttachment(editor) {
    const area = editor.closest('input-area-v2, input-area, form, [data-test-id="input-area"]') || editor.parentElement;
    return findVisible('file-preview, uploaded-file, .file-preview, [data-test-id*="file-preview"], [data-test-id*="attachment-chip"], [data-test-id="uploaded-file"], [contenteditable="false"]', area).length > 0 ||
      !!area.querySelector('input[type="file"]')?.files?.length || !!editor.querySelector("img, button");
  }
  // Material dialogs and native modal dialogs can leave the original composer
  // fully laid out but inaccessible behind their backdrop.
  function modalVisible() {
    const selector = 'dialog[open], [aria-modal="true"], [role="dialog"], [role="alertdialog"], mat-dialog-container, .cdk-overlay-backdrop-showing';
    return findVisible(selector).some(node => {
      const box = node.getBoundingClientRect();
      return box.width > 0 && box.height > 0 && box.bottom > 0 && box.right > 0 && box.top < innerHeight && box.left < innerWidth;
    });
  }
  async function waitForModal(s) {
    if (!modalVisible()) return;
    const entered = Date.now();
    const deadline = entered + 120000;
    const expired = () => {
      if (Date.now() >= deadline) throw failure("web_modal_timeout", "Gemini 弹窗等待已超时。处理后可重新连接。");
    };
    s.modalWaiting = true;
    try {
      await activity(s, "waiting_user", "请在 Gemini 网页处理弹窗，关闭后将继续。", {code:"web_modal_waiting"});
      while (modalVisible()) {
        if (session !== s) throw Error("连接已停止。");
        checkRoute(s);
        expired();
        if (Date.now() >= s.nextPoll) {
          s.nextPoll = Date.now() + 2500;
          const state = await rpc(s, "status");
          if (state.state === "stopped") throw failure("web_stopped", "工作台已停止连接。");
        }
        await pause(350);
      }
      // A suspended background tab can wake after its deadline with the dialog
      // already closed. A late wake must not release stale content.
      expired();
      s.progressAt = Date.now();
      if (s.echo) {
        s.echo.until += Date.now() - entered;
        s.echo.dialogClosedAt = Date.now();
      }
    } finally { s.modalWaiting = false; }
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
    if (location.pathname !== s.path) throw failure("web_route_changed", "聊天地址已变更。");
  }
  function normal(text) {
    return text.replace(/\r\n/g, "\n").replaceAll("\u00a0", " ").replace(/\n$/, "");
  }
  function ownsDraft(editor, text) {
    if (normal(editor.innerText) === normal(text)) return true;
    // Compare the actual characters in Quill paragraphs. innerText can collapse
    // spaces in JSON strings and insert blank lines at paragraph margins.
    function characters(node) {
      if (node.nodeType === Node.TEXT_NODE || !node.querySelector?.("br") || !node.textContent) {
        return node.textContent;
      }
      const copy = node.cloneNode(true);
      copy.querySelectorAll("br").forEach(br => br.replaceWith("\n"));
      return copy.textContent;
    }
    const lines = [];
    let inline = null;
    for (const node of editor.childNodes) {
      if (node.nodeName === "P" || node.nodeName === "DIV") {
        if (inline !== null) lines.push(inline);
        lines.push(characters(node));
        inline = null;
      } else {
        inline = (inline || "") + (node.nodeName === "BR" ? "\n" : characters(node));
      }
    }
    if (inline !== null) lines.push(inline);
    return normal(lines.join("\n")) === normal(text);
  }
  async function send(s, text, verifyTurn) {
    await waitForModal(s);
    ensureLive(s);
    if (!verifyTurn()) throw failure("web_turn_changed", "聊天轮次已改变，已停止发送。");
    if (!clearComposer() || busy()) return false;
    const editor = composer();
    editor.focus();
    // Focus handlers may open a modal synchronously. Never type into its background.
    await waitForModal(s);
    ensureLive(s);
    if (composer() !== editor || !clearComposer() || !verifyTurn()) return false;
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(true);
    selection.removeAllRanges();
    selection.addRange(range);
    if (modalVisible()) return false;
    if (!document.execCommand("insertText", false, text)) throw failure("web_send_failed", "无法填入聊天输入框。");
    for (let i = 0; i < 20; i++) {
      await waitForModal(s);
      ensureLive(s);
      if (composer() !== editor || !verifyTurn()) throw failure("web_turn_changed", "编辑器或聊天轮次已改变，已停止自动发送。");
      if (hasAttachment(editor)) throw failure("web_draft_blocked", "发现附件，已停止自动发送。");
      if (!ownsDraft(editor, text)) throw failure("web_draft_blocked", "输入框内容有变动，已停止自动发送。");
      const button = sendButton();
      if (button && !modalVisible()) {
        // Gemini may instead show a dismissible invitation on the send action.
        // Keep the ticket until its exact user-turn echo is actually visible.
        s.echo = {text, editor, verifyTurn, until: Date.now() + 30000};
        button.click();
        return true;
      }
      await pause(100);
    }
    throw failure("web_send_failed", "未找到可用的发送按钮，已保留草稿。");
  }

  async function rpc(s, command, fields = {}) {
    let response;
    try {
      response = await chrome.runtime.sendMessage({command, bridge: s.id, ...fields});
    } catch (error) {
      throw failure("web_workbench_unavailable", error.message);
    }
    if (response?.error || !response?.data) throw failure("web_workbench_unavailable", response?.error || "工作台连接中断。");
    return response.data;
  }
  function end(s, reason, code) {
    if (session !== s) return;
    session = null;
    void rpc(s, "end", {reason, code}).catch(() => {});
  }
  function userText(node) {
    const body = node?.querySelector(".query-text, [data-test-id='user-query-text']") || node;
    if (!body) return "";
    const lines = [...body.querySelectorAll(".query-text-line")];
    if (lines.length) return lines.map(line => line.innerText).join("\n");
    return body.innerText;
  }
  function echoMatches(el, echo) {
    const expected = normal(echo.text);
    if (normal(userText(el)) === expected) return true;
    // innerText may collapse repeated spaces. Use the rendered query-line
    // elements' actual characters without normalizing user-authored content.
    const lines = [...el.querySelectorAll(".query-text-line")];
    return !!lines.length && normal(lines.map(line => line.textContent).join("\n")) === expected;
  }

  const excluded = 'model-thoughts, model-thoughts-v2, thoughts-module, [data-test-id="thoughts-container"], [aria-hidden="true"], .cdk-visually-hidden, button';
  function finalBodies(model) {
    const finalNodes = selector => findVisible(selector, model).filter(node => !node.closest(excluded));
    const panels = finalNodes(".markdown-main-panel");
    if (panels.length) return panels;
    return finalNodes("message-content, .model-response-text, [data-message-content]").slice(0, 1);
  }
  function complete(model) {
    return !model.querySelector('[aria-busy="true"]') && !!model.querySelector('message-actions, response-footer, .response-footer, [data-test-id="response-footer"], button[aria-label="Good response" i], button[aria-label="回答得好"]');
  }
  // Read only visible answer bodies from the bound turn. Build text without
  // thought widgets, accessibility announcers or the code-copy toolbar.
  function answerText(bodies) {
    const parts = [];
    function childrenText(node, inCell) {
      const start = parts.length;
      for (const child of node.childNodes) append(child, inCell);
      return parts.splice(start).join("").trim();
    }
    function appendTable(table) {
      const shown = node => visible(node) && !node.closest(excluded);
      if (table.caption && shown(table.caption)) parts.push("\n", childrenText(table.caption, false), "\n");
      const rows = [...table.rows].filter(shown).map(row => [...row.cells].filter(shown)).filter(cells => cells.length);
      if (!rows.length) return;
      const values = rows.map(cells => cells.map(cell => {
        const text = childrenText(cell, true).replace(/\s+/g, " ");
        // An odd backslash escapes a pipe. Preserve any literal backslashes
        // immediately before it as pairs for the Markdown table reader.
        return text.replace(/(\\*)\|/g, (_, slashes) => slashes + slashes + "\\|");
      }));
      const width = values.reduce((max, row) => Math.max(max, row.length), 0);
      const hasHeader = rows[0][0].closest("thead") ||
        rows[0].some(cell => cell.tagName === "TH" && cell.scope !== "row" && cell.scope !== "rowgroup");
      const header = hasHeader ? values.shift() : [];
      while (header.length < width) header.push("");
      const lines = [header, Array(width).fill("---"), ...values].map(row => "| " + row.join(" | ") + " |");
      parts.push("\n\n", lines.join("\n"), "\n\n");
    }
    function append(node, inCell = false) {
      if (node.nodeType === Node.TEXT_NODE) { parts.push(node.nodeValue); return; }
      if (node.nodeType !== Node.ELEMENT_NODE || node.matches(excluded)) return;
      const style = getComputedStyle(node);
      if (style.display === "none" || style.visibility === "hidden") return;
      if (node.matches("code-block") && node.querySelector("pre")) { append(node.querySelector("pre"), inCell); return; }
      if (node.tagName === "TABLE" && !inCell) { appendTable(node); return; }
      if (node.tagName === "BR") { parts.push("\n"); return; }
      if (node.tagName === "PRE") {
        if (inCell) parts.push(node.innerText);
        else parts.push("\n```\n", node.innerText, "\n```\n");
        return;
      }
      if (node.tagName === "LI") {
        const item = childrenText(node, inCell);
        const marker = node.parentElement.tagName === "OL" ?
          (node.parentElement.start + [...node.parentElement.children].indexOf(node)) + "." : "-";
        parts.push("\n", marker, " ", item, "\n");
        return;
      }
      const block = node.matches("p,div,tr,blockquote,h1,h2,h3,h4,h5,h6");
      if (block) parts.push("\n");
      for (const child of node.childNodes) append(child, inCell);
      if (block) parts.push("\n");
    }
    for (const body of bodies) append(body);
    return parts.join("").trim();
  }
  function echoedToolResult(s, position, text) {
    if (s.lastResult?.position !== position || !text.includes('"result"')) return false;
    const fenced = /^`{3}(?:json|text|plain|plaintext)?[ \t]*\r?\n([\s\S]*?)\r?\n`{3}$/i.exec(text.trim());
    try { return JSON.stringify(JSON.parse(fenced ? fenced[1] : text)) === s.lastResult.json; }
    catch { return false; }
  }
  // Preserve literal spaces and line endings in plain-text messages. innerText
  // folds whitespace in normal paragraphs; textContent alone drops BR breaks.
  function plainMessage(node, inCode = false) {
    let text = "", previousBlock = false, seen = false;
    const allowed = inCode ? "div,p,span,br,a,wbr" : "div,p,span,br";
    for (const child of node.childNodes) {
      if (child.nodeType !== Node.TEXT_NODE && child.nodeType !== Node.ELEMENT_NODE) continue;
      let part, block = false;
      if (child.nodeType === Node.TEXT_NODE) {
        part = child.nodeValue;
      } else {
        const style = getComputedStyle(child);
        if (child.matches(excluded) || child.hidden || style.display === "none" || style.visibility === "hidden") continue;
        if (!child.matches(allowed)) return null;
        block = child.matches("p,div");
        part = child.tagName === "BR" ? "\n" : plainMessage(child, inCode);
        if (part === null) return null;
      }
      if (seen && (block || previousBlock)) text += "\n";
      text += part;
      seen = true;
      previousBlock = block;
    }
    return text;
  }
  function noProseOutside(body, blocks) {
    const originals = [...body.querySelectorAll("pre")];
    const outside = body.cloneNode(true);
    const copies = outside.querySelectorAll("pre");
    const widgets = new Set();
    for (const pre of blocks) {
      const copy = copies[originals.indexOf(pre)];
      const widget = copy.closest("code-block");
      if (widget) widgets.add(widget);
      copy.remove();
    }
    outside.querySelectorAll(excluded + ",[hidden]").forEach(el => el.remove());
    for (const widget of widgets) {
      if (/^(?:json|text|plaintext|plain)?$/i.test(widget.textContent.trim())) widget.remove();
    }
    return !outside.textContent.trim();
  }
  const wirePrefix = /^\s*(?:\{|\[\s*\{\s*"(?:tool|args)"\s*:|LOCALDESK_COMMAND_V1(?:\r?\n|$))/;
  function standaloneWireText(model) {
    if (!complete(model)) return null;
    const bodies = finalBodies(model);
    if (bodies.length !== 1) return null;
    const body = bodies[0];
    if (findVisible("table,blockquote,li", body).some(node => !node.closest(excluded))) return null;
    const blocks = findVisible("pre", body).filter(node => !node.closest(excluded));
    let text;
    if (blocks.length) {
      if (!noProseOutside(body, blocks)) return null;
      const candidates = [];
      for (const pre of blocks) {
        const code = pre.querySelector("code");
        const language = code?.dataset.language || pre.dataset.language || pre.closest("code-block")?.dataset.language ||
          [pre.className, code?.className].join(" ").match(/(?:^|\s)language-([\w+-]+)/i)?.[1];
        if (language && !/^(json|text|plaintext|plain)$/i.test(language)) return null;
        const value = plainMessage(code || pre, true);
        if (value === null) return null;
        // Several independent blocks may only go to the server as a complete
        // malformed command reply, never as a set of executable requests.
        if (blocks.length > 1) {
          if (/^json$/i.test(language || "") ||
              !/^LOCALDESK_COMMAND_V1\r?\n[^\r\n]*\r?\n[^\r\n]+(?:\r?\n[ \t]*)*$/.test(value)) return null;
        } else if (!wirePrefix.test(value)) return null;
        candidates.push(language ? "```" + language + "\n" + value + (value.endsWith("\n") ? "" : "\n") + "```" : value);
      }
      text = candidates.join("\n\n");
    } else {
      text = plainMessage(body);
      if (text === null || (!wirePrefix.test(text) && !/^\s*```/.test(text))) return null;
    }
    return text && text.length <= 512 * 1024 ? text : null;
  }
  async function classify(s, text) {
    const {kind, retry} = await rpc(s, "classify", {text});
    if (!["request", "command_error", "tool_error", "answer"].includes(kind)) throw failure("web_workbench_unavailable", "工作台未能辨认回复格式，请核对版本。");
    // Older services can display an invalid command but cannot return a format
    // error to Gemini. Only send such a request with explicit server support.
    return {kind, retry: retry === true};
  }
  const formatError = kind => kind === "command_error" || kind === "tool_error";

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

  function firstTurnRoute(base, pathname) {
    return (/^\/(?:u\/\d+\/)?(?:app|gem(?:\/[\w-]+)?)$/.test(base) &&
      pathname.startsWith(base + "/") && /^[\w-]+$/.test(pathname.slice(base.length + 1)));
  }

  function checkRoute(s) {
    if (location.pathname === s.path) return true;
    const base = s.path.replace(/\/$/, "");
    if (s.bootstrap && Date.now() < s.bootstrapUntil && firstTurnRoute(base, location.pathname)) {
      // Gemini assigns a permanent chat URL asynchronously. Its accessible label
      // may abbreviate a long prompt, so bind using the unique nonce in the new
      // user turn. An unrelated conversation cannot satisfy this handshake.
      const handshake = handshakeTurn(s);
      if (!handshake) return false;
      s.path = location.pathname;
      s.bootstrap = false;
      void rpc(s, "bound", {path:s.path}).catch(() => {});
      s.anchor = handshake;
      return true;
    }
    throw failure("web_route_changed", "聊天已切换，已停止自动往返。");
  }

  function turnPosition(s, user) {
    // Angular can remount the same bubble. Count turns after the witnessed
    // handshake instead of treating a fresh DOM object as a fresh request.
    if (!s.anchor?.isConnected) s.anchor = handshakeTurn(s);
    if (!user || !s.anchor) return -1;
    const turns = [...document.querySelectorAll(userSelector)];
    return turns.indexOf(user) - turns.indexOf(s.anchor);
  }
  function receiptTurn(s) {
    if (s.echo.first) return handshakeTurn(s);
    const prior = s.outgoing || s.pending;
    if (!prior) return null;
    if (!s.anchor?.isConnected) s.anchor = handshakeTurn(s);
    if (!s.anchor) return null;
    const users = [...document.querySelectorAll(userSelector)];
    // The user may already be typing/sending their next question. Confirm the
    // exact next user turn after the request, even if it is no longer the latest.
    const expected = users[users.indexOf(s.anchor) + prior.position + 1];
    return expected && echoMatches(expected, s.echo) ? expected : null;
  }
  function pendingTurn(s, turn) {
    const currentUser = last(userSelector);
    const currentModel = last(modelSelector);
    return currentUser && currentModel && turnPosition(s, currentUser) === turn.position &&
      userText(currentUser) === turn.userText &&
      !!(currentUser.compareDocumentPosition(currentModel) & Node.DOCUMENT_POSITION_FOLLOWING) &&
      standaloneWireText(currentModel) === turn.text;
  }
  async function activity(s, state, text, {id = s.answering?.id || s.outgoing?.id, code} = {}) {
    text = [...text].slice(0, 6000).join("");
    if (s.lastActivity?.state === state && s.lastActivity.id === id &&
        (s.lastActivity.text === text || (state === "generating" && Date.now() - s.lastActivity.at < 1000))) return;
    if (code && s.lastActivity?.code !== code) void rpc(s, "diagnostic", {code}).catch(() => {});
    await rpc(s, "activity", {state, id, text});
    s.lastActivity = {state, id, text, code, at:Date.now()};
  }
  async function acceptAnswer(s, id, text, position, kind = "answer") {
    if (new TextEncoder().encode(text).length > 256 * 1024) throw failure("web_response_unrecognized", "Gemini 的回复太长，请在原聊天查看完整内容。");
    const flags = kind === "command_error" ? {command_candidate:true} : kind === "tool_error" ? {tool_candidate:true} : {};
    await rpc(s, "answer", {id, text, ...flags});
    s.processed = position;
    s.answering = null;
    s.candidate = null;
    s.lastActivity = null;
    s.progressAt = Date.now();
  }
  function olderModel(s, position) {
    if (!s.anchor?.isConnected) s.anchor = handshakeTurn(s);
    const users = [...document.querySelectorAll(userSelector)];
    const user = users[users.indexOf(s.anchor) + position];
    const next = users[users.indexOf(user) + 1];
    if (!s.anchor || !user || !next) return null;
    return [...document.querySelectorAll(modelSelector)].find(model =>
      !s.oldModels.has(model) && (user.compareDocumentPosition(model) & Node.DOCUMENT_POSITION_FOLLOWING) &&
      (model.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING));
  }
  async function tick(s) {
    if (!navigator.onLine) throw failure("web_offline", "Gemini 网页已离线，请检查网络后重新连接。");
    if (!checkRoute(s)) return;
    await waitForModal(s);
    if (session !== s || !checkRoute(s)) return;
    if (Date.now() >= s.nextPoll || s.pending) {
      s.nextPoll = Date.now() + 950;
      s.status = await rpc(s, "status");
      if (session !== s || !checkRoute(s)) return;
      if (s.status.state === "stopped") throw failure("web_stopped", "本机已停止连接。");
      if (modalVisible()) return;
      if (s.pending && !s.echo) {
        const turn = s.pending;
        if (!pendingTurn(s, turn)) throw failure("web_turn_changed", "等待结果时聊天轮次已改变。");
        if (s.status.state === "pending") return;
        if (s.status.state !== "done" || s.status.id !== turn.id || typeof s.status.reply !== "string") throw failure("web_turn_changed", "工作台返回了不同轮次。");
        if (!await send(s, s.status.reply, () => pendingTurn(s, turn))) {
          await activity(s, "waiting_user", "Gemini 输入框已有草稿、附件或未完成的回复。", {code:"web_draft_blocked"});
        }
        return;
      }
    }
    const user = last(userSelector);
    if (s.echo) {
      const echo = s.echo;
      const echoed = receiptTurn(s);
      if (!echoed) {
        if (Date.now() >= echo.until) throw failure("web_receipt_timeout", "无法确认消息已发送到原聊天，请核对草稿。");
        // Only retry an intercepted click after the user has closed the modal,
        // the same original draft is still present, and the turn is unchanged.
        if (echo.dialogClosedAt && !echo.retried && Date.now() - echo.dialogClosedAt > 1500 &&
            !modalVisible() && !busy() && echo.verifyTurn() && composer() === echo.editor &&
            ownsDraft(echo.editor, echo.text) && !hasAttachment(echo.editor)) {
          const button = sendButton();
          if (button) { echo.retried = true; button.click(); }
        }
        return;
      }
      s.echo = null;
      if (!s.anchor) s.anchor = echoed;
      if (s.outgoing) {
        await rpc(s, "delivered", {id:s.outgoing.id});
        s.answering = {id:s.outgoing.id, position:s.outgoing.position + 1};
        s.delivered.add(s.outgoing.id);
        s.outgoing = null;
      } else if (echo.first && s.answering) {
        await rpc(s, "delivered", {id:s.answering.id});
      } else if (s.pending) {
        await rpc(s, "ack", {id:s.pending.id});
        s.lastResult = {position:s.pending.position + 1, json:JSON.stringify(JSON.parse(echo.text))};
        if (s.answering) s.answering.position = s.pending.position + 1;
        s.pending = null;
      }
      s.progressAt = Date.now();
    }
    const position = turnPosition(s, user);
    if (position < 0) {
      if (Date.now() - s.progressAt > 150000) throw failure("web_turn_changed", "找不到与本机连接的聊天轮次，请核对原聊天后重新连接。");
      return;
    }
    if (s.answering && position > s.answering.position) {
      const previousPosition = s.answering.position;
      const prior = olderModel(s, previousPosition);
      if (!prior || !complete(prior)) throw failure("web_turn_changed", "本地问题等待答复时，Gemini 网页已进入其他轮次。");
      const wire = standaloneWireText(prior);
      const priorBodies = finalBodies(prior);
      const priorHasMedia = priorBodies.some(body => findVisible("img,svg,canvas,video,audio", body).some(el => !el.closest(excluded)));
      const original = answerText(priorBodies) || (priorHasMedia ? "[非文本内容]" : "");
      if (!original || echoedToolResult(s, previousPosition, original)) throw failure("web_turn_changed", "本地问题等待答复时，Gemini 网页已进入其他轮次。");
      const {kind} = wire ? await classify(s, wire) : {kind:"answer"};
      if (session !== s || !checkRoute(s)) return;
      if (wire) {
        const latest = olderModel(s, previousPosition);
        if (!latest || standaloneWireText(latest) !== wire) return;
      }
      if (kind === "request") throw failure("web_turn_changed", "原聊天已进入下一轮，先前的工具请求已失效。");
      await acceptAnswer(s, s.answering.id, formatError(kind) ? wire : original, previousPosition, kind);
    }
    const model = last(modelSelector);
    const current = model && !s.oldModels.has(model) && (user.compareDocumentPosition(model) & Node.DOCUMENT_POSITION_FOLLOWING);
    if (position > s.processed) {
      const problem = (current && findVisible('response-error, [data-test-id="response-error"], .response-error', model)[0]) ||
        findVisible('[role="alert"], [data-test-id="error-banner"]').find(el => !s.oldErrors.has(el) &&
          /something went wrong|couldn.t (generate|respond)|network error|出了点问题|服务暂不可用|网络错误|无法生成/i.test(el.innerText));
      if (problem) throw failure("web_response_error", "Gemini 网页返回错误。" + problem.innerText.trim().slice(0, 240));
      const bodies = current ? finalBodies(model) : [];
      const generating = busy() || !current || !complete(model);
      if (generating) {
        // Only publish a transient preview of unambiguously plain prose.
        const partial = bodies.length && !bodies.some(body => body.querySelector("pre,code-block,code")) ? answerText(bodies) : "";
        const plain = /^[^{}`[\]]/.test(partial) && !partial.startsWith("LOCALDESK_COMMAND_V1") && !/"(?:tool|args|result)"\s*:/.test(partial) ? partial : "";
        // Track overall visible progress (including thinking panels and code blocks)
        // so long Deep Research / Thinking / code generation is not falsely timed out.
        const liveProgress = current ? (model.innerText || "").length + ":" + bodies.reduce((n, body) => n + (body.textContent || "").length, 0) : "";
        if (s.lastPartial !== plain || s.lastLiveProgress !== liveProgress) {
          s.progressAt = Date.now();
          s.lastPartial = plain;
          s.lastLiveProgress = liveProgress;
        }
        if (s.answering && Date.now() - s.progressAt > 150000) throw failure("web_response_timeout", "长时间未收到 Gemini 答复，请检查原聊天的网络、错误提示或登录状态。");
        await activity(s, "generating", plain);
        return;
      }
      const wire = standaloneWireText(model);
      const hasMedia = bodies.some(body => findVisible("img,svg,canvas,video,audio", body).some(el => !el.closest(excluded)));
      const text = wire || answerText(bodies) || (hasMedia ? "[非文本内容]" : "");
      if (!text || echoedToolResult(s, position, text)) {
        if (s.answering && Date.now() - s.progressAt > 150000) throw failure("web_response_unrecognized", "无法识别 Gemini 当前回复，请在原聊天查看。");
        await activity(s, "waiting_user", "工作台未识别这条回复，请在 Gemini 网页查看。", {code:"web_response_unrecognized"});
        return;
      }
      const now = performance.now();
      const question = userText(user);
      if (s.candidate?.position !== position || s.candidate.text !== text || s.candidate.wire !== wire ||
          s.candidate.question !== question) {
        s.candidate = {position, text, wire, question, since:now};
        s.progressAt = Date.now();
        return;
      }
      if (now - s.candidate.since < 750) return;
      if (wire && !s.candidate.classification) {
        s.candidate.classification = await classify(s, wire);
        // Re-read the bound position, completion state and wire on the next tick
        // before submitting anything. The page can change while the RPC runs.
        return;
      }
      const {kind, retry} = s.candidate.classification || {kind:"answer"};
      if (kind === "request" || (formatError(kind) && retry)) {
        const id = crypto.randomUUID();
        s.processed = position;
        s.pending = {id, position, userText:userText(user), text};
        await rpc(s, "request", {id,text});
      } else {
        await acceptAnswer(s, s.answering?.id || (s.id + ":reply:" + position),
          formatError(kind) ? text : (answerText(bodies) || text), position, kind);
      }
      return;
    }
    const outbound = s.status?.outbound;
    if (!outbound || s.delivered.has(outbound.id) || s.pending || s.answering || s.echo) return;
    const original = userText(user);
    const sameTurn = () => {
      const latest = last(userSelector);
      return !!latest && turnPosition(s, latest) === position && userText(latest) === original && !busy();
    };
    if (await send(s, outbound.prompt ?? outbound.text, sameTurn)) {
      s.outgoing = {id:outbound.id, position};
      s.progressAt = Date.now();
    } else {
      await activity(s, "waiting_user", "请先处理 Gemini 输入框里的草稿或附件。", {id:outbound.id, code:"web_draft_blocked"});
    }
  }

  async function loop(s) {
    try {
      while (session === s) {
        await pause(600);
        if (session === s) await tick(s);
      }
    } catch (error) { end(s, error.message || "自动往返已停止。", error.code); }
  }
  async function command(msg) {
    if (msg.command === "ping") return {ok: session?.id === msg.bridge, modalWaiting: !!session?.modalWaiting};
    if (msg.command === "stop") {
      if (session?.id === msg.bridge) session = null;
      return {ok: true};
    }
    if (location.origin !== "https://gemini.google.com" || location.pathname !== msg.path) throw failure("web_route_changed", "聊天地址已改变。");
    if (modalVisible()) throw failure("web_modal_waiting", "请先在 Gemini 页面处理弹窗，再连接聊天。");
    if (!clearComposer()) throw failure("web_draft_blocked", "输入框已有草稿或附件，请先处理后连接。");
    if (busy()) throw Error("请等当前回复完成再连接。");
    if (msg.command === "check") return {ok: true};
    if (msg.command !== "start" || session) throw Error("已连接或未知命令。");
    const s = {id: msg.bridge, path: msg.path, bootstrap: true, nextPoll: 0, delivered:new Set(),
      answering:msg.questionId ? {id:msg.questionId, position:0} : null, progressAt:Date.now(),
      marker: "本次网页连接标识 " + crypto.randomUUID(), bootstrapUntil: Date.now() + 30000,
      oldUsers: new WeakSet(document.querySelectorAll(userSelector)),
      oldErrors: new WeakSet(findVisible('[role="alert"], [data-test-id="error-banner"]')),
      oldModels: new WeakSet(document.querySelectorAll(modelSelector)), processed: -1};
    session = s;
    try {
      const prompt = msg.prompt + "\n" + s.marker + "。";
      const beforeUser = last(userSelector);
      const beforeModel = last(modelSelector);
      if (!await send(s, prompt, () => last(userSelector) === beforeUser && last(modelSelector) === beforeModel)) throw failure("web_turn_changed", "输入框或回复状态已改变。");
      s.echo.first = true;
      void loop(s);
      return {ok: true};
    } catch (error) { end(s, error.message, error.code); throw error; }
  }
  chrome.runtime.onMessage.addListener((msg, sender, respond) => {
    if (sender.id !== chrome.runtime.id) return;
    command(msg).then(respond, error => respond({error: error.message, code: error.code}));
    return true;
  });
  // Navigation events fire even if the user leaves and returns between polls.
  window.navigation?.addEventListener("navigate", event => {
    const s = session;
    if (!s) return;
    const dest = new URL(event.destination.url);
    const base = s.path.replace(/\/$/, "");
    const possibleFirstTurn = s.bootstrap && firstTurnRoute(base, dest.pathname);
    if (dest.origin !== location.origin || (dest.pathname !== s.path && !possibleFirstTurn)) {
      end(s, "聊天已切换。", "web_route_changed");
    }
  });
  addEventListener("pagehide", () => { if (session) end(session, "聊天页面已离开。", "web_route_changed"); });
})();
