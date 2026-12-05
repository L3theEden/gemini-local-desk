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

async function revealTool(locator) {
  await locator.waitFor({state:"attached"});
  const group = locator.locator("xpath=ancestor::details[contains(@class,'readonly-group')]");
  if (await group.count() && await group.getAttribute("open") === null) await group.locator(":scope > summary").click();
}
async function closePanel(page, id) {
  const dialog = page.locator("#" + id);
  if (await dialog.isVisible() && await dialog.getAttribute("data-motion") !== "closing") await dialog.locator("[data-close-dialog]").first().click();
  await dialog.waitFor({state:"hidden"});
}
async function openPanel(page, kind) {
  const id = kind + "-dialog";
  for (const other of ["connection-dialog","trusted-dialog","recovery-dialog"]) if (other !== id) await closePanel(page,other);
  if (await page.locator("#" + id).isVisible()) return;
  const trigger = page.locator(kind === "connection" ? "#model-chip" : "#open-" + kind);
  if (!await trigger.isVisible()) await page.locator("#toggle-menu").click();
  await trigger.click();
}
async function openManual(page) {
  await openPanel(page,"recovery");
  await page.locator("#recovery-manual-tab").click();
}
async function manualDraft(page, text) {
  await openManual(page); await page.locator("#desk-request").fill(text);
}
async function downloadDiagnostics(page, button) {
  const opened = !await button.isVisible();
  if (opened) {await openPanel(page,"recovery"); await page.locator("#recovery-diagnostics-tab").click();}
  const [download] = await Promise.all([page.waitForEvent("download"),button.click()]);
  assert.match(download.suggestedFilename(),/^gemini-local-desk-diagnostics-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z\.json$/);
  const text = fs.readFileSync(await download.path(),"utf8");
  await download.delete();
  if (opened) await closePanel(page,"recovery-dialog");
  return {text, report:JSON.parse(text)};
}

