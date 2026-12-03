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
    page.on("pageerror", e => errors.push(e.message));
    await page.goto(url.href);
    const bridge = (await api("bridge/start", {kind:"web"})).id;
    const peer = (route, fields={}) => api("bridge/" + route, {bridge, ...fields});
    async function completedTool(id) {
      for (let i = 0; i < 80; i++) {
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
    await peer("answer", {id:directoryQuestion, text:"找到了这两项。"});

    const emptyQuestion = await ask("资料目录里有什么？");
    await peer("request", {id:"list-empty", text:JSON.stringify({tool:"list",args:{path:"资料"}})});
    await page.locator("#execute").click();
    assert.deepEqual(JSON.parse((await completedTool("list-empty")).reply).result.entries, []);
    await feed.locator(".directory-empty").filter({hasText:"此目录没有可见条目。"}).waitFor();
    await peer("ack", {id:"list-empty"});
    await peer("answer", {id:emptyQuestion, text:"资料目录里没有可见条目。"});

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
    await peer("answer", {id:pathOnly, text:'{"path":"."}'});
    await feed.locator(".directory-hint").waitFor();
    assert.equal(await feed.locator("details.tool-card").count(), toolCount);
    await peer("stop", {reason:"绑定的测试标签页已关闭。"});
    await page.getByText("绑定的测试标签页已关闭。", {exact:true}).first().waitFor();
    assert.deepEqual(errors, []);
    console.log("Packaged chat UI passed desktop and mobile round trips, refresh, approvals, command failure, draft rendering, and disconnect.");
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
