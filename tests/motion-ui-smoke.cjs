// Actual motion and dismissal against the packaged server, with synthetic
// Gemini transport and a private temporary project. Run after scripts/build.py.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {createInterface} = require('node:readline');
const {chromium} = require('playwright');
const repo = path.resolve(__dirname, '..');

async function frames(page, action, selector, duration=350) {
  return page.evaluate(({action, selector, duration}) => new Promise(resolve => {
    const samples=[], start=performance.now();
    const inspect=()=>{
      const el=document.querySelector(selector), css=getComputedStyle(el), rect=el.getBoundingClientRect();
      const rail=parseFloat(getComputedStyle(document.body).gridTemplateColumns.split(' ')[0]);
      samples.push({at:performance.now()-start,open:el.open,closing:el.dataset.motion==='closing',
        opacity:parseFloat(css.opacity),transform:css.transform,x:rect.x,right:rect.right,height:rect.height,
        rail,main:document.querySelector('#main').getBoundingClientRect().x,
        background:css.backgroundColor,canvas:getComputedStyle(document.documentElement).backgroundColor,modalCount:document.querySelectorAll('dialog[open]').length,
        backdropHidden:document.querySelector('#drawer-backdrop').hidden,inert:el.inert});
      if(performance.now()-start<duration) requestAnimationFrame(inspect); else resolve(samples);
    };
    if(action==='sidebar') document.querySelector('#toggle-menu').click();
    else if(action==='theme') document.querySelector('#theme-toggle').click();
    else if(action==='summary') document.querySelector(selector+' > summary').click();
    else if(action) document.querySelector(action).click();
    requestAnimationFrame(inspect);
  }),{action,selector,duration});
}
async function outside(page,id) {
  const box=await page.locator('#'+id).boundingBox();
  assert(box && box.x>20,'Desktop drawer must leave a clickable backdrop');
  await page.mouse.click(Math.max(5,box.x-35),Math.min(180,box.y+70));
}
async function hidden(page,id) {await page.locator('#'+id).waitFor({state:'hidden'});}
async function settle(page) {await page.waitForTimeout(260);}