// Simulate the Mac transport boundary only. The real packaged page handles
// source selection, progress, errors, history and resuming after a lost reply.
async function checkMacResume(browser,python,archive,project) {
  const fixture = String.raw`
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from localdesk.engine import Engine
from localdesk.server import DeskServer

root = Path(sys.argv[2])
server = DeskServer(Engine(root, {}), root, {})
server._mac_available = lambda: True
server.on_bridge_start = lambda *args: None
attempts = []
server.on_bridge_can_resume = lambda key: len(attempts) < 4
def resume(old, new):
    attempts.append((old, new))
    if len(attempts) <= 2:
        raise ValueError("请先回到原聊天并等候生成结束。")
server.on_bridge_resume = resume
pair_attempts = []
def pair(new_id, prompt, expected_reply):
    pair_attempts.append((new_id, prompt, expected_reply))
    if len(pair_attempts) == 1:
        raise ValueError("尚未看到匹配的验证码回复。")
    if len(pair_attempts) == 2:
        raise ValueError("无法唯一核对配对问答。")
server.on_bridge_pair = pair
opening = server.dispatch("/api/bridge/start", {"kind": "mac", "question": "原聊天中的问题"})
server.dispatch("/api/policy", {"mode": "read"})
server.dispatch("/api/bridge/request", {"bridge": opening["id"], "id": "previous-list", "text": '{"tool":"list","args":{"path":"."}}'})
server.dispatch("/api/bridge/ack", {"bridge": opening["id"], "id": "previous-list"})
server.dispatch("/api/policy", {"mode": "ask"})
server.dispatch("/api/bridge/answer", {"bridge": opening["id"], "id": opening["question_id"],
                                      "text": "示例的第二部分\n[表格]\n[非文本内容]"})
server.fail_bridge(opening["id"], "测试会话已离开原窗口。")
print(server.origin + "/#" + server.token, flush=True)
server.serve_forever()
`;
  const service = spawn(python,["-I","-c",fixture,archive,project],{cwd:project});
  const page = await browser.newPage({viewport:{width:1280,height:800}});
  const resumes = [], sends = [], unexpected = [], original = "原聊天中的问题";
  const legacyResult = '{"result":{"path":".","entries":[null]}}';
  const pairBegins = [], pairFinishes = [];
  let release, initialId, resumedId;
  page.on("request",r=>{
    const action = new URL(r.url()).pathname;
    if (action === "/api/chat/send") sends.push(r.postDataJSON());
    if (action === "/api/bridge/pair/begin") pairBegins.push(r.postDataJSON());
    if (["/api/bridge/start","/api/bridge/request","/api/execute"].includes(action)) unexpected.push(action);
  });
  await page.route("**/api/chat/history",async route=>{
    const history = await (await route.fetch()).json();
    if (history.messages) history.messages.splice(1,0,{id:"legacy-list",role:"tool",state:"executed",tool:"list",text:"旧目录回执",result:legacyResult});
    return route.fulfill({json:history});
  });
  await page.route("**/api/bridge/resume",async route=>{
    resumes.push(route.request().postDataJSON());
    if (resumes.length <= 2) {initialId = resumes[0].bridge; return route.continue();}
    if (resumes.length === 3) {
      await new Promise(resolve=>{release = resolve;});
      const response = await route.fetch(); assert(response.ok());
      resumedId = (await response.json()).id;
      return route.fulfill({response});
    }
    const response = await route.fetch(); assert(response.ok());
    return route.abort("failed");  // The real server accepted this last resume.
  });
  await page.route("**/api/bridge/pair/finish",async route=>{
    pairFinishes.push(route.request().postDataJSON());
    if (pairFinishes.length === 1) return route.fulfill({status:410,json:{error:"配对码已过期。"}});
    if (pairFinishes.length === 4) {assert((await route.fetch()).ok()); return route.abort("failed");}
    return route.continue();
  });
  try {
    let address;
    for await (const line of createInterface({input:service.stdout})) {
      if (line.startsWith("http://127.")) {address = line; break;}
    }
    assert(address,"Packaged Mac transport fixture should announce its address");
    await page.goto(address);
    const banner = page.locator("#bridge-error"), panel = page.locator("#mac-resume-panel"), input = page.locator("#opening-question");
    const fromBanner = banner.getByRole("button",{name:"接回原聊天"}), fromPanel = panel.getByRole("button",{name:"接回原聊天"});
    await page.locator("#messages").getByText(original,{exact:true}).waitFor();
    const legacy = page.locator('[data-message-id="legacy-list"]');
    await revealTool(legacy); await legacy.getByText("工具回执 · 查看原文",{exact:true}).click();
    assert.equal(await legacy.locator("pre").textContent(),legacyResult);
    assert.equal(await page.locator("#connection").getAttribute("data-state"),"ok");
    await page.getByText(/这条回复含有只能在 Gemini Mac App 中查看的内容/).waitFor();
    await openPanel(page,"connection"); await fromPanel.waitFor(); await closePanel(page,"connection-dialog"); await fromBanner.waitFor();
    const afterFailure = await downloadDiagnostics(page,banner.getByRole("button",{name:"导出诊断信息"}));
    assert.equal(afterFailure.report.scope,"session");
    for (const secret of [original,"测试会话已离开原窗口。",new URL(address).hash.slice(1)]) {
      assert(!afterFailure.text.includes(secret),"Diagnostics should not contain transcript, errors or local token values");
    }
    await input.fill("保留我的追问"); await input.press("Enter");
    assert(await page.locator("#send-message").isDisabled());
    assert.deepEqual(resumes,[]); assert.deepEqual(sends,[]);
    await fromBanner.click(); await banner.getByRole("status").filter({hasText:"请先回到原聊天并等候生成结束。"}).waitFor();
    assert.deepEqual(resumes,[{bridge:initialId}]); assert.equal(await input.inputValue(),"保留我的追问");
    await openPanel(page,"connection"); await fromPanel.click(); await panel.getByRole("status").filter({hasText:"找不到首条消息时，可用配对码连接"}).waitFor();
    await closePanel(page,"connection-dialog");
    await page.setViewportSize({width:390,height:760});
    await banner.getByRole("button",{name:"用配对码连接当前聊天"}).click();
    const mobileDialog = page.getByRole("dialog",{name:"用配对码连接当前聊天"});
    await mobileDialog.getByRole("button",{name:"复制配对消息"}).waitFor();
    await page.keyboard.press("Escape"); await mobileDialog.waitFor({state:"hidden"});
    assert.deepEqual(pairFinishes,[],"Leaving a pairing dialog cannot bind the chat");
    await banner.getByRole("button",{name:"手动传递与核对上条请求"}).click();
    const manual = page.locator("#manual-panel");
    await manual.getByRole("button",{name:"复制已有结果"}).waitFor();
    await page.context().grantPermissions(["clipboard-read","clipboard-write"],{origin:new URL(address).origin});
    await manual.getByRole("button",{name:"复制已有结果"}).click();
    const previousResult = JSON.parse(await page.evaluate(()=>navigator.clipboard.readText()));
    assert.equal(previousResult.result.tool,"list"); assert(Array.isArray(previousResult.result.entries));
    await manual.getByRole("button",{name:"查看上条工具记录"}).click();
    assert(await page.locator('[data-tool="list"] .tool-card[open]').last().isVisible());
    assert(!await page.locator("#main").evaluate(el=>el.inert));
    await page.setViewportSize({width:1280,height:800});
    await openPanel(page,"connection"); await page.locator("#setup-manual").click();
    await manualDraft(page,'{"tool":"write","args":{"path":"unapproved.md","content":"保留草稿"}}');
    await page.locator("#desk-preview").click(); await page.getByText("确认手动请求",{exact:true}).waitFor();
    assert(!fs.existsSync(path.join(project,"unapproved.md")));
    await openPanel(page,"connection");
    const submitted = page.waitForRequest("**/api/bridge/resume"); await fromPanel.click(); await submitted;
    assert(await fromPanel.isDisabled()); assert(await fromBanner.isDisabled());
    await panel.getByRole("status").filter({hasText:"正在核对原聊天窗口"}).waitFor();
    await page.evaluate(()=>{document.getElementById("mac-resume").click();document.getElementById("error-resume").click();});
    assert.equal(resumes.length,3); release();
    await page.locator("#bridge-stop").waitFor(); await banner.waitFor({state:"hidden"}); assert.deepEqual(sends,[]);
    await closePanel(page,"connection-dialog");
    await page.getByText("确认手动请求",{exact:true}).waitFor(); await page.locator("#cancel").click();
    assert(!fs.existsSync(path.join(project,"unapproved.md")));
    assert.equal(await input.inputValue(),"保留我的追问");
    await page.locator("#send-message").click();
    await page.locator("#messages").getByText("保留我的追问",{exact:true}).waitFor();
    assert.notEqual(resumedId,initialId); assert.equal(sends.length,1); assert.equal(sends[0].bridge,resumedId);
    await openPanel(page,"connection"); await page.locator("#bridge-stop").click(); await fromPanel.waitFor(); assert(!await banner.isVisible());
    await page.reload(); await openPanel(page,"connection"); await fromPanel.waitFor(); assert.equal(resumes.length,3);
    await fromPanel.click(); await page.locator("#bridge-stop").waitFor();
    await page.locator("#notice").waitFor({state:"hidden"});
    await page.locator("#messages").getByText(original,{exact:true}).waitFor();
    assert.deepEqual(resumes,[{bridge:initialId},{bridge:initialId},{bridge:initialId},{bridge:resumedId}]); assert.equal(sends.length,1);
    await page.locator("#bridge-stop").click(); await page.reload(); await openPanel(page,"connection"); await page.locator("#mac-pair").waitFor();
    assert(!await fromPanel.isVisible(),"A fresh page offers code pairing even without a resumable Mac bookmark");
    await page.locator("#source-help").getByText(/已有 Mac App 聊天可用配对码接入/).waitFor();
    // No code is generated during polling and no text is sent by the Desk.
    assert.equal(pairBegins.length,1);
    await closePanel(page,"connection-dialog"); await input.fill("配对时也保留的草稿"); await openPanel(page,"connection"); await page.locator("#mac-pair").click();
    const dialog = page.getByRole("dialog",{name:"用配对码连接当前聊天"});
    const finish = dialog.getByRole("button",{name:"完成配对"});
    await dialog.getByRole("button",{name:"复制配对消息"}).click();
    const pairPrompt = await dialog.getByLabel("配对消息",{exact:true}).inputValue();
    assert(pairPrompt.length > 10); assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),pairPrompt);
    assert.deepEqual(pairBegins,[{},{}]); assert.deepEqual(pairFinishes,[]); assert.equal(sends.length,1);
    await finish.click(); await dialog.getByRole("status").filter({hasText:"配对码已过期"}).waitFor();
    assert(await finish.isDisabled()); await dialog.getByRole("button",{name:"获取配对消息"}).click();
    await finish.click(); await dialog.getByRole("status").filter({hasText:"尚未看到匹配的验证码回复"}).waitFor();
    await finish.click(); await dialog.getByRole("status").filter({hasText:"如果同一条配对消息发过多次"}).waitFor();
    const oldPrompt = await dialog.getByLabel("配对消息",{exact:true}).inputValue();
    await dialog.getByRole("button",{name:"换一条配对消息"}).click();
    await dialog.getByRole("status").filter({hasText:"等 Gemini 回显新码"}).waitFor();
    assert.notEqual(await dialog.getByLabel("配对消息",{exact:true}).inputValue(),oldPrompt);
    await finish.click(); await dialog.getByRole("status").filter({hasText:"核对同一次连接"}).waitFor();
    assert.equal(pairFinishes.length,4); await finish.click(); await dialog.waitFor({state:"hidden"});
    await openPanel(page,"connection"); await page.locator("#bridge-stop").waitFor(); assert.equal(await input.inputValue(),"配对时也保留的草稿");
    assert.deepEqual(pairBegins,[{},{},{},{replace:pairFinishes[2].id}]); assert.deepEqual(pairFinishes[1],pairFinishes[2]);
    assert.notEqual(pairFinishes[2].id,pairFinishes[3].id); assert.deepEqual(pairFinishes[3],pairFinishes[4]);
    assert.equal(sends.length,1);
    assert.deepEqual(unexpected,[],"Resuming never starts another chat, resends a prompt or replays a tool");
  } finally {
    if (release) release();
    await page.close();
    const ended = service.exitCode !== null || service.signalCode !== null ? Promise.resolve() :
      new Promise(resolve=>service.once("exit",resolve));
    service.kill(); await ended;
  }
}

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
  const service = spawn(python, [archive, project, "--tasks", tasks, "--no-browser"],
                        {cwd:directory, env:{...process.env, HOME:directory, USERPROFILE:directory}});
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
    await page.addLocatorHandler(page.locator('.readonly-group:not([open])').first(),async group => {await group.locator(':scope > summary').click();},{noWaitAfter:true});
    const errors = [];
    const localPreviews = [];
    const questionSubmits = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("request", r => { if (r.url().endsWith("/api/preview")) localPreviews.push(r.postDataJSON().text); });
    page.on("request", r => { if (r.url().endsWith("/api/questions/submit")) questionSubmits.push(r.postDataJSON()); });
    await page.goto(url.href);
    await page.locator('#connection[data-state="ok"]').waitFor();
    const diagnosticButton = page.locator("#export-diagnostics");
    const fresh = await downloadDiagnostics(page,diagnosticButton);
    assert.equal(fresh.report.schema_version,1);
    assert.equal(fresh.report.scope,"session","Workbench can export without any Gemini connection");
    assert(fresh.report.browser_events.some(event=>event.source === "workbench" && event.code === "page_opened"));
    assert(!fresh.text.includes("星图计划"));
    assert(!fresh.text.includes(url.hash.slice(1)));
    await page.evaluate(() => {
      for (let index = 0; index < 80; index++) {
        window.dispatchEvent(new ErrorEvent("error",{message:"fixture-private-console-detail",filename:"file:///hidden"}));
        window.dispatchEvent(new Event("unhandledrejection"));
      }
      window.dispatchEvent(new ErrorEvent("error",{message:"fixture-private-console-detail",
        filename:location.origin+"/app.js?fixture-private-query#fixture-private-fragment",lineno:155,colno:9}));
    });
    const busy = await downloadDiagnostics(page,diagnosticButton);
    assert.equal(busy.report.browser_events.length,48);
    assert(busy.report.browser_events.some(event=>event.code === "javascript_error"));
    assert(busy.report.browser_events.some(event=>event.code === "javascript_error" &&
      event.script === "app.js" && event.line === 155 && event.column === 9));
    assert(busy.report.browser_events.some(event=>event.code === "unhandled_rejection"));
    assert(!busy.text.includes("fixture-private-") && !busy.text.includes("file:///hidden"));
    const offlineRoutes = "**/api/{overview,chat/history,diagnostics/export}";
    let releaseExport;
    const heldExport = new Promise(resolve=>{releaseExport = resolve;});
    await page.route(offlineRoutes,async route=>{
      if (route.request().url().endsWith("/api/diagnostics/export")) await heldExport;
      await route.abort().catch(()=>{});
    });
    const networkNotice = page.locator("#notice-diagnostics");
    let offline;
    try {
      await networkNotice.waitFor();
      offline = await downloadDiagnostics(page,networkNotice);
    } finally {
      releaseExport();
      await page.unroute(offlineRoutes);
    }
    assert.equal(offline.report.scope,"browser_only");
    assert.equal(offline.report.browser_events.length,48);
    assert(offline.report.browser_events.some(event=>event.code === "local_unreachable"));
    assert(offline.report.browser_events.some(event=>event.code === "api_network_error" && event.operation === "diagnostics/export"));
    assert(offline.report.browser_events.some(event=>event.code === "report_export_failed"));
    assert(!offline.text.includes(url.origin) && !offline.text.includes(url.hash.slice(1)));
    await page.locator("#feedback").getByText(/已下载浏览器诊断报告/).waitFor();
    await networkNotice.waitFor({state:"hidden"});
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
    await api("policy",{mode:"ask"});
    const input = page.locator("#opening-question");
    const feed = page.locator("#messages");
    await page.waitForFunction(() => !document.getElementById("bridge-live").hidden);
    const legacyRule = (await api("overview",{})).allowlist.find(rule=>rule.source === "legacy_task");
    assert(legacyRule && legacyRule.alias === "check", "Legacy --tasks maps to a visible session-scoped trusted command");
    assert.deepEqual((await api("overview",{})).allowlist.filter(rule=>rule.source !== "legacy_task"),[]);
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

    const directoryQuestion = await ask("  列出当前目录下的文件和子目录\n  请保留输入格式  ");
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

    const locate = await ask("找出 notes 并读取开头");
    await peer("request",{id:"lookup",text:JSON.stringify({tool:"search",args:{query:"NOTES"}})});
    await page.locator("#execute").click();
    const found = JSON.parse((await completedTool("lookup")).reply).result.matches;
    assert.deepEqual(found,[{path:"notes.md",type:"file"}]);
    const resultCard = feed.locator('[data-tool="search"] .tool-card');
    await resultCard.locator(":scope > summary").click();
    await resultCard.locator(".discovery-result").getByText("notes.md",{exact:true}).waitFor();
    await peer("ack",{id:"lookup"});
    await peer("request",{id:"read-group",text:JSON.stringify({tool:"read",args:{files:["notes.md","absent.md"]}})});
    await page.locator("#execute").click();
    const batch = JSON.parse((await completedTool("read-group")).reply).result;
    assert.equal(batch.tool,"read");
    assert.deepEqual(batch.files.map(file=>file.path),["notes.md","absent.md"]);
    const batchCard = feed.locator('[data-tool="read"] .tool-card').filter({hasText:"批量读取"});
    await revealTool(batchCard); await batchCard.locator(":scope > summary").click();
    await batchCard.getByText("notes.md · 第 1 行起",{exact:true}).click();
    await batchCard.locator("pre").filter({hasText:"待校准"}).waitFor();
    await batchCard.getByText("absent.md · 未读取",{exact:true}).waitFor();
    await peer("ack",{id:"read-group"});
    await peer("answer",{id:locate,text:"已找到记录文件。"});

    await input.fill("把记录改为已校准");
    await input.dispatchEvent("keydown", {key:"Enter", code:"Enter", isComposing:true});
    assert.equal(await input.inputValue(), "把记录改为已校准");
    assert.equal((await peer("status")).outbound, undefined);
    const first = await ask("把记录改为已校准");
    await peer("activity", {state:"generating", id:first, text:"正在检查记录"});
    await page.getByText("正在检查记录", {exact:true}).first().waitFor();
    const edit = {tool:"edit", args:{path:"notes.md", edits:[{old_text:"待校准", new_text:"已校准"}]}};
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
    await peer("request", {id:"run-1", text:JSON.stringify({tool:"command",args:{command:legacyRule.command}})});
    await page.locator("#execute").click();
    const done = await completedTool("run-1");
    const result = JSON.parse(done.reply).result;
    assert.equal(result.exit_code, 3);
    assert.match(result.output, /calibration missing/);
    await peer("ack", {id:"run-1"});
    await peer("answer", {id:second, text:"检查退出码为 3。请查看输出。"});
    await feed.getByText("检查退出码为 3。请查看输出。", {exact:true}).waitFor();
    const failed = (await api("chat/history", {})).messages.find(m => m.tool === "command");
    assert.equal(failed.state, "error");
    const commandCard = feed.locator("details.tool-card").filter({hasText:"退出码 3"});
    await commandCard.locator("summary").click();
    await commandCard.getByText("calibration missing", {exact:true}).waitFor();
    await api("allowlist/remove",{entry:legacyRule.command,cwd:"."});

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
      await page.getByText("运行本机命令",{exact:true}).waitFor();
      const detail = await page.locator("#review-detail").innerText();
      assert(detail.includes(shellLine(name)) && detail.includes("资料") && /cmd\.exe|\/bin\/sh/i.test(detail));
      assert(!started(name));
      return question;
    }
    await api("policy",{mode:"all"});
    await openPanel(page,"trusted");
    const gitAuto = page.locator("#git-policy");
    assert.equal(await gitAuto.inputValue(),"off");
    await gitAuto.selectOption("read");
    await page.waitForFunction(()=>document.getElementById("git-policy").value === "read");
    assert.equal((await api("session",{})).git_policy,"read");
    await closePanel(page,"trusted-dialog");
    const gitQuestion = await ask("在一个批次中查看 Git 版本和项目目录");
    const gitBatch = JSON.stringify([
      {tool:"command",args:{command:"git --version && git --version"}},
      {tool:"list",args:{path:"."}}
    ]);
    const gitReply = await peer("request",{id:"git-auto-batch",text:gitBatch});
    assert.equal(gitReply.state,"done");
    const [gitReceipt, gitBatchListing] = JSON.parse(gitReply.reply).results.map(packet=>packet.result);
    assert.equal(gitReceipt.authorization,"git");
    assert.equal(gitReceipt.exit_code,0);
    assert.equal((gitReceipt.output.match(/git version/g) || []).length,2);
    assert(gitBatchListing.entries.some(entry=>entry.name === "资料"));
    await feed.locator('[data-tool="command"] .tool-status').filter({hasText:"Git 自动执行"}).waitFor();
    await peer("ack",{id:"git-auto-batch"});
    await peer("answer",{id:gitQuestion,text:"已查看 Git 版本和项目目录。"});
    await openPanel(page,"trusted"); await gitAuto.selectOption("off");
    await page.waitForFunction(()=>document.getElementById("git-policy").value === "off");
    await closePanel(page,"trusted-dialog");
    assert.equal((await api("session",{})).git_auto,false);

    const allowlistPanel = page.locator("#allowlist-settings");
    const allowlistRows = page.locator("#allowlist-list");
    const allowlistCommand = "git --version";
    const literalRequest = cwd => JSON.stringify({tool:"command",args:{command:allowlistCommand,cwd}});
    fs.writeFileSync(path.join(project,"AGENTS.md"),"## 验证\n\n| 检查 | 命令 |\n| --- | --- |\n| Git 版本 | `git --version` |\n");
    await openPanel(page,"trusted");
    await allowlistRows.getByText("尚未添加受信任命令").waitFor();
    const suggestion = page.locator(".allowlist-preset").filter({hasText:allowlistCommand});
    await suggestion.getByRole("button",{name:"信任",exact:true}).waitFor();
    assert.deepEqual((await api("overview",{})).allowlist,[],"Project discovery does not grant authority");
    await suggestion.getByRole("button",{name:"信任",exact:true}).click();
    await allowlistRows.getByText(allowlistCommand,{exact:true}).waitFor();
    const discovered = (await api("overview",{})).allowlist;
    assert.equal(discovered.length,1); assert.equal(discovered[0].source,"discovered");
    assert.equal(discovered[0].command,allowlistCommand);
    await allowlistRows.getByRole("button",{name:`移除白名单命令 ${allowlistCommand}，工作目录 .`,exact:true}).click();
    await allowlistRows.getByText("尚未添加受信任命令").waitFor();

    await allowlistPanel.getByLabel("完整命令").fill(allowlistCommand);
    await allowlistPanel.getByLabel("工作目录（项目相对路径）").fill("资料");
    await allowlistPanel.getByRole("button",{name:"信任这条命令",exact:true}).click();
    await allowlistRows.getByText("git --version",{exact:true}).waitFor();
    await allowlistRows.getByText(/工作目录 资料 · 程序.*git/i).waitFor();
    assert.deepEqual((await api("overview",{})).allowlist.map(({command,cwd})=>({command,cwd})),
      [{command:allowlistCommand,cwd:"资料"}]);

    await closePanel(page,"trusted-dialog");
    async function cancelLiteralCommand(id,cwd) {
      const question = await ask("核对临时命令 " + id);
      const pending = await peer("request",{id,text:literalRequest(cwd)});
      assert.equal(pending.state,"pending");
      await page.locator("#cancel").click();
      assert.equal(JSON.parse((await completedTool(id)).reply).result.cancelled,true);
      await peer("ack",{id});
      await peer("answer",{id:question,text:"本次操作已取消。"});
    }
    await cancelLiteralCommand("literal-wrong-directory",".");
    const allowedQuestion = await ask("查询已登记的 Git 版本");
    const allowed = await peer("request",{id:"literal-allowed",text:literalRequest("资料")});
    assert.equal(allowed.state,"done");
    const allowedResult = JSON.parse(allowed.reply).result;
    assert.equal(allowedResult.authorization,"allowlist");
    assert.equal(allowedResult.exit_code,0);
    assert.match(allowedResult.output,/git version/i);
    await feed.locator('[data-tool="command"] .tool-status').filter({hasText:"白名单自动执行"}).waitFor();
    await peer("ack",{id:"literal-allowed"});
    await peer("answer",{id:allowedQuestion,text:"已取得 Git 版本。"});

    await api("policy",{mode:"read"});
    await cancelLiteralCommand("literal-read-mode","资料");
    await api("policy",{mode:"all"});

    await openPanel(page,"trusted");
    await allowlistPanel.getByRole("button",{name:/移除白名单命令 git --version/}).click();
    await allowlistRows.getByText("尚未添加受信任命令").waitFor();
    await closePanel(page,"trusted-dialog");
    const rememberQuestion = await ask("核对后记住这条命令");
    const pendingLiteral = await peer("request",{id:"literal-remember",text:literalRequest("资料")});
    assert.equal(pendingLiteral.state,"pending");
    assert.equal(pendingLiteral.preview.whitelistable,true);
    const remember = page.getByLabel("成功执行后记住这条命令，供当前项目下次自动执行");
    await remember.waitFor();
    assert.equal(await remember.isChecked(),false);
    await remember.check();
    const rememberRequest = page.waitForRequest("**/api/execute");
    await page.locator("#execute").click();
    assert.deepEqual((await rememberRequest).postDataJSON(),{id:pendingLiteral.preview.id,remember:true});
    assert.equal(JSON.parse((await completedTool("literal-remember")).reply).result.exit_code,0);
    await peer("ack",{id:"literal-remember"});
    await peer("answer",{id:rememberQuestion,text:"已完成命令。"});
    await openPanel(page,"trusted");
    await allowlistPanel.getByRole("button",{name:/移除白名单命令 git --version/}).click();
    await allowlistRows.getByText("尚未添加受信任命令").waitFor();

    await closePanel(page,"trusted-dialog");
    const deniedQuestion = await requestCommand("denied");
    await page.locator("#cancel").click();
    assert(JSON.parse((await completedTool("denied")).reply).result.cancelled);
    assert(!started("denied"));
    await peer("ack",{id:"denied"});
    await peer("answer",{id:deniedQuestion,text:"已保留原状态。"});

    // Only a server diagnostic offers a retry. A plain answer can safely
    // quote a command object even when the entire answer is valid tool JSON.
    const reissueName = "recover-reissued";
    const corrected = JSON.stringify({tool:"command",args:{command:'echo "fixture only" && '+shellLine(reissueName),cwd:"资料"}});
    const fenced = ["```json",corrected,"```"].join("\n");
    const retry = feed.getByRole("button",{name:"让 Gemini 重发命令"});
    const example = await ask("展示一份命令格式说明");
    await peer("answer",{id:example,text:"下面是文档示例。\n"+fenced});
    await feed.getByText("下面是文档示例。",{exact:true}).waitFor();
    assert.equal(await retry.count(),0);
    assert.equal(await feed.locator(".command-format-error").count(),0);
    const echoed = await ask("按原样引用这个示例");
    await peer("answer",{id:echoed,text:corrected});
    const echoedRow = (await api("chat/history",{})).messages.at(-1);
    assert.equal(echoedRow.command_error,undefined);
    const echoCard = feed.locator('[data-message-id="'+echoedRow.id+'"]');
    await echoCard.getByText(corrected,{exact:true}).waitFor();
    assert.equal(await echoCard.locator("[data-resend-request]").count(),0);
    assert.equal(await retry.count(),0);
    assert.equal(await feed.locator(".command-format-error").count(),0);
    async function rejectedRequests(round, name, texts, command=false) {
      const kind = command ? "command_error" : "tool_error";
      for (const [i,text] of texts.entries()) {
        const classification = await peer("classify",{text});
        assert.equal(classification.kind,kind);
        assert.equal(classification.retry,i < 2);
        if (i === 2) {
          await peer("answer",{id:round,text,[command ? "command_candidate" : "tool_candidate"]:true});
          return (await api("chat/history",{})).messages.at(-1);
        }
        const id = name + "-" + i;
        const returned = await peer("request",{id,text});
        assert.equal(returned.state,"done");
        assert.equal(JSON.parse(returned.reply).result.code,"invalid_tool_request");
        const row = (await api("chat/history",{})).messages.at(-1);
        assert.equal(row.role,"tool"); assert.equal(row.state,"failed");
        const card = feed.locator('[data-message-id="'+row.id+'"]');
        const warning = card.locator(".tool-format-error"); await warning.waitFor();
        assert.equal(await warning.textContent(),row[kind]);
        assert.equal(await card.locator("[data-resend-request]").count(),0);
        assert.equal(await page.locator("#execute").isVisible(),false);
        if (i === 0) {
          await card.getByText("查看原文",{exact:true}).click();
          await page.waitForFunction(({id,size})=>document.querySelector('[data-message-id="'+id+'"] .answer-raw')?.textContent.length === size,
            {id:row.id,size:text.length});
          assert.equal(await card.locator(".answer-raw").textContent(),text);
          if (text.length > 96 * 1024) assert.equal(row.raw_truncated,true);
        }
        await peer("ack",{id});
        await card.getByText("错误说明已发回原聊天，可供 Gemini 修正请求。",{exact:true}).waitFor();
      }
    }

    const invalidRead = '{"tool":"read","args":[]}';
    const largeRead = '{"tool":"read","args":[' + " ".repeat(97 * 1024) + ']}';
    const readRound = await ask("先读取这份记录");
    const invalid = await rejectedRequests(readRound,"invalid-read",[largeRead,invalidRead,invalidRead]);
    assert.equal(invalid.role,"assistant"); assert.equal(invalid.tool_name,"read");
    const invalidRow = feed.locator('[data-message-id="'+invalid.id+'"]');
    const correctTool = invalidRow.getByRole("button",{name:"让 Gemini 修正工具请求"});
    await correctTool.waitFor(); assert.equal(await invalidRow.locator(".tool-format-error").textContent(),invalid.tool_error);
    await invalidRow.getByRole("button",{name:"查看原文"}).click();
    assert.equal(await invalidRow.locator(".answer-raw").textContent(),invalidRead);
    const readSent = page.waitForResponse(r=>r.url().endsWith("/api/chat/send") && r.status() === 200);
    await correctTool.click(); await readSent;
    const correction = (await peer("status")).outbound;
    assert(correction.text.includes(invalid.tool_error) && !correction.text.includes("LOCALDESK_COMMAND_V1"));
    await peer("delivered",{id:correction.id});
    await peer("request",{id:"valid-read",text:JSON.stringify({tool:"read",args:{path:"notes.md"}})});
    assert.match(JSON.parse((await completedTool("valid-read")).reply).result.text,/已校准/);
    await peer("ack",{id:"valid-read"}); await peer("answer",{id:correction.id,text:"已成功读取记录。"});
    await correctTool.waitFor({state:"hidden"});

    const missingRound = await ask("读取一份项目内缺失的文件");
    const missingRequest = JSON.stringify({tool:"read",args:{path:"not-in-demo.txt"}});
    const missing = await peer("request",{id:"missing-read",text:missingRequest});
    const previewError = JSON.parse(missing.reply).result;
    assert.equal(previewError.code,"tool_preview_error"); assert.equal(previewError.executed,false);
    const missingRow = (await api("chat/history",{})).messages.at(-1);
    const missingCard = feed.locator('[data-message-id="'+missingRow.id+'"]');
    await missingCard.getByText("预览未通过",{exact:true}).waitFor();
    assert.equal(await missingCard.locator(".tool-format-error").textContent(),previewError.error);
    await missingCard.getByText("查看原文",{exact:true}).click();
    assert.equal(await missingCard.locator(".answer-raw").textContent(),missingRequest);
    await peer("ack",{id:"missing-read"}); await peer("answer",{id:missingRound,text:"未找到指定文件。"});

    const badEscape = String.raw`{"tool":"command","args":{"command":"grep -nE 'Example\.render' sample.txt","cwd":"."}}`;
    const escapeRound = await ask("定位示例调用");
    const escaped = await rejectedRequests(escapeRound,"invalid-command",[badEscape,badEscape,badEscape],true);
    await feed.locator('[data-message-id="'+escaped.id+'"] .command-format-error').filter({hasText:String.raw`无效的 JSON 转义 \.`}).waitFor();
    assert.equal((await peer("status")).state,"idle");
    assert.equal(await page.locator("#execute").isVisible(),false);
    await retry.waitFor();
    const oldRow = await retry.getAttribute("data-resend-request");
    // Simulate a second controller advancing the conversation before the next poll.
    await page.route("**/api/chat/history",r => r.request().postDataJSON().after !== undefined ?
      r.fulfill({json:{unchanged:true}}) : r.continue());
    await api("chat/send",{bridge,id:"other-controller",text:"继续普通聊天"});
    await peer("delivered",{id:"other-controller"}); await peer("answer",{id:"other-controller",text:"继续原聊天。"});
    const staleSend = page.waitForResponse(r => r.url().endsWith("/api/chat/send"));
    await retry.click();
    const staleResponse = await staleSend;
    assert.equal(staleResponse.status(),409);
    assert.equal(staleResponse.request().postDataJSON().after_message,oldRow);
    await page.getByText("原聊天已进入其他轮次，请核对最新回复。",{exact:true}).waitFor();
    assert.equal((await peer("status")).outbound,undefined);
    await page.unroute("**/api/chat/history");
    await feed.getByText("继续原聊天。",{exact:true}).waitFor();
    assert.equal(await feed.locator('[data-resend-request="'+oldRow+'"]').isVisible(),false);

    const reissue = await ask("重新准备项目检查");
    const rawLine = 'echo "fixture only" && ' + shellLine(reissueName) + "   ";
    const rejectedWire = ["LOCALDESK_COMMAND_V1",'{"cwd":"资料","unknown":true}',rawLine].join("\n");
    const correctedWire = ["LOCALDESK_COMMAND_V1",'{"cwd":"资料"}',rawLine].join("\n");
    const rejected = await rejectedRequests(reissue,"invalid-wire",[rejectedWire,rejectedWire,rejectedWire],true);
    assert.equal(rejected.role,"assistant"); assert.equal(rejected.text,rejectedWire);
    assert.match(rejected.command_error,/命令格式错误，尚未执行/);
    assert.match(rejected.command_error,/LOCALDESK_COMMAND_V1\n/);
    const rejectedRow = feed.locator('[data-message-id="'+rejected.id+'"]');
    const warning = rejectedRow.locator(".command-format-error");
    await warning.waitFor(); assert.equal(await warning.textContent(),rejected.command_error);
    assert.equal(await page.locator("#execute").isVisible(),false); assert(!started(reissueName));
    await rejectedRow.getByRole("button",{name:"查看原文"}).click();
    assert.equal(await rejectedRow.locator(".answer-raw").textContent(),rejectedWire);
    await page.context().grantPermissions(["clipboard-read","clipboard-write"],{origin:url.origin});
    await rejectedRow.getByRole("button",{name:"复制原文"}).click();
    assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),rejectedWire);
    await rejectedRow.getByRole("button",{name:"收起原文"}).click();
    assert.equal(await rejectedRow.locator(".answer-raw").count(),0);
    await retry.waitFor();
    const sourceMessage = await retry.getAttribute("data-resend-request");
    await input.fill("保留这份未发送的草稿");
    const questionPosts = [];
    const capture = r => {if (r.url().endsWith("/api/chat/send")) questionPosts.push(r.postDataJSON());};
    page.on("request",capture);
    const sent = page.waitForResponse(r => r.url().endsWith("/api/chat/send") && r.status() === 200);
    await retry.evaluate(button => {button.click(); button.click();});
    await sent; page.off("request",capture);
    const reissued = (await peer("status")).outbound;
    assert.equal(questionPosts.length,1); assert.equal(reissued.id,questionPosts[0].id);
    assert.equal(questionPosts[0].after_message,sourceMessage); assert.equal(questionPosts[0].bridge,bridge);
    assert.match(reissued.text,/第一行.*LOCALDESK_COMMAND_V1.*第二行.*cwd.*timeout_seconds.*第三行.*逐字.*批准/);
    assert(!reissued.text.includes("fixture only"));
    assert.equal(await input.inputValue(),"保留这份未发送的草稿");
    await peer("delivered",{id:reissued.id});
    assert.equal((await peer("request",{id:"reissued-preview",text:correctedWire})).state,"pending");
    const preview = page.locator("#review-detail").filter({hasText:'echo "fixture only"'});
    await preview.waitFor(); assert((await preview.textContent()).endsWith(rawLine));
    assert(!started(reissueName));
    await page.locator("#execute").click();
    const reissuedResult = JSON.parse((await completedTool("reissued-preview")).reply).result;
    assert.equal(reissuedResult.exit_code,4); assert(reissuedResult.output.includes(reissueName));
    assert.equal(fs.readFileSync(path.join(workdir,reissueName+".count"),"utf8"),"ran\n");
    await peer("ack",{id:"reissued-preview"}); await peer("answer",{id:reissued.id,text:"已收到本次检查结果。"});
    await feed.getByText("已收到本次检查结果。",{exact:true}).waitFor();
    assert.equal(await retry.count(),0);
    assert(await warning.isVisible(),"The earlier error remains visible after the reissued request succeeds");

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
    assert.deepEqual(localPreviews,[listRequest]);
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
      if (history.bridge) history.bridge.kind = "mac";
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
    assert.equal(await historyPage.locator(".docs-guide").count(),0);
    await historyPage.locator("[data-copy-answer]").first().waitFor({state:"attached"});
    await historyPage.close();

    // Render only actual Markdown tables. Save the server's original answer,
    // including escaping, fences, line endings, and trailing whitespace.
    const markdown = [
      "# 仪表读数", "", "指标 | 中值 | 读数 | 状态 | 备注", ":--- | :---: | ---: | --- | ---",
      "**北\\|南** | `x\\|y` | 28 | 稳定 | <img src=x>", "| 第二组 | 4 | 5 | 已记录 | |",
      "", "~~~~text 样例", "| 代码 | 样例 |", "| --- | --- |", "| A | B |", "~~~~",
      "", "普通段落可以包含 A | B。", "表头数量不一致 | 保持原样", "| --- | --- | --- |", "",
      "    | 缩进 | 示例 |", "    | --- | --- |", "", "保留末尾两个空格  ", ""
    ].join("\r\n");
    const tableRound = await ask("列一张仪表读数表");
    await page.evaluate(()=>{
      const original = HTMLTableElement.prototype.createTHead;
      HTMLTableElement.prototype.createTHead = function() {
        HTMLTableElement.prototype.createTHead = original;
        throw Error("Simulated formatter error");
      };
    });
    await peer("answer",{id:tableRound,text:markdown});
    const report = feed.locator('[data-role="assistant"]').filter({hasText:"普通段落可以包含 A | B。"});
    await report.getByText("这条回复的排版暂不可用，已显示原文。").waitFor();
    assert.equal(await report.locator(".answer-raw").textContent(),markdown);
    assert.equal(await page.locator("#connection").getAttribute("data-state"),"ok");
    await report.getByRole("button",{name:"显示排版"}).click();
    const table = report.getByRole("table");
    await table.waitFor(); assert.equal(await table.count(),1);
    await report.getByRole("button",{name:"查看原文"}).click();
    assert.equal(await report.locator(".answer-raw").textContent(),markdown);
    assert.equal(await report.locator(".answer-body img, .answer-body table").count(),0);
    await report.getByRole("button",{name:"显示排版"}).click(); await table.waitFor();
    assert.deepEqual(await table.getByRole("columnheader").allTextContents(),["指标","中值","读数","状态","备注"]);
    assert.equal(await table.getByRole("columnheader",{name:"中值"}).evaluate(cell=>getComputedStyle(cell).textAlign),"center");
    assert.equal(await table.getByRole("cell",{name:"28",exact:true}).evaluate(cell=>getComputedStyle(cell).textAlign),"right");
    assert.equal(await table.locator("strong").innerText(),"北|南"); assert.equal(await table.locator("code").innerText(),"x|y");
    assert.equal(await report.locator("img").count(),0);
    await report.locator("pre code").filter({hasText:"| 代码 | 样例 |"}).waitFor();
    assert(await report.locator(".table-scroll").evaluate(el=>el.scrollWidth > el.clientWidth));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1));
    assert.equal(await report.locator(".docs-guide").count(),0);
    const docs = report.locator(".answer-actions");
    const copyAnswer = docs.locator("[data-copy-answer]");
    const deskContext = page.context(), tabsBeforeCopy = deskContext.pages().length;
    await deskContext.grantPermissions(["clipboard-read","clipboard-write"],{origin:url.origin});
    await copyAnswer.click(); await copyAnswer.filter({hasText:"已复制"}).waitFor();
    const copied = await page.evaluate(async () => {
      const [item] = await navigator.clipboard.read();
      const html = new DOMParser().parseFromString(await (await item.getType("text/html")).text(),"text/html");
      return {
        text:await (await item.getType("text/plain")).text(),
        tables:html.querySelectorAll("table").length, headers:[...html.querySelectorAll("th")].map(n=>n.textContent),
        firstCell:html.querySelector("tbody td strong")?.textContent, code:html.querySelector("pre code")?.textContent,
        controls:html.querySelectorAll("button,script,img").length
      };
    });
    assert.deepEqual(copied.headers,["指标","中值","读数","状态","备注"]); assert.equal(copied.tables,1);
    assert.equal(copied.firstCell,"北|南"); assert.equal(copied.controls,0); assert.match(copied.code,/代码 \| 样例/);
    assert.equal(copied.text.replaceAll("\r\n","\n"),markdown.replaceAll("\r\n","\n"));
    assert.equal(deskContext.pages().length,tabsBeforeCopy,"Copying cannot open or create a Google document");
    await page.evaluate(()=>{
      const editor = document.createElement("div"); editor.id = "paste-fixture"; editor.contentEditable = "true";
      document.body.append(editor); editor.focus();
    });
    await page.keyboard.press("ControlOrMeta+v");
    await page.locator("#paste-fixture table tbody td").getByText("北|南",{exact:true}).waitFor();
    assert.equal(await page.locator("#paste-fixture table").count(),1);
    await page.locator("#paste-fixture").evaluate(el=>el.remove());
    // Text-only clipboard support retains raw Markdown. A lost source must
    // show an error instead of reporting a successful copy.
    await page.evaluate(()=>Object.defineProperty(navigator.clipboard,"write",{value:undefined,configurable:true}));
    await copyAnswer.click(); await copyAnswer.filter({hasText:"已复制"}).waitFor();
    assert.equal((await page.evaluate(()=>navigator.clipboard.readText())).replaceAll("\r\n","\n"),markdown.replaceAll("\r\n","\n"));
    await page.evaluate(()=>{delete navigator.clipboard.write;});
    await page.route("**/api/exports/source",route=>route.fulfill({status:409,json:{error:"全文已移出历史。"}}),{times:1});
    await copyAnswer.click(); await docs.getByRole("status").filter({hasText:"全文已移出历史。"}).waitFor();

    const target = path.join(project,"资料","读数.md"), dialog = page.getByRole("dialog",{name:"保存 Markdown 回复"});
    const saveButton = report.getByRole("button",{name:"保存为 .md",exact:true});
    const filePath = dialog.getByLabel("项目内的文件路径");
    async function previewSave() {
      await dialog.getByRole("button",{name:"预览保存"}).click();
      await dialog.getByRole("button",{name:"确认保存"}).waitFor();
    }
    await api("policy",{mode:"all"});
    await saveButton.click(); await filePath.fill("资料/读数.txt");
    await dialog.getByRole("button",{name:"预览保存"}).click();
    assert(!await filePath.evaluate(el=>el.validity.valid)); assert(!fs.existsSync(target));
    await filePath.fill("资料/读数.md"); await previewSave(); assert(!fs.existsSync(target));
    await dialog.getByText(/新建文件/).first().waitFor(); await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"}); assert(!fs.existsSync(target));
    await saveButton.click(); await filePath.fill("资料/读数.md"); await previewSave();
    await dialog.getByRole("button",{name:"确认保存"}).click();
    await dialog.getByText("已保存到 资料/读数.md").waitFor();
    assert.equal(fs.readFileSync(target,"utf8"),markdown); await dialog.getByRole("button",{name:"完成"}).click();
    fs.writeFileSync(target,"待替换\n");
    await saveButton.click(); await filePath.fill("资料/读数.md"); await previewSave();
    await dialog.locator(".deletion").filter({hasText:"待替换"}).waitFor(); fs.writeFileSync(target,"其他程序的修改\n");
    await dialog.getByRole("button",{name:"确认保存"}).click(); await dialog.getByText(/自预览后已变化/).waitFor();
    assert.equal(fs.readFileSync(target,"utf8"),"其他程序的修改\n");
    await previewSave(); await dialog.getByRole("button",{name:"确认保存"}).click();
    await dialog.getByText("已保存到 资料/读数.md").waitFor(); await dialog.getByRole("button",{name:"完成"}).click();
    assert.equal(fs.readFileSync(target,"utf8"),markdown); assert.equal((await peer("status")).outbound,undefined);

    const longReply = "完整答复开头\n" + "a".repeat(100*1024) + "\n\n| 指标 | 读数 |\n| --- | ---: |\n| 尾部 | 42 |\n\n完整答复结尾";
    const longRound = await ask("给出长答复"); await peer("answer",{id:longRound,text:longReply});
    const longRow = feed.locator('[data-role="assistant"]').filter({hasText:"完整答复开头"});
    await longRow.getByText("此回复仅显示部分内容。").waitFor();
    await longRow.getByRole("button",{name:"查看原文"}).click();
    await longRow.locator(".answer-raw").filter({hasText:"完整答复结尾"}).waitFor();
    assert.equal(await longRow.locator(".answer-raw").textContent(),longReply);
    await longRow.getByRole("button",{name:"显示排版"}).click();
    const longDocs = longRow.locator(".answer-actions");
    await longDocs.locator("[data-copy-answer]").click();
    await longDocs.locator("[data-copy-answer]").filter({hasText:"已复制"}).waitFor();
    assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),longReply);
    assert(await page.evaluate(async ()=>{
      const [item] = await navigator.clipboard.read();
      const html = new DOMParser().parseFromString(await (await item.getType("text/html")).text(),"text/html");
      return html.querySelector("tbody td")?.textContent === "尾部";
    }),"A table beyond the history preview is included in rich clipboard output");
    await api("policy",{mode:"ask"});
    const separateRound = await ask("保留审批状态");
    const separate = await peer("request",{id:"still-awaiting",text:listRequest}); assert.equal(separate.state,"pending");
    await longRow.getByRole("button",{name:"保存为 .md"}).click(); await filePath.fill("输出/存档/完整.md"); await previewSave();
    await dialog.locator("#markdown-diff").filter({hasText:"同时创建目录"}).waitFor();
    assert(!fs.existsSync(path.join(project,"输出")));
    await dialog.getByRole("button",{name:"确认保存"}).click(); await dialog.getByText("已保存到 输出/存档/完整.md").waitFor();
    await dialog.getByRole("button",{name:"完成"}).click();
    assert.equal(fs.readFileSync(path.join(project,"输出","存档","完整.md"),"utf8"),longReply);
    assert.equal((await peer("status")).preview.id,separate.preview.id);
    await page.locator("#cancel").click(); await completedTool("still-awaiting"); await peer("ack",{id:"still-awaiting"});
    await peer("answer",{id:separateRound,text:"目录读取已取消。"}); await api("policy",{mode:"read"});

    const questions = [
      {id:"30",question:"先处理哪部分？",options:["手册","脚本"]},
      {id:"5",question:"需要哪些输出？",options:["表格","文本","图片"],multiple:true}
    ];
    const questionRequest = JSON.stringify({tool:"ask_user",args:{questions}});
    const questionForm = page.locator("#question-form"), advance = questionForm.locator("#question-next");
    const custom = questionForm.getByLabel("自定义回答");
    const userQuestion = await ask("先问我需要什么");
    const received = await peer("request",{id:"survey",text:questionRequest});
    assert.equal(received.preview.tool,"ask_user");
    await questionForm.waitFor(); await advance.click();
    await page.reload(); await questionForm.getByRole("checkbox",{name:"表格"}).waitFor();
    await advance.click(); assert.equal(await questionForm.getByText("未回答",{exact:true}).count(),2);
    assert(await questionForm.getByRole("button",{name:"确认提交"}).isDisabled());
    await questionForm.getByRole("button",{name:"修改第 1 题"}).click();
    await custom.fill("字".repeat(2001)); await advance.click(); await custom.fill("可先浏览所有问题"); await advance.click();
    await questionForm.getByText("请将自定义回答缩短至 2,000 个字符以内。",{exact:true}).waitFor();
    assert(await advance.isDisabled(),"A selected option or other completed questions cannot override an invalid answer");
    await questionForm.getByRole("button",{name:"修改第 1 题"}).click();
    await custom.fill("文本\u0007"); await advance.click(); await advance.click();
    await questionForm.getByText("自定义回答含有无效字符，请删去控制字符或重新输入。",{exact:true}).waitFor();
    assert(await advance.isDisabled());
    await questionForm.getByRole("button",{name:"修改第 1 题"}).click();
    await questionForm.getByRole("radio",{name:"手册"}).press("Space"); await custom.fill("先做第一章");
    await advance.click(); await questionForm.getByRole("checkbox",{name:"表格"}).check();
    await questionForm.getByRole("checkbox",{name:"文本"}).check(); await custom.fill("附中文标题");
    await page.reload();
    await questionForm.getByRole("checkbox",{name:"表格"}).waitFor();
    assert(await questionForm.getByRole("checkbox",{name:"文本"}).isChecked());
    assert.equal(await custom.inputValue(),"附中文标题");
    await questionForm.getByRole("button",{name:"上一题"}).click();
    assert(await questionForm.getByRole("radio",{name:"手册"}).isChecked());
    await advance.click(); await advance.click();
    await questionForm.getByRole("heading",{name:"复核全部回答"}).waitFor();
    await questionForm.getByRole("button",{name:"修改第 1 题"}).click();
    await questionForm.getByRole("radio",{name:"脚本"}).check(); await custom.fill("注释用中文");
    await advance.click(); await advance.click(); await page.reload();
    await questionForm.getByRole("button",{name:"确认提交"}).waitFor();
    assert.equal(questionSubmits.length,0,"Editing, review, navigation and refresh cannot submit partial answers");
    assert.equal((await peer("status")).state,"pending");
    await questionForm.getByRole("button",{name:"确认提交"}).click();
    const expected = {"30":{selected:["脚本"],text:"注释用中文"},"5":{selected:["表格","文本"],text:"附中文标题"}};
    assert.deepEqual(questionSubmits,[{id:received.preview.id,answers:expected}]);
    const ticketResult = JSON.parse((await completedTool("survey")).reply).result;
    assert.deepEqual(ticketResult.answers["5"],{question:questions[1].question,...expected["5"]});
    const surveyCard = feed.locator('[data-tool="ask_user"] .tool-card').first();
    await surveyCard.locator("summary").click();
    await surveyCard.locator(".answer-heading").first().waitFor();
    assert.deepEqual(await surveyCard.locator(".answer-heading strong").allTextContents(),questions.map(q=>q.question));
    await peer("ack",{id:"survey"}); await peer("answer",{id:userQuestion,text:"按确认的要求处理。"});
    const cancelledRound = await ask("再问一次");
    await peer("request",{id:"survey-cancel",text:questionRequest});
    await questionForm.getByRole("radio",{name:"脚本"}).waitFor();
    assert(!await questionForm.getByRole("radio",{name:"脚本"}).isChecked());
    assert.equal(await custom.inputValue(),"");
    await questionForm.getByRole("button",{name:"取消问卷"}).click();
    assert(JSON.parse((await completedTool("survey-cancel")).reply).result.cancelled);
    assert.equal(questionSubmits.length,1);
    await peer("ack",{id:"survey-cancel"}); await peer("answer",{id:cancelledRound,text:"问卷已取消。"});
    await peer("stop", {reason:"绑定的测试标签页已关闭。"});
    await page.locator("#bridge-error").getByText("绑定的测试标签页已关闭。", {exact:true}).waitFor();
    assert.equal(await page.getByText("绑定的测试标签页已关闭。",{exact:true}).count(),1);
    await page.locator("#bridge-error").getByRole("button",{name:"查看连接"}).waitFor();
    assert((await api("chat/history",{})).messages.some(m=>m.role === "system" && m.text === "绑定的测试标签页已关闭。"));
    await page.setViewportSize({width:1280,height:800});
    await api("policy",{mode:"all"});
    await openManual(page);
    await manualDraft(page,questionRequest); await page.locator("#desk-preview").click();
    await custom.fill("我自己说明"); await advance.click(); await custom.fill("只需要一段文字"); await advance.click();
    await page.reload(); await questionForm.getByRole("heading",{name:"复核全部回答"}).waitFor();
    assert.equal(questionSubmits.length,1,"Restoring a manual ticket never submits it");
    await questionForm.getByRole("button",{name:"确认提交"}).click();
    await page.locator("#manual-answers").getByText("只需要一段文字",{exact:true}).waitFor();
    assert.deepEqual(JSON.parse(await page.locator("#desk-result").textContent()).result.answers["5"].selected,[]);
    assert.deepEqual(await page.locator("#manual-answers .answer-heading strong").allTextContents(),questions.map(q=>q.question));
    await page.reload(); await page.locator("#manual-answers").getByText("我自己说明",{exact:true}).waitFor();
    assert.equal(questionSubmits.length,2,"A completed manual result can be recovered without replay");
    await openManual(page);
    async function manualPreview(name) {
      await manualDraft(page,commandRequest(name)); await page.locator("#desk-preview").click();
      await page.getByText("运行本机命令",{exact:true}).waitFor(); assert(!started(name));
    }
    await api("allowlist/add", {entry:allowlistCommand,cwd:"资料"});
    await manualDraft(page,literalRequest("资料")); await page.locator("#desk-preview").click();
    await page.getByText("运行本机命令",{exact:true}).waitFor();
    await page.locator("#review-detail").filter({hasText:allowlistCommand}).waitFor();
    assert(!await page.locator("#allow-on-execute").isChecked(),"An exact allowlist rule never auto-executes a manual preview");
    await page.locator("#cancel").click();
    await api("allowlist/remove", {entry:allowlistCommand,cwd:"资料"});
    await manualDraft(page,badEscape);
    await page.locator("#desk-preview").click();
    await page.locator("#notice-text").filter({hasText:String.raw`无效的 JSON 转义 \.`}).waitFor();
    assert.equal(await page.locator("#desk-request").inputValue(),badEscape);
    assert.equal(await page.locator("#execute").isVisible(),false);
    await manualDraft(page,correctedWire);
    const manualPost = page.waitForRequest("**/api/preview");
    await page.locator("#desk-preview").click();
    assert.equal((await manualPost).postDataJSON().text,correctedWire);
    await page.locator("#review-detail").filter({hasText:'echo "fixture only"'}).waitFor();
    assert((await page.locator("#review-detail").textContent()).endsWith(rawLine));
    await page.locator("#cancel").click();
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
    await openManual(page);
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
      try {if (edited) await manualDraft(page,edited);}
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
    const sameTab = await browser.newPage();
    await sameTab.goto(url.origin + "/");
    await sameTab.evaluate(() => { document.body.dataset.original = "yes"; location.hash = "opening-question"; });
    await sameTab.waitForURL("**/#opening-question");
    assert.equal(await sameTab.locator("body").getAttribute("data-original"),"yes","In-page navigation preserves the document");
    await sameTab.goto(url.href);
    await sameTab.waitForFunction(() => !location.hash && !!document.querySelector("#desk-prompt").textContent);
    assert.equal(await sameTab.locator("body").getAttribute("data-original"),null,"A new launch token opens the authenticated document");
    await sameTab.close();
    await checkMacResume(browser,python,archive,project);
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
