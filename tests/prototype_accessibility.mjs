// Run against an isolated headless Chromium CDP endpoint and static prototype server.
import assert from 'node:assert/strict';
const [debugUrl, appUrl] = process.argv.slice(2);
if (!debugUrl || !appUrl) throw Error('Usage: node tests/prototype_accessibility.mjs DEBUG_URL APP_URL');
const tabs = await (await fetch(`${debugUrl}/json/list`)).json();
const ws = new WebSocket(tabs.find(t => t.type === 'page').webSocketDebuggerUrl);
await new Promise(resolve => { ws.onopen = resolve; });
let id = 0; const pending = new Map();
ws.onmessage = event => { const x = JSON.parse(event.data); if (!x.id) return; const [resolve,reject] = pending.get(x.id); pending.delete(x.id); x.error ? reject(x.error) : resolve(x.result); };
const call = (method, params={}) => new Promise((resolve,reject) => { pending.set(++id,[resolve,reject]); ws.send(JSON.stringify({id,method,params})); });
const evaluate = async expression => { const x = await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true}); if(x.exceptionDetails) throw Error(JSON.stringify(x.exceptionDetails)); return x.result.value; };
const wait = () => new Promise(r => setTimeout(r,150));
try {
  await call('Page.enable'); await call('Network.enable'); await call('Network.setCacheDisabled',{cacheDisabled:true}); await call('Page.navigate',{url:appUrl}); await wait();
  for (const width of [320,390,768,1440]) {
    await call('Emulation.setDeviceMetricsOverride',{width,height:900,deviceScaleFactor:1,mobile:false});
    for (const state of ['ready','empty','loading','error','partial']) {
      await evaluate(`location.hash='admin'`); await wait();
      await evaluate(`state.value='${state}'; state.dispatchEvent(new Event('change'))`);
      assert.equal(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'),true,`${width}/${state} overflow`);
      assert.equal(await evaluate('!!document.querySelector("#inbox").textContent.trim()'),true,`${state} content`);
    }
    await evaluate(`location.hash='public'`); await wait();
    assert.equal(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'),true,`${width}/public overflow`);
  }
  assert.equal(await evaluate(`(()=>{const f=document.querySelector('#report-form');f.reset();f.requestSubmit();return document.querySelector('#receipt').hidden && !f.checkValidity()})()`),true,'required form fields block receipt');
  await wait();
  assert.equal(await evaluate(`(()=>{let f=document.querySelector('#report-form');f.dispatchEvent(new Event('submit',{cancelable:true}));return !document.querySelector('#receipt').hidden && document.activeElement.id==='receipt'})()`),true,'receipt receives focus');
  await evaluate(`location.hash='admin'`); await wait();
  assert.equal(await evaluate(`(()=>{document.querySelector('[data-detail]').click();return document.activeElement.id==='detail' && document.querySelector('#detail').textContent.includes('CONTOH-01')})()`),true,'detail focus');
  assert.equal(await evaluate(`document.querySelector('.batch-bar button').disabled && document.querySelector('#detail button[disabled]') !== null`),true,'unavailable actions disabled');
  assert.equal(await evaluate(`!!document.querySelector('#detail [data-back]')`),true,'detail offers a keyboard-accessible return');
  await evaluate(`document.querySelector('#detail [data-back]').focus()`);
  await call('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  await call('Input.dispatchKeyEvent',{type:'char',key:'Enter',code:'Enter',text:'\r',unmodifiedText:'\r',windowsVirtualKeyCode:13});
  await call('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  await wait();
  assert.equal(await evaluate(`document.activeElement.outerHTML`),await evaluate(`document.querySelector('[data-detail="0"]').outerHTML`),'return restores focus to the originating report');
  await evaluate(`state.value='partial';state.dispatchEvent(new Event('change'))`);
  assert.equal(await evaluate(`document.querySelector('#progress-content').textContent.includes('sebagian gagal')`),true,'partial failure content');
  await evaluate(`location.hash='public'; document.activeElement.blur()`); await wait();
  const sequence = [];
  for (let n=0;n<13;n++) {
    await call('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
    await call('Input.dispatchKeyEvent',{type:'keyUp',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
    sequence.push(await evaluate(`({id:document.activeElement.id,tag:document.activeElement.tagName,outline:getComputedStyle(document.activeElement).outlineStyle})`));
  }
  assert.deepEqual([...new Set(sequence.map(x=>x.id).filter(Boolean))].slice(0,3),['location','date','video'],'keyboard form order');
  console.log('Keyboard sequence', JSON.stringify(sequence));
  assert.ok(sequence.filter(x=>x.tag!=='BODY').every(x=>x.outline!=='none'),'keyboard focus outline');
  console.log('PASS keyboard focus order and visible outline', JSON.stringify(sequence));
  console.log('PASS responsive widths/states, required fields, receipt focus, detail focus, disabled actions and partial failure');
} finally { ws.close(); }
