// Optional developer test. Requires Playwright, Chrome with Extensions.triggerAction,
// and a Python interpreter (override PYTHON if needed). No signed-in browser is used.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const { chromium } = require("playwright");

const repo = path.resolve(__dirname, "..");
const chatUrl = "https://gemini.google.com/app";
const reply = '{"tool":"read","args":{"path":"sample.txt"}}';
// Synthetic page at the intercepted Gemini origin. Only explicit user-query and
// completed model-response nodes are observed, just as in the real adapter.
const fixture = `<!doctype html><meta charset="utf-8">
<section id="history"><user-query><p class="query-text">old task</p></user-query>
<model-response><message-content><pre id="reply">${reply}</pre></message-content><message-actions>done</message-actions></model-response></section>
<form><rich-textarea><div class="ql-editor" role="textbox" contenteditable="true"><p><br></p></div>
<div class="ql-clipboard" contenteditable="true"></div></rich-textarea>
<button class="send-button" disabled type="button" aria-label="Send message">Send</button></form>
<script>
const editor = document.querySelector(".ql-editor");
const send = document.querySelector(".send-button");
const historyEl = document.querySelector("#history");
window.sent = [];
window.answer = (text, complete = true, prose = "") => {
  const turn = document.createElement("model-response");
  const thoughts = document.createElement("model-thoughts");
  thoughts.hidden = true;
  const note = document.createElement("div"); note.className = "markdown-main-panel"; note.innerText = "thoughts";
  thoughts.append(note); turn.append(thoughts);
  const body = document.createElement("message-content"); body.className = "markdown-main-panel";
  const block = document.createElement("pre");
  block.textContent = text;
  if (prose) body.append(document.createTextNode(prose));
  body.append(block); turn.append(body);
  if (complete) turn.append(document.createElement("message-actions"));
  historyEl.append(turn);
};
editor.addEventListener("input", () => { send.disabled = !editor.textContent; });
send.addEventListener("click", () => {
  if (send.disabled) return;
  const text = editor.innerText;
  window.sent.push(text);
  const turn = document.createElement("user-query");
  const body = document.createElement("div"); body.className = "query-text";
  const hint = document.createElement("h2"); hint.className = "cdk-visually-hidden";
  hint.innerText = "你说 " + text.slice(0, 50); body.append(hint);
  const line = document.createElement("p"); line.className = "query-text-line"; line.innerText = text;
  body.append(line); turn.append(body); historyEl.append(turn);
  // Gemini remounts prior bubbles when a new turn arrives.
  for (const old of [...historyEl.children].slice(0, -1)) old.replaceWith(old.cloneNode(true));
  editor.replaceChildren(); send.disabled = true;
  if (text.includes("本次网页连接标识") && location.pathname === "/app") history.pushState({}, "", "/app/test-chat");
  try {
    const packet = JSON.parse(text);
    if (packet.result?.tool === "read") {
      window.answer(JSON.stringify({tool:"write", args:{path:"summary.txt",content:"approved"}}));
    } else if (packet.result?.tool === "write") {
      window.answer("任务已完成");
    }
  } catch {}
});
</script>`;

