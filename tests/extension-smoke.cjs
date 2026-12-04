// Optional developer test. Requires grep, Playwright, Chrome with Extensions.triggerAction,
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
const openingQuestion = "介绍下这个项目是做什么的？";
const readmeFact = "GLD-731";
const reply = '{"tool":"read","args":{"path":"sample.txt"}}';
const exampleData = '{"tool":"write","args":{"path":"example-only.txt","content":"example"}}';
const wireCases = JSON.parse(fs.readFileSync(path.join(repo, "tests", "command-wire-cases.json"), "utf8"));
const toolCases = JSON.parse(fs.readFileSync(path.join(repo, "tests", "tool-wire-cases.json"), "utf8"));
const regexCase = wireCases.find(test => test.name === "regex-v1");
const gitCommand = 'git status --short && echo "=== DIFF STAT ===" && git diff --stat && git diff --cached --stat && echo "=== MAIN DIFF ===" && git diff src/main';
const rawQuotedCommand = '{"tool":"command","args":{"command":"' + gitCommand + '","cwd":"."}}';
const malformedRead = toolCases.find(test => test.name === "read-trailing-comma").text;
const repairedRead = JSON.stringify({tool:"read",args:{path:"src/file.txt"}});
const dataQuestion = "解释 JSON 里的 tool 和 result。\n第二行  保留空格与引号：\"示例\"。";
const tableAnswer = `<p>校准结果如下。</p><table><caption>观测记录</caption>
<thead><tr><th>位置</th><th>读数</th><th>备注</th></tr></thead><tbody>
<tr><th scope="row">东侧</th><td>3 | 4</td><td>第一行<br>第二行<button>操作控件</button></td></tr>
<tr><th scope="row">西侧</th><td></td><td>路径\\|末尾</td></tr>
<tr hidden><td>隐藏行</td></tr></tbody></table><p>这些是合成样例。</p>`;
// Synthetic page at the intercepted Gemini origin. Only explicit user-query and
// completed model-response nodes are observed, just as in the real adapter.
const fixture = `<!doctype html><meta charset="utf-8">
<style>.ql-editor,.query-text-line {white-space:pre-wrap}</style>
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
window.formatReceipts = [];
window.toolGuideReceipts = [];
window.followupText = wire => {
  const end = wire.indexOf("\\n\\n");
  const guide = wire.slice(0, end);
  return end >= 0 && guide.startsWith("运行 shell 命令") && guide.includes("LOCALDESK_COMMAND_V1")
    ? wire.slice(end + 2) : null;
};
window.coveredClicks = 0;
window.showInvitation = () => {
  const dialog = document.createElement("dialog");
  dialog.innerHTML = '<p>登录即可解锁更多功能</p><button type="button">以后再说</button>';
  dialog.querySelector("button").onclick = () => { dialog.close(); dialog.remove(); };
  document.body.append(dialog); dialog.showModal();
};
window.answer = (text, complete = true, prose = "") => {
  const turn = document.createElement("model-response");
  const thoughts = document.createElement("model-thoughts");
  thoughts.hidden = true;
  const note = document.createElement("div"); note.className = "markdown-main-panel"; note.innerText = "thoughts";
  thoughts.append(note); turn.append(thoughts);
  const body = document.createElement("message-content"); body.className = "markdown-main-panel";
  const block = document.createElement(text.startsWith("{") ? "pre" : "p");
  block.textContent = text;
  if (prose) body.append(document.createTextNode(prose));
  body.append(block); turn.append(body);
  if (complete) turn.append(document.createElement("message-actions"));
  historyEl.append(turn);
};
const wireCases = ${JSON.stringify(wireCases)};
function wireAnswer(wire) {
  window.answer("");
  const body = historyEl.lastElementChild.querySelector("message-content");
  body.replaceChildren();
  const fenced = /^\x60{3}([^\\r\\n]*)\\r?\\n([\\s\\S]*?)\\r?\\n\x60{3}(?:\\r?\\n)?$/.exec(wire);
  if (fenced) {
    const pre = document.createElement("pre"), code = document.createElement("code");
    if (fenced[1]) code.dataset.language = fenced[1];
    code.textContent = fenced[2]; pre.append(code); body.append(pre);
  } else {
    const p = document.createElement("p");
    p.textContent = wire; body.append(p);
  }
}
editor.addEventListener("input", () => { send.disabled = !editor.textContent; });
send.addEventListener("click", () => {
  if (send.disabled) return;
  // Quill stores one line per paragraph. innerText can add blank lines for
  // paragraph margins, which changes what the fixture pretends Gemini received.
  const wire = [...editor.childNodes].map(node => node.textContent).join("\\n");
  const text = window.followupText(wire) ?? wire;
  if (document.querySelector("dialog[open]")) { window.coveredClicks++; return; }
  if (window.interceptSend) { window.interceptSend = false; window.showInvitation(); return; }
  window.sent.push(wire);
  const turn = document.createElement("user-query");
  const body = document.createElement("div"); body.className = "query-text";
  const hint = document.createElement("h2"); hint.className = "cdk-visually-hidden";
  hint.innerText = "你说 " + wire.slice(0, 50); body.append(hint);
  const line = document.createElement("p"); line.className = "query-text-line"; line.innerText = wire;
  body.append(line); turn.append(body); historyEl.append(turn);
  // Gemini remounts prior bubbles when a new turn arrives.
  for (const old of [...historyEl.children].slice(0, -1)) old.replaceWith(old.cloneNode(true));
  editor.replaceChildren(); send.disabled = true;
  if (text.includes("本次网页连接标识")) {
    if (location.pathname === "/app") history.pushState({}, "", "/app/test-chat");
    window.answer(text.includes("${openingQuestion}") ? "${readmeFact} 日晷校准项目。" : "已连接工作台。");
  }
  if (text.startsWith("协议样例 ")) {
    window.feedbackMode = "matrix";
    window.feedbackCase = text.slice(5);
    wireAnswer(wireCases.find(test => test.name === window.feedbackCase).text);
  }
  if (text === "纠正读取请求" || text === "反复发出错误读取请求" || text === "反复发出错误命令请求") {
    window.feedbackMode = text === "纠正读取请求" ? "repair" : "repeat";
    window.invalidWire = text.includes("命令") ? ${JSON.stringify(rawQuotedCommand)} : ${JSON.stringify(malformedRead)};
    wireAnswer(window.invalidWire);
  }
  if (text === "旧服务命令格式提示") wireAnswer(${JSON.stringify(rawQuotedCommand)});
  if (text === "讲解错误的读取示例") window.answer(${JSON.stringify(malformedRead)}, true, "错误示例如下，请勿执行。");
  if (text === "核对变化中的回复") wireAnswer("LOCALDESK_COMMAND_V1\\n{}\\necho DESK_OBSOLETE");
  if (text === "继续解释校准表") window.answer("表格用于校准日晷的读数。");
  if (text === "逐次核对两条命令") window.answer(JSON.stringify({tool:"command",args:{command:"echo DESK_FIRST"}}));
  if (text === "解释这样的命令格式") window.answer(${JSON.stringify(rawQuotedCommand)}, true, "这是一段命令格式示例：");
  if (text === "展示校准结果表" || text === "展示单格示例表") {
    window.answer("");
    const body = historyEl.lastElementChild.querySelector("message-content");
    body.innerHTML = text === "展示校准结果表" ? ${JSON.stringify(tableAnswer)} : "<table><tr><td><pre></pre></td></tr></table>";
    if (body.querySelector("pre")) body.querySelector("pre").textContent = ${JSON.stringify(exampleData)};
  }
  if (text === ${JSON.stringify(dataQuestion)}) window.answer('{"result":"普通数据","tool":"统计字段"}');
  if (text === "展示带语言标记的示例") {
    window.answer(${JSON.stringify(exampleData)});
    historyEl.lastElementChild.querySelector("pre").className = "language-python";
  }
  if (text === "查看示例文件") window.answer('{"tool":"read","args":{"path":"example.json"}}');
  if (text === "逐字回显文件中的命令样例") window.answer('{"tool":"read","args":{"path":"wire-example.txt"}}');
  if (text === "打印示例记录") window.answer('{"tool":"run","args":{"task":"record"}}');
  if (text === "按原格式展示刚才的执行记录") window.answer(window.lastProgramResult);
  if (text === "按需查看工具说明后查找 Python 文件") {
    window.answer(JSON.stringify({tool:"tool_help",args:{tool:"search"}}));
  }
  if (text === "一次读取两个项目文件") {
    window.answer(JSON.stringify({tool:"read",args:{files:["src/help-example.py","missing.txt"]}}));
  }
  if (text === "在同一批次执行两次检查") {
    wireAnswer(JSON.stringify([
      {tool:"command",args:{command:"echo first-check"}},
      {tool:"command",args:{command:"echo second-check"}}
    ]));
  }
  if (text === "把报告偏好放在一组问题里") window.answer(JSON.stringify({tool:"ask_user",args:{questions:[
    {id:"format",question:"使用哪种格式？",options:["文档","表格"]},
    {id:"topics",question:"包含哪些内容？",options:["摘要","示例"],multiple:true}
  ]}}));
  if (text === "将校准结果存起来") window.answer(JSON.stringify({tool:"write",args:{path:"checked.txt",content:"checked"}}));
  if (text === "模拟生成中") window.answer("正在计算温差", false);
  if (text === "模拟服务错误") {
    const model = document.createElement("model-response");
    const error = document.createElement("response-error"); error.textContent = "服务暂不可用，请稍后重试";
    model.append(error); historyEl.append(model);
  }
  try {
    const packet = JSON.parse(text);
    if (Array.isArray(packet.results)) {
      window.toolBatchReceipt = packet.results;
      window.answer("已收到整批回执");
    } else if (packet.result?.code === "invalid_tool_request") {
      window.formatReceipts.push(packet.result);
      if (window.feedbackMode === "repair") window.answer(${JSON.stringify(repairedRead)});
      else if (window.feedbackMode === "repeat") wireAnswer(window.invalidWire);
      else window.answer("已收到格式提示：" + window.feedbackCase);
    } else if (packet.result?.cancelled && window.matrix) {
      window.answer("已收到测试拒绝");
    } else if (packet.result?.tool === "command") {
      if (packet.result.output?.trim() === "DESK_FIRST") {
        window.answer(${JSON.stringify(regexCase.text)}, false);
      } else {
        window.answer("收到第二条命令的退出码 " + packet.result.exit_code);
      }
    } else if (packet.result?.tool === "ask_user") {
      window.answer("按已提交的选择使用" + packet.result.answers.format.selected[0] + "，" + packet.result.answers.topics.text);
    } else if (packet.result?.tool === "tool_help" && packet.result.name === "search") {
      window.toolGuideReceipts.push(packet.result);
      const glob = packet.result.examples.find(example => example.args.mode === "glob");
      window.answer(JSON.stringify(glob));
    } else if (packet.result?.tool === "search" && packet.result.mode === "glob") {
      window.answer("按说明找到文件：" + packet.result.matches.map(match => match.path).join("、"));
    } else if (packet.result?.tool === "read" && Array.isArray(packet.result.files)) {
      window.batchReceipt = packet.result;
      window.answer("批量结果：" + packet.result.files.map(file => file.path).join("、"));
    } else if (packet.result?.tool === "read" && window.feedbackMode === "repair") {
      window.answer("修正后的读取完成：" + packet.result.text);
    } else if (packet.result?.tool === "read" && packet.result.path === "wire-example.txt") {
      wireAnswer(packet.result.text);
    } else if (packet.result?.tool === "read" && packet.result.path === "example.json") {
      window.answer("文件里的 tool 只是示例字段。");
    } else if (packet.result?.tool === "run" && packet.result.task === "record") {
      window.lastProgramResult = text;
      window.answer("标准输出中的 tool 和 args 是记录的内容。");
    } else if (packet.result?.tool === "read") {
      window.answer(JSON.stringify({tool:"write", args:{path:"summary.txt",content:"approved"}}));
    } else if (packet.result?.tool === "search" && packet.result.mode === "content") {
      window.answer(JSON.stringify({tool:"edit", args:{path:"sample.txt",old_text:"sample result",new_text:"updated sample"}}));
    } else if (["write","edit"].includes(packet.result?.tool)) {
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
  return async (action, expectedFeedback, newQuestion) => {
    const expression = `(async () => {
      let button;
      for (let i = 0; i < 100; i++) {
        button = document.querySelector('[data-action="${action}"]');
        if (button?.closest("details")) button.closest("details").open = true;
        if (button?.offsetWidth) break;
        await new Promise(resolve => setTimeout(resolve, 30));
      }
      if (!button?.offsetWidth) return "hidden: " + document.getElementById("context").textContent;
      const changeQuestion = ${newQuestion === undefined ? "null" : JSON.stringify(newQuestion)};
      if (changeQuestion !== null) {
        const field = document.getElementById("question");
        field.value = changeQuestion;
        field.dispatchEvent(new Event("input", {bubbles:true}));
      }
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
  for (const dir of ["src", "local", "events", "scripts"]) fs.mkdirSync(path.join(workspace, dir));
  fs.writeFileSync(path.join(workspace, "src", "fixture.txt"), "ExcelUtil.fill\nExcelUtilXfill\n");
  fs.writeFileSync(path.join(workspace, "src", "file.txt"), "sample result\n");
  fs.writeFileSync(path.join(workspace, "src", "help-example.py"), "# Tool guide smoke fixture\n");
  for (const file of ["template.yaml", "build.gradle"]) fs.writeFileSync(path.join(workspace, file), "fixture\n");
  fs.writeFileSync(path.join(workspace, "sample.txt"), "sample result\n");
  fs.writeFileSync(path.join(workspace, "example.json"), exampleData);
  fs.writeFileSync(path.join(workspace, "wire-example.txt"), regexCase.text);
  fs.writeFileSync(path.join(workspace, "README.md"), "# 合成项目\n将日晷读数转换成 " + readmeFact + " 校准表。\n");
  const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  const tasks = path.join(base, "tasks.json");
  fs.writeFileSync(tasks, JSON.stringify({record:[python, "-c", "import sys; print(sys.argv[1])", exampleData]}));
  const child = spawn(python, ["-m", "localdesk", "--no-browser", workspace, "--tasks", tasks], { cwd: repo });
  let context;
  try {
    const url = await serverUrl(child);
    context = await chromium.launchPersistentContext(path.join(base, "profile"), {
      channel: "chrome", headless: true, args: ["--enable-unsafe-extension-debugging"],
      ignoreDefaultArgs: ["--disable-extensions"]
    });
    const cdp = await context.browser().newBrowserCDPSession();
    const { id } = await cdp.send("Extensions.loadUnpacked", { path: path.join(repo, "extension") });
    const action = async (page, name, feedback, question) => (await openAction(cdp, id, page))(name, feedback, question);
    const desk = context.pages()[0];
    const location = new URL(url);
    async function diagnosticsReport() {
      const response = await desk.request.post(location.origin + "/api/diagnostics/export", {
        headers:{Origin:location.origin, "X-Desk-Token":location.hash.slice(1)}, data:{}
      });
      assert(response.ok());
      return response.json();
    }
    const starts = [], toolRequests = [], answerPosts = [], diagnostics = [];
    desk.on("request", request => {
      if (request.url().endsWith("/api/bridge/answer")) answerPosts.push(request.postDataJSON());
      if (request.url().endsWith("/api/bridge/start")) starts.push(request.postDataJSON());
      if (request.url().endsWith("/api/bridge/request")) toolRequests.push(request.postDataJSON().text);
      if (request.url().endsWith("/api/diagnostics/event")) diagnostics.push(request.postDataJSON());
    });
    await desk.goto(url);
    await desk.waitForFunction(() => document.querySelector("#desk-prompt")?.textContent);
    await desk.locator("#manual-panel > summary").click();
    const introButton = desk.locator("#prepare-intro");
    await desk.locator("#desk-request").fill("已有草稿");
    assert.equal(await introButton.isDisabled(), true);
    await desk.locator("#desk-request").fill("");
    await introButton.click();
    await desk.locator("#review").waitFor();
    assert.equal(await desk.locator("#intro-text").textContent(), "");
    await desk.locator("#execute").click();
    await desk.locator("#copy-intro").waitFor();
    const intro = await desk.locator("#intro-text").textContent();
    assert(intro.includes(readmeFact) && intro.includes("README.md"));
    assert(intro.endsWith("介绍下这个项目是做什么的？"));
    assert(!intro.includes('"tool":') && !intro.includes(workspace));
    await context.grantPermissions(["clipboard-read", "clipboard-write"], {origin: new URL(url).origin});
    await desk.locator("#copy-intro").click();
    assert.equal(await desk.evaluate(() => navigator.clipboard.readText()), intro);
    await desk.locator("#manual-panel > summary").click();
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
    const selectionWire = wireCases.find(test => test.name === "literal-boundaries");
    await chat.evaluate(text => {
      const pre = document.querySelector("#reply");
      pre.textContent = text;
      const range = document.createRange(); range.selectNodeContents(pre);
      const selected = window.getSelection(); selected.removeAllRanges(); selected.addRange(range);
    }, selectionWire.text);
    await action(chat, "request");
    await confirm.waitFor();
    assert.equal(await desk.locator("#desk-request").inputValue(), selectionWire.text);
    assert((await desk.locator("#review-detail").textContent()).includes(selectionWire.request.args.command));
    await desk.locator("#cancel").click();
    const blockedDraftEvent = desk.waitForRequest(req => req.url().endsWith("/api/diagnostics/event") &&
      req.postDataJSON().code === "web_draft_blocked");
    const refuseDraft = await action(chat, "start", "输入框已有草稿");
    await refuseDraft();
    assert.deepEqual((await blockedDraftEvent).postDataJSON(), {code:"web_draft_blocked"});
    await editor.fill("");
    await chat.evaluate(() => window.showInvitation());
    const blockedStart = await action(chat, "start", "请先在 Gemini 页面处理弹窗");
    await blockedStart();
    assert.equal(await editor.textContent(), "");
    await chat.getByRole("button", {name:"以后再说"}).click();
    await desk.getByRole("button", {name: openingQuestion}).click();
    assert.equal(await desk.locator("#opening-question").inputValue(), openingQuestion);
    await desk.locator('input[name="policy"][value="read"]').click();
    await desk.locator("#question-help").filter({hasText:"自动读取项目文件"}).waitFor();
    await (await action(chat, "pair-chat", "已配对此聊天"))();
    await desk.locator("#source-web").click();
    // Optional diagnostics may be missing on an older Desk. The main RPC
    // channel must still send the question and receive the answer.
    const noDiagnostics = "**/api/diagnostics/event";
    await desk.route(noDiagnostics, route => route.fulfill({
      status:404, contentType:"application/json", body:JSON.stringify({error:"Unavailable"})
    }));
    const noEndpoint = desk.waitForResponse(response => response.url().endsWith("/api/diagnostics/event") &&
      response.request().postDataJSON().code === "web_started");
    await desk.locator("#send-message").click();
    await chat.waitForFunction(() => window.sent.length === 1 && location.pathname === "/app/test-chat");
    assert.deepEqual(starts, [{kind:"web", question:openingQuestion}], "The paired workspace contributes the opening question");
    const firstMessage = await chat.evaluate(() => window.sent[0]);
    assert(firstMessage.includes(openingQuestion), "The ordinary question travels with the first message");
    assert(firstMessage.includes(readmeFact), "Read authorization supplies actual README context in the first message");
    const answers = desk.locator('#messages > [data-role="assistant"]');
    await answers.filter({hasText:readmeFact}).waitFor();
    assert.equal((await noEndpoint).status(),404);
    await desk.unroute(noDiagnostics);
    assert(!await answers.filter({hasText:"thoughts"}).count(), "Hidden thought text is excluded");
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
    await chat.evaluate(() => {
      window.interceptSend = true; // The website diverts a send click into a sign-in invitation.
      document.querySelector("model-response:last-child").append(document.createElement("message-actions"));
    });
    await chat.getByRole("dialog").waitFor();
    await delay(1900);
    assert.equal(await chat.evaluate(() => window.sent.length), 3, "Intercepted click is not a delivered result");
    await chat.getByRole("button", {name:"以后再说"}).click();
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

    await desk.locator('input[name="policy"][value="ask"]').click();
    await desk.locator("#question-help").filter({hasText:"每次批准"}).waitFor();
    const reconnected = await action(chat, "start", "自动往返已开启", "");
    await reconnected();
    assert.deepEqual(starts[1], {kind:"web"}, "Clearing the question in the popup permits a normal chat-first follow-up");
    const secondStart = await chat.evaluate(() => window.sent.at(-1));
    assert(!secondStart.includes(readmeFact), "Ask mode does not send README content before approval");
    await delay(1200);
    await editor.fill("修改"); await chat.locator(".send-button").click();
    await chat.evaluate(() => window.answer(JSON.stringify({tool:"write", args:{path:"wrong-chat.txt", content:"x"}})));
    await confirm.waitFor();
    await chat.evaluate(() => history.pushState({}, "", "/app/another-chat"));
    await confirm.waitFor({state: "hidden"});
    assert.equal(fs.existsSync(path.join(workspace, "wrong-chat.txt")), false);
    assert.equal(await chat.evaluate(() => window.sent.length), 8, "No result sent across a chat switch");
    await desk.locator("#bridge-setup").waitFor();
    await desk.locator('input[name="policy"][value="read"]').click();
    await desk.locator("#question-help").filter({hasText:"自动读取项目文件"}).waitFor();
    const searchChat = await action(chat, "start", "自动往返已开启", "");
    await searchChat();
    await editor.fill("在文本里找到 sample result，把它改成 updated sample。");
    await chat.locator(".send-button").click();
    await chat.evaluate(() => window.answer(JSON.stringify({tool:"search", args:{mode:"content",query:"sample result"}})));
    await confirm.waitFor();
    assert.equal(await desk.locator("#tool-label").textContent(), "edit", "Read mode searches content and awaits approval for edit");
    await desk.locator("#review-detail .addition").filter({hasText:"updated sample"}).waitFor();
    await desk.locator("#review-detail .deletion").filter({hasText:"sample result"}).waitFor();
    assert.equal(fs.readFileSync(path.join(workspace, "sample.txt"), "utf8"), "sample result\n");
    const found = await chat.evaluate(() => window.sent.map(text => {try {return JSON.parse(text).result;} catch {return null;}})
      .find(result => result?.tool === "search" && result.mode === "content"));
    assert(!found.error && JSON.stringify(found).includes("sample.txt"), "Content search returned the real match");
    const previousModalEvents = diagnostics.filter(event => event.code === "web_modal_waiting").length;
    const modalEvent = desk.waitForRequest(req => req.url().endsWith("/api/diagnostics/event") &&
      req.postDataJSON().code === "web_modal_waiting");
    await chat.evaluate(() => window.showInvitation()); // This time the dialog appears before approval.
    const beforeModal = await chat.evaluate(() => window.sent.length);
    await confirm.click();
    await delay(1800);
    assert.deepEqual((await modalEvent).postDataJSON(), {code:"web_modal_waiting"});
    assert.equal(diagnostics.filter(event => event.code === "web_modal_waiting").length, previousModalEvents + 1,
      "A blocked modal emits once, independently of polling");
    assert.equal(await editor.textContent(), "", "Do not insert results behind an open modal");
    assert.equal(await chat.evaluate(() => window.sent.length), beforeModal);
    await chat.getByRole("button", {name:"以后再说"}).click();
    await chat.waitForFunction(() => window.sent.some(text => {try {return JSON.parse(text).result?.tool === "edit";} catch {return false;}}));
    assert.equal(fs.readFileSync(path.join(workspace, "sample.txt"), "utf8"), "updated sample\n");
    await desk.locator('#messages > [data-role="tool"]').filter({hasText:"sample.txt"}).first().waitFor();
    await desk.locator('input[name="policy"][value="ask"]').click();
    await editor.fill("最后读一遍"); await chat.locator(".send-button").click();
    await chat.evaluate(text => window.answer(text), reply);
    await confirm.waitFor();
    await chat.evaluate(() => window.showInvitation());
    await confirm.click();
    await delay(1500);
    const held = await chat.evaluate(() => window.sent.length);
    const stopHold = await action(chat, "stop", "已停止自动往返");
    await stopHold();
    await chat.getByRole("button", {name:"以后再说"}).click();
    await delay(1200);
    assert.equal(await chat.evaluate(() => window.sent.length), held, "Stopping a modal wait must not send later");
    assert.equal(await editor.textContent(), "");
    assert.equal(await chat.evaluate(() => window.coveredClicks), 0, "Never click Send behind a modal");
    const timeoutChat = await action(chat, "start", "自动往返已开启", "");
    await timeoutChat();
    await chat.evaluate(() => window.showInvitation());
    const expiredModal = desk.waitForResponse(response => response.url().endsWith("/api/diagnostics/event") &&
      response.request().postDataJSON().code === "web_modal_timeout");
    const serviceWorker = context.serviceWorkers().find(worker => worker.url().endsWith("/worker.js"));
    await serviceWorker.evaluate(async () => {
      const {active} = await chrome.storage.session.get("active");
      for (let i = 0; i < 40; i++) {
        const ping = await chrome.tabs.sendMessage(active.tabId, {command:"ping", bridge:active.bridge});
        if (ping.modalWaiting) break;
        if (i === 39) throw Error("Expected a modal wait");
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      // Simulate waking the isolated content script after two minutes. Avoid a
      // real multi-minute delay and leave the server and user's system clock alone.
      await chrome.scripting.executeScript({target: {tabId:active.tabId}, func: () => {
        const actual = Date.now.bind(Date);
        Date.now = () => actual() + 121000;
        document.querySelector("dialog[open] button").click();
      }});
    });
    await desk.locator("#bridge-setup").waitFor();
    const reason = await serviceWorker.evaluate(async () => (await chrome.storage.session.get("lastStop")).lastStop);
    assert(reason.includes("超时"), "A late wake cannot resume an expired modal wait");
    assert((await expiredModal).ok());
    const recentEvents = (await diagnosticsReport()).events.filter(event => event.source === "extension");
    for (const code of ["web_draft_blocked","web_modal_waiting","web_modal_timeout","web_route_changed"]) {
      assert(recentEvents.some(event => event.code === code), code + " can be exported after disconnecting");
    }
    // Pairing survives a Desk reload. Connect from Desk and keep all subsequent
    // interaction in its transcript, including draft holds and approval cards.
    await desk.reload();
    await desk.locator("#source-web").click();
    await desk.locator("#web-connect").click();
    await desk.locator("#bridge-state").filter({hasText:"已连接"}).waitFor();
    const sendQuestion = async text => {
      await desk.locator("#opening-question").fill(text);
      await desk.locator("#send-message").click();
    };
    const firstCount = await chat.evaluate(() => window.sent.length);
    await editor.fill("稍后修改的网页草稿");
    await sendQuestion("继续解释校准表");
    await desk.locator("#activity").filter({hasText:"草稿"}).waitFor();
    assert.equal(await editor.innerText(), "稍后修改的网页草稿");
    assert.equal(await chat.evaluate(() => window.sent.length), firstCount);
    await editor.fill("");
    await answers.filter({hasText:"表格用于校准日晷的读数。"}).waitFor();
    await sendQuestion("继续解释校准表");
    await desk.waitForFunction(() => [...document.querySelectorAll('#messages > [data-role="assistant"]')]
      .filter(el => el.textContent.includes("表格用于校准日晷的读数。")).length === 2);
    assert.equal(await chat.evaluate(() => window.sent.filter(text => window.followupText(text) === "继续解释校准表").length), 2,
      "Two separately submitted identical messages have different delivery IDs");
    await sendQuestion("模拟生成中");
    await desk.locator("#activity").filter({hasText:"正在计算温差"}).waitFor();
    await chat.evaluate(() => {
      const model = document.querySelector("model-response:last-child");
      model.querySelector("message-content p").textContent = "本轮温差为四度。";
      model.append(document.createElement("message-actions"));
    });
    await answers.filter({hasText:"本轮温差为四度。"}).waitFor();
    await sendQuestion("将校准结果存起来");
    await confirm.waitFor();
    assert(!fs.existsSync(path.join(workspace, "checked.txt")));
    await confirm.click();
    await answers.filter({hasText:"任务已完成"}).waitFor();
    assert.equal(fs.readFileSync(path.join(workspace,"checked.txt"),"utf8"), "checked");
    const natural = (await answers.allTextContents()).join("");
    assert(!natural.includes("old task") && !natural.includes('"tool":') && !natural.includes("thoughts"),
      "Only new natural answers enter the local conversation");
    const beforeExamples = toolRequests.length;
    await sendQuestion("展示校准结果表");
    const report = answers.filter({hasText:"校准结果如下。"});
    await report.getByText("这些是合成样例。",{exact:true}).waitFor();
    await report.getByText("观测记录",{exact:true}).waitFor();
    assert.deepEqual(await report.getByRole("columnheader").allTextContents(),["位置","读数","备注"]);
    assert.deepEqual(await report.getByRole("cell").allTextContents(),["东侧","3 | 4","第一行 第二行","西侧","","路径\\|末尾"]);
    assert(!/隐藏行|操作控件/.test(await report.textContent()));
    await sendQuestion("展示单格示例表");
    await answers.getByRole("cell",{name:exampleData,exact:true}).waitFor();
    assert.equal(toolRequests.length,beforeExamples,"A tool-shaped code sample in a table is ordinary response data");
    await sendQuestion(dataQuestion);
    await answers.filter({hasText:"普通数据"}).waitFor();
    assert.equal(await chat.evaluate(q => window.sent.filter(text => window.followupText(text) === q).length, dataQuestion), 1,
      "The follow-up includes the current command guide and preserves each character of the user's multiline question");
    await sendQuestion("展示带语言标记的示例");
    await answers.filter({hasText:"example-only.txt"}).waitFor();
    assert.equal(toolRequests.length, beforeExamples, "Data and explicitly labeled code examples are not tool calls");
    await desk.locator('input[name="policy"][value="all"]').click();
    await desk.locator("#question-help").filter({hasText:"自动"}).waitFor();
    await sendQuestion("查看示例文件");
    await answers.filter({hasText:"文件里的 tool 只是示例字段。"}).waitFor();
    await sendQuestion("打印示例记录");
    await answers.filter({hasText:"标准输出中的 tool 和 args 是记录的内容。"}).waitFor();
    assert.deepEqual(toolRequests.slice(beforeExamples).map(text => JSON.parse(text)), [
      {tool:"read",args:{path:"example.json"}}, {tool:"run",args:{task:"record"}}
    ], "Only the two completed assistant calls ran across remounted historical bubbles");
    const recorded = await chat.evaluate(() => window.sent.flatMap(text => {
      try { return [JSON.parse(text).result].filter(Boolean); } catch { return []; }
    }));
    assert.equal(recorded.find(result => result.path === "example.json").text, exampleData);
    const printed = recorded.find(result => result.task === "record");
    assert.equal(printed.exit_code, 0);
    assert.equal(printed.output.trimEnd(), exampleData);
    assert(!fs.existsSync(path.join(workspace,"example-only.txt")), "File data and command output cannot initiate another call");
    await sendQuestion("按原格式展示刚才的执行记录");
    await answers.filter({hasText:'"exit_code": 0'}).waitFor();
    assert.equal(toolRequests.length, beforeExamples + 2, "A later question can quote tool output as ordinary data");
    const beforeCommands = toolRequests.length;
    await sendQuestion("解释这样的命令格式");
    await answers.filter({hasText:"这是一段命令格式示例"}).waitFor();
    assert.equal(answerPosts.at(-1).command_candidate, undefined, "Prose next to a code sample cannot produce a command warning");
    assert.equal(toolRequests.length, beforeCommands, "An explained command is not an operation");
    await sendQuestion("逐次核对两条命令");
    await desk.locator("#review-detail").filter({hasText:"echo DESK_FIRST"}).waitFor();
    await confirm.click();
    await chat.locator("model-response:last-child").filter({hasText:"LOCALDESK_COMMAND_V1"}).waitFor();
    await delay(1100);
    assert.equal(toolRequests.length, beforeCommands + 1, "An incomplete command cannot enter approval");
    await chat.evaluate(() => document.querySelector("model-response:last-child").append(document.createElement("message-actions")));
    await desk.locator("#review-detail").filter({hasText:regexCase.request.args.command}).waitFor();
    assert.equal(toolRequests.length, beforeCommands + 2);
    assert.equal(toolRequests.at(-1), regexCase.text, "The service receives the exact model response");
    const commandResults = () => chat.evaluate(() => window.sent.flatMap(text => {
      try { const r = JSON.parse(text).result; return r?.tool === "command" ? [r] : []; }
      catch { return []; }
    }));
    assert.equal((await commandResults()).length, 1, "The second command waits for its own approval even in all mode");
    await confirm.click();
    await answers.filter({hasText:"收到第二条命令的退出码 0"}).waitFor();
    const results = await commandResults();
    assert.equal(results.length, 2);
    assert.equal(results[1].exit_code, 0);
    assert(results[1].output.includes("ExcelUtil.fill") && !results[1].output.includes("ExcelUtilXfill") &&
      !results[1].output.includes("NO_RESIDUAL_REFERENCES"), "grep sees the literal escaped dot in the third line");
    const beforeEcho = toolRequests.length;
    const echo = desk.waitForRequest(req => req.url().endsWith("/api/bridge/answer") && req.postDataJSON().text === regexCase.text);
    await sendQuestion("逐字回显文件中的命令样例");
    assert.equal((await echo).postDataJSON().command_candidate, undefined);
    assert.deepEqual(toolRequests.slice(beforeEcho).map(text => JSON.parse(text)),
      [{tool:"read",args:{path:"wire-example.txt"}}], "Verbatim file data cannot open a second approval");
    await desk.locator('input[name="policy"][value="ask"]').click();
    const beforeHelp = toolRequests.length;
    await sendQuestion("按需查看工具说明后查找 Python 文件");
    await confirm.waitFor();
    assert.equal(await desk.locator("#tool-label").textContent(), "search", "Help needs no approval, while search does");
    const guide = await chat.evaluate(() => window.toolGuideReceipts.at(-1));
    const glob = guide.examples.find(example => example.args.mode === "glob");
    assert.deepEqual(toolRequests.slice(beforeHelp).map(text => JSON.parse(text)), [
      {tool:"tool_help",args:{tool:"search"}}, glob
    ]);
    assert.equal(await answers.filter({hasText:"按说明找到文件："}).count(), 0);
    await confirm.click();
    await answers.filter({hasText:"按说明找到文件：src/help-example.py"}).waitFor();
    const beforeBatch = toolRequests.length;
    await sendQuestion("一次读取两个项目文件");
    await confirm.waitFor();
    assert.equal(await desk.locator("#tool-label").textContent(), "read");
    assert.deepEqual(toolRequests.slice(beforeBatch).map(text => JSON.parse(text)),
      [{tool:"read",args:{files:["src/help-example.py","missing.txt"]}}]);
    assert.equal(await chat.evaluate(() => window.batchReceipt), undefined,
      "A batch read in ask mode waits for one approval");
    await confirm.click();
    await answers.filter({hasText:"批量结果：src/help-example.py、missing.txt"}).waitFor();
    const batch = await chat.evaluate(() => window.batchReceipt);
    assert.equal(batch.tool, "read");
    assert.equal(batch.read_count, 1);
    assert.equal(batch.files[0].text, "# Tool guide smoke fixture\n");
    assert(batch.files[1].error && !Object.hasOwn(batch.files[1], "text"));
    await sendQuestion("在同一批次执行两次检查");
    for (const marker of ["first-check","second-check"]) {
      await desk.locator("#review-detail").filter({hasText:"echo " + marker}).waitFor();
      assert.equal(await chat.evaluate(() => window.toolBatchReceipt),undefined);
      await confirm.click();
    }
    await answers.filter({hasText:"已收到整批回执"}).waitFor();
    assert.deepEqual(await chat.evaluate(() => window.toolBatchReceipt.map(({result}) =>
      [result.exit_code, result.output.trim()])), [[0,"first-check"],[0,"second-check"]]);
    await chat.evaluate(() => { window.matrix = true; });
    for (const test of wireCases) {
      const transfer = desk.waitForRequest(req => req.url().endsWith("/api/bridge/request") || req.url().endsWith("/api/bridge/answer"));
      const count = await chat.evaluate(() => window.formatReceipts.length);
      await sendQuestion("协议样例 " + test.name);
      const packet = await transfer, body = packet.postDataJSON();
      if (test.kind === "request") {
        assert(packet.url().endsWith("/request"), test.name + " must enter review");
        await confirm.waitFor();
        if (test.request.tool === "command") {
          assert((await desk.locator("#review-detail").textContent()).includes(test.request.args.command), test.name + " command changed");
        }
        const receipt = desk.waitForRequest(req => req.url().endsWith("/api/bridge/answer") &&
          req.postDataJSON().text === "已收到测试拒绝");
        await desk.locator("#cancel").click();
        await receipt;
      } else if (test.kind === "error") {
        assert(packet.url().endsWith("/request"), test.name + " must return a diagnostic to the same conversation");
        // Chrome reconstructs fences around rendered code. CRLF and LF are
        // equivalent delimiters, while every command character must survive.
        assert.equal(body.text.replace(/\r\n/g,"\n"), test.text.replace(/\r\n/g,"\n"),
          test.name + " must preserve the original request");
        await chat.waitForFunction(n => window.formatReceipts.length === n + 1, count);
        const feedback = await chat.evaluate(() => window.formatReceipts.at(-1));
        assert.equal(feedback.executed, false);
        assert.equal(feedback.tool, "command");
        assert(feedback.error.includes(test.contains), test.name);
        await answers.last().filter({hasText:"已收到格式提示：" + test.name}).waitFor();
      } else {
        assert(packet.url().endsWith("/answer"), test.name + " must remain an answer");
        assert.equal(body.command_candidate, undefined, test.name);
        assert.equal(body.tool_candidate, undefined, test.name);
      }
    }
    await chat.evaluate(() => { window.matrix = false; });
    const beforeRepair = toolRequests.length;
    await sendQuestion("讲解错误的读取示例");
    await answers.filter({hasText:"错误示例如下，请勿执行。"}).waitFor();
    assert.equal(toolRequests.length, beforeRepair);
    assert.equal(answerPosts.at(-1).tool_candidate, undefined);
    await sendQuestion("纠正读取请求");
    await confirm.waitFor();
    assert.deepEqual(toolRequests.slice(beforeRepair), [malformedRead, repairedRead], "A corrected request still needs ordinary approval");
    const readError = await chat.evaluate(() => window.formatReceipts.at(-1));
    assert.equal(readError.code, "invalid_tool_request"); assert.equal(readError.tool, "read"); assert.equal(readError.executed, false);
    assert.equal(await desk.locator('[data-request-error="true"]').last().locator(".request-original pre").textContent(),
      malformedRead, "The failed tool card retains the exact original beside the corrected request");
    await confirm.click();
    await answers.filter({hasText:"修正后的读取完成：sample result"}).waitFor();

    for (const [question, original, flag] of [["反复发出错误读取请求", malformedRead, "tool_candidate"],
                                            ["反复发出错误命令请求", rawQuotedCommand, "command_candidate"]]) {
      const calls = toolRequests.length, count = await chat.evaluate(() => window.formatReceipts.length);
      const stopped = desk.waitForRequest(req => req.url().endsWith("/api/bridge/answer") && req.postDataJSON()[flag] === true);
      await sendQuestion(question);
      const final = (await stopped).postDataJSON();
      assert.equal(final.text, original);
      assert.deepEqual(toolRequests.slice(calls), [original, original], "Two automatic error replies per question");
      assert.equal(await chat.evaluate(() => window.formatReceipts.length), count + 2);
      await answers.last().locator(".tool-format-error").waitFor();
    }
    const beforeLegacy = toolRequests.length;
    await desk.route("**/api/bridge/classify", route => route.fulfill({
      contentType:"application/json", body:JSON.stringify({kind:"command_error", error:"旧工作台格式提示"})
    }));
    try {
      const displayed = desk.waitForRequest(req => req.url().endsWith("/api/bridge/answer") && req.postDataJSON().command_candidate === true);
      await sendQuestion("旧服务命令格式提示");
      assert.equal((await displayed).postDataJSON().text, rawQuotedCommand);
      assert.equal(toolRequests.length, beforeLegacy, "An older service without retry support must not receive a malformed tool call");
    } finally {await desk.unroute("**/api/bridge/classify");}
    const beforeChange = toolRequests.length;
    let classifyStarted, releaseClassification;
    const started = new Promise(resolve => { classifyStarted = resolve; });
    const release = new Promise(resolve => { releaseClassification = resolve; });
    await desk.route("**/api/bridge/classify", async route => {
      if (!route.request().postDataJSON().text.includes("DESK_OBSOLETE")) return route.continue();
      classifyStarted(); await release; await route.continue();
    });
    try {
      await sendQuestion("核对变化中的回复");
      await Promise.race([started, delay(7000).then(() => {throw Error("Missing classification RPC");})]);
      await chat.locator("model-response:last-child message-content").evaluate(el => { el.textContent = "模型已经改为自然语言回答。"; });
      releaseClassification();
      await answers.filter({hasText:"模型已经改为自然语言回答。"}).waitFor();
      assert.equal(toolRequests.length, beforeChange, "A stale successful classification cannot submit a changed reply");
    } finally {
      releaseClassification();
      await desk.unroute("**/api/bridge/classify");
    }
    await sendQuestion("把报告偏好放在一组问题里");
    await desk.getByRole("radio",{name:"表格",exact:true}).check();
    await desk.getByRole("button",{name:"下一题",exact:true}).click();
    await desk.getByRole("checkbox",{name:"摘要",exact:true}).check();
    await desk.getByRole("checkbox",{name:"示例",exact:true}).check();
    const form = desk.locator("#question-form");
    await form.locator("textarea").fill("同时列出版本号");
    await form.getByRole("button",{name:"复核回答",exact:true}).click();
    const countReceipts = () => chat.evaluate(() => window.sent.filter(text => {
      try { return JSON.parse(text).result?.tool === "ask_user"; } catch { return false; }
    }).length);
    assert.equal(await countReceipts(),0);
    await form.getByRole("button",{name:"确认提交",exact:true}).click();
    await answers.filter({hasText:"按已提交的选择使用表格，同时列出版本号"}).waitFor();
    assert.equal(await countReceipts(),1);
    const failureEvent = desk.waitForResponse(response => response.url().endsWith("/api/diagnostics/event") &&
      response.request().postDataJSON().code === "web_response_error");
    await sendQuestion("模拟服务错误");
    const serviceError = desk.locator("#bridge-error").filter({hasText:"服务暂不可用"});
    await serviceError.getByRole("button",{name:"查看连接"}).waitFor();
    const diagnosticResponse = await failureEvent;
    assert(diagnosticResponse.ok(), "Store the safe extension error in the local report");
    assert.deepEqual(diagnosticResponse.request().postDataJSON(), {code:"web_response_error"});
    for (const diagnostic of diagnostics) {
      assert.deepEqual(Object.keys(diagnostic), ["code"]);
      assert.match(diagnostic.code, /^web_[a-z_]+$/);
    }
    const diagnosticReport = await diagnosticsReport();
    assert(diagnosticReport.events.some(event => event.source === "extension" && event.code === "web_response_error"));
    const reportText = JSON.stringify(diagnosticReport);
    for (const sensitive of [workspace, readmeFact, "我的草稿", "服务暂不可用", "sample result", location.hash.slice(1)]) {
      assert(!reportText.includes(sensitive), "Project, chat, vendor error and token strings stay out of the report");
    }
    assert.equal(await chat.evaluate(() => window.sent.filter(text => window.followupText(text) === "模拟服务错误").length), 1,
      "Vendor errors are reported without retransmitting the question");
    console.log("Extension flow passed: local conversation, status, approvals, drafts, worker restart, modal resume/expiry, site errors and navigation guards.");
  } finally {
    child.kill();
    if (context) await context.close();
    fs.rmSync(base, { recursive: true, force: true });
  }
}

smoke().catch(error => { console.error(error); process.exitCode = 1; });
