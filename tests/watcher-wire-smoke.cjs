// Focused DOM and classifier regression using an isolated desktop Chrome.
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const repo = path.resolve(__dirname, "..");
const watcher = fs.readFileSync(path.join(repo, "extension", "watcher.js"), "utf8");
const batch = JSON.stringify([{tool:"read",args:{path:"sample.txt"}}, {tool:"list",args:{}}]);
const commandBatch = JSON.stringify([{tool:"list",args:{}}, {tool:"command",args:{command:"git status --short"}}]);
const git = "LOCALDESK_COMMAND_V1\n{}\ngit status --short";
const malformed = "LOCALDESK_COMMAND_V1\nnot-json\ngit status --short";
const textBlock = text => ({text, language:"text"});

async function smoke() {
  const browser = await chromium.launch({channel:"chrome"});
  try {
    const page = await browser.newPage();
    const listener = "  chrome.runtime.onMessage.addListener";
    assert(watcher.includes(listener));
    await page.addScriptTag({content:
      "globalThis.chrome = {runtime:{onMessage:{addListener(){}}}};\n" + watcher.replace(listener,
        "  globalThis.inspectReply = standaloneWireText;\n  globalThis.testFirstTurnRoute = firstTurnRoute;\n" + listener)
    });
    const cases = [
      {plain:batch, kind:"request"},
      {blocks:[{text:batch,language:"json"}], kind:"request"},
      {blocks:[{text:commandBatch,language:"json"}], kind:"request"},
      {blocks:[{html:'{"tool":"write","args":{"path":"doc.md","content":"<a href=\\"https://example.com\\">https://example.com</a>"}}',language:"json"}], kind:"request"},
      {plain:commandBatch.slice(0, -1) + ",]", kind:"tool_error"},
      {blocks:[{text:'[{"result":"ordinary data"}]',language:"json"}], kind:null},
      {blocks:[textBlock(git),textBlock(git)], kind:"command_error"},
      {blocks:[textBlock(git),textBlock(malformed)], kind:"command_error"},
      {blocks:[textBlock(git),textBlock(git)], prose:"这些是示例。", kind:null},
      {blocks:[textBlock(git),textBlock("git status --short")], kind:null},
      {blocks:[{text:batch,language:"json"}], wrapper:"blockquote", kind:null},
      {blocks:[{text:batch,language:"json"}], pending:true, kind:null}
    ];
    const wires = await page.evaluate(cases => cases.map(({plain,blocks,prose,wrapper,pending}) => {
      const model = document.createElement("model-response");
      const panel = document.createElement("message-content");
      model.append(panel);
      if (!pending) model.append(document.createElement("message-actions"));
      if (prose) panel.append(prose);
      if (plain) panel.append(plain);
      const container = wrapper ? panel.appendChild(document.createElement(wrapper)) : panel;
      for (const {text,html,language} of blocks || []) {
        const pre = container.appendChild(document.createElement("pre"));
        const code = pre.appendChild(document.createElement("code"));
        code.dataset.language = language;
        if (html) code.innerHTML = html;
        else code.textContent = text;
      }
      document.body.append(model);
      return globalThis.inspectReply(model);
    }), cases);
    const routeChecks = await page.evaluate(() => ({
      appOk: globalThis.testFirstTurnRoute("/app", "/app/chat-123"),
      userAppOk: globalThis.testFirstTurnRoute("/u/0/app", "/u/0/app/chat_456"),
      gemOk: globalThis.testFirstTurnRoute("/gem/coding-helper", "/gem/coding-helper/turn-789"),
      userGemOk: globalThis.testFirstTurnRoute("/u/1/gem/abc", "/u/1/gem/abc/xyz"),
      crossGemNo: globalThis.testFirstTurnRoute("/gem/abc", "/gem/other/xyz"),
      nestedNo: globalThis.testFirstTurnRoute("/app", "/app/a/b"),
    }));
    assert.deepEqual(routeChecks, {appOk:true, userAppOk:true, gemOk:true, userGemOk:true, crossGemNo:false, nestedNo:false});
    const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
    const classified = spawnSync(python, ["-c", "import json,sys; from localdesk.protocol import classify_bridge_message as classify; print(json.dumps([classify(text)['kind'] if text is not None else None for text in json.load(sys.stdin)]))"],
      {cwd:repo, encoding:"utf8", input:JSON.stringify(wires)});
    assert.equal(classified.status, 0, classified.stderr || String(classified.error));
    assert.deepEqual(JSON.parse(classified.stdout), cases.map(test => test.kind));
    assert.equal(wires[0], batch);
  } finally { await browser.close(); }
  console.log("Watcher passed standalone tool batches, separate V1 frames, and ordinary content guards.");
}

smoke().catch(error => {console.error(error); process.exitCode = 1;});