function serverUrl(child) {
  return new Promise((resolve, reject) => {
    let buffer = "";
    child.on("error", reject);
    child.on("exit", code => reject(new Error("Desk exited: " + code)));
    child.stdout.on("data", part => {
      buffer += part;
      const url = buffer.match(/http:\/\/127\.0\.0\.1:\d+\/#\S+/);
      if (url) resolve(url[0]);
    });
  });
}

// Extension action popups are separate CDP targets outside context.pages().
async function openAction(cdp, id, page) {
  await page.bringToFront();
  const targets = (await cdp.send("Target.getTargets", { filter: [{}] })).targetInfos;
  const tab = targets.find(item => item.type === "tab" && item.url === page.url());
  assert(tab, "Expected active tab target");
  await cdp.send("Extensions.triggerAction", { id, targetId: tab.targetId });
  let target;
  for (let i = 0; i < 100 && !target; i++) {
    const result = await cdp.send("Target.getTargets");
    target = result.targetInfos.find(item => item.url === "chrome-extension://" + id + "/popup.html");
    if (!target) await delay(30);
  }
  assert(target, "Expected extension popup");
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId: target.targetId });

  // The page action has already granted activeTab. Run one synthetic popup button click.
  return async (action, expectedFeedback) => {
    const expression = `(async () => {
      let button;
      for (let i = 0; i < 100; i++) {
        button = document.querySelector('[data-action="${action}"]');
        if (button?.closest("details")) button.closest("details").open = true;
        if (button?.offsetWidth) break;
        await new Promise(resolve => setTimeout(resolve, 30));
      }
      if (!button?.offsetWidth) return "hidden: " + document.getElementById("context").textContent;
      button.click();
      const expected = ${JSON.stringify(expectedFeedback || "")};
      for (let i = 0; i < 100; i++) {
        if (document.getElementById("feedback").textContent.includes(expected)) return true;
        await new Promise(resolve => setTimeout(resolve, 30));
      }
      return document.getElementById("feedback").textContent;
    })()`;
    const id = 1;
    let listener;
    const clicked = new Promise(resolve => {
      listener = e => {
        if (e.sessionId !== sessionId) return;
        const msg = JSON.parse(e.message);
        if (msg.id === id) resolve(msg.result?.result?.value);
      };
      cdp.on("Target.receivedMessageFromTarget", listener);
    });
    try {
      const command = { id, method: "Runtime.evaluate", params: { expression, awaitPromise: true, returnByValue: true } };
      await cdp.send("Target.sendMessageToTarget", { sessionId, message: JSON.stringify(command) });
      assert.equal(await Promise.race([clicked, delay(7500, false, {ref:false})]), true, "Popup action unavailable: " + action);
    } finally {
      cdp.off("Target.receivedMessageFromTarget", listener);
    }
    return () => cdp.send("Target.closeTarget", { targetId: target.targetId });
  };
}

