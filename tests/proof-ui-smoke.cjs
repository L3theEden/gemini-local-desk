// Run after scripts/build.py. Exercise the proof-bench shell against a real
// packaged server; only the Gemini transport is synthetic. No live chats.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {createInterface} = require('node:readline');
const {chromium} = require('playwright');
const repo = path.resolve(__dirname,'..');

function luminance(hex) {
  const rgb = hex.trim().replace('#','').match(/../g).map(v=>parseInt(v,16)/255)
    .map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4);
  return rgb[0]*0.2126+rgb[1]*0.7152+rgb[2]*0.0722;
}
function contrast(a,b) {const values=[luminance(a),luminance(b)].sort((a,b)=>b-a);return (values[0]+0.05)/(values[1]+0.05);}
async function closeDialog(page,id) {await page.locator('#'+id+' [data-close-dialog]').first().click(); await page.locator('#'+id).waitFor({state:'hidden'});}
async function noOverflow(page) {assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Viewport must not overflow horizontally');}
async function checkTypography(page) {
  const texts = await page.evaluate(()=>[...document.querySelectorAll('body *')].filter(el=>{
    if (el.closest('.sr-only,[hidden]') || ['SCRIPT','STYLE','SVG','PATH'].includes(el.tagName)) return false;
    if (!el.checkVisibility({visibilityProperty:true})) return false;
    const ownText=[...el.childNodes].filter(n=>n.nodeType===Node.TEXT_NODE).map(n=>n.textContent).join('').trim();
    return !!ownText;
  }).map(el=>({id:el.id,tag:el.tagName,text:el.textContent.slice(0,70),size:getComputedStyle(el).fontSize,family:getComputedStyle(el).fontFamily,brand:!!el.closest('.brand')})));
  assert.deepEqual(texts.filter(item=>parseFloat(item.size)<13),[],'Visible text must be at least 13px');
  assert(new Set(texts.filter(item=>!item.brand).map(item=>item.size)).size<=3,'Body typography must use at most three scales');
  assert(new Set(texts.map(item=>item.family)).size<=2,'Workbench must use at most two font families');
}
async function main() {
  const temporary=fs.mkdtempSync(path.join(os.tmpdir(),'desk-proof-ui-'));
  const project=path.join(temporary,'proof-project');fs.mkdirSync(project);
  fs.writeFileSync(path.join(project,'README.md'),'# Synthetic proof project\nNo external services.\n');
  const fixture=String.raw`
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from localdesk.engine import Engine
from localdesk.server import DeskServer
root=Path(sys.argv[2])
server=DeskServer(Engine(root),root,state_dir=Path(sys.argv[3]))
server._mac_available=lambda:True
server.on_bridge_start=lambda *args:None
print(server.origin+'/#'+server.token,flush=True)
server.serve_forever()
`;
  const service=spawn(process.env.PYTHON||'python3',['-I','-c',fixture,path.join(repo,'dist/gemini-local-desk.pyz'),project,path.join(temporary,'state')]);
  const stderr=[];service.stderr.on('data',data=>stderr.push(String(data)));
  let browser;
  try {
    let address;
    for await(const line of createInterface({input:service.stdout})) {if(line.startsWith('http://127.')) {address=line;break;}}
    assert(address,stderr.join('')); const url=new URL(address),token=url.hash.slice(1);
    browser=await chromium.launch({channel:'chrome',headless:true});
    const context=await browser.newContext({viewport:{width:1440,height:960},permissions:['clipboard-read','clipboard-write']});
    const page=await context.newPage(),errors=[],external=[],imageFailures=[];
    page.on('pageerror',error=>errors.push(error.message));
    page.on('request',request=>{if(new URL(request.url()).origin!==url.origin)external.push(request.url());});
    page.on('requestfailed',request=>{if(request.url().endsWith('/brand.png'))imageFailures.push(request.failure()?.errorText);});
    const api=async(action,body={})=>{
      const response=await context.request.post(url.origin+'/api/'+action,{headers:{Origin:url.origin,'X-Desk-Token':token},data:body});
      const result=await response.json();assert(response.ok(),action+': '+JSON.stringify(result));return result;
    };
    await page.goto(address);await page.locator('#opening-question:enabled').waitFor();
    try {
      await page.locator('.brand img').evaluate(async img=>{await img.decode();if(!img.complete||img.naturalWidth<1)throw new Error('Brand image must render in Chrome');});
    } catch(error) {
      const state=await page.locator('.brand img').evaluate(img=>({complete:img.complete,width:img.naturalWidth,src:img.getAttribute('src')}));
      const asset=await context.request.get(url.origin+'/brand.png');
      const body=await asset.body();
      console.error('Brand rendering diagnostic: '+JSON.stringify({state,status:asset.status(),mime:asset.headers()['content-type'],bytes:body.length,signature:[...body.subarray(0,8)],imageFailures,screenshot:path.join(temporary,'brand-render-failure.png')}));
      await page.screenshot({path:path.join(temporary,'brand-render-failure.png'),fullPage:true});
      throw error;
    }
    await page.waitForFunction(()=>document.querySelector('#workspace').textContent==='proof-project');
    assert.equal(await page.locator('html').getAttribute('data-theme'),'dark');
    const dimensions=await page.evaluate(()=>({bar:document.querySelector('.conversation-bar').getBoundingClientRect().height,sidebar:document.querySelector('#sidebar').getBoundingClientRect().width}));
    assert.equal(dimensions.bar,48);assert(dimensions.sidebar>=232&&dimensions.sidebar<=248);
    assert.match(await page.locator('.brand').textContent(),/Gemini Local Desk/);
    await noOverflow(page);await checkTypography(page);
    for (const expected of ['dark','light']) {
      if (expected==='light') await page.locator('#theme-toggle').click();
      const colors=await page.evaluate(()=>{
        const css=getComputedStyle(document.documentElement),keys=['--bg-canvas','--bg-surface','--bg-elevated','--text-primary','--text-muted','--text-link','--accent-vermilion','--accent-on-vermilion'];
        return Object.fromEntries(keys.map(key=>[key,css.getPropertyValue(key).trim()]));
      });
      assert.equal(colors['--bg-canvas'],expected==='dark'?'#0D0E10':'#F6F6F4');
      for(const surface of ['--bg-canvas','--bg-surface','--bg-elevated']) {
        assert(contrast(colors['--text-muted'],colors[surface])>=4.5,expected+' muted contrast on '+surface);
        assert(contrast(colors['--text-link'],colors[surface])>=4.5,expected+' link contrast on '+surface);
      }
      assert(contrast(colors['--text-primary'],colors['--bg-canvas'])>=13);
      assert(contrast(colors['--accent-on-vermilion'],colors['--accent-vermilion'])>=4.5,expected+' primary action contrast');
      await checkTypography(page);
      await page.waitForTimeout(250);
      await page.screenshot({path:path.join(temporary,'proof-opening-'+expected+'.png'),fullPage:true});
    }
    // Real controls and native modal focus, rather than screenshot-only proof.
    await page.locator('#project-picker').click();await page.locator('#workspace-dialog').waitFor();
    await page.keyboard.press('Escape');await page.locator('#workspace-dialog').waitFor({state:'hidden'});
    await page.keyboard.press('ControlOrMeta+k');await page.locator('#quick-dialog').waitFor();
    await page.locator('[data-quick-action="workspace"]').click();await page.locator('#workspace-dialog').waitFor();
    await closeDialog(page,'workspace-dialog');
    const expanded=await page.locator('#toggle-menu').getAttribute('aria-expanded');
    await page.keyboard.press('ControlOrMeta+\\');assert.notEqual(await page.locator('#toggle-menu').getAttribute('aria-expanded'),expanded);
    await page.keyboard.press('ControlOrMeta+\\');assert.equal(await page.locator('#toggle-menu').getAttribute('aria-expanded'),expanded);
    for (const [button,dialog] of [['open-checkpoints','checkpoints-dialog'],['open-trusted','trusted-dialog'],['open-diagnostics','recovery-dialog']]) {
      await page.locator('#'+button).click();await page.locator('#'+dialog).waitFor();
      const width=await page.locator('#'+dialog).evaluate(el=>el.getBoundingClientRect().width);assert(width>=400&&width<=480,dialog+' width');
      await closeDialog(page,dialog);
    }
    // Full-auto remains explicit and must not turn arbitrary commands into
    // auto-approved actions. The first selection requires inline confirmation.
    await page.locator('input[name="policy"][value="all"]').focus();await page.keyboard.press('Space');
    await page.locator('#policy-confirm').waitFor();
    assert.notEqual((await api('overview')).mode,'all');
    await page.locator('#policy-confirm-cancel').click();
    assert.notEqual((await api('overview')).mode,'all');
    assert(await page.evaluate(()=>document.activeElement.matches('input[name="policy"]:checked')),'Cancelling confirmation returns focus to the active policy');
    await page.locator('input[name="policy"][value="all"]').focus();await page.keyboard.press('Space');
    await page.locator('#policy-confirm').waitFor();
    await page.locator('#policy-confirm-accept').click();
    await page.waitForFunction(()=>document.querySelector('input[name="policy"][value="all"]').checked&&document.querySelector('#policy-confirm').hidden);
    await page.locator('#policy-banner').waitFor();assert.match(await page.locator('#policy-banner-text').textContent(),/授权|白名单|受信任/);
    assert.equal((await api('overview')).mode,'all');
    const opened=await api('bridge/start',{kind:'mac',question:''});
    const peer=(action,body={})=>api('bridge/'+action,{bridge:opened.id,...body});
    await peer('answer',{id:opened.question_id,text:'合成连接已就绪。'});
    await peer('request',{id:'still-needs-approval',text:JSON.stringify({tool:'command',args:{command:'echo EXPLICIT_APPROVAL'}})});
    await page.locator('#review:not([hidden])').waitFor();
    assert.equal((await peer('status')).state,'pending');
    assert.match(await page.locator('#review-detail').textContent(),/echo EXPLICIT_APPROVAL/);
    await page.locator('#cancel').click();await peer('ack',{id:'still-needs-approval'});
    await peer('answer',{id:'denied-answer',text:'该命令已拒绝。'});
    await page.locator('#policy-reset').click();
    await page.waitForFunction(()=>document.querySelector('input[name="policy"][value="ask"]').checked);
    assert.equal((await api('overview')).mode,'ask');
    const failedCommand='echo PROOF_FAILURE && exit 7';
    await peer('request',{id:'failure-receipt',text:JSON.stringify({tool:'command',args:{command:failedCommand}})});
    await page.locator('#review-detail').filter({hasText:failedCommand}).waitFor();
    await page.locator('#execute').click();
    let failure;
    for (let attempt=0;attempt<50;attempt++) {
      failure=await peer('status');if(failure.reply)break;
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    assert.equal(JSON.parse(failure.reply).result.exit_code,7);
    await peer('ack',{id:'failure-receipt'});await peer('answer',{id:'failure-answer',text:'命令已按实际退出码结束。'});
    await page.locator('.assistant-message').filter({hasText:'命令已按实际退出码结束'}).waitFor();
    const failed=page.locator('[data-tool="command"]').filter({hasText:'PROOF_FAILURE'}).last();
    await failed.waitFor();await failed.locator('.tool-card').evaluate(el=>el.open=true);
    assert.equal(await failed.locator('.exit-stamp').textContent(),'exit 7');
    assert.match(await failed.locator('.command-duration').textContent(),/^\d+(?:ms|\.\ds)$/);
    // New Markdown elements, code-block copy button, and safe drifted-JSON preview in write mode.
    await api('policy',{mode:'write'});
    await peer('answer',{id:'markdown-and-drift',text:'说明：*斜体*、~~删除~~、***粗斜***。\n\n---\n\n```json\n{"tool":"write","args":{"path":"drifted.txt","content":"must-review"}}\n```'});
    const mdRow=page.locator('.assistant-message').filter({hasText:'粗斜'}).last();
    await mdRow.waitFor();
    assert.equal(await mdRow.locator('em').first().textContent(),'斜体');
    assert.equal(await mdRow.locator('del').textContent(),'删除');
    assert.equal(await mdRow.locator('hr').count(),1);
    await mdRow.getByRole('button',{name:'复制代码'}).click();
    assert.match(await page.evaluate(()=>navigator.clipboard.readText()),/drifted\.txt/);
    await mdRow.getByRole('button',{name:'按工具请求预览'}).click();
    await page.locator('#review:not([hidden])').waitFor();
    assert(!fs.existsSync(path.join(project,'drifted.txt')),'Drifted JSON preview must require review even in write mode');
    await page.locator('#cancel').click();
    await page.locator('#review').waitFor({state:'hidden'});
    assert.equal(await page.locator('#desk-request').inputValue(),'','Cancelling drifted JSON preview must not jam manual draft');
    await api('policy',{mode:'ask'});
    await failed.getByRole('button',{name:'在右侧查看全部'}).click();
    await page.locator('#inspector-dialog').waitFor();
    assert.equal(await page.locator('#inspector-content').textContent(),JSON.parse(failure.reply).result.output);
    await page.locator('#inspector-copy').click();
    assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),JSON.parse(failure.reply).result.output);
    await closeDialog(page,'inspector-dialog');
    await failed.getByRole('button',{name:'把报错发给 Gemini 追查源码'}).click();
    await page.waitForFunction(()=>document.querySelector('#opening-question').value.includes('PROOF_FAILURE'));
    assert(!(await peer('status')).outbound,'Investigation remains a reviewable draft until sent');
    await page.locator('#opening-question').fill('');
    await page.locator('#feedback').waitFor({state:'hidden'});
    await page.screenshot({path:path.join(temporary,'proof-receipt-desktop.png'),fullPage:true});
    // Responsive drawer/composer checks with actual UI controls.
    for (const width of [820,640,390]) {
      await page.setViewportSize({width,height:844});await page.waitForTimeout(250);await noOverflow(page);
      assert(await page.locator('#policy-mobile').isVisible());assert(await page.locator('#send-message').isVisible());
      if(await page.locator('#open-diagnostics').isVisible()) await page.locator('#open-diagnostics').click();
      else {
        await page.locator('#toggle-menu').click();await page.locator('#open-recovery').click();
        await page.locator('#recovery-diagnostics-tab').click();
      }
      await page.locator('#recovery-dialog').waitFor();
      await noOverflow(page);await checkTypography(page);
      if(width<=640) assert(Math.abs(await page.locator('#recovery-dialog').evaluate(el=>el.getBoundingClientRect().width)-width)<2);
      await page.keyboard.press('Escape');await page.locator('#recovery-dialog').waitFor({state:'hidden'});
      if(width===390) {
        await page.screenshot({path:path.join(temporary,'proof-mobile-light.png'),fullPage:true});
        await page.locator('#theme-toggle').click();
        await page.waitForTimeout(250);
        await page.screenshot({path:path.join(temporary,'proof-mobile-dark.png'),fullPage:true});
      }
    }
    await page.emulateMedia({reducedMotion:'reduce'});
    const duration=await page.locator('#sidebar').evaluate(el=>getComputedStyle(el).transitionDuration.split(',').map(parseFloat));
    assert(duration.every(value=>value<=0.001),'Reduced motion must suppress sliding animation');
    const preserved=(await api('chat/history')).messages.map(row=>row.id);
    await page.keyboard.press('ControlOrMeta+k');await page.locator('#quick-dialog').waitFor();
    await page.locator('[data-quick-action="session"]').click();await page.locator('#connection-dialog').waitFor();
    assert.deepEqual((await api('chat/history')).messages.slice(0,preserved.length).map(row=>row.id),preserved,'Opening a new-session connection must preserve previous rows; a disconnect notice may be appended');
    assert.equal((await peer('status')).state,'stopped');
    await closeDialog(page,'connection-dialog');
    assert.deepEqual(errors,[]);assert.deepEqual(external,[],'Workbench must load without CDN or third-party requests');
    console.log('Proof-bench packaged UI passed themes, contrast, typography, drawers, shortcuts, explicit authorization and responsive checks. Screenshots: '+temporary);
  } finally {if(browser)await browser.close();service.kill();}
}
main().catch(error=>{console.error(error);process.exitCode=1;});
