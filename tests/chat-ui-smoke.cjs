// Run after python3 scripts/build.py. Playwright controls the packaged Desk;
// the test peer uses the same authenticated HTTP transport as the extension.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {setTimeout: delay} = require("node:timers/promises");
const {chromium} = require("playwright");

async function run() {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "gemini-local-ui-"));
  const project = path.join(directory, "星图计划");
  fs.mkdirSync(project);
  const notes = path.join(project, "notes.md");
  fs.writeFileSync(notes, "待校准\n");
  fs.mkdirSync(path.join(project, "资料"));
  fs.writeFileSync(path.join(project, ".hidden"), "");
  const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  const tasks = path.join(directory, "tasks.json");
  fs.writeFileSync(tasks, JSON.stringify({check:[python, "-c", "print('calibration missing'); raise SystemExit(3)"]}));
  const archive = path.resolve(__dirname, "../dist/gemini-local-desk.pyz");
  const service = spawn(python, [archive, project, "--tasks", tasks, "--no-browser"], {cwd:directory});
  let browser;
  try {
    let url;
    for await (const line of createInterface({input:service.stdout})) {
      if (line.startsWith("http://127.")) { url = new URL(line); break; }
    }
    assert(url, "Packaged Desk should announce a local address");
    const api = async (route, body) => {
      const response = await fetch(url.origin + "/api/" + route, {
        method:"POST", headers:{"Content-Type":"application/json", Origin:url.origin, "X-Desk-Token":url.hash.slice(1)},
        body:JSON.stringify(body)
      });
      const data = await response.json();
      assert.equal(response.status, 200, JSON.stringify(data));
      return data;
    };
    browser = await chromium.launch({channel:"chrome"});
    const page = await browser.newPage({viewport:{width:1280, height:800}});
    const errors = [];
    const localPreviews = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("request", r => { if (r.url().endsWith("/api/preview")) localPreviews.push(JSON.parse(r.postDataJSON().text)); });
    await page.goto(url.href);
    const bridge = (await api("bridge/start", {kind:"web"})).id;
    const peer = (route, fields={}) => api("bridge/" + route, {bridge, ...fields});
    async function completedTool(id, timeout=8000) {
      const deadline = Date.now() + timeout;
      while (Date.now() < deadline) {
        const status = await peer("status");
        if (status.id === id && status.state === "done") return status;
        await delay(100);
      }
      assert.fail("The tool did not finish after the approval decision: " + id);
    }
    await peer("answer", {id:(await peer("status")).question_id, text:"协议已就绪"});
    const input = page.locator("#opening-question");
    const feed = page.locator("#messages");
    await page.waitForFunction(() => !document.getElementById("bridge-live").hidden);
    async function ask(text) {
      await input.fill(text);
      await page.waitForFunction(() => !document.getElementById("send-message").disabled);
      await input.press("Enter");
      for (let i = 0; i < 40; i++) {
        const message = (await peer("status")).outbound;
        if (message) {
          assert.equal(message.text, text);
          await peer("delivered", {id:message.id});
          return message.id;
        }
        await delay(200);
      }
      assert.fail("Message entered on the local page did not reach the peer");
    }

    const directoryQuestion = await ask("列出当前目录下的文件和子目录");
    const listRequest = JSON.stringify({tool:"list",args:{path:"."}});
    await peer("request", {id:"list-root", text:listRequest});
    await page.locator("#execute").waitFor();
    assert.equal(await feed.locator(".directory-entry").count(), 0);
    await page.locator("#execute").click();
    const listing = JSON.parse((await completedTool("list-root")).reply).result;
    assert.deepEqual(listing.entries, [{name:"资料",type:"dir"},{name:"notes.md",type:"file"}]);
    const listingView = feed.locator(".directory-result");
    await listingView.locator('[data-type="dir"]').filter({hasText:"资料"}).waitFor();
    await listingView.locator('[data-type="file"]').filter({hasText:"notes.md"}).waitFor();
    assert.equal(await listingView.getByText(".hidden").count(), 0);
    await peer("ack", {id:"list-root"});
    await peer("answer", {id:directoryQuestion, text:'{"path":"."}'});
    const listCard = feed.locator('[data-tool="list"] details.tool-card').first();
    await listCard.locator(":scope > summary").click();
    await listCard.locator(":scope > summary").getByText("已列出 2 项",{exact:true}).waitFor();
    await feed.getByRole("button",{name:"在本机查看目录"}).click();
    await listingView.locator('[data-type="file"]').filter({hasText:"notes.md"}).waitFor();
    assert.equal(localPreviews.length,0,"Reveal the verified result from this turn without another read");

    const emptyQuestion = await ask("资料目录里有什么？");
    await peer("request", {id:"list-empty", text:JSON.stringify({tool:"list",args:{path:"资料"}})});
    await page.locator("#execute").click();
    assert.deepEqual(JSON.parse((await completedTool("list-empty")).reply).result.entries, []);
    await feed.locator(".directory-empty").filter({hasText:"此目录没有可见条目。"}).waitFor();
    await peer("ack", {id:"list-empty"});
    await peer("answer", {id:emptyQuestion, text:"资料目录里没有可见条目。"});

    const contextQuestion = await ask("查看项目概览");
    await peer("request",{id:"context",text:JSON.stringify({tool:"context",args:{}})});
    await page.locator("#execute").click();
    await completedTool("context");
    const contextCard = feed.locator('[data-tool="context"]');
    await contextCard.locator(".directory-entry").getByText("notes.md",{exact:true}).waitFor();
    await contextCard.getByText("项目概览原始结果",{exact:true}).click();
    await contextCard.locator(".context-data pre").filter({hasText:"entries_truncated"}).waitFor();
    await peer("ack",{id:"context"});
    await peer("answer",{id:contextQuestion,text:"概览已返回。"});

    await input.fill("把记录改为已校准");
    await input.dispatchEvent("keydown", {key:"Enter", code:"Enter", isComposing:true});
    assert.equal(await input.inputValue(), "把记录改为已校准");
    assert.equal((await peer("status")).outbound, undefined);
    const first = await ask("把记录改为已校准");
    await peer("activity", {state:"generating", id:first, text:"正在检查记录"});
    await page.getByText("正在检查记录", {exact:true}).first().waitFor();
    const edit = {tool:"edit", args:{path:"notes.md", old_text:"待校准", new_text:"已校准"}};
    await peer("request", {id:"edit-1", text:JSON.stringify(edit)});
    await page.locator("#execute").waitFor();
    assert.equal(fs.readFileSync(notes, "utf8"), "待校准\n");
    await page.reload();
    await page.locator("#execute").click();
    await completedTool("edit-1");
    assert.equal(fs.readFileSync(notes, "utf8"), "已校准\n");
    await peer("ack", {id:"edit-1"});
    const answer = "**校准完成**，见 `notes.md`。\n\n```text\n已校准\n```\n\n<img src=x onerror=alert(1)>";
    await peer("answer", {id:first, text:answer});
    await feed.getByText("校准完成", {exact:true}).waitFor();
    assert.equal(await feed.locator("img, script").count(), 0);
    assert.equal(await feed.locator("pre code").filter({hasText:"已校准"}).count(), 1);

    const second = await ask("运行 check");
    await peer("request", {id:"run-1", text:JSON.stringify({tool:"run",args:{task:"check"}})});
    await page.locator("#execute").click();
    const done = await completedTool("run-1");
    const result = JSON.parse(done.reply).result;
    assert.equal(result.exit_code, 3);
    assert.match(result.output, /calibration missing/);
    await peer("ack", {id:"run-1"});
    await peer("answer", {id:second, text:"检查退出码为 3。请查看输出。"});
    await feed.getByText("检查退出码为 3。请查看输出。", {exact:true}).waitFor();
    const failed = (await api("chat/history", {})).messages.find(m => m.tool === "run");
    assert.equal(failed.state, "error");
    const commandCard = feed.locator("details.tool-card").filter({hasText:"退出码 3"});
    await commandCard.locator("summary").click();
    await commandCard.getByText("calibration missing", {exact:true}).waitFor();

    // Run a project-owned fixture with all four command outcomes. The subprocess
    // writes markers only under the temporary project.
    const workdir = path.join(project,"资料");
    fs.writeFileSync(path.join(workdir,"fixture.py"), [
      "import sys, time", "from pathlib import Path", "case = sys.argv[1]",
      "Path(case + '.started').write_text('started')",
      "if case.startswith('recover-'):", "    with open(case + '.count', 'a') as f: f.write('ran\\n')",
      "    print(case)", "    sys.exit(4)",
      "if case == 'failed':", "    print('temporary command failed')", "    sys.exit(7)",
      "if case == 'timeout':", "    print('x' * 48000 + 'timeout capture tail', flush=True)",
      "else:", "    print('before stop', flush=True)",
      "time.sleep(45)", "Path(case + '.finished').write_text('finished')"
    ].join("\n"));
    const executable = process.platform === "win32" ? '"' + python + '"' : "'" + python.replaceAll("'", "'\\''") + "'";
    const shellLine = name => executable + " fixture.py " + name;
    const commandRequest = name => {
      const args = {command:shellLine(name),cwd:"资料"};
      if (name === "timeout") args.timeout_seconds = 3;
      return JSON.stringify({tool:"command",args});
    };
    const started = name => fs.existsSync(path.join(workdir,name+".started"));
    async function waitStarted(name) {
      for (let i = 0; !started(name) && i < 100; i++) await delay(60);
      assert(started(name),"expected the approved command to start");
    }
    async function requestCommand(name) {
      const question = await ask("验证临时命令 " + name);
      const ticket = await peer("request",{id:name,text:commandRequest(name)});
      assert.equal(ticket.state,"pending","every temporary command must get individual approval");
      await page.getByText("允许执行这条临时命令？",{exact:true}).waitFor();
      const detail = await page.locator("#review-detail").innerText();
      assert(detail.includes(shellLine(name)) && detail.includes("资料") && /cmd\.exe|\/bin\/sh/i.test(detail));
      assert(!started(name));
      return question;
    }
    await api("policy",{mode:"all"});
    const deniedQuestion = await requestCommand("denied");
    await page.locator("#cancel").click();
    assert(JSON.parse((await completedTool("denied")).reply).result.cancelled);
    assert(!started("denied"));
    await peer("ack",{id:"denied"});
    await peer("answer",{id:deniedQuestion,text:"已保留原状态。"});

    const failQuestion = await requestCommand("failed");
    await page.locator("#execute").click();
    const failResult = JSON.parse((await completedTool("failed")).reply).result;
    assert.equal(failResult.exit_code,7); assert.equal(failResult.cwd,"资料"); assert(started("failed"));
    const failedCard = feed.locator('[data-tool="command"] .tool-card').filter({hasText:"退出码 7"});
    await failedCard.locator("summary").click(); await failedCard.getByText("temporary command failed",{exact:true}).waitFor();
    await peer("ack",{id:"failed"}); await peer("answer",{id:failQuestion,text:"已报告失败。"});

    const stoppedQuestion = await requestCommand("chat-stop");
    await page.locator("#execute").click(); await waitStarted("chat-stop");
    await page.locator("#command-stop").click();
    assert(JSON.parse((await completedTool("chat-stop")).reply).result.cancelled);
    await feed.locator('[data-tool="command"][data-state="interrupted"] .tool-status').filter({hasText:"运行已中止"}).waitFor();
    assert(!fs.existsSync(path.join(workdir,"chat-stop.finished")));
    await peer("ack",{id:"chat-stop"}); await peer("answer",{id:stoppedQuestion,text:"已中止命令。"});

    const timeoutQuestion = await requestCommand("timeout");
    await page.locator("#execute").click();
    const timeoutResult = JSON.parse((await completedTool("timeout",45000)).reply).result;
    assert(timeoutResult.timeout_seconds === 3 && timeoutResult.timed_out && !timeoutResult.cancelled && timeoutResult.output_truncated &&
      timeoutResult.output.includes("timeout capture tail"));
    const timeoutCard = feed.locator('[data-tool="command"] .tool-card').filter({hasText:"执行超时（3 秒）"});
    await timeoutCard.locator("summary").click();
    await timeoutCard.locator(".command-result pre").filter({hasText:"timeout capture tail"}).waitFor();
    await timeoutCard.getByText("聊天记录仅显示部分输出。",{exact:true}).waitFor();
    await timeoutCard.getByText("工具采集的输出已截断。",{exact:true}).waitFor();
    await peer("ack",{id:"timeout"}); await peer("answer",{id:timeoutQuestion,text:"执行已超时。"});
    await api("policy",{mode:"ask"});

    await page.setViewportSize({width:390, height:844});
    await page.emulateMedia({reducedMotion:"reduce"});
    await page.reload();
    await feed.getByText("校准完成", {exact:true}).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    assert(await input.isVisible());
    const third = await ask("保留原记录");
    await peer("request", {id:"write-1", text:JSON.stringify({tool:"write",args:{path:"notes.md",content:"覆盖"}})});
    await page.locator("#cancel").click();
    assert.equal(JSON.parse((await completedTool("write-1")).reply).result.cancelled, true);
    await peer("ack", {id:"write-1"});
    await peer("answer", {id:third, text:"保留原记录。"});
    assert.equal(fs.readFileSync(notes, "utf8"), "已校准\n");
    const pathOnly = await ask("返回路径");
    const toolCount = await feed.locator("details.tool-card").count();
    await peer("answer", {id:pathOnly, text:"{'path':'.'}"});
    const pathMessage = feed.locator('[data-role="assistant"]').filter({hasText:"{'path':'.'}"});
    const reveal = pathMessage.getByRole("button",{name:"在本机查看目录"});
    await reveal.waitFor();
    assert.equal(await feed.locator("details.tool-card").count(), toolCount);
    assert.equal(localPreviews.length,0,"A path-only reply does not authorize reading anything");
    await input.fill("保留我的草稿");
    await reveal.click();
    assert.deepEqual(localPreviews,[{tool:"list",args:{path:"."}}]);
    assert.equal(await pathMessage.locator(".directory-entry").count(),0);
    await pathMessage.getByRole("button",{name:"取消",exact:true}).click();
    await reveal.click();
    await pathMessage.getByRole("button",{name:"确认读取"}).click();
    await pathMessage.locator('[data-type="file"]').getByText("notes.md",{exact:true}).waitFor();
    assert.equal(await input.inputValue(),"保留我的草稿");
    assert.equal((await peer("status")).outbound,undefined,"Local recovery does not share the listing with Gemini");
    await input.fill("");
    await api("policy",{mode:"read"});
    // Replay an incomplete historical result through the normal history UI.
    // Only its stored result is changed. The directory read still uses the real service.
    const historyPage = await browser.newPage();
    await historyPage.route("**/api/chat/history",async route => {
      const history = await (await route.fetch()).json();
      const row = history.messages?.find(m => m.tool === "list");
      if (row) row.result = JSON.stringify({result:{tool:"list",path:"."}});
      await route.fulfill({json:history});
    });
    await historyPage.goto(url.href);
    const incomplete = historyPage.locator('[data-tool="list"]').filter({hasText:"清单缺失"});
    await incomplete.getByText("这条记录没有保存子项清单，无法判断目录是否为空。").waitFor();
    await incomplete.getByRole("button",{name:"在本机查看目录"}).click();
    await incomplete.locator(".directory-entry").getByText("notes.md",{exact:true}).waitFor();
    assert.equal(await incomplete.getByRole("button",{name:"确认读取"}).count(),0);
    await historyPage.close();
    await peer("stop", {reason:"绑定的测试标签页已关闭。"});
    await page.getByText("绑定的测试标签页已关闭。", {exact:true}).first().waitFor();
    await page.setViewportSize({width:1280,height:800});
    await api("policy",{mode:"all"});
    await page.locator("#manual-panel>summary").click();
    async function manualPreview(name) {
      await page.locator("#desk-request").fill(commandRequest(name)); await page.locator("#desk-preview").click();
      await page.getByText("允许执行这条临时命令？",{exact:true}).waitFor(); assert(!started(name));
    }
    await manualPreview("manual-denied"); await page.locator("#cancel").click();
    const terminal = page.locator("#manual-command-result");
    await terminal.getByText("临时命令 · 已拒绝",{exact:true}).waitFor();
    assert(JSON.parse(await page.locator("#desk-result").textContent()).result.cancelled); assert(!started("manual-denied"));
    await manualPreview("manual-stop"); await page.locator("#execute").click(); await waitStarted("manual-stop");
    await page.reload(); await page.locator("#command-stop").click();
    await terminal.locator("strong").filter({hasText:"运行已中止"}).waitFor();
    await terminal.getByText("before stop",{exact:true}).waitFor();
    const manualResult = await page.locator("#desk-result").textContent(); assert(JSON.parse(manualResult).result.cancelled);
    await page.context().grantPermissions(["clipboard-read","clipboard-write"],{origin:url.origin});
    await page.locator("#copy-result").click(); assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),manualResult);
    await page.reload(); await terminal.locator("strong").filter({hasText:"运行已中止"}).waitFor();
    assert.equal(await page.locator("#desk-result").textContent(),manualResult);
    await page.locator("#manual-panel>summary").click();
    const draft = page.locator("#desk-request");
    for (const name of ["recover-original","recover-edited"]) {
      await manualPreview(name);
      // Let the real server run once, then lose only its response to the tab.
      await page.route("**/api/execute",async route => {
        assert((await route.fetch()).ok());
        await route.abort("failed");
      },{times:1});
      let release;
      const gate = new Promise(resolve => {release = resolve;});
      await page.route("**/api/command/result",async route => {
        await gate; await route.continue();
      },{times:1});
      const requested = page.waitForRequest("**/api/command/result");
      await page.locator("#execute").click();
      await page.locator("#notice-text").filter({hasText:"执行状态尚未确认"}).waitFor();
      await requested;
      const edited = name === "recover-edited" ? listRequest : "";
      try {if (edited) await draft.fill(edited);}
      finally {release();}
      await terminal.getByText(name,{exact:true}).waitFor();
      assert.equal(await draft.inputValue(),edited);
      assert.equal(await page.locator("#notice").isVisible(),false);
      assert.equal(fs.readFileSync(path.join(workdir,name+".count"),"utf8").trim(),"ran");
    }
    // A second tab replaces the locally retained manual result. The old tab
    // must explain the missing result after reload instead of silently losing it.
    const superseding = await api("preview",{text:JSON.stringify({tool:"command",args:{command:"echo new-result"}})});
    await api("execute",{id:superseding.id});
    await page.reload();
    await page.locator("#notice-text").filter({hasText:"未能恢复这次手动命令的结果"}).waitFor();
    assert.equal(await page.locator("#result-panel").isVisible(),false);
    assert.deepEqual(errors, []);
    console.log("Packaged chat UI passed desktop and mobile round trips, approvals, command denial, nonzero exit, timeout, truncated output, interruption and manual result recovery.");
  } finally {
    if (browser) await browser.close();
    const ended = service.exitCode !== null || service.signalCode !== null
      ? Promise.resolve() : new Promise(resolve => service.once("exit", resolve));
    service.kill();
    await ended;
    fs.rmSync(directory, {recursive:true, force:true});
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