async function main() {
  const temporary=fs.mkdtempSync(path.join(os.tmpdir(),'desk-motion-ui-'));
  const project=path.join(temporary,'motion-project');fs.mkdirSync(project);
  fs.writeFileSync(path.join(project,'README.md'),'# Synthetic motion project\n');
  fs.writeFileSync(path.join(project,'value.py'),'value = 1\n');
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
  const stderr=[];service.stderr.on('data',chunk=>stderr.push(String(chunk)));
  let browser;
  try {
    let address;
    for await(const line of createInterface({input:service.stdout})) if(line.startsWith('http://127.')) {address=line;break;}
    assert(address,stderr.join(''));const url=new URL(address),token=url.hash.slice(1);
    browser=await chromium.launch({channel:'chrome',headless:true});
    const context=await browser.newContext({viewport:{width:1440,height:960}});
    const page=await context.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    const request=async(action,body={})=>context.request.post(url.origin+'/api/'+action,{headers:{Origin:url.origin,'X-Desk-Token':token},data:body});
    const api=async(action,body={})=>{const response=await request(action,body),data=await response.json();assert(response.ok(),action+': '+JSON.stringify(data));return data;};
    await page.goto(address);await page.locator('#opening-question:enabled').waitFor();await settle(page);

    // Real intermediate layout frames prove the desktop rail moves rather
    // than disappearing after a CSS declaration that never interpolates.
    const collapsed=await frames(page,'sidebar','#sidebar');
    assert(collapsed.some(frame=>frame.rail>2&&frame.rail<238),'Desktop rail must interpolate between 240px and 0');
    assert(collapsed.some(frame=>frame.main>2&&frame.main<238),'Main canvas must follow the rail, rather than jump');
    assert(collapsed.every(frame=>frame.inert),'Closing rail becomes non-interactive immediately');
    assert(collapsed.at(-1).rail<1);assert(collapsed.at(-1).right<2);
    const expanded=await frames(page,'sidebar','#sidebar');
    assert(expanded.some(frame=>frame.rail>2&&frame.rail<238),'Opening rail must interpolate too');
    assert(Math.abs(expanded.at(-1).rail-240)<1);
    await page.evaluate(()=>{
      document.querySelector('#toggle-menu').click();
      setTimeout(()=>document.querySelector('#toggle-menu').click(),55);
    });await settle(page);
    assert.equal(await page.locator('#toggle-menu').getAttribute('aria-expanded'),'true');
    assert(Math.abs(await page.locator('#main').evaluate(el=>el.getBoundingClientRect().x)-240)<1,'Rapid reversal settles in the latest state');
    await page.locator('#new-session').focus();await page.keyboard.press('ControlOrMeta+\\');await settle(page);
    assert.equal(await page.evaluate(()=>document.activeElement.id),'toggle-menu','Closing a focused rail must return focus to its toggle');
    await page.keyboard.press('ControlOrMeta+\\');await settle(page);

    // All right-side drawers animate both directions, and keep their native
    // modal boundary until the outgoing surface is actually gone.
    await page.locator('#project-picker').focus();
    const opening=await frames(page,'#project-picker','#workspace-dialog');
    assert(opening.some(frame=>frame.open&&frame.opacity>0&&frame.opacity<.99),'Drawer must have a visible entry phase');
    assert(opening.every(frame=>frame.modalCount<=1));
    const closing=await frames(page,'#workspace-dialog [data-close-dialog]','#workspace-dialog');
    assert(closing.some(frame=>frame.open&&frame.closing&&frame.opacity>0&&frame.opacity<.99),'Drawer remains modal through its visible exit');
    assert.equal(closing.at(-1).open,false);
    assert.equal(await page.evaluate(()=>document.activeElement.id),'project-picker','Dismissal restores the opener focus');
    await page.locator('#project-picker').click();await settle(page);
    const box=await page.locator('#workspace-dialog').boundingBox();
    // Selecting text inside, then releasing outside, is not a backdrop click.
    await page.mouse.move(box.x+60,box.y+90);await page.mouse.down();
    await page.mouse.move(box.x-35,box.y+90,{steps:5});await page.mouse.up();await settle(page);
    assert(await page.locator('#workspace-dialog').evaluate(el=>el.open),'Cross-boundary drag must not dismiss');
    await outside(page,'workspace-dialog');await hidden(page,'workspace-dialog');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'project-picker');

    const interrupted=await page.evaluate(()=>new Promise(resolve=>{
      const dialog=document.querySelector('#workspace-dialog');
      document.querySelector('#project-picker').click();
      setTimeout(()=>{
        const before=parseFloat(getComputedStyle(dialog).opacity);
        dialog.querySelector('[data-close-dialog]').click();
        const after=parseFloat(getComputedStyle(dialog).opacity);
        resolve({before,after});
      },50);
    }));
    assert(Math.abs(interrupted.after-interrupted.before)<.08,'Closing during entry must continue from the visible opacity, rather than flash fully opaque');
    await hidden(page,'workspace-dialog');

    // Reversals and panel switches must not strand an invisible modal or
    // allow two native modal drawers to exist at the same time.
    const switched=await page.evaluate(()=>new Promise(resolve=>{
      const samples=[],start=performance.now();
      document.querySelector('#project-picker').click();
      setTimeout(()=>document.querySelector('#workspace-dialog [data-close-dialog]').click(),50);
      setTimeout(()=>document.querySelector('#project-picker').click(),75);
      setTimeout(()=>document.querySelector('#open-trusted').click(),90);
      const inspect=()=>{samples.push([...document.querySelectorAll('dialog[open]')].map(el=>el.id));if(performance.now()-start<650)requestAnimationFrame(inspect);else resolve(samples);};
      requestAnimationFrame(inspect);
    }));
    assert(switched.every(ids=>ids.length<=1),'Rapid panel changes cannot stack modal layers');
    assert.deepEqual(switched.at(-1),['trusted-dialog']);
    await page.keyboard.press('Escape');await hidden(page,'trusted-dialog');
    await page.keyboard.press('ControlOrMeta+k');await page.locator('#quick-dialog').waitFor();await settle(page);
    await outside(page,'quick-dialog');await hidden(page,'quick-dialog');

    const colors=await frames(page,'theme','#sidebar');
    assert(new Set(colors.map(frame=>frame.background)).size>2,'Theme surface changes must interpolate');
    assert(new Set(colors.map(frame=>frame.canvas)).size>2,'Main canvas theme changes must interpolate too');
    await page.locator('#project-picker').click();await settle(page);
    if(await page.evaluate(()=>CSS.supports('interpolate-size','allow-keywords')&&CSS.supports('selector(details::details-content)'))) {
      const details=await frames(page,'summary','#path-details');
      const heights=details.map(frame=>frame.height),minimum=Math.min(...heights),maximum=Math.max(...heights);
      assert(maximum-minimum>10);
      assert(heights.some(value=>value>minimum+1&&value<maximum-1),'Supported disclosure content should close smoothly');
    }
    await outside(page,'workspace-dialog');await hidden(page,'workspace-dialog');

    // Use the packaged receipt renderer with bounded synthetic output to
    // exercise reversible expansion without running an unrelated shell job.
    await page.evaluate(()=>{
      const fixture=document.createElement('section');fixture.id='motion-receipt-fixture';
      fixture.append(ChatView.commandView({tool:'command',exit_code:0,output:Array.from({length:40},(_,index)=>'line '+index).join('\n')}));
      document.querySelector('.conversation').append(fixture);
    });
    const expandedOutput=await frames(page,'#motion-receipt-fixture .output-actions button:first-child','#motion-receipt-fixture .output');
    assert(expandedOutput.some(frame=>frame.height>262&&frame.height<expandedOutput.at(-1).height-2),'Long output expands through real intermediate heights');
    const reversedOutput=await page.evaluate(()=>new Promise(resolve=>{
      const fixture=document.querySelector('#motion-receipt-fixture'),button=fixture.querySelector('.output-actions button'),output=fixture.querySelector('.output');
      const original=output.textContent;button.click();
      setTimeout(()=>{const before=output.getBoundingClientRect().height;button.click();const after=output.getBoundingClientRect().height;
        setTimeout(()=>resolve({before,after,text:output.textContent===original,height:output.style.height,max:output.style.maxHeight,expanded:button.getAttribute('aria-expanded')}),280);
      },50);
    }));
    assert(Math.abs(reversedOutput.after-reversedOutput.before)<2,'Reversing output expansion continues from its current height');
    assert(reversedOutput.text);assert.equal(reversedOutput.height,'');assert.equal(reversedOutput.max,'');assert.equal(reversedOutput.expanded,'true');
    await page.locator('#motion-receipt-fixture').evaluate(el=>el.remove());

    // Cancelling a conflict from the backdrop must invalidate its one-use
    // ticket, keep the external version, and never perform an implicit undo.
    const opened=await api('bridge/start',{kind:'mac',question:''});
    const peer=(action,body={})=>api('bridge/'+action,{bridge:opened.id,...body});
    await peer('answer',{id:opened.question_id,text:'合成传输已就绪。'});await api('policy',{mode:'write'});
    const edit=await peer('request',{id:'motion-edit',text:JSON.stringify({tool:'edit',args:{path:'value.py',edits:[{old_text:'value = 1',new_text:'value = 2'}]}})});
    assert.equal(edit.state,'done');const checkpoint=JSON.parse(edit.reply).result.checkpoint_id;assert(checkpoint);
    await peer('ack',{id:'motion-edit'});await peer('answer',{id:'edit-complete',text:'已更新合成文件。'});
    fs.writeFileSync(path.join(project,'value.py'),'value = 99\n');
    await page.locator('#open-checkpoints').click();await page.locator('#undo-all:not([hidden])').waitFor();
    const previewResponse=page.waitForResponse(response=>response.url().endsWith('/api/checkpoints/undo_all'));
    await page.locator('#undo-all').click();const conflict=await (await previewResponse).json();assert.equal(conflict.status,'conflict');
    await page.locator('#undo-dialog').waitFor();await settle(page);
    assert.equal(await page.locator('dialog[open]').count(),1);
    const cancelled=page.waitForResponse(response=>response.url().endsWith('/api/cancel'));
    await outside(page,'undo-dialog');assert((await cancelled).ok());await hidden(page,'undo-dialog');
    assert.equal(fs.readFileSync(path.join(project,'value.py'),'utf8'),'value = 99\n');
    assert.equal((await request('execute',{id:conflict.preview_id})).status(),409,'Dismissed conflict ticket cannot be reused');

    // Snapshot navigation stays available while a separate action is pending,
    // but the drawer must not offer an executable undo during that operation.
    await peer('request',{id:'motion-pending-command',text:JSON.stringify({tool:'command',args:{command:'echo MOTION_REVIEW'}})});
    await page.locator('#review:not([hidden])').waitFor();
    await page.locator('#open-checkpoints').click();await page.locator('#checkpoints-dialog').waitFor();
    assert(await page.locator('#undo-all').isDisabled());
    assert(await page.locator('#changed-files [data-undo-checkpoint]').evaluateAll(buttons=>buttons.length>0&&buttons.every(button=>button.disabled)),'Pending approvals disable snapshot execution');
    await settle(page);await outside(page,'checkpoints-dialog');await hidden(page,'checkpoints-dialog');
    await page.locator('#cancel').click();await peer('ack',{id:'motion-pending-command'});
    await peer('answer',{id:'pending-denied',text:'演示命令已拒绝。'});
    await api('bridge/stop',{bridge:opened.id});
    const next=await api('bridge/start',{kind:'web',question:''});
    await api('bridge/answer',{bridge:next.id,id:next.question_id,text:'第二场合成会话已就绪。'});
    const archived=page.locator('#session-list button').filter({hasText:'已保存在本机'});
    await archived.first().waitFor();await archived.first().click();await page.locator('#return-live').waitFor();
    await page.locator('#open-checkpoints').click();await page.locator('#checkpoints-dialog').waitFor();
    assert(await page.locator('#undo-all').isDisabled());
    assert(await page.locator('#changed-files [data-undo-checkpoint]').evaluateAll(buttons=>buttons.length>0&&buttons.every(button=>button.disabled)),'Read-only history immediately disables cached snapshot buttons');
    await settle(page);await outside(page,'checkpoints-dialog');await hidden(page,'checkpoints-dialog');
    await page.locator('#return-live').click();

    await page.setViewportSize({width:390,height:844});await settle(page);
    const mobileOpen=await frames(page,'sidebar','#sidebar');
    assert(mobileOpen.some(frame=>frame.x>-238&&frame.x<-2),'Mobile rail entry must slide');
    const mobileClose=await frames(page,'#drawer-backdrop','#sidebar');
    assert(mobileClose.some(frame=>frame.x>-238&&frame.x<-2&&!frame.backdropHidden),'Backdrop remains present for the visible mobile exit');
    assert(mobileClose.at(-1).backdropHidden);
    await page.locator('#toggle-menu').click();await settle(page);await page.keyboard.press('Escape');await settle(page);
    assert.equal(await page.locator('#toggle-menu').getAttribute('aria-expanded'),'false');
    assert.equal(await page.locator('#main').evaluate(el=>el.inert),false);

    // Reduced motion bypasses delayed exits instead of leaving a 210ms modal
    // or focus lock around after its visual animation has been disabled.
    await page.setViewportSize({width:1440,height:960});await page.emulateMedia({reducedMotion:'reduce'});await settle(page);
    await page.locator('#project-picker').click();
    const reduced=await frames(page,'#workspace-dialog [data-close-dialog]','#workspace-dialog',60);
    assert(reduced.every(frame=>!frame.open),'Reduced-motion close must complete before the next paint');
    const reducedRail=await frames(page,'sidebar','#sidebar',60);
    assert(reducedRail.every(frame=>frame.rail<1),'Reduced-motion rail must change without interpolation');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);
    console.log('Packaged motion UI passed real intermediate frames, reversible rails, animated modal dismissal, drag protection, conflict cancellation, focus and reduced-motion checks.');
  } finally {if(browser)await browser.close();service.kill();}
}
main().catch(error=>{console.error(error);process.exitCode=1;});
