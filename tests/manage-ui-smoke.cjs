// Session management and local command reruns against the real packaged server.
// Gemini transport and archived conversations use synthetic fixtures only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {createInterface} = require('node:readline');
const {chromium} = require('playwright');
const repo = path.resolve(__dirname, '..');

const marker = (name, index) => `${name}_ROW_${String(index).padStart(3, '0')}`;
const expected = (name, start, end) => Array.from({length: end - start}, (_, at) => marker(name, start + at));
async function rows(page) {return page.locator('#messages .answer-body').allTextContents();}
async function waitRows(page, name, start, end) {
  try {await page.waitForFunction(({name, start, end}) => {
    const actual = [...document.querySelectorAll('#messages .answer-body')].map(el => el.textContent);
    const wanted = Array.from({length: end - start}, (_, at) => `${name}_ROW_${String(start + at).padStart(3, '0')}`);
    return JSON.stringify(actual) === JSON.stringify(wanted);
  }, {name, start, end}, {timeout: 8000});}
  catch (error) {console.error('History row order: ' + JSON.stringify(await rows(page))); throw error;}
  assert.deepEqual(await rows(page), expected(name, start, end));
}

async function main() {
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'desk-manage-ui-'));
  const project = path.join(temporary, 'project');
  fs.mkdirSync(project); fs.mkdirSync(path.join(project, 'subdir'));
  fs.writeFileSync(path.join(project, 'README.md'), '# Synthetic management project\n');
  execFileSync('git', ['init', '--quiet', project]);
  const fixture = String.raw`
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from localdesk.engine import Engine
from localdesk.server import DeskServer
root = Path(sys.argv[2])
server = DeskServer(Engine(root), root, state_dir=Path(sys.argv[3]))
server._mac_available = lambda: True
server.on_bridge_start = lambda *args: None
sessions = {}
for name, count in (("PAGE100", 100), ("PAGE200", 200)):
    journal = server.workspace_store.begin_session("web")
    for index in range(count):
        journal.record({"id": name + "_" + str(index), "role": "assistant",
                        "text": name + "_ROW_" + str(index).zfill(3)})
    journal.archive()
    server.workspace_store.rename(journal.id, name)
    sessions[name] = journal.id
print(json.dumps({"address": server.origin + "/#" + server.token, "sessions": sessions}), flush=True)
server.serve_forever()
`;
  const service = spawn(process.env.PYTHON || 'python3', ['-I', '-c', fixture,
    process.env.DESK_PYZ || path.join(repo, 'dist/gemini-local-desk.pyz'), project, path.join(temporary, 'state')]);
  const stderr = []; service.stderr.on('data', data => stderr.push(String(data)));
  let browser, page;
  try {
    let setup;
    for await (const line of createInterface({input: service.stdout})) {
      if (line.startsWith('{')) {setup = JSON.parse(line); break;}
    }
    assert(setup, stderr.join(''));
    const url = new URL(setup.address), token = url.hash.slice(1), sessions = setup.sessions;
    browser = await chromium.launch({channel: 'chrome', headless: true});
    const context = await browser.newContext({viewport: {width: 1440, height: 960}, permissions: ['clipboard-read', 'clipboard-write']});
    page = await context.newPage(); const pageErrors = [], bridgeRequests = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    page.on('request', request => {if (/\/api\/(chat\/send|bridge\/)/.test(request.url())) bridgeRequests.push(request.url());});
    const api = async (action, body = {}) => {
      const response = await context.request.post(url.origin + '/api/' + action,
        {headers: {Origin: url.origin, 'X-Desk-Token': token}, data: body});
      const result = await response.json(); assert(response.ok(), action + ': ' + JSON.stringify(result)); return result;
    };
    await page.goto(setup.address); await page.locator('#opening-question:enabled').waitFor();
    const sessionRow = name => page.locator('#session-list .rail-row').filter({has: page.locator('button > span', {hasText: new RegExp('^' + name + '$')})});
    const open = async name => {await sessionRow(name).locator('button').first().click();};
    for (const [name, count] of [['PAGE100', 100], ['PAGE200', 200]]) {
      await open(name); await waitRows(page, name, count - 80, count);
      let start = count - 80;
      while (start > 0) {
        await page.locator('#session-earlier').click(); start = Math.max(0, start - 80);
        await waitRows(page, name, start, count);
      }
      assert(await page.locator('#session-earlier').isHidden());
      assert.equal(new Set(await rows(page)).size, count, 'Every archived message appears once');
    }
    // Export must include retained rows which have not yet been loaded into the UI.
    await open('PAGE200'); await waitRows(page, 'PAGE200', 120, 200);
    await page.locator('#export-session').click();
    await page.waitForFunction(() => !document.querySelector('#export-session').disabled);
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    assert(copied.startsWith('# PAGE200\n'));
    assert.deepEqual(copied.match(/PAGE200_ROW_\d{3}/g), expected('PAGE200', 0, 200));
    assert.deepEqual(await rows(page), expected('PAGE200', 120, 200), 'Export need not load old rows into the current view');

    // Hold one genuine page response so repeat activation and stale responses
    // are deterministic instead of relying on the speed of the local server.
    async function holdOlderPage(name) {
      let release, started; let count = 0;
      const gate = new Promise(resolve => {release = resolve;});
      const ready = new Promise(resolve => {started = resolve;});
      const handler = async route => {
        const body = route.request().postDataJSON();
        if (body.id !== sessions[name] || !body.before) {await route.continue(); return;}
        count++; const response = await route.fetch(); started(); await gate; await route.fulfill({response});
      };
      await page.route('**/api/sessions/history', handler);
      return {ready, release, count: () => count, close: () => page.unroute('**/api/sessions/history', handler)};
    }
    await open('PAGE100'); await waitRows(page, 'PAGE100', 20, 100);
    let held = await holdOlderPage('PAGE100');
    await page.locator('#session-earlier').evaluate(button => {button.click(); button.click();});
    await held.ready; assert(await page.locator('#session-earlier').isDisabled()); assert.equal(held.count(), 1);
    held.release(); await waitRows(page, 'PAGE100', 0, 100); await held.close();
    await open('PAGE200'); await waitRows(page, 'PAGE200', 120, 200);
    held = await holdOlderPage('PAGE200'); await page.locator('#session-earlier').click(); await held.ready;
    await open('PAGE100'); await waitRows(page, 'PAGE100', 20, 100);
    let delivered = page.waitForResponse(response => response.url().endsWith('/api/sessions/history') && response.request().postDataJSON().before === 120);
    held.release(); await delivered; await held.close();
    await waitRows(page, 'PAGE100', 20, 100);
    assert(await page.locator('#session-earlier').isEnabled());
    await open('PAGE200'); await waitRows(page, 'PAGE200', 120, 200);
    held = await holdOlderPage('PAGE200'); await page.locator('#session-earlier').click(); await held.ready;
    await page.locator('#return-live').click(); await page.locator('#return-live').waitFor({state: 'hidden'});
    delivered = page.waitForResponse(response => response.url().endsWith('/api/sessions/history') && response.request().postDataJSON().before === 120);
    held.release(); await delivered; await held.close();
    assert.equal(await page.locator('#messages [data-message-id^="PAGE"]').count(), 0, 'An old response cannot repopulate the live conversation');

    await sessionRow('PAGE100').getByRole('button', {name: '重命名会话 PAGE100', exact: true}).click();
    await page.locator('#rename-dialog').waitFor(); await page.locator('#rename-input').fill('Renamed synthetic session');
    await page.locator('#rename-confirm').click(); await page.locator('#rename-dialog').waitFor({state: 'hidden'});
    await sessionRow('Renamed synthetic session').waitFor();
    await page.locator('#session-filter').fill('RENAMED');
    assert.equal(await page.locator('#session-list .rail-row').count(), 1);
    await page.locator('#session-filter').fill('missing session');
    assert.equal(await page.locator('#session-list .rail-row').count(), 0);
    await page.locator('#session-filter').fill('');
    await open('Renamed synthetic session'); await waitRows(page, 'PAGE100', 20, 100);
    await sessionRow('Renamed synthetic session').getByRole('button', {name: '删除会话 Renamed synthetic session', exact: true}).click();
    await page.locator('#switch-confirm-dialog').waitFor(); await page.locator('#switch-confirm-continue').click();
    await page.locator('#switch-confirm-dialog').waitFor({state: 'hidden'});
    await page.locator('#return-live').waitFor({state: 'hidden'});
    assert.equal(await page.locator('#messages [data-message-id^="PAGE100"]').count(), 0);
    assert(!(await api('workspaces')).sessions.some(session => session.id === sessions.PAGE100));

    // A completed live receipt can be rerun locally under explicit manual
    // approval even while automatic Git approval is enabled for Gemini.
    const opened = await api('bridge/start', {kind: 'mac', question: ''});
    const peer = (action, body = {}) => api('bridge/' + action, {bridge: opened.id, ...body});
    await peer('answer', {id: opened.question_id, text: 'Synthetic live conversation ready.'});
    await api('policy', {mode: 'ask'});
    const command = {tool: 'command', args: {command: 'git status --short', cwd: 'subdir', timeout_seconds: 43}};
    await peer('request', {id: 'original-git-command', text: JSON.stringify(command)});
    await page.locator('#review-detail').filter({hasText: command.args.command}).waitFor();
    await page.locator('#execute').click();
    let receipt;
    for (let attempt = 0; attempt < 60; attempt++) {
      receipt = await peer('status'); if (receipt.reply) break;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    const result = JSON.parse(receipt.reply).result; assert.equal(result.exit_code, 0); assert.equal(result.timeout_seconds, 43);
    await peer('ack', {id: 'original-git-command'});
    await peer('answer', {id: 'git-answer', text: 'Synthetic Git command finished.'});
    const originalBridgeState = (await peer('status')).state;
    const row = page.locator('#messages [data-tool="command"]').filter({hasText: command.args.command}).last();
    await row.waitFor(); await row.locator('details').evaluate(el => {el.open = true;});
    const rerun = row.getByRole('button', {name: '重跑此命令', exact: true}); await rerun.waitFor();
    await api('policy', {mode: 'all'}); await api('git-policy', {level: 'read'});
    await page.waitForFunction(() => document.querySelector('input[name="policy"][value="all"]').checked);
    // Existing manual text is never discarded by the receipt action.
    await page.locator('#desk-request').evaluate(field => {field.value = 'preserve this manual draft'; field.dispatchEvent(new Event('input', {bubbles: true}));});
    await rerun.click();
    assert.equal(await page.locator('#desk-request').inputValue(), 'preserve this manual draft');
    assert.match(await page.locator('#feedback').textContent(), /已有草稿/);
    await page.locator('#desk-request').evaluate(field => {field.value = ''; field.dispatchEvent(new Event('input', {bubbles: true}));});
    const beforeBridge = bridgeRequests.length; let previewCount = 0, executeCount = 0;
    const requestObserver = request => {if (request.url().endsWith('/api/preview')) previewCount++; if (request.url().endsWith('/api/execute')) executeCount++;};
    page.on('request', requestObserver);
    const previewResponse = page.waitForResponse(response => response.url().endsWith('/api/preview'));
    await rerun.click(); const preview = await (await previewResponse).json();
    assert.equal(preview.tool, 'command'); assert(preview.id); assert.equal(preview.result, undefined);
    await page.locator('#review:not([hidden])').waitFor();
    assert.match(await page.locator('#review-detail').textContent(), /git status --short/);
    assert.match(await page.locator('#review-detail').textContent(), /subdir/);
    assert.equal(previewCount, 1); assert.equal(executeCount, 0, 'Git grants never autoexecute a local rerun');
    assert.equal(bridgeRequests.length, beforeBridge, 'Local reruns do not send anything to Gemini');
    const executedResponse = page.waitForResponse(response => response.url().endsWith('/api/execute'));
    await page.locator('#execute').click(); const executed = await (await executedResponse).json();
    assert.equal(executed.result.exit_code, 0); assert.equal(executed.result.cwd, 'subdir'); assert.equal(executed.result.timeout_seconds, 43);
    assert.equal(executeCount, 1); assert.equal(bridgeRequests.length, beforeBridge);
    await page.waitForFunction(() => document.querySelector('#desk-result').textContent.includes('"exit_code"'));
    assert.equal((await peer('status')).state, originalBridgeState);
    // Lose the approval HTTP response after the server has already executed.
    // Recovery must retrieve the same manual receipt without executing twice
    // or redirecting the result into the live Gemini conversation.
    let lostResult, recoveredId, recoveries = 0;
    page.on('request', request => {
      if (request.url().endsWith('/api/command/result')) {recoveries++; recoveredId = request.postDataJSON().id;}
    });
    await page.route('**/api/execute', async route => {
      const response = await route.fetch(); lostResult = (await response.json()).result;
      await route.abort('failed');
    });
    const repeatedPreview = page.waitForResponse(response => response.url().endsWith('/api/preview'));
    await rerun.click(); const missingId = (await (await repeatedPreview).json()).id;
    await page.locator('#review:not([hidden])').waitFor(); assert.equal(previewCount, 2);
    await page.locator('#execute').click();
    await page.locator('#manual-command-result:not([hidden]) > strong').filter({hasText: '退出码 0'}).waitFor();
    assert.equal(lostResult.exit_code, 0); assert.equal(lostResult.cwd, 'subdir'); assert.equal(lostResult.timeout_seconds, 43);
    assert(recoveries > 0, 'A lost execute response must be recovered through command/result');
    assert.equal(recoveredId, missingId, 'Recovery uses the approved operation id');
    assert.equal(executeCount, 2, 'Recovering the second rerun must not submit a third execution');
    assert.equal(bridgeRequests.length, beforeBridge, 'Lost local receipts never send to Gemini');
    const recovered = JSON.parse(await page.locator('#desk-result').textContent()).result;
    for (const key of ['exit_code', 'cwd', 'timeout_seconds', 'output']) assert.equal(recovered[key], lostResult[key]);
    await page.unroute('**/api/execute');
    assert.equal((await peer('status')).state, originalBridgeState);
    assert.deepEqual(pageErrors, []);
    console.log('Management packaged UI passed history pagination/races/export, rename/filter/delete and explicit local reruns.');
  } catch (error) {
    if (page) {try {await page.screenshot({path: path.join(temporary, 'failure.png'), fullPage: true}); console.error('Failure screenshot: ' + path.join(temporary, 'failure.png'));} catch {}}
    throw error;
  } finally {
    try {if (browser) await browser.close();}
    finally {
      if (service.exitCode === null) {
        const stopped = new Promise(resolve => service.once('exit', resolve)); service.kill(); await stopped;
      }
    }
  }
}
main().catch(error => {console.error(error); process.exitCode = 1;});
