// Run after scripts/build.py. Verify the real drawer UI with a private project,
// real allowlist APIs, and synthetic project recommendations. No live chats.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {createInterface} = require('node:readline');
const {chromium} = require('playwright');
const repo = path.resolve(__dirname, '..');

async function hidden(page, id) {await page.locator('#' + id).waitFor({state: 'hidden'});}
async function close(page, id) {await page.locator('#' + id + ' .drawer-head [data-close-dialog]').click(); await hidden(page, id);}
async function open(page, trigger, id) {await page.locator('#' + trigger).click(); await page.locator('#' + id).waitFor();}
async function countText(page, expected) {
  await page.waitForFunction(expected => {
    const actual = document.querySelector('#allowlist-count').textContent.replace(/\s/g, '');
    return actual === expected || actual.startsWith(expected + '·');
  }, expected.replace(/\s/g, ''));
}
async function noOverflow(page) {
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'The page must not overflow horizontally');
  const overflow = await page.locator('dialog[open]').evaluateAll(dialogs => dialogs.filter(dialog => dialog.scrollWidth > dialog.clientWidth + 1).map(dialog => dialog.id));
  assert.deepEqual(overflow, [], 'The drawer must not overflow horizontally');
}
async function drawerShell(page, id) {
  await page.locator('#' + id).evaluate(dialog => Promise.allSettled(dialog.getAnimations({subtree: false}).map(animation => animation.finished)));
  const result = await page.locator('#' + id).evaluate(dialog => {
    const head = dialog.querySelector(':scope > .drawer-head'), body = dialog.querySelector(':scope > .drawer-body');
    const h = head?.getBoundingClientRect(), d = dialog.getBoundingClientRect();
    return {head: !!head, body: !!body, headCount: dialog.querySelectorAll(':scope > .drawer-head').length,
      titleSize: head && getComputedStyle(head.querySelector('h2')).fontSize,
      padding: head && getComputedStyle(head).padding, headHeight: h?.height,
      x: d.x, width: d.width, headY: h?.y, overflow: body && getComputedStyle(body).overflowY};
  });
  assert(result.head && result.body, id + ' must use the shared head/body structure');
  assert.equal(result.headCount, 1, id + ' has one header');
  assert.equal(result.titleSize, '18px', id + ' uses the shared title scale');
  assert(['auto', 'scroll'].includes(result.overflow), id + ' scrolls its body');
  return result;
}