async function smoke() {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), "localdesk-extension-"));
  const workspace = path.join(base, "example");
  fs.mkdirSync(workspace);
  fs.writeFileSync(path.join(workspace, "sample.txt"), "sample result\n");
  const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  const child = spawn(python, ["-m", "localdesk", "--no-browser", workspace], { cwd: repo });
  let context;
  try {
    const url = await serverUrl(child);
    context = await chromium.launchPersistentContext(path.join(base, "profile"), {
      channel: "chrome", headless: true, args: ["--enable-unsafe-extension-debugging"],
      ignoreDefaultArgs: ["--disable-extensions"]
    });
    const cdp = await context.browser().newBrowserCDPSession();
    const { id } = await cdp.send("Extensions.loadUnpacked", { path: path.join(repo, "extension") });
    const action = async (page, name, feedback) => (await openAction(cdp, id, page))(name, feedback);
    const desk = context.pages()[0];
    await desk.goto(url);
    await desk.waitForFunction(() => document.querySelector("#desk-prompt")?.textContent);
    const closePair = await action(desk, "pair", "请在 Gemini 聊天页面打开扩展");
    await closePair();

    const chat = await context.newPage();
    await chat.route("**/*", route => route.request().url() === chatUrl
      ? route.fulfill({ contentType: "text/html", body: fixture }) : route.abort());
    await chat.goto(chatUrl);
    const editor = chat.locator(".ql-editor");
    const closePrompt = await action(chat, "prompt", "已插入聊天草稿");
    await editor.filter({hasText:"list"}).waitFor();
    const originalDraft = await editor.innerText();
    await closePrompt();
    const closeAgain = await action(chat, "prompt", "输入框已有草稿");
    await closeAgain();
    assert.equal(await editor.innerText(), originalDraft, "Preserve the user's draft");
    await editor.fill("");
    await chat.evaluate(() => {
      const range = document.createRange();
      range.selectNodeContents(document.querySelector("#reply"));
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    });
    await action(chat, "request");
    const confirm = desk.getByRole("button", {name:"确认执行"});
    await confirm.waitFor();
    assert.equal(await desk.locator("#desk-result").textContent(), "");
    await confirm.click();
    await desk.locator("#desk-result").filter({hasText:"sample result"}).waitFor();
    const closeResult = await action(chat, "result", "已插入聊天草稿");
    await editor.filter({hasText:"sample result"}).waitFor();
    await closeResult();
    const refuseDraft = await action(chat, "start", "输入框已有草稿");
    await refuseDraft();
    await editor.fill("");
    await desk.locator('input[name="policy"][value="read"]').check();
    const accepted = await action(chat, "start", "自动往返已开启");
    await accepted();
    await chat.waitForFunction(() => window.sent.length === 1 && location.pathname === "/app/test-chat");
    await delay(1300);
    assert.equal(await chat.evaluate(() => window.sent.length), 1, "Ignore all assistant turns before connect");
    await editor.fill(reply);                       // A user-authored JSON must never execute.
    await chat.locator(".send-button").click();
    await chat.evaluate(text => window.answer(text, true, "Only an example:"), reply);
    await delay(1900);
    assert.equal(await chat.evaluate(() => window.sent.length), 2, "Ignore embedded examples and user text");
    await editor.fill("请读取 sample.txt，再把摘要写入 summary.txt");
    await chat.locator(".send-button").click();
    await chat.evaluate(text => window.answer(text, false), reply);
    await delay(1900);
    assert.equal(await chat.evaluate(() => window.sent.length), 3, "Wait for response completion");
    await chat.evaluate(() => document.querySelector("model-response:last-child").append(document.createElement("message-actions")));
    await chat.waitForFunction(() => window.sent.some(text => text.includes('"text":"sample result') ||
      (text.includes('"result"') && text.includes("sample result"))));
    await confirm.waitFor();
    assert.equal(fs.existsSync(path.join(workspace, "summary.txt")), false);
    const {targetInfos} = await cdp.send("Target.getTargets");
    const worker = targetInfos.find(target => target.type === "service_worker" &&
      target.url === "chrome-extension://" + id + "/worker.js");
    assert(worker, "Expected the MV3 service worker");
    await cdp.send("Target.closeTarget", {targetId: worker.targetId});
    await editor.fill("我的草稿");
    await confirm.click();
    await delay(1900);
    assert.equal(await editor.innerText(), "我的草稿");
    assert.equal(await chat.evaluate(() => window.sent.length), 4, "Hold result while draft exists");
    await editor.fill("");
    await chat.waitForFunction(() => window.sent.length === 5);
    assert.equal(JSON.parse(await chat.evaluate(() => window.sent.at(-1))).result.tool, "write");
    assert.equal(fs.readFileSync(path.join(workspace, "summary.txt"), "utf8"), "approved");
    const stopped = await action(chat, "stop", "已停止自动往返");
    await stopped();
    await editor.fill("再读一次"); await chat.locator(".send-button").click();
    await chat.evaluate(text => window.answer(text), reply);
    await delay(1900);
    assert.equal(await chat.evaluate(() => window.sent.length), 6, "Stop prevents new dispatch");

    const reconnected = await action(chat, "start", "自动往返已开启");
    await reconnected();
    await delay(1200);
    await editor.fill("修改"); await chat.locator(".send-button").click();
    await chat.evaluate(() => window.answer(JSON.stringify({tool:"write", args:{path:"wrong-chat.txt", content:"x"}})));
    await confirm.waitFor();
    await chat.evaluate(() => history.pushState({}, "", "/app/another-chat"));
    await confirm.waitFor({state: "hidden"});
    assert.equal(fs.existsSync(path.join(workspace, "wrong-chat.txt")), false);
    assert.equal(await chat.evaluate(() => window.sent.length), 8, "No result sent across a chat switch");
    console.log("Extension manual and automatic flows passed, including multi-turn approval, draft, streaming, stop and navigation guards.");
  } finally {
    child.kill();
    if (context) await context.close();
    fs.rmSync(base, { recursive: true, force: true });
  }
}

smoke().catch(error => { console.error(error); process.exitCode = 1; });
