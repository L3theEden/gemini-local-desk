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
const fixture = '<pre id="reply">' + reply + '</pre><rich-textarea>' +
  '<div class="ql-editor" role="textbox" contenteditable="true"><p><br></p></div>' +
  '<div class="ql-clipboard" contenteditable="true"></div></rich-textarea>';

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
        if (button?.offsetWidth) break;
        await new Promise(resolve => setTimeout(resolve, 30));
      }
      if (!button?.offsetWidth) return false;
      button.click();
      const expected = ${JSON.stringify(expectedFeedback || "")};
      for (let i = 0; i < 100; i++) {
        if (document.getElementById("feedback").textContent.includes(expected)) return true;
        await new Promise(resolve => setTimeout(resolve, 30));
      }
      return false;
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
      assert(await Promise.race([clicked, delay(7500, false, {ref:false})]), "Popup action unavailable: " + action);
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
    await action(chat, "result", "已插入聊天草稿");
    await editor.filter({hasText:"sample result"}).waitFor();
    console.log("Extension pairing, draft insertion, review and result handoff passed.");
  } finally {
    child.kill();
    if (context) await context.close();
    fs.rmSync(base, { recursive: true, force: true });
  }
}

smoke().catch(error => { console.error(error); process.exitCode = 1; });