async function main() {
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'desk-drawer-ui-'));
  const project = path.join(temporary, 'drawer-project'), other = path.join(temporary, 'other-project');
  const state = path.join(temporary, 'private-state'), rules = path.join(state, 'commands.json');
  for (const folder of [project, other]) {fs.mkdirSync(folder); execFileSync('git', ['init', '--quiet', folder]);}
  fs.writeFileSync(path.join(project, 'README.md'), '# Synthetic drawer project\n');
  fs.writeFileSync(path.join(project, 'value.txt'), 'original\n');
  const recommendations = [
    ['Git 状态', 'git status --short'], ['Git 差异', 'git diff --stat'],
    ['git log -3 --oneline', 'git log -3 --oneline'], ['当前分支', 'git branch --show-current'],
    ['文件清单', 'git ls-files'], ['项目根目录', 'git rev-parse --show-toplevel'], ['git --version', 'git --version']
  ];
  fs.writeFileSync(path.join(project, 'AGENTS.md'), '| 验证 | 命令 |\n| --- | --- |\n' + recommendations.map(([alias, command]) => `| ${alias} | \`${command}\` |`).join('\n') + '\n');
  fs.writeFileSync(path.join(other, 'AGENTS.md'), '| 验证 | 命令 |\n| --- | --- |\n| Other project only | `git show --stat` |\n');
  const fixture = String.raw`
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from localdesk.engine import Engine
from localdesk.server import DeskServer
root, state = Path(sys.argv[2]), Path(sys.argv[3])
tasks = {"startup-check": ["git", "--no-optional-locks", "status", "--short", "--branch"]}
server = DeskServer(Engine(root, tasks), root, tasks, state_dir=state, allowlist_path=state / "commands.json")
server._mac_available = lambda: True
server.on_bridge_start = lambda *args: None
print(server.origin + '/#' + server.token, flush=True)
server.serve_forever()
`;
  const service = spawn(process.env.PYTHON || 'python3', ['-I', '-c', fixture,
    process.env.DESK_PYZ || path.join(repo, 'dist/gemini-local-desk.pyz'), project, state]);
  const stderr = []; service.stderr.on('data', data => stderr.push(String(data)));
  let browser, page;
  try {
    let address;
    for await (const line of createInterface({input: service.stdout})) if (line.startsWith('http://127.')) {address = line; break;}
    assert(address, stderr.join('')); const url = new URL(address), token = url.hash.slice(1);
    browser = await chromium.launch({channel: 'chrome', headless: true});
    const context = await browser.newContext({viewport: {width: 1440, height: 960}});
    page = await context.newPage(); const errors = [], executions = [], external = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      if (request.url().endsWith('/api/execute')) executions.push(request.postDataJSON());
      if (new URL(request.url()).origin !== url.origin) external.push(request.url());
    });
    const api = async (action, body = {}) => {
      const response = await context.request.post(url.origin + '/api/' + action, {headers: {Origin: url.origin, 'X-Desk-Token': token}, data: body});
      const result = await response.json(); assert(response.ok(), action + ': ' + JSON.stringify(result)); return result;
    };
    const trusted = () => open(page, 'open-trusted', 'trusted-dialog');
    await page.goto(address); await page.locator('#opening-question:enabled').waitFor();
    await trusted();
    await page.locator('.allowlist-preset').first().waitFor();
    await countText(page, '0 / 64');
    const legacy = page.locator('#allowlist-list .allowlist-row').filter({hasText: 'startup-check'});
    assert.equal(await legacy.count(), 1); assert(await legacy.locator('button[data-legacy-task="true"]').isDisabled());
    assert.match(await page.locator('#allowlist-mode-bar').textContent(), /只读/);
    assert.equal(await page.locator('#allowlist-mode-bar').getAttribute('data-active'), 'false');
    assert(await page.locator('#git-policy').isDisabled());
    assert.match(await page.locator('#git-policy-lock-hint').textContent(), /全自动/);
    assert(await page.locator('#allowlist-list').evaluate(list => !!(list.compareDocumentPosition(document.querySelector('#allowlist-presets')) & Node.DOCUMENT_POSITION_FOLLOWING)), 'Existing rules appear before recommendations');
    assert.equal(await page.locator('.allowlist-preset:visible').count(), 4);
    const more = page.locator('#allowlist-presets-more'); await more.click();
    assert.equal(await page.locator('.allowlist-preset:visible').count(), recommendations.length);
    const noAlias = page.locator('.allowlist-preset').filter({has: page.locator('code', {hasText: /^git log -3 --oneline$/})});
    assert.equal(await noAlias.locator('code').count(), 1); assert.equal(await noAlias.locator('strong').count(), 0, 'A command without a distinct alias must not repeat itself');
    const compact = await noAlias.locator('button').evaluate(button => ({width: button.getBoundingClientRect().width,
      row: button.parentElement.getBoundingClientRect().width, after: getComputedStyle(button, '::after').content}));
    assert(compact.width < compact.row / 2, 'Trust is a compact action rather than a full-width accordion');
    assert(['none', 'normal', '""'].includes(compact.after), 'Trust must not have an accordion chevron');
    await more.click(); assert.equal(await page.locator('.allowlist-preset:visible').count(), 4);

    // Manual failures stay beside the action and preserve the editable draft.
    await page.locator('#allowlist-entry').fill('git status | cat');
    await page.locator('#allowlist-alias').fill('Keep this draft');
    await page.locator('#allowlist-add').click();
    await page.locator('#allowlist-status').filter({hasText: /字面|引号|控制符/}).waitFor();
    assert.equal(await page.locator('#allowlist-entry').inputValue(), 'git status | cat');
    assert.equal(await page.locator('#allowlist-alias').inputValue(), 'Keep this draft');
    assert(await page.locator('#allowlist-status').evaluate(status => {
      const action = document.querySelector('#allowlist-add').getBoundingClientRect(), rect = status.getBoundingClientRect();
      return Math.abs(rect.top - action.top) < 140;
    }), 'Validation errors stay next to the add action');
    await page.locator('#allowlist-entry').fill('git --version'); await page.locator('#allowlist-cwd').fill('.');
    await page.locator('#allowlist-alias').fill('Manual version check'); await page.locator('#allowlist-add').click();
    await countText(page, '1 / 64');
    for (const id of ['allowlist-entry', 'allowlist-cwd', 'allowlist-alias']) assert.equal(await page.locator('#' + id).inputValue(), '', id + ' clears after successful registration');
    assert.equal((await api('overview')).allowlist.find(rule => rule.alias === 'Manual version check').source, 'user');
    const longCommand = 'git -c synthetic.drawer=' + 'x'.repeat(650) + ' status --short';
    await page.locator('#allowlist-entry').fill(longCommand); await page.locator('#allowlist-add').click();
    await countText(page, '2 / 64');
    const longRule = page.locator('#allowlist-list code').filter({hasText: longCommand});
    assert.equal(await longRule.textContent(), longCommand, 'The original full command stays intact');
    assert(await longRule.evaluate(code => code.scrollWidth <= code.clientWidth + 1), 'Long command text wraps within the drawer');

    // Hold overview refreshes: adding a recommendation must filter it locally
    // from the mutation result, without waiting for a later overview poll.
    let releaseOverview;
    const overviewGate = new Promise(resolve => {releaseOverview = resolve;});
    const holdOverview = async route => {
      await overviewGate;
      try {await route.continue();}
      catch (error) {if (!page.isClosed() && !/already handled|closed/i.test(error.message)) throw error;}
    };
    await page.route('**/api/overview', holdOverview);
    try {
      const suggestion = page.locator('.allowlist-preset').filter({has: page.locator('code', {hasText: /^git status --short$/})});
      await suggestion.getByRole('button', {name: '信任', exact: true}).click();
      await countText(page, '3 / 64');
      await page.waitForFunction(() => ![...document.querySelectorAll('.allowlist-preset code')].some(code => code.textContent === 'git status --short'));
      assert.equal((await api('overview')).allowlist.filter(entry => entry.source === 'discovered').length, 1);
    } finally {releaseOverview(); await page.unroute('**/api/overview', holdOverview);}
    assert.equal(executions.length, 0, 'Registering trusted rules never executes a command');
    assert(await legacy.locator('button[data-legacy-task="true"]').isDisabled(), 'Repeated controls updates cannot enable a legacy removal action');

    // Mode changes affect explanatory state, not authority granted by opening
    // the drawer. An existing Git grant can still be turned off outside all.
    for (const [mode, label] of [['ask', '询问'], ['write', '读写']]) {
      await api('policy', {mode});
      await page.waitForFunction(label => document.querySelector('#allowlist-mode-bar').textContent.includes(label), label);
      assert(await page.locator('#git-policy').isDisabled());
    }
    await api('policy', {mode: 'all'});
    await page.waitForFunction(() => document.querySelector('#allowlist-mode-bar').dataset.active === 'true');
    await page.locator('#git-policy:enabled').waitFor();
    await page.locator('#git-policy').selectOption('read');
    await page.locator('#git-policy-help').filter({hasText: /只读/}).waitFor();
    assert.equal((await api('overview')).git_policy, 'read');
    await page.locator('#git-policy').selectOption('write');
    await page.locator('#git-policy-help').filter({hasText: /推送|远端/}).waitFor();
    await api('policy', {mode: 'read'});
    await page.waitForFunction(() => document.querySelector('#allowlist-mode-bar').dataset.active === 'false');
    assert.equal(await page.locator('#git-policy').inputValue(), 'write');
    assert(!(await page.locator('#git-policy').isDisabled()), 'A dormant grant can be revoked outside full auto');
    assert.match(await page.locator('#git-policy-lock-hint').textContent(), /全自动|暂不|暂停/);
    await page.locator('#git-policy').selectOption('off');
    await page.waitForFunction(() => document.querySelector('#git-policy').disabled);
    assert.equal((await api('overview')).git_policy, 'off');

    // Real damaged configuration goes through the server warning slot, then
    // disappears when the original private file is restored.
    const savedRules = fs.readFileSync(rules);
    fs.writeFileSync(rules, '{damaged synthetic configuration');
    await page.locator('#allowlist-warning').waitFor();
    assert.match(await page.locator('#allowlist-warning').textContent(), /无法读取/);
    fs.writeFileSync(rules, savedRules);
    await page.locator('#allowlist-warning').waitFor({state: 'hidden'});
    await countText(page, '3 / 64');

    const screenshots = path.join(repo, 'output/playwright'); fs.mkdirSync(screenshots, {recursive: true});
    for (const theme of ['dark', 'light']) {
      if (await page.locator('html').getAttribute('data-theme') !== theme) {
        await close(page, 'trusted-dialog'); await page.locator('#theme-toggle').click(); await trusted();
      }
      await noOverflow(page); await drawerShell(page, 'trusted-dialog');
      const header = await page.locator('#trusted-dialog > .drawer-head').boundingBox();
      const scroll = await page.locator('#trusted-dialog > .drawer-body').evaluate(body => {body.scrollTop = body.scrollHeight; return {top: body.scrollTop, max: body.scrollHeight - body.clientHeight};});
      assert(scroll.top > 0 && scroll.max > 0, 'A long rules list scrolls inside the drawer body');
      const after = await page.locator('#trusted-dialog > .drawer-head').boundingBox();
      assert(Math.abs(header.y - after.y) < 0.5, 'The close control stays fixed while content scrolls');
      await page.screenshot({path: path.join(screenshots, 'drawer-' + theme + '-form-desktop.png'), fullPage: true});
      await page.locator('#trusted-dialog > .drawer-body').evaluate(body => {body.scrollTop = 0;});
      await page.screenshot({path: path.join(screenshots, 'drawer-' + theme + '-desktop.png'), fullPage: true});
      await page.setViewportSize({width: 390, height: 844});
      await noOverflow(page);
      const mobile = await drawerShell(page, 'trusted-dialog'); assert.equal(mobile.x, 0); assert.equal(mobile.width, 390);
      assert(await longRule.evaluate(code => code.scrollWidth <= code.clientWidth + 1));
      await page.screenshot({path: path.join(screenshots, 'drawer-' + theme + '-mobile.png'), fullPage: true});
      await page.setViewportSize({width: 1440, height: 960});
    }
    await close(page, 'trusted-dialog');
    for (const [trigger, id] of [['project-picker', 'workspace-dialog'], ['open-checkpoints', 'checkpoints-dialog'],
      ['model-chip', 'connection-dialog'], ['open-trusted', 'trusted-dialog'], ['open-diagnostics', 'recovery-dialog']]) {
      await open(page, trigger, id); const shell = await drawerShell(page, id);
      assert(shell.width >= 400 && shell.width <= 480, id + ' uses the shared desktop width');
      await page.keyboard.press('Escape'); await hidden(page, id);
      assert.equal(await page.evaluate(() => document.activeElement.id), trigger, id + ' restores trigger focus');
    }
    // The same inspector event used by actual command receipts supplies a
    // long synthetic output so header/body scrolling is checked independently.
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('desk:inspect', {detail: {title: 'Synthetic full output', text: 'output line\n'.repeat(150)}})));
    await page.locator('#inspector-dialog').waitFor(); await drawerShell(page, 'inspector-dialog'); await close(page, 'inspector-dialog');
    await api('policy', {mode: 'ask'});
    const change = await api('preview', {text: JSON.stringify({tool: 'write', args: {path: 'value.txt', content: 'changed\n'}})});
    await api('execute', {id: change.id}); fs.writeFileSync(path.join(project, 'value.txt'), 'external\n');
    await open(page, 'open-checkpoints', 'checkpoints-dialog');
    const conflict = page.waitForResponse(response => response.url().endsWith('/api/checkpoints/undo'));
    await page.locator('#changed-files [data-undo-checkpoint]').first().click();
    const undoTicket = (await (await conflict).json()).preview_id;
    await page.locator('#undo-dialog').waitFor(); await drawerShell(page, 'undo-dialog');
    await page.locator('#undo-close').click(); await hidden(page, 'undo-dialog');
    assert.equal(fs.readFileSync(path.join(project, 'value.txt'), 'utf8'), 'external\n', 'Closing the conflict drawer preserves the disk version');
    const consumed = await context.request.post(url.origin + '/api/execute', {headers: {Origin: url.origin, 'X-Desk-Token': token}, data: {id: undoTicket}});
    assert(!consumed.ok(), 'Closing the conflict drawer cancels its one-use approval ticket');
    const structures = await page.locator('dialog.inspector-drawer').evaluateAll(dialogs => dialogs.map(dialog => ({id: dialog.id,
      head: !!dialog.querySelector(':scope > .drawer-head'), body: !!dialog.querySelector(':scope > .drawer-body')})));
    assert(structures.length >= 7); assert(structures.every(item => item.head && item.body), 'Every right drawer shares the same shell');
    await trusted(); const box = await page.locator('#trusted-dialog').boundingBox();
    await page.mouse.click(box.x - 30, box.y + 80); await hidden(page, 'trusted-dialog');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'open-trusted');
    await page.emulateMedia({reducedMotion: 'reduce'}); await trusted();
    const animations = await page.locator('#trusted-dialog').evaluate(dialog => getComputedStyle(dialog).animationDuration.split(',').map(parseFloat));
    assert(animations.every(value => value <= 0.001), 'Reduced motion suppresses drawer slides');
    await close(page, 'trusted-dialog'); await page.emulateMedia({reducedMotion: 'no-preference'});

    // A discovery result started on one project must not reappear after
    // switching projects. This also verifies a true empty saved-rule state.
    let started, release;
    const waitingDiscovery = new Promise(resolve => {started = resolve;}), discoveryGate = new Promise(resolve => {release = resolve;});
    let held = false;
    const staleDiscovery = async route => {
      if (held) {await route.continue(); return;}
      held = true; const response = await route.fetch(); started(); await discoveryGate; await route.fulfill({response});
    };
    await page.route('**/api/trusted/discover', staleDiscovery);
    await trusted(); await waitingDiscovery; await close(page, 'trusted-dialog');
    await open(page, 'project-picker', 'workspace-dialog');
    await page.locator('#workspace-entry').fill(other); await page.locator('#workspace-switch').click();
    await page.locator('#switch-confirm-dialog').waitFor(); await page.locator('#switch-confirm-continue').click();
    await page.waitForFunction(() => document.querySelector('#workspace').textContent === 'other-project');
    await hidden(page, 'workspace-dialog'); await trusted();
    await page.locator('.allowlist-preset').filter({hasText: 'git show --stat'}).waitFor();
    await countText(page, '0 / 64'); await page.locator('#allowlist-list').getByText('尚未添加受信任命令', {exact: true}).waitFor();
    const late = page.waitForResponse(response => response.url().endsWith('/api/trusted/discover'));
    release(); await late; await page.unroute('**/api/trusted/discover', staleDiscovery);
    await page.waitForTimeout(60);
    assert.deepEqual(await page.locator('.allowlist-preset code').allTextContents(), ['git show --stat']);
    assert.equal((await api('overview')).git_policy, 'off');
    assert.deepEqual(errors, []); assert.deepEqual(external, [], 'Drawers load without external requests');
    console.log('Drawer packaged UI passed shared shells, responsive themes, literal-rule registration, Git mode guidance, recommendations, warnings and project races.');
  } catch (error) {
    if (page) {try {await page.screenshot({path: path.join(temporary, 'failure.png'), fullPage: true}); console.error('Failure screenshot: ' + path.join(temporary, 'failure.png'));} catch {}}
    throw error;
  } finally {
    try {if (browser) await browser.close();}
    finally {if (service.exitCode === null) {const stopped = new Promise(resolve => service.once('exit', resolve)); service.kill(); await stopped;}}
  }
}
main().catch(error => {console.error(error); process.exitCode = 1;});
