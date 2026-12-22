import fs from 'node:fs';
import assert from 'node:assert/strict';

const [debugUrl, appUrl] = process.argv.slice(2);
const tabs = await (await fetch(`${debugUrl}/json/list`)).json();
const ws = new WebSocket(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
await new Promise(resolve => { ws.onopen = resolve; });
let id = 0;
const pending = new Map();
ws.onmessage = event => {
  const response = JSON.parse(event.data);
  if (!response.id) return;
  const [resolve, reject] = pending.get(response.id);
  pending.delete(response.id);
  response.error ? reject(response.error) : resolve(response.result);
};
const call = (method, params = {}) => new Promise((resolve, reject) => {
  pending.set(++id, [resolve, reject]);
  ws.send(JSON.stringify({id, method, params}));
});
const evaluate = async expression => {
  const result = await call('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
  if (result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails));
  return result.result.value;
};
const wait = async expression => {
  for (let n = 0; n < 100; n++) {
    if (await evaluate(expression)) return;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw Error(`Timeout: ${expression}`);
};
async function check(expression, message) {
  assert.equal(Boolean(await evaluate(expression)), true, message);
  console.log(`PASS ${message}`);
}
try {
  await call('Page.enable');
  await call('Emulation.setDeviceMetricsOverride', {width: 1366, height: 768, deviceScaleFactor: 1, mobile: false});
  await call('Page.navigate', {url: appUrl});
  await wait('document.querySelector("#review-image")?.naturalWidth > 0');
  await check('!document.querySelector("dialog") && document.querySelector("#review-queue").getBoundingClientRect().top >= innerHeight', 'queue is inline below first-screen viewer');
  await check('document.querySelector("#review-image").getBoundingClientRect().height > innerHeight * .6', 'large desktop viewer retained');
  await evaluate('document.querySelector("#review-queue").scrollIntoView()');
  await check('document.querySelector("#review-queue").getBoundingClientRect().top < innerHeight', 'queue reachable by document scroll');
  await evaluate('document.querySelector("#grid-page-jump").value = 8; document.querySelector("#grid-page-jump").dispatchEvent(new KeyboardEvent("keydown", {key:"Enter", bubbles:true}))');
  await check('gridOffset === 7 && document.querySelector("#grid-page").textContent.includes("Halaman 8 / 9") && document.querySelector(".queue-chip").dataset.index === "224"', 'Enter jumps directly to page 8');
  await evaluate('document.querySelector("#grid-page-jump").value = 99; document.querySelector("#grid-page-go").click()');
  await check('gridOffset === 7 && document.querySelector("#grid-page-jump").getAttribute("aria-invalid") === "true"', 'out-of-range jump leaves page unchanged');
  await evaluate('document.querySelector("[data-filter=approve]").click()');
  await check('gridOffset === 0 && document.querySelector("#grid-page-jump").max === "2" && document.querySelector("#grid-page").textContent.includes("40 item")', 'filter resets page and updates page counts');
  await evaluate('document.querySelector("#grid-page-jump").value = 2; document.querySelector("#grid-page-go").click()');
  await check('gridOffset === 1 && document.querySelectorAll(".queue-chip").length === 8', 'button jumps directly within filtered results');
  await evaluate('document.querySelector("[data-filter=reject]").click()');
  await check('document.querySelector("#grid-page-jump").disabled && document.querySelector("#grid-page-go").disabled && document.querySelector(".grid-empty")', 'empty filter disables page jump');
  await evaluate('document.querySelector("[data-filter=all]").click(); document.querySelector("#grid-page-jump").value = 8; document.querySelector("#grid-page-go").click(); document.querySelector(".queue-chip").click()');
  await check('index === 224 && scrollY < 40 && document.activeElement.id === "jump-number"', 'queue selection returns focus and scroll to viewer');
  await evaluate('document.querySelector("#notes").value = "draft note"; document.querySelector("#reviewer").value = "QA"; document.querySelector("#next").click(); document.querySelector("#prev").click()');
  await check('document.querySelector("#notes").value === "draft note"', 'draft survives navigation');
  await evaluate('document.querySelector("[data-mode=yolo]").click()');
  await check('boxMode === "yolo" && document.querySelectorAll("#overlay rect").length === 0', 'annotation toggle retained');
  await evaluate('document.querySelector("[data-decision=uncertain]").click()');
  await wait('!saving && index === 225');
  await check('items[224].review.decision === "uncertain" && items[224].review.notes === "draft note"', 'save and auto advance retained');
  await check('(async () => (await (await fetch("/api/items?dataset=d2")).json()).items[224].review.notes === "draft note")()', 'saved review read back from temporary store');
  for (const [width, height] of [[1920,1080], [390,844]]) {
    await call('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: false});
    await new Promise(resolve => setTimeout(resolve, 100));
    // Check both document flow and the full-HD viewer after resizing.
    await check('document.documentElement.scrollWidth <= innerWidth', `no horizontal overflow at ${width}px`);
    await check('document.querySelector("#review-queue").getBoundingClientRect().top > document.querySelector("#content").getBoundingClientRect().bottom', `queue follows workstation at ${width}px`);
    if (width > 900) await check('document.querySelector("#review-image").getBoundingClientRect().height > innerHeight * .6', 'large full-HD viewer retained');
  }
  await evaluate('document.querySelector("[data-dataset=d3]").click()');
  await wait('dataset === "d3" && document.querySelector("#review-image")?.naturalWidth > 0');
  await check('document.querySelectorAll("#overlay rect").length === 2 && document.querySelector("#content").textContent.includes("2 kotak valid")', 'Dataset 3 displays every box and count');
  await check(`(() => { const i=document.querySelector('#review-image').getBoundingClientRect(), s=document.querySelector('#overlay').getBoundingClientRect(), r=document.querySelector('#overlay rect').getBoundingClientRect(); return Math.abs(s.left-i.left)<1 && Math.abs(s.top-i.top)<1 && Math.abs(s.width-i.width)<1 && Math.abs(s.height-i.height)<1 && Math.abs(r.left-(i.left+i.width*.1))<1 && Math.abs(r.top-(i.top+i.height*.2))<1 && Math.abs(r.width-i.width*.3)<1 && Math.abs(r.height-i.height*.4)<1 })()`, 'YOLO box aligns to contained image on mobile');
  await call('Emulation.setDeviceMetricsOverride', {width: 1366, height: 768, deviceScaleFactor: 1, mobile: false});
  await new Promise(resolve => setTimeout(resolve, 150));
  await check(`(() => { const i=document.querySelector('#review-image').getBoundingClientRect(), r=document.querySelector('#overlay rect').getBoundingClientRect(); return Math.abs(r.left-(i.left+i.width*.1))<1 && Math.abs(r.top-(i.top+i.height*.2))<1 && Math.abs(r.width-i.width*.3)<1 && Math.abs(r.height-i.height*.4)<1 })()`, 'YOLO box aligns after desktop resize');
  for (const text of ['Label kosong — bukan bukti negatif', 'File label tidak ditemukan', 'Label bermasalah pada baris 2']) {
    await evaluate('document.querySelector("#next").click()');
    await check(`document.querySelector('#content').textContent.includes(${JSON.stringify(text)})`, text);
  }
  await check('document.querySelectorAll("#overlay rect").length === 1 && document.querySelector("#content").textContent.includes("1 kotak valid")', 'valid boxes remain visible in partially malformed label');
  console.log('ALL BROWSER CHECKS PASSED');
} finally {
  ws.close();
}
