// Multi-context headless Chromium CDP verification for P07 review races,
// focus/video continuity, WCAG contrast, responsive layout, and restart persistence.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [debugUrl, appUrl, clipPath, shotDir, adminPassword, controlDir] = process.argv.slice(2);
if (!debugUrl || !appUrl || !clipPath || !shotDir || !adminPassword) {
  throw Error('Usage: node tests/p07_browser_e2e.mjs DEBUG_URL APP_URL CLIP_PATH SHOT_DIR ADMIN_PASSWORD [CONTROL_DIR]');
}
fs.mkdirSync(shotDir, { recursive: true });

const versionInfo = await (await fetch(`${debugUrl}/json/version`)).json();
const ws = new WebSocket(versionInfo.webSocketDebuggerUrl);
await new Promise((resolve) => { ws.onopen = resolve; });

let nextId = 0;
const pending = new Map();
const sessions = new Map();

ws.onmessage = (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id) {
    const entry = pending.get(msg.id);
    if (entry) {
      pending.delete(msg.id);
      msg.error ? entry.reject(msg.error) : entry.resolve(msg.result);
    }
    return;
  }
  const sess = msg.sessionId ? sessions.get(msg.sessionId) : null;
  if (!sess) return;
  if (msg.method === 'Runtime.exceptionThrown') {
    sess.pageErrors.push(msg.params.exceptionDetails.text || 'Runtime exception');
  } else if (msg.method === 'Console.messageAdded' && msg.params.message.level === 'error') {
    sess.consoleErrors.push(msg.params.message.text);
  } else if (msg.method === 'Network.responseReceived') {
    const { status, url } = msg.params.response;
    sess.responses.set(msg.params.requestId, { status, url });
    if (status >= 500) sess.failedResponses.push(`${status} ${url}`);
  } else if (msg.method === 'Network.requestWillBeSent') {
    sess.requestedUrls.push(msg.params.request.url);
  } else if (msg.method === 'Fetch.requestPaused') {
    sess.pausedRequests.push(msg.params);
  }
};

function callBrowser(method, params = {}, sessionId = undefined) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    pending.set(id, { resolve, reject });
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    ws.send(JSON.stringify(payload));
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function createIsolatedSession(name) {
  const { browserContextId } = await callBrowser('Target.createBrowserContext');
  const { targetId } = await callBrowser('Target.createTarget', { url: 'about:blank', browserContextId });
  const { sessionId } = await callBrowser('Target.attachToTarget', { targetId, flatten: true });
  const sess = {
    name,
    browserContextId,
    targetId,
    sessionId,
    consoleErrors: [],
    pageErrors: [],
    failedResponses: [],
    requestedUrls: [],
    responses: new Map(),
    pausedRequests: [],
    call: (method, params = {}) => callBrowser(method, params, sessionId),
    evaluate: async (expression) => {
      const res = await callBrowser('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }, sessionId);
      if (res.exceptionDetails) {
        throw Error(`[${name}] Eval failed: ${JSON.stringify(res.exceptionDetails)}`);
      }
      return res.result.value;
    },
    waitFor: async (fnExpr, timeoutMs = 15000, label = 'condition') => {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        const val = await sess.evaluate(fnExpr);
        if (val) return val;
        await sleep(80);
      }
      const diagnostic = await sess.evaluate(`JSON.stringify({progress: document.querySelector('#progress-content')?.innerText, feedback: document.querySelector('#inbox-feedback')?.innerText, errors: [...document.querySelectorAll('[role=alert]')].map(x => x.innerText)})`);
      throw Error(`[${name}] Timed out waiting for ${label}; page state: ${diagnostic}`);
    },
  };
  sessions.set(sessionId, sess);
  await sess.call('Page.enable');
  await sess.call('Emulation.setFocusEmulationEnabled', { enabled: true });
  await sess.call('DOM.enable');
  await sess.call('Runtime.enable');
  await sess.call('Console.enable');
  await sess.call('Network.enable');
  await sess.call('Network.setCacheDisabled', { cacheDisabled: true });
  return sess;
}

async function dispatchKey(sess, key, code, keyCode, modifiers = 0) {
  await sess.call('Input.dispatchKeyEvent', {
    type: 'keyDown',
    key,
    code,
    modifiers,
    windowsVirtualKeyCode: keyCode,
  });
  if (key === 'Enter' || key === ' ') {
    const ch = key === 'Enter' ? '\r' : ' ';
    await sess.call('Input.dispatchKeyEvent', {
      type: 'char',
      key,
      code,
      text: ch,
      unmodifiedText: ch,
      modifiers,
      windowsVirtualKeyCode: keyCode,
    });
  }
  await sess.call('Input.dispatchKeyEvent', {
    type: 'keyUp',
    key,
    code,
    modifiers,
    windowsVirtualKeyCode: keyCode,
  });
}

async function capture(sess, name, width, height = 900) {
  await sess.call('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  await sleep(150);
  const overflow = await sess.evaluate('document.documentElement.scrollWidth > document.documentElement.clientWidth');
  assert.equal(overflow, false, `Horizontal overflow detected at ${width}px (${name})`);
  const shot = await sess.call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
  fs.writeFileSync(path.join(shotDir, name), Buffer.from(shot.data, 'base64'));
}

async function checkOverflow(sess, width, label) {
  await sess.call('Emulation.setDeviceMetricsOverride', { width, height: 900, deviceScaleFactor: 1, mobile: width < 600 });
  await sleep(100);
  const overflow = await sess.evaluate('document.documentElement.scrollWidth > document.documentElement.clientWidth');
  assert.equal(overflow, false, `Horizontal overflow detected at ${width}px (${label})`);
}

async function scanContrast(sess, viewName) {
  const samples = await sess.evaluate(`(() => {
    const parse = (s) => {
      const n = (s.match(/[\\d.]+/g) || [0,0,0,1]).map(Number);
      return [n[0], n[1], n[2], n[3] ?? 1];
    };
    const blend = (a, b) => [0, 1, 2].map((i) => a[i] * a[3] + b[i] * (1 - a[3]));
    const lum = (c) => {
      const x = c.map((v) => {
        const u = v / 255;
        return u <= 0.04045 ? u / 12.92 : ((u + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * x[0] + 0.7152 * x[1] + 0.0722 * x[2];
    };
    return [...document.querySelectorAll('body *')]
      .filter((e) => {
        if (e.closest('[hidden]') || !e.getClientRects().length) return false;
        const st = getComputedStyle(e);
        if (st.visibility !== 'visible' || st.display === 'none' || Number(st.opacity) === 0) return false;
        if (e.classList.contains('skip-link')) return false;
        return [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
      })
      .map((e) => {
        const s = getComputedStyle(e);
        let bg = [255, 255, 255];
        const layers = [];
        for (let a = e; a; a = a.parentElement) layers.push(parse(getComputedStyle(a).backgroundColor));
        for (let i = layers.length - 1; i >= 0; i--) bg = blend(layers[i], bg);
        const fg = blend(parse(s.color), bg);
        const l = [lum(fg), lum(bg)].sort((a, b) => b - a);
        const ratio = Number(((l[0] + 0.05) / (l[1] + 0.05)).toFixed(2));
        const size = parseFloat(s.fontSize);
        const weight = parseFloat(s.fontWeight) || 400;
        const isLarge = size >= 24 || (weight >= 700 && size >= 18.67);
        return { view: '${viewName}', tag: e.tagName, cls: e.className, text: e.textContent.trim().slice(0, 60), ratio, size, weight, isLarge };
      });
  })()`);
  // WCAG 2.x AA large-text threshold: >= 24 CSS px normal or >= 18.67 CSS px bold.
  const failures = samples.filter((s) => s.ratio < (s.isLarge ? 3.0 : 4.5));
  assert.deepEqual(failures, [], `Contrast failures on ${viewName}: ${JSON.stringify(failures)}`);
  return samples;
}

async function scanViewAcrossWidths(sess, stateName, allContrast) {
  await sess.call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await sleep(100);
  allContrast.push(...await scanContrast(sess, `${stateName}_1440`));
  await checkOverflow(sess, 1440, stateName);
  await sess.call('Emulation.setDeviceMetricsOverride', { width: 390, height: 900, deviceScaleFactor: 1, mobile: true });
  await sleep(100);
  allContrast.push(...await scanContrast(sess, `${stateName}_390`));
  await checkOverflow(sess, 390, stateName);
  await sess.call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
}

async function auditTapTargets390(sess, label) {
  await sess.call('Emulation.setDeviceMetricsOverride', { width: 390, height: 900, deviceScaleFactor: 1, mobile: true });
  await sleep(100);
  const report = await sess.evaluate(`(() => {
    const selectors = ['#review-conflict button', '#save-review-btn', '.judgment-btn', '.evidence-tabs button', '[data-back]'];
    const rects = [];
    const under = [];
    for (const sel of selectors) {
      for (const el of document.querySelectorAll(sel)) {
        if (el.closest('[hidden]') || !el.getClientRects().length) continue;
        const r = el.getBoundingClientRect();
        const item = { sel, text: el.textContent.trim().slice(0, 30), width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
        rects.push(item);
        if (r.width < 43.5 || r.height < 43.5) under.push(item);
      }
    }
    const overlaps = [];
    const conflictBtns = rects.filter((x) => x.sel === '#review-conflict button');
    for (let i = 0; i < conflictBtns.length; i++) {
      for (let j = i + 1; j < conflictBtns.length; j++) {
        const a = conflictBtns[i];
        const b = conflictBtns[j];
        const overlapX = a.left < b.right && a.right > b.left;
        const overlapY = a.top < b.bottom && a.bottom > b.top;
        if (overlapX && overlapY) overlaps.push([a.text, b.text]);
      }
    }
    return { count: rects.length, under, overlaps };
  })()`);
  await sess.call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  assert.deepEqual(report.under, [], `Tap target <44px at 390px (${label}): ${JSON.stringify(report.under)}`);
  assert.deepEqual(report.overlaps, [], `Overlapping conflict buttons at 390px (${label}): ${JSON.stringify(report.overlaps)}`);
  return report.count;
}

async function uploadReport(sess, road, observedDate) {
  await sess.evaluate(`(() => {
    document.querySelector('#location').value = ${JSON.stringify(road)};
    document.querySelector('#date').value = ${JSON.stringify(observedDate)};
    document.querySelector('#consent').checked = true;
  })()`);
  const doc = await sess.call('DOM.getDocument', { depth: -1 });
  const inputNode = await sess.call('DOM.querySelector', { nodeId: doc.root.nodeId, selector: '#video' });
  await sess.call('DOM.setFileInputFiles', { nodeId: inputNode.nodeId, files: [clipPath] });
  await sess.evaluate(`document.querySelector('#report-form').requestSubmit()`);
  await sess.waitFor(`(() => {
    const box = document.querySelector('#upload-status');
    return box && !box.hidden && box.textContent.includes('ID referensi:');
  })()`, 15000, `upload receipt for ${road}`);
}

async function loginAdmin(sess, password) {
  await sess.call('Page.navigate', { url: `${appUrl}/admin` });
  await sess.waitFor(`document.readyState === 'complete' && !!document.querySelector('#admin-login-form')`, 15000, 'login form');
  await sess.evaluate(`document.querySelector('#admin-password').value = ${JSON.stringify(password)}; document.querySelector('#admin-login-form').requestSubmit()`);
  await sess.waitFor(`!!document.querySelector('#admin-workspace')`, 15000, 'admin workspace load');
}

async function waitForPausedFetch(sess, predicate, timeoutMs = 10000, label = 'paused fetch') {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const idx = sess.pausedRequests.findIndex(predicate);
    if (idx !== -1) {
      return sess.pausedRequests.splice(idx, 1)[0];
    }
    await sleep(40);
  }
  throw Error(`[${sess.name}] Timed out waiting for ${label}`);
}

const allContrast = [];
const clickThrough = [];
const activeSessions = [];

try {
  const sessA = await createIsolatedSession('SessionA');
  const sessB = await createIsolatedSession('SessionB');
  activeSessions.push(sessA, sessB);

  // 1. Public page: reduced-motion, validation error, keyboard Tab, contrast, responsive 320/390/1440, uploads
  await sessA.call('Page.navigate', { url: `${appUrl}/` });
  await sessA.waitFor(`document.readyState === 'complete' && !!document.querySelector('#report-form')`);

  await sessA.call('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
  const reducedDur = await sessA.evaluate(`getComputedStyle(document.querySelector('#submit-report-btn')).transitionDuration`);
  assert.ok(['0s', '0.01ms', '1e-05s'].includes(reducedDur), `prefers-reduced-motion must clamp transitions, got ${reducedDur}`);
  await sessA.call('Emulation.setEmulatedMedia', { features: [] });

  await sessA.evaluate(`document.querySelector('#report-form').requestSubmit()`);
  await sessA.waitFor(`!document.querySelector('#upload-error').hidden`);
  await scanViewAcrossWidths(sessA, 'public_error', allContrast);
  clickThrough.push('public empty submit -> #upload-error shown');

  await sessA.call('Page.reload', { ignoreCache: true });
  await sessA.waitFor(`document.readyState === 'complete' && !!document.querySelector('#report-form')`);
  const tabSeq = [];
  for (let i = 0; i < 14; i++) {
    await dispatchKey(sessA, 'Tab', 'Tab', 9);
    tabSeq.push(await sessA.evaluate(`({id: document.activeElement.id, tag: document.activeElement.tagName, outline: getComputedStyle(document.activeElement).outlineStyle})`));
  }
  assert.deepEqual(
    [...new Set(tabSeq.map((x) => x.id).filter(Boolean))].slice(0, 5),
    ['location', 'date', 'video', 'consent', 'submit-report-btn'],
    `Unexpected form tab order: ${JSON.stringify(tabSeq)}`,
  );
  assert.ok(tabSeq.filter((x) => x.tag !== 'BODY').every((x) => x.outline !== 'none'), 'Visible focus outline required');

  await capture(sessA, '1440-public.png', 1440);
  await scanViewAcrossWidths(sessA, 'public', allContrast);
  await capture(sessA, '390-public.png', 390);
  await capture(sessA, '320-public.png', 320);
  await sessA.call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

  await sessA.evaluate(`(() => {
    document.querySelector('#location').value = 'Jalan 😀';
    document.querySelector('#date').value = '2026-11-30';
    document.querySelector('#consent').checked = true;
  })()`);
  const docPre = await sessA.call('DOM.getDocument', { depth: -1 });
  const inputPre = await sessA.call('DOM.querySelector', { nodeId: docPre.root.nodeId, selector: '#video' });
  await sessA.call('DOM.setFileInputFiles', { nodeId: inputPre.nodeId, files: [clipPath] });
  await sessA.evaluate(`document.querySelector('#report-form').requestSubmit()`);
  await sessA.waitFor(`(() => {
    const box = document.querySelector('#upload-error');
    return box && !box.hidden && box.textContent.includes('ASCII/Latin-1');
  })()`, 5000, 'non-Latin-1 road validation error');

  await uploadReport(sessA, 'Jalan Campuran', '2026-11-30');
  await uploadReport(sessA, 'Jalan Kosong', '2026-11-30');
  await uploadReport(sessA, 'Jalan Gagal', '2026-11-30');
  await uploadReport(sessA, 'Jalan Ditolak', '2026-11-30');
  clickThrough.push('public upload x4 -> 4 reports persisted');

  // 2. Login gate (anonymous safety, error contrast, login in both isolated contexts)
  await sessA.call('Page.navigate', { url: `${appUrl}/admin` });
  await sessA.waitFor(`document.readyState === 'complete' && !!document.querySelector('#admin-login-form')`, 15000, 'SessionA login form');
  const anonText = await sessA.evaluate(`document.body.innerText`);
  assert.equal(anonText.includes('Jalan Campuran'), false, 'Anonymous /admin leaked report data');
  await capture(sessA, '1440-login.png', 1440);
  await capture(sessA, '390-login.png', 390);
  await scanViewAcrossWidths(sessA, 'login', allContrast);

  await sessA.evaluate(`document.querySelector('#admin-password').value = 'wrong-pass'; document.querySelector('#admin-login-form').requestSubmit()`);
  await sessA.waitFor(`!document.querySelector('#login-error').hidden`);
  await scanViewAcrossWidths(sessA, 'login_error', allContrast);
  clickThrough.push('wrong admin password -> #login-error shown');

  await sessA.evaluate(`document.querySelector('#admin-password').value = ${JSON.stringify(adminPassword)}; document.querySelector('#admin-login-form').requestSubmit()`);
  await sessA.waitFor(`!!document.querySelector('#admin-workspace')`, 15000, 'SessionA workspace');
  await sessA.waitFor(`document.querySelectorAll('.report').length === 4`, 15000, '4 reports in SessionA');
  await scanViewAcrossWidths(sessA, 'admin_empty', allContrast);

  // Verify ARIA contract on #detail (no aria-live on whole panel, detail-heading exists).
  const detailAria = await sessA.evaluate(`({
    hasAriaLive: document.querySelector('#detail').hasAttribute('aria-live'),
    headingId: document.querySelector('#detail-heading')?.id || null,
  })`);
  assert.equal(detailAria.hasAriaLive, false, '#detail must not carry aria-live');
  assert.equal(detailAria.headingId, 'detail-heading', '#detail-heading must exist in empty state');

  await loginAdmin(sessB, adminPassword);
  await sessB.waitFor(`document.querySelectorAll('.report').length === 4`, 15000, '4 reports in SessionB');
  // Alur v2 membuka tahap "Pilih laporan" secara bawaan; skenario ini bekerja di tampilan Semua laporan.
  assert.equal(await sessA.evaluate(`document.querySelector('[data-status-filter=pending]').getAttribute('aria-pressed')`), 'true', 'default stage is Pilih laporan');
  for (const s of [sessA, sessB]) {
    await s.evaluate(`document.querySelector('[data-status-filter=all]').click()`);
    await s.waitFor(`document.querySelector('[data-status-filter=all]').getAttribute('aria-pressed') === 'true' && document.querySelectorAll('.report').length === 4`, 5000, 'all filter');
  }

  // 3. Select 3 reports and start batch manually (auto_close_all_succeeded=False keeps the batch active for 1s polling)
  for (const road of ['Jalan Campuran', 'Jalan Kosong', 'Jalan Gagal']) {
    await sessA.evaluate(`(() => {
      const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes(${JSON.stringify(road)}));
      const cb = card.querySelector('input[type="checkbox"]');
      if (!cb.checked) cb.click();
    })()`);
    await sessA.waitFor(`(() => {
      const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes(${JSON.stringify(road)}));
      return card && card.textContent.includes('Antre batch');
    })()`, 10000, `select ${road}`);
  }
  await sessA.waitFor(`!document.querySelector('#start-batch-btn').disabled`);
  await sessA.evaluate(`document.querySelector('#start-batch-btn').click()`);
  await sessA.waitFor(`!!document.querySelector('dialog[open] button[type=submit]')`, 5000, 'batch confirmation dialog');
  await sessA.evaluate(`document.querySelector('dialog[open] button[type=submit]').click()`);
  await sessA.waitFor(`(() => {
    const txt = document.querySelector('#progress-content').textContent;
    return txt.includes('Selesai 2') && txt.includes('Gagal 1') && txt.includes('Antre 0') && txt.includes('Diproses 0');
  })()`, 30000, 'batch 2 succeeded + 1 failed');
  clickThrough.push('batch start -> 2 succeeded, 1 failed, active polling running');

  // 4. Failed report state + retry
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Gagal'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail').textContent.includes('Tinjauan tersedia setelah AI selesai')`, 10000, 'failed locks review form');
  await scanViewAcrossWidths(sessA, 'admin_failed', allContrast);

  await sessA.evaluate(`(() => {
    const rows = [...document.querySelectorAll('.batch-item-row')];
    const failedRow = rows.find((r) => r.textContent.includes('Gagal'));
    failedRow.querySelector('button').click();
  })()`);
  await sessA.waitFor(`(() => {
    const txt = document.querySelector('#progress-content').textContent;
    return txt.includes('Selesai 3') && txt.includes('Gagal 0');
  })()`, 25000, 'retry completion');
  clickThrough.push('retry failed video -> Selesai 3');

  // 5. Real keyboard navigation, <video> focus ring + playback continuity, zero PPM re-fetch, inbox focus retention
  const campuranId = await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Campuran'));
    const btn = card.querySelector('[data-detail-report-id]');
    btn.click();
    return btn.dataset.detailReportId;
  })()`);
  const kosongId = await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Kosong'));
    return card.querySelector('[data-detail-report-id]').dataset.detailReportId;
  })()`);

  await sessA.waitFor(`(() => {
    const tabs = document.querySelectorAll('.evidence-tabs button');
    return tabs.length >= 2 && document.querySelectorAll('.detection-row').length === 4 && !!document.querySelector('#review-note') && !!document.querySelector('#detail video');
  })()`, 15000, 'Jalan Campuran detail ready');

  // Verify #detail-heading exists in active detail view and no em dash exists in body text.
  const activeHeading = await sessA.evaluate(`document.querySelector('#detail-heading')?.textContent || ''`);
  assert.ok(activeHeading.includes('Jalan Campuran'), `Expected #detail-heading to match Jalan Campuran, got ${activeHeading}`);
  const bodyHasEmDash = await sessA.evaluate(`document.body.innerText.includes('\\u2014')`);
  assert.equal(bodyHasEmDash, false, 'UI body text must not contain em dash');

  // Hold a real scheduled poll while another session changes a report and the user changes filter.
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/admin/reports', requestStage: 'Request' }] });
  const listPoll = await waitForPausedFetch(sessA, (p) => p.request.url.endsWith('/admin/reports'), 10000, 'scheduled report-list poll');
  await sessB.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    card.querySelector('input[type="checkbox"]').click();
  })()`);
  await sessB.waitFor(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    return card && card.textContent.includes('Antre batch');
  })()`, 10000, 'other session selection committed');
  await sessA.evaluate(`(() => {
    document.querySelector('[data-status-filter=pending]').click();
  })()`);
  assert.equal(await sessA.evaluate(`document.querySelector('[data-status-filter=pending]').getAttribute('aria-pressed')`), 'true');
  assert.equal(await sessA.evaluate(`[...document.querySelectorAll('.report')].some((c) => c.textContent.includes('Jalan Ditolak') && c.textContent.includes('Antre batch'))`), false, 'Held poll has not yet applied the other session change');
  await sessA.call('Fetch.continueRequest', { requestId: listPoll.requestId });
  await sessA.call('Fetch.disable');
  await sessA.waitFor(`(() => {
    const cards = [...document.querySelectorAll('.report')];
    return document.querySelector('[data-status-filter=pending]').getAttribute('aria-pressed') === 'true' && cards.some((c) => c.textContent.includes('Jalan Ditolak') && c.textContent.includes('Antre batch'));
  })()`, 10000, 'changed poll applies with stage filter intact');
  assert.equal(await sessA.evaluate(`[...document.querySelectorAll('.report')].every((c) => !c.textContent.includes('Perlu ditinjau'))`), true, 'Stage Pilih laporan only lists unprocessed reports after poll');
  await sessB.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    card.querySelector('input[type="checkbox"]').click();
  })()`);
  await sessA.waitFor(`[...document.querySelectorAll('.report')].some((c) => c.textContent.includes('Jalan Ditolak') && c.textContent.includes('Baru masuk'))`, 10000, 'stage list reflects reverted selection after poll');
  await sessA.evaluate(`(() => {
    document.querySelector('[data-status-filter=all]').click();
  })()`);
  await sessA.waitFor(`document.querySelectorAll('.report').length === 4`, 5000, 'all reports restored after filter interleaving');
  clickThrough.push('held list poll + concurrent selection + filter change -> filtered list stays current');

  // Test #inbox focus retention during a changing 1s poll (Session B toggles Jalan Ditolak selection).
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    card.querySelector('input[type="checkbox"]').focus();
  })()`);
  const inboxFocusBefore = await sessA.evaluate(`document.activeElement?.dataset?.focusKey`);
  assert.ok(inboxFocusBefore && inboxFocusBefore.startsWith('select:'), 'Inbox checkbox focused');
  await sessB.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    card.querySelector('input[type="checkbox"]').click();
  })()`);
  await sessA.waitFor(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    return card && card.textContent.includes('Antre batch');
  })()`, 5000, 'SessionA poll received SessionB selection change');
  const inboxFocusAfter = await sessA.evaluate(`document.activeElement?.dataset?.focusKey`);
  assert.equal(inboxFocusAfter, inboxFocusBefore, 'Changing poll must preserve #inbox focus');
  // Revert SessionB selection so Jalan Ditolak returns to pending for reject test later.
  await sessB.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    card.querySelector('input[type="checkbox"]').click();
  })()`);
  await sessA.waitFor(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    return card && card.textContent.includes('Baru masuk');
  })()`, 5000, 'Jalan Ditolak reverted to pending');
  clickThrough.push('inbox focus preserved across changing poll');

  // Reach the video via keyboard Tab from its preceding focusable control.
  await sessA.evaluate(`document.querySelector('#detail video').focus()`);
  await dispatchKey(sessA, 'Tab', 'Tab', 9, 8);
  await dispatchKey(sessA, 'Tab', 'Tab', 9);
  const videoFocusInfo = await sessA.evaluate(`(() => {
    const v = document.querySelector('#detail video');
    const active = document.activeElement;
    const st = getComputedStyle(v);
    return {
      isVideoActive: active === v,
      active: active?.outerHTML?.slice(0, 500),
      outlineStyle: st.outlineStyle,
      outlineWidth: st.outlineWidth,
    };
  })()`);
  assert.equal(videoFocusInfo.isVideoActive, true, `Tab from [data-back] must focus <video>; got ${videoFocusInfo.active}`);
  assert.notEqual(videoFocusInfo.outlineStyle, 'none', '<video> must show :focus-visible outline');
  assert.equal(videoFocusInfo.outlineWidth, '3px', '<video> focus outline must be 3px');
  await capture(sessA, '1440-admin-video-focus.png', 1440);

  await sessA.evaluate(`(async () => {
    const v = document.querySelector('#detail video');
    v.muted = true;
    await v.play();
    window.__vidRef = v;
  })()`);
  await sessA.waitFor(`(() => { const v = document.querySelector('#detail video'); return v && !v.paused && v.currentTime > 0.1; })()`, 5000, 'video playing');

  // Frame switch via real keyboard Enter: focus stays on tab, video node + playback preserved.
  // Frame tanpa kotak disembunyikan secara default; tampilkan semua dulu agar frame indeks 1 bisa difokus.
  await sessA.evaluate(`(() => { const t = document.querySelector('.frames-toggle'); if (t && t.textContent.includes('Tampilkan')) t.click(); })()`);
  await sessA.evaluate(`document.querySelectorAll('.evidence-tabs button')[1].focus()`);
  const tBeforeFrame = await sessA.evaluate(`document.querySelector('#detail video').currentTime`);
  await dispatchKey(sessA, 'Enter', 'Enter', 13);
  await sessA.waitFor(`document.querySelectorAll('.evidence-tabs button')[1].getAttribute('aria-pressed') === 'true'`, 5000, 'keyboard Enter frame switch');
  const afterFrameState = await sessA.evaluate(`(() => {
    const v = document.querySelector('#detail video');
    return {
      sameNode: v === window.__vidRef,
      paused: v.paused,
      time: v.currentTime,
      activeKey: document.activeElement?.dataset?.focusKey,
    };
  })()`);
  assert.equal(afterFrameState.sameNode, true, 'Frame switch must not replace <video>');
  assert.equal(afterFrameState.paused, false, 'Frame switch must not pause <video>');
  assert.ok(afterFrameState.time >= tBeforeFrame, 'Frame switch must not reset video.currentTime');
  assert.ok(afterFrameState.activeKey?.startsWith('frame:'), 'Frame switch must preserve focus on frame button');

  // Return to frame 0 so detection overlays for frame 0 can be verified too.
  await sessA.evaluate(`document.querySelectorAll('.evidence-tabs button')[0].focus()`);
  await dispatchKey(sessA, 'Enter', 'Enter', 13);
  await sessA.waitFor(`document.querySelectorAll('.evidence-tabs button')[0].getAttribute('aria-pressed') === 'true'`, 5000, 'frame 0 active');

  // Judgment toggle via real keyboard Space: zero PPM re-fetch, focus preserved, video preserved.
  const reqCountBeforeJudgment = sessA.requestedUrls.length;
  await sessA.evaluate(`document.querySelectorAll('.detection-row')[0].querySelectorAll('.judgment-btn')[0].focus()`);
  const focusBeforeJudg = await sessA.evaluate(`document.activeElement?.dataset?.focusKey`);
  await dispatchKey(sessA, ' ', 'Space', 32);
  await sessA.waitFor(`document.querySelectorAll('.detection-row')[0].querySelectorAll('.judgment-btn')[0].getAttribute('aria-pressed') === 'true'`, 5000, 'keyboard Space judgment toggle');
  const evidenceFetchesDuringJudgment = sessA.requestedUrls.slice(reqCountBeforeJudgment).filter((u) => u.includes('/evidence/'));
  assert.deepEqual(evidenceFetchesDuringJudgment, [], 'Judgment toggle must not re-fetch PPM evidence');
  const afterJudgState = await sessA.evaluate(`(() => {
    const v = document.querySelector('#detail video');
    return {
      sameNode: v === window.__vidRef,
      paused: v.paused,
      activeKey: document.activeElement?.dataset?.focusKey,
    };
  })()`);
  assert.equal(afterJudgState.sameNode, true, 'Judgment toggle must not replace <video>');
  assert.equal(afterJudgState.paused, false, 'Judgment toggle must not pause <video>');
  assert.equal(afterJudgState.activeKey, focusBeforeJudg, 'Judgment toggle must preserve focus');
  // Toggle judgment back off via Space so clean baseline remains.
  await dispatchKey(sessA, ' ', 'Space', 32);
  await sessA.waitFor(`document.querySelectorAll('.detection-row')[0].querySelectorAll('.judgment-btn')[0].getAttribute('aria-pressed') === 'false'`, 5000, 'judgment untoggled');

  // Attempt history button via keyboard Enter: focus & <video> continuity preserved.
  await sessA.evaluate(`document.querySelector('.history-item button').focus()`);
  const attFocusBefore = await sessA.evaluate(`document.activeElement?.dataset?.focusKey`);
  await dispatchKey(sessA, 'Enter', 'Enter', 13);
  const afterAttState = await sessA.evaluate(`(() => {
    const v = document.querySelector('#detail video');
    return {
      sameNode: v === window.__vidRef,
      paused: v.paused,
      activeKey: document.activeElement?.dataset?.focusKey,
    };
  })()`);
  assert.equal(afterAttState.sameNode, true, 'Attempt switch must not replace <video>');
  assert.equal(afterAttState.paused, false, 'Attempt switch must not pause <video>');
  assert.equal(afterAttState.activeKey, attFocusBefore, 'Attempt switch must keep focus on attempt button');
  clickThrough.push('keyboard Tab/Enter/Space: video focus and frame/judgment continuity verified; attempt Enter retained focus and video');

  // 6a. Changing poll while SessionA is typing -> non-rebasing #review-conflict + preserved draft and textarea caret.
  await sessA.evaluate(`document.querySelector('#tab-results').click()`);
  await sessA.evaluate(`(() => {
    const sel = document.querySelector('input[name="disposition"][value="needs_further_inspection"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.focus();
    note.value = 'Catatan admin A sedang mengetik';
    note.setSelectionRange(15, 15);
    note.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);

  console.error('Focus A before B:', JSON.stringify(await sessA.evaluate(`({id: document.activeElement?.id, focused: document.hasFocus()})`)));
  // Session B submits a review on Jalan Campuran -> server revision changes.
  await sessB.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Campuran'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessB.waitFor(`!!document.querySelector('#review-form')`, 10000, 'SessionB review form');
  await sessB.evaluate(`(() => {
    const sel = document.querySelector('input[name="disposition"][value="confirmed"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Revisi dari Session B';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#review-form').requestSubmit();
  })()`);
  await sessB.waitFor(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (1)')`, 10000, 'SessionB review committed');

  // Wait for Session A's active 1s poll to observe Session B's revision.
  await sessA.waitFor(`!document.querySelector('#review-conflict').hidden`, 8000, 'SessionA poll surfaces #review-conflict');
  const conflictTypingState = await sessA.evaluate(`(() => {
    const v = document.querySelector('#detail video');
    const note = document.querySelector('#review-note');
    const c = document.querySelector('#review-conflict');
    return {
      noteValue: note.value,
      dispValue: document.querySelector('input[name="disposition"]:checked').value,
      saveDisabled: document.querySelector('#save-review-btn').disabled,
      activeId: document.activeElement?.id,
      selStart: note.selectionStart,
      conflictRole: c.getAttribute('role'),
      sameVideo: v === window.__vidRef,
      videoPaused: v.paused,
    };
  })()`);
  assert.equal(conflictTypingState.noteValue, 'Catatan admin A sedang mengetik', 'Poll conflict must not overwrite draft note');
  assert.equal(conflictTypingState.dispValue, 'needs_further_inspection', 'Poll conflict must not overwrite draft disposition');
  assert.equal(conflictTypingState.saveDisabled, true, 'Save must be disabled during conflict');
  assert.equal(conflictTypingState.activeId, 'review-note', 'Poll conflict must not steal focus from textarea');
  assert.equal(conflictTypingState.selStart, 15, 'Poll conflict must preserve textarea caret');
  assert.equal(conflictTypingState.conflictRole, 'alert');
  assert.equal(conflictTypingState.sameVideo, true, 'Poll conflict must keep <video> mounted');
  assert.equal(conflictTypingState.videoPaused, false, 'Poll conflict must not pause <video>');

  await capture(sessA, '1440-admin-conflict.png', 1440);
  await capture(sessA, '390-admin-conflict.png', 390);
  await scanViewAcrossWidths(sessA, 'admin_conflict', allContrast);
  const conflictTapCount = await auditTapTargets390(sessA, 'admin_conflict');
  assert.ok(conflictTapCount >= 3, 'Tap target audit should inspect conflict, form, and back buttons');
  await sessA.evaluate(`document.querySelector('#tab-results').click()`);
  const resultsTapCount = await auditTapTargets390(sessA, 'admin_results');
  assert.ok(resultsTapCount >= 3, 'Tap target audit should inspect judgment, frame, and back buttons');
  await sessA.evaluate(`document.querySelector('#tab-results').click()`);
  clickThrough.push('changing poll -> #review-conflict alert without rebasing draft or interrupting typing');

  // Explicit rebase via keyboard Enter -> keeps draft, updates baseReviewId, enables save, focuses #save-review-btn.
  await sessA.evaluate(`document.querySelector('[data-conflict-action="rebase"]').focus()`);
  await dispatchKey(sessA, 'Enter', 'Enter', 13);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && !document.querySelector('#save-review-btn').disabled`, 5000, 'rebase clears conflict');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Catatan admin A sedang mengetik');
  assert.equal(await sessA.evaluate(`document.activeElement?.id`), 'save-review-btn');
  clickThrough.push('conflict rebase -> draft kept, save enabled, focus on #save-review-btn');

  // Explicit reload test: Session B posts revision 2 while Session A edits draft -> reload discards draft & loads server.
  await sessA.evaluate(`(() => {
    const note = document.querySelector('#review-note');
    note.value = 'Draf yang akan dibuang';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await sessB.evaluate(`(() => {
    const sel = document.querySelector('input[name="disposition"][value="needs_further_inspection"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Revisi 2 Session B';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#review-form').requestSubmit();
  })()`);
  await sessB.waitFor(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (2)')`, 10000, 'SessionB revision 2');
  await sessA.waitFor(`!document.querySelector('#review-conflict').hidden`, 8000, 'SessionA sees revision 2 conflict');
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').focus()`);
  await dispatchKey(sessA, 'Enter', 'Enter', 13);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && document.querySelector('#review-note').value === 'Revisi 2 Session B'`, 8000, 'reload loads latest server review');
  clickThrough.push('conflict reload -> discards draft and loads Revisi 2 Session B');

  // 6b. 422 policy test: no_confirmed_finding + confirmed box judgment
  await sessA.evaluate(`(() => {
    document.querySelectorAll('.detection-row')[0].querySelectorAll('.judgment-btn')[0].click();
    const sel = document.querySelector('input[name="disposition"][value="no_confirmed_finding"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Uji validasi 422';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#review-form').requestSubmit();
  })()`);
  await sessA.waitFor(`!document.querySelector('#review-feedback').hidden`, 8000, '422 feedback shown');
  const err422 = await sessA.evaluate(`({
    text: document.querySelector('#review-feedback').textContent,
    role: document.querySelector('#review-feedback').getAttribute('role'),
    note: document.querySelector('#review-note').value,
    disp: document.querySelector('input[name="disposition"]:checked').value,
  })`);
  assert.equal(err422.role, 'alert');
  assert.equal(err422.text.includes('[object Object]'), false, '422 message must not stringify object');
  assert.ok(err422.text.includes('Tidak ada dugaan terkonfirmasi'), `Expected localized 422 guidance, got: ${err422.text}`);
  assert.equal(err422.note, 'Uji validasi 422');
  assert.equal(err422.disp, 'no_confirmed_finding');
  await capture(sessA, '1440-admin-feedback-422.png', 1440);
  await scanViewAcrossWidths(sessA, 'admin_error', allContrast);
  // Reset box #1 back off after 422 check.
  await sessA.evaluate(`document.querySelectorAll('.detection-row')[0].querySelectorAll('.judgment-btn')[0].click()`);
  clickThrough.push('422 validation -> clear Indonesian error & draft preserved');

  // 6c. 409 race via CDP Fetch pause: Session A starts POST, Session B commits first, Session A resumes -> 409.
  await sessA.evaluate(`(() => {
    const sel = document.querySelector('input[name="disposition"][value="confirmed"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Draf A akan 409';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }, { urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => { window.__saveDone = false; submitReviewForReport('${campuranId}', document.querySelector('#save-review-btn')).finally(() => { window.__saveDone = true; }); })()`);
  const paused409 = await waitForPausedFetch(sessA, (r) => r.request.method === 'POST' && r.request.url.includes('/reviews'), 10000, 'paused POST for 409');
  assert.equal(await sessA.evaluate(`document.querySelector('#save-review-btn').disabled`), true, 'Save button disabled while POST in flight');

  const staleResults = await sessB.evaluate(`fetch('/admin/reports/${campuranId}/results').then(r => r.text())`);
  // Session B commits revision 3 while Session A's POST is paused.
  await sessB.evaluate(`(() => {
    const sel = document.querySelector('input[name="disposition"][value="confirmed"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Revisi 3 Session B menang duluan';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#review-form').requestSubmit();
  })()`);
  await sessB.waitFor(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (3)')`, 10000, 'SessionB revision 3');

  // Observe completion of the actual save handler rather than fetch headers.
  await sessA.call('Fetch.continueRequest', { requestId: paused409.requestId });
  const pausedRecovery = await waitForPausedFetch(sessA, (r) => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'paused 409 recovery GET');
  // A failed poll must not invalidate the pending recovery.
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => { window.__pollDone = false; loadDetail('${campuranId}', false, true).finally(() => { window.__pollDone = true; }); })()`);
  const failedPoll = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'failed poll');
  await sessA.call('Fetch.fulfillRequest', { requestId: failedPoll.requestId, responseCode: 400, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from('{"detail":"poll failed"}').toString('base64') });
  await sessA.waitFor(`window.__pollDone`, 8000, 'failed poll completed');
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Kosong'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Kosong')`, 8000, 'away during recovery');
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Campuran'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  // The automatic poll can race the navigation and issue another matching GET.
  // Drain those until the current response renders, keeping the held stale recovery request.
  const returnDeadline = Date.now() + 10000;
  while (!(await sessA.evaluate(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (3)')`))) {
    if (Date.now() >= returnDeadline) throw Error('Timed out waiting for newer return navigation');
    const index = sessA.pausedRequests.findIndex(r => r.request.method === 'GET' && r.request.url.includes(campuranId));
    if (index < 0) { await sleep(40); continue; }
    const [request] = sessA.pausedRequests.splice(index, 1);
    await sessA.call('Fetch.continueRequest', { requestId: request.requestId });
  }
  await sessA.evaluate(`(() => { window.__historyRegressed = false; const root = document.querySelector('#detail'); window.__historyObserver = new MutationObserver(() => { if (root.textContent.includes('Riwayat tinjauan (2)')) window.__historyRegressed = true; }); window.__historyObserver.observe(root, {childList:true, subtree:true, characterData:true}); window.__trackRecovery = true; })()`);
  await sessA.evaluate(`(() => {
    document.querySelector('#detail .tab-btn[data-tab="results"]').click();
    const note = document.querySelector('#review-note');
    note.focus();
    note.setSelectionRange(4, 4);
  })()`);
  const noteCaret = `(() => {
    const note = document.querySelector('#review-note');
    return [document.activeElement === note, note.selectionStart, note.selectionEnd];
  })()`;
  assert.deepEqual(await sessA.evaluate(noteCaret), [true, 4, 4], 'note focused before delayed recovery');
  await sessA.call('Fetch.fulfillRequest', { requestId: pausedRecovery.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(staleResults).toString('base64') });
  await sessA.waitFor(`window.__saveDone`, 8000, '409 save handler completed');
  assert.deepEqual(await sessA.evaluate(noteCaret), [true, 4, 4], 'delayed 409 must preserve note focus and caret');
  await sessA.call('Fetch.disable');
  await sessA.waitFor(`!document.querySelector('#review-conflict').hidden`, 10000, '409 triggers #review-conflict');
  assert.equal(await sessA.evaluate(`window.__historyRegressed`), false, 'stale recovery must never render older detail');
  assert.ok(await sessA.evaluate(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (3)')`), 'stale recovery must not replace newer detail');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf A akan 409', '409 must preserve draft note');
  // Resolve by reloading latest revision 3.
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').click()`);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && document.querySelector('#review-note').value === 'Revisi 3 Session B menang duluan'`, 8000, 'reload after 409');
  clickThrough.push('delayed POST 409 race -> #review-conflict preserves draft, focus, and caret');

  // A poll with revision 2 must not override a recovery containing revision 3.
  await sessA.evaluate(`(() => { if (state.pollTimer) clearTimeout(state.pollTimer); state.pollTimer = null; const n = document.querySelector('#review-note'); n.value = 'Draf recovery terbaru'; n.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  const newerRecoverySnapshot = await sessA.evaluate(`JSON.stringify(state.detailData)`);
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }, { urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => { window.__newRecoveryDone = false; submitReviewForReport('${campuranId}', document.querySelector('#save-review-btn')).finally(() => { window.__newRecoveryDone = true; }); })()`);
  const newRecoveryPost = await waitForPausedFetch(sessA, r => r.request.method === 'POST', 10000, 'new recovery POST');
  await sessA.call('Fetch.fulfillRequest', { requestId: newRecoveryPost.requestId, responseCode: 409, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from('{"detail":"revision conflict"}').toString('base64') });
  const newRecoveryGet = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'new recovery GET');
  await sessA.evaluate(`(() => { window.__oldPollDone = false; loadDetail('${campuranId}', false, true).finally(() => { window.__oldPollDone = true; }); })()`);
  const stalePollBeforeRecovery = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'old poll');
  await sessA.call('Fetch.fulfillRequest', { requestId: stalePollBeforeRecovery.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(staleResults).toString('base64') });
  await sessA.waitFor(`window.__oldPollDone`, 8000, 'old poll completed');
  await sessA.call('Fetch.fulfillRequest', { requestId: newRecoveryGet.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(newerRecoverySnapshot).toString('base64') });
  await sessA.waitFor(`window.__newRecoveryDone`, 8000, 'new recovery completed');
  assert.equal(await sessA.evaluate(`state.detailData.review_history.length`), 3, 'newer recovery must replace older poll');
  assert.equal(await sessA.evaluate(`state.draftsByReport['${campuranId}'].conflict.serverReviewId`), JSON.parse(newerRecoverySnapshot).expected_review_id, 'conflict must use latest review');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf recovery terbaru');
  await sessA.call('Fetch.disable');
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').click()`);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && !document.querySelector('#save-review-btn').disabled`, 8000, 'reload after newer recovery');

  // A successful poll during recovery must not strand the recovery or let its older snapshot overwrite the poll.
  await sessA.evaluate(`(() => { if (state.pollTimer) clearTimeout(state.pollTimer); state.pollTimer = null; const n = document.querySelector('#review-note'); n.value = 'Draf recovery sukses'; n.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  const recoverySnapshot = JSON.parse(await sessA.evaluate(`JSON.stringify(state.detailData)`));
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }, { urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => { window.__successfulRecoveryDone = false; submitReviewForReport('${campuranId}', document.querySelector('#save-review-btn')).finally(() => { window.__successfulRecoveryDone = true; }); })()`);
  const successfulRecoveryPost = await waitForPausedFetch(sessA, r => r.request.method === 'POST', 10000, 'successful recovery POST');
  await sessA.call('Fetch.fulfillRequest', { requestId: successfulRecoveryPost.requestId, responseCode: 409, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from('{"detail":"revision conflict"}').toString('base64') });
  const olderRecovery = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'older recovery');
  await sessA.evaluate(`(() => { window.__successfulPollDone = false; loadDetail('${campuranId}', false, true).finally(() => { window.__successfulPollDone = true; }); })()`);
  const newerPoll = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'newer poll');
  const pollSnapshot = { ...recoverySnapshot, race_marker: 'newer-poll' };
  await sessA.call('Fetch.fulfillRequest', { requestId: newerPoll.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(JSON.stringify(pollSnapshot)).toString('base64') });
  await sessA.waitFor(`window.__successfulPollDone`, 8000, 'newer poll completed');
  await sessA.call('Fetch.fulfillRequest', { requestId: olderRecovery.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(JSON.stringify({ ...recoverySnapshot, race_marker: 'older-recovery' })).toString('base64') });
  await sessA.waitFor(`window.__successfulRecoveryDone || state.detailData.race_marker === 'older-recovery' || state.draftsByReport['${campuranId}'].conflict?.kind !== 'server_state_unknown'`, 8000, 'recovery response processed');
  assert.notEqual(await sessA.evaluate(`state.detailData.race_marker`), 'older-recovery', 'older recovery must not overwrite newer poll');
  assert.equal(await sessA.evaluate(`state.draftsByReport['${campuranId}'].conflict?.kind`), 'server_state_unknown', 'incomparable snapshots must remain locked');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf recovery sukses');
  await sessA.call('Fetch.disable');
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').click()`);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && !document.querySelector('#save-review-btn').disabled`, 8000, 'reload after successful recovery race');

  // A matching poll during recovery cannot make a 409 disappear.
  await sessA.evaluate(`(() => { if (state.pollTimer) clearTimeout(state.pollTimer); state.pollTimer = null; })()`);
  const beforeRecoveryRace = JSON.parse(await sessA.evaluate(`JSON.stringify(state.detailData)`));
  await sessA.evaluate(`(() => { const n = document.querySelector('#review-note'); n.value = 'Draf poll recovery'; n.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }, { urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => { window.__raceRecoveryDone = false; submitReviewForReport('${campuranId}', document.querySelector('#save-review-btn')).finally(() => { window.__raceRecoveryDone = true; }); })()`);
  const recoveryRacePost = await waitForPausedFetch(sessA, r => r.request.method === 'POST' && r.request.url.includes('/reviews'), 10000, 'poll recovery POST');
  await sessA.call('Fetch.fulfillRequest', { requestId: recoveryRacePost.requestId, responseCode: 409, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from('{"detail":"revision conflict"}').toString('base64') });
  const pendingRecoveryGet = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'poll recovery GET');
  await sessA.evaluate(`(() => { window.__duringRecoveryPollDone = false; loadDetail('${campuranId}', false, true).finally(() => { window.__duringRecoveryPollDone = true; }); })()`);
  const duringRecoveryPoll = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'poll during recovery');
  beforeRecoveryRace.race_marker = 'poll-during-recovery';
  await sessA.call('Fetch.fulfillRequest', { requestId: duringRecoveryPoll.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(JSON.stringify(beforeRecoveryRace)).toString('base64') });
  await sessA.waitFor(`window.__duringRecoveryPollDone`, 8000, 'poll during recovery completed');
  await sessA.call('Fetch.failRequest', { requestId: pendingRecoveryGet.requestId, errorReason: 'Failed' });
  await sessA.waitFor(`window.__raceRecoveryDone`, 8000, 'poll recovery handler completed');
  assert.equal(await sessA.evaluate(`document.querySelector('#save-review-btn').disabled`), true, 'poll during failed recovery must not unlock save');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf poll recovery');
  await sessA.call('Fetch.disable');
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').click()`);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && !document.querySelector('#save-review-btn').disabled`, 8000, 'reload after poll recovery race');

  // A 409 followed by a failed recovery must not permit an unverified rebase.
  await sessA.evaluate(`(() => { if (state.pollTimer) clearTimeout(state.pollTimer); state.pollTimer = null; })()`);
  await sessA.evaluate(`(() => { const n = document.querySelector('#review-note'); n.value = 'Draf recovery gagal'; n.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }, { urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => { window.__failedRecoverySaveDone = false; submitReviewForReport('${campuranId}', document.querySelector('#save-review-btn')).finally(() => { window.__failedRecoverySaveDone = true; }); })()`);
  const failedRecoveryPost = await waitForPausedFetch(sessA, r => r.request.method === 'POST' && r.request.url.includes('/reviews'), 10000, '409 for failed recovery');
  await sessA.call('Fetch.fulfillRequest', { requestId: failedRecoveryPost.requestId, responseCode: 409, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from('{"detail":"revision conflict"}').toString('base64') });
  const failedRecoveryGet = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'failed recovery GET');
  await sessA.call('Fetch.failRequest', { requestId: failedRecoveryGet.requestId, errorReason: 'Failed' });
  await sessA.waitFor(`window.__failedRecoverySaveDone`, 8000, 'failed recovery handler completed');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf recovery gagal', 'failed recovery must preserve draft');
  assert.equal(await sessA.evaluate(`document.querySelector('#save-review-btn').disabled`), true, 'failed recovery must disable save');
  assert.equal(await sessA.evaluate(`Boolean(document.querySelector('[data-conflict-action="rebase"]'))`), false, 'failed recovery must not offer unverified rebase');
  assert.ok(await sessA.evaluate(`document.querySelector('#review-conflict').textContent.includes('Status terbaru server tidak dapat dimuat')`), 'failed recovery must explain unknown server state');
  // A later poll matching the old revision is not a verified conflict recovery.
  const sameRevisionDetail = JSON.parse(await sessA.evaluate(`JSON.stringify(state.detailData)`));
  sameRevisionDetail.race_marker = 'same-revision-after-failure';
  await sessA.evaluate(`(() => { if (state.pollTimer) clearTimeout(state.pollTimer); state.pollTimer = null; window.__unknownPollDone = false; loadDetail('${campuranId}', false, true).finally(() => { window.__unknownPollDone = true; }); })()`);
  const unknownPoll = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'poll after failed recovery');
  await sessA.call('Fetch.fulfillRequest', { requestId: unknownPoll.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(JSON.stringify(sameRevisionDetail)).toString('base64') });
  await sessA.waitFor(`window.__unknownPollDone`, 8000, 'poll after failed recovery completed');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf recovery gagal', 'poll must preserve draft after failed recovery');
  assert.equal(await sessA.evaluate(`document.querySelector('#save-review-btn').disabled`), true, 'poll must not unlock unverified conflict');
  assert.equal(await sessA.evaluate(`Boolean(document.querySelector('[data-conflict-action="rebase"]'))`), false, 'poll must not offer unverified rebase');
  // A changed poll must not convert an unknown-server lock into a rebase offer.
  await sessA.evaluate(`(() => { window.__mismatchPollDone = false; loadDetail('${campuranId}', false, true).finally(() => { window.__mismatchPollDone = true; }); })()`);
  const mismatchPoll = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'mismatching poll after failed recovery');
  const mismatchedDetail = JSON.parse(JSON.stringify(sameRevisionDetail));
  mismatchedDetail.expected_review_id = 'different-server-revision';
  await sessA.call('Fetch.fulfillRequest', { requestId: mismatchPoll.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(JSON.stringify(mismatchedDetail)).toString('base64') });
  await sessA.waitFor(`window.__mismatchPollDone`, 8000, 'mismatching poll completed');
  assert.equal(await sessA.evaluate(`state.draftsByReport['${campuranId}'].conflict?.kind`), 'server_state_unknown', 'poll must not replace unverified state lock');
  assert.equal(await sessA.evaluate(`Boolean(document.querySelector('[data-conflict-action="rebase"]'))`), false, 'mismatching poll must not offer rebase');

  // A failed explicit reload must not discard the locked draft.
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').click()`);
  const reloadFailure = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'failed conflict reload');
  await sessA.call('Fetch.fulfillRequest', { requestId: reloadFailure.requestId, responseCode: 400, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from('{"detail":"reload failed"}').toString('base64') });
  await sessA.waitFor(`document.body.textContent.includes('reload failed')`, 8000, 'reload failure displayed');
  assert.equal(await sessA.evaluate(`state.draftsByReport['${campuranId}'].dirty`), true, 'failed reload must retain dirty draft');
  assert.ok(await sessA.evaluate(`Boolean(state.draftsByReport['${campuranId}'].conflict)`), 'failed reload must retain conflict');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf recovery gagal');
  await sessA.evaluate(`(() => { window.__postFailedReloadPoll = false; loadDetail('${campuranId}', false, true).finally(() => { window.__postFailedReloadPoll = true; }); })()`);
  const postFailedReloadPoll = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'poll after failed reload');
  sameRevisionDetail.race_marker = 'after-reload-failure';
  await sessA.call('Fetch.fulfillRequest', { requestId: postFailedReloadPoll.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(JSON.stringify(sameRevisionDetail)).toString('base64') });
  await sessA.waitFor(`window.__postFailedReloadPoll`, 8000, 'poll after failed reload completed');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf recovery gagal', 'poll after failed reload must preserve draft');
  assert.equal(await sessA.evaluate(`document.querySelector('#save-review-btn').disabled`), true, 'poll after failed reload must retain safety lock');
  await sessA.call('Fetch.disable');
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').click()`);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && !document.querySelector('#save-review-btn').disabled`, 8000, 'fresh reload after failed recovery');

  // A poll based on an older snapshot must not overwrite a successful 409 recovery.
  await sessA.evaluate(`(() => { const n = document.querySelector('#review-note'); n.value = 'Draf stale poll'; n.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  const oldDetail = await sessA.evaluate(`JSON.stringify(state.detailData)`);
  // Prevent the background timer from injecting an unrelated paused results GET.
  await sessA.evaluate(`(() => { if (state.pollTimer) clearTimeout(state.pollTimer); state.pollTimer = null; })()`);
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }, { urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => { window.__oldPollDone = false; loadDetail('${campuranId}', false, true).finally(() => { window.__oldPollDone = true; }); })()`);
  const oldPoll = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'old poll');
  await sessA.evaluate(`(() => { window.__newRecoveryDone = false; submitReviewForReport('${campuranId}', document.querySelector('#save-review-btn')).finally(() => { window.__newRecoveryDone = true; }); })()`);
  const racePost = await waitForPausedFetch(sessA, r => r.request.method === 'POST' && r.request.url.includes('/reviews'), 10000, 'race POST');
  await sessA.call('Fetch.fulfillRequest', { requestId: racePost.requestId, responseCode: 409, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from('{"detail":"revision conflict"}').toString('base64') });
  const raceRecovery = await waitForPausedFetch(sessA, r => r.request.method === 'GET' && r.request.url.includes(campuranId) && r.requestId !== oldPoll.requestId, 10000, 'new recovery GET');
  const current = JSON.parse(await sessB.evaluate(`fetch('/admin/reports/${campuranId}/results').then(r => r.text())`));
  current.race_marker = 'new-recovery';
  await sessA.call('Fetch.fulfillRequest', { requestId: raceRecovery.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(JSON.stringify(current)).toString('base64') });
  await sessA.waitFor(`window.__newRecoveryDone`, 8000, 'new recovery completed');
  await sessA.call('Fetch.fulfillRequest', { requestId: oldPoll.requestId, responseCode: 200, responseHeaders: [{name:'Content-Type', value:'application/json'}], body: Buffer.from(oldDetail).toString('base64') });
  await sessA.waitFor(`window.__oldPollDone`, 8000, 'old poll completed');
  assert.equal(await sessA.evaluate(`state.detailData.race_marker`), 'new-recovery', 'old poll must not overwrite newer recovery');
  await sessA.call('Fetch.disable');
  await sessA.evaluate(`document.querySelector('[data-conflict-action="reload"]').click()`);
  await sessA.waitFor(`document.querySelector('#review-conflict').hidden && !document.querySelector('#save-review-btn').disabled`, 8000, 'reload after stale poll race');

  // 6d. G2 edit during G1 in-flight save: G1 completion advances baseReviewId without clobbering G2.
  await sessA.evaluate(`(() => {
    const sel = document.querySelector('input[name="disposition"][value="confirmed"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Edit G1';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`document.querySelector('#review-form').requestSubmit()`);
  const pausedG1 = await waitForPausedFetch(sessA, (r) => r.request.method === 'POST' && r.request.url.includes('/reviews'), 10000, 'paused G1 POST');

  // Make G2 edit while G1 is in flight (textarea and select must remain enabled).
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').disabled`), false, 'Textarea must stay enabled during save');
  await sessA.evaluate(`(() => {
    const note = document.querySelector('#review-note');
    note.value = 'Edit G2 saat G1 berjalan';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);

  await sessA.call('Fetch.continueRequest', { requestId: pausedG1.requestId });
  await sessA.call('Fetch.disable');
  await sessA.waitFor(`!document.querySelector('#save-review-btn').disabled && document.querySelector('#detail').textContent.includes('Riwayat tinjauan (4)')`, 10000, 'G1 resolved');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Edit G2 saat G1 berjalan', 'G1 completion must not clobber G2 draft');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-conflict').hidden`), true, 'G1 self-save must not flash false conflict');

  // Submit G2 -> succeeds using updated baseReviewId from G1.
  await sessA.evaluate(`document.querySelector('#review-form').requestSubmit()`);
  await sessA.waitFor(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (5)')`, 10000, 'G2 saved using updated baseReviewId');
  clickThrough.push('G2 edit during G1 save -> G2 preserved and saved cleanly');

  // 6e. Delayed POST + report switch: saving Campuran then switching to Kosong must not steal navigation or clear Kosong's draft.
  await sessA.evaluate(`(() => {
    const note = document.querySelector('#review-note');
    note.value = 'Simpan lalu pindah laporan';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await sessA.evaluate(`(() => {
    window.__switchPostDone = false;
    const original = submitReviewForReport;
    submitReviewForReport = function(...args) {
      const result = original.apply(this, args);
      if (args[0] === '${campuranId}') {
        result.finally(() => { window.__switchPostDone = true; });
        submitReviewForReport = original;
      }
      return result;
    };
  })()`);
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: '*/reviews', requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`document.querySelector('#review-form').requestSubmit()`);
  const pausedSwitchPost = await waitForPausedFetch(sessA, (r) => r.request.method === 'POST' && r.request.url.includes('/reviews'), 10000, 'paused POST before switch');

  // Switch to Jalan Kosong and type a draft there while Campuran POST is still in flight.
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Kosong'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Kosong')`, 8000, 'switched to Jalan Kosong');
  await sessA.evaluate(`(() => {
    const note = document.querySelector('#review-note');
    note.value = 'Draf Jalan Kosong';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);

  await sessA.call('Fetch.continueRequest', { requestId: pausedSwitchPost.requestId });
  await sessA.call('Fetch.disable');
  await sessA.waitFor(`window.__switchPostDone`, 10000, 'switched report POST processing completed');
  assert.equal(sessA.responses.get(pausedSwitchPost.networkId)?.status, 201, 'specific switched report POST must succeed');
  assert.ok(await sessA.evaluate(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Kosong')`), 'Completed POST must not steal navigation back to Jalan Campuran');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf Jalan Kosong', 'Completed POST for Campuran must not clear Kosong draft');
  clickThrough.push('delayed POST + report switch -> navigation and target draft preserved');

  // 6f. Stale poll vs user click race via CDP Fetch Pause on GET /results
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Campuran'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Campuran')`, 8000, 'on Campuran for stale poll test');
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => {
    window.__stalePollDone = false;
    const originalFetch = window.fetch;
    window.fetch = (url, options = {}) => originalFetch(url, {
      ...options, headers: { ...options.headers, 'X-P07-Race-Probe': 'stale-poll' },
    });
    try {
      loadDetail('${campuranId}', false, true).finally(() => { window.__stalePollDone = true; });
    } finally {
      window.fetch = originalFetch;
    }
  })()`);
  const pausedPoll = await waitForPausedFetch(sessA, (r) => r.request.method === 'GET' && r.request.url.includes(campuranId) && r.request.headers['X-P07-Race-Probe'] === 'stale-poll', 10000, 'paused Campuran poll GET');
  // Click Jalan Kosong while Campuran poll is paused (Kosong fetch is not intercepted).
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Kosong'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Kosong')`, 8000, 'clicked to Jalan Kosong');
  // Resume stale Campuran poll and verify Kosong remains displayed with its draft intact.
  await sessA.call('Fetch.continueRequest', { requestId: pausedPoll.requestId });
  await sessA.call('Fetch.disable');
  await sessA.waitFor(`window.__stalePollDone`, 10000, 'stale poll processing completed');
  assert.equal(sessA.responses.get(pausedPoll.networkId)?.status, 200, 'specific stale poll GET must succeed');
  assert.ok(await sessA.evaluate(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Kosong')`), 'Stale poll must not overwrite newer user click');
  assert.equal(await sessA.evaluate(`document.querySelector('#review-note').value`), 'Draf Jalan Kosong', 'Stale poll must not disturb Kosong draft');
  clickThrough.push('stale poll vs user click -> newer report selection preserved');

  // Failed navigation must never leave a different report's detail visible.
  await sessA.call('Fetch.enable', { patterns: [{ urlPattern: `*/admin/reports/${campuranId}/results`, requestStage: 'Request' }] });
  sessA.pausedRequests.length = 0;
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Campuran'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  const failedNavigation = await waitForPausedFetch(sessA, (r) => r.request.method === 'GET' && r.request.url.includes(campuranId), 10000, 'failed destination GET');
  await sessA.call('Fetch.fulfillRequest', { requestId: failedNavigation.requestId, responseCode: 400, responseHeaders: [{name: 'Content-Type', value: 'application/json'}], body: Buffer.from(JSON.stringify({detail: 'forced navigation failure'})).toString('base64') });
  await sessA.call('Fetch.disable');
  await sessA.waitFor(`document.body.textContent.includes('forced navigation failure')`, 8000, 'navigation error visible');
  assert.ok(!(await sessA.evaluate(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Kosong')`)), 'Failed destination must not display previous report detail');
  clickThrough.push('failed navigation -> no stale previous report detail');

  // Counter shortcut must apply the same filter as the list control.
  await sessA.evaluate(`document.querySelector('[data-counter-filter="pending"]').closest('details').open = true`);
  await sessA.evaluate(`document.querySelector('[data-counter-filter="pending"]').click()`);
  assert.equal(await sessA.evaluate(`document.querySelector('[data-status-filter=pending]').getAttribute('aria-pressed')`), 'true');
  assert.equal(await sessA.evaluate(`document.querySelectorAll('.report').length`), 1);
  await sessA.evaluate(`(() => { document.querySelector('[data-status-filter=all]').click(); })()`);
  clickThrough.push('counter shortcut -> pending filter applied');

  // 7. Reject Jalan Ditolak, filter check, finalize Jalan Campuran & Jalan Kosong reviews, capture desktop/mobile screenshots
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail-heading')?.textContent.includes('Jalan Ditolak') && !!document.querySelector('.detail-reject')`);
  await sessA.evaluate(`document.querySelector('.detail-reject').click()`);
  await sessA.waitFor(`!!document.querySelector('dialog.reject-dialog[open] textarea')`);
  await sessA.evaluate(`(() => {
    const preset = document.querySelector('dialog.reject-dialog select');
    preset.value = 'Lainnya';
    preset.dispatchEvent(new Event('change', { bubbles: true }));
    const inp = document.querySelector('dialog.reject-dialog textarea');
    inp.value = 'Lokasi di luar ruas pengamatan';
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('dialog.reject-dialog form').requestSubmit();
  })()`);
  await sessA.waitFor(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Ditolak'));
    return card && card.textContent.includes('Ditolak') && card.textContent.includes('Lokasi di luar ruas pengamatan');
  })()`, 10000, 'reject persisted');

  await sessA.evaluate(`(() => {
    document.querySelector('[data-status-filter=rejected]').click();
  })()`);
  await sessA.waitFor(`document.querySelectorAll('.report').length === 1`, 5000, 'filter rejected');
  await sessA.evaluate(`(() => {
    document.querySelector('[data-status-filter=all]').click();
  })()`);
  await sessA.waitFor(`document.querySelectorAll('.report').length === 4`, 5000, 'filter all');

  // Finalize Jalan Campuran judgments (#1 Tepat, #2 Salah deteksi) + review
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Campuran'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`(() => {
    const canvas = document.querySelector('#detail canvas');
    return canvas && canvas.width === 32 && canvas.height === 24 && document.querySelectorAll('.detection-row').length === 4 && document.querySelectorAll('#detail .evidence-box').length === 2;
  })()`, 15000, 'Campuran canvas and overlays');
  await sessA.evaluate(`(() => {
    const rows = document.querySelectorAll('.detection-row');
    rows[0].querySelectorAll('.judgment-btn')[0].click();
    rows[1].querySelectorAll('.judgment-btn')[1].click();
    const sel = document.querySelector('input[name="disposition"][value="needs_further_inspection"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Perlu pemeriksaan ulang karena cahaya rendah';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#review-form').requestSubmit();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail').textContent.includes('Perlu pemeriksaan ulang karena cahaya rendah') && document.querySelector('#detail').textContent.includes('Riwayat tinjauan (7)')`, 10000, 'final Campuran review saved');

  await capture(sessA, '1440-admin-detail.png', 1440);
  await scanViewAcrossWidths(sessA, 'admin_active', allContrast);
  await capture(sessA, '768-admin.png', 768);
  await capture(sessA, '390-admin-detail.png', 390);
  await capture(sessA, '320-admin.png', 320);
  await sessA.call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

  // Finalize Jalan Kosong zero-detection review
  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Kosong'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail').textContent.includes('Tidak adanya deteksi AI bukan bukti bahwa ruas jalan bebas lubang.')`, 10000, 'zero-detection honesty banner');
  await sessA.evaluate(`(() => {
    const sel = document.querySelector('input[name="disposition"][value="no_confirmed_finding"]');
    sel.checked = true;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    const note = document.querySelector('#review-note');
    note.value = 'Tidak terlihat lubang pada sampel video';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#review-form').requestSubmit();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (1)')`, 10000, 'Kosong review saved');
  clickThrough.push('final reviews on Campuran (7 revisions) & Kosong (one review saved)');

  // 8. Browser refresh + actual backend uvicorn restart persistence verification.
  let restartVerified = false;
  if (controlDir) {
    fs.writeFileSync(path.join(controlDir, 'PHASE1_READY_FOR_RESTART'), JSON.stringify({ ready: true }));
    const restartDeadline = Date.now() + 30000;
    const restartedMarker = path.join(controlDir, 'SERVER_RESTARTED');
    while (!fs.existsSync(restartedMarker)) {
      if (Date.now() > restartDeadline) {
        throw Error('Timed out waiting for SERVER_RESTARTED signal from runner');
      }
      await sleep(100);
    }
    restartVerified = true;
  }

  await sessA.call('Page.reload', { ignoreCache: true });
  await sessA.waitFor(`!!document.querySelector('#admin-workspace') && !!document.querySelector('[data-status-filter=all]') && document.querySelectorAll('.report').length > 0`, 15000, 'workspace survives reload/restart');
  await sessA.evaluate(`document.querySelector('[data-status-filter=all]').click()`);
  await sessA.waitFor(`document.querySelectorAll('.report').length === 4`, 5000, 'all reports after reload');
  await sessA.waitFor(`(() => {
    const txt = document.querySelector('#counters-content').textContent;
    return txt.includes('4 laporan') && txt.includes('3 selesai') && txt.includes('Total riwayat tinjauan8');
  })()`, 10000, 'counters preserved across reload/restart');

  await sessA.evaluate(`(() => {
    const card = [...document.querySelectorAll('.report')].find((c) => c.textContent.includes('Jalan Campuran'));
    card.querySelector('[data-detail-report-id]').click();
  })()`);
  await sessA.waitFor(`document.querySelector('#detail').textContent.includes('Riwayat tinjauan (7)') && document.querySelector('#detail').textContent.includes('Perlu pemeriksaan ulang karena cahaya rendah') && document.querySelector('#detail').textContent.includes('Salah deteksi')`, 10000, 'Campuran review & judgments persisted after restart');
  clickThrough.push(`page reload -> counters show 8 reviews; Campuran shows 7 review entries and saved text (${restartVerified ? 'uvicorn restarted' : 'reload only'})`);

  // Close active batch cleanly via UI button, then logout cleanly.
  await sessA.evaluate(`(() => { const b = document.querySelector('#close-batch-btn'); if (b && !b.hidden) b.click(); })()`);
  await sessA.waitFor(`document.querySelector('#close-batch-btn')?.hidden === true`, 10000, 'close batch');
  // Deterministic presentation-only pagination fixture; the real four-report workflow is complete.
  await sessA.evaluate(`(() => {
    window.__p07OriginalReports = state.reports;
    window.__p07OriginalDetail = state.detailData;
    const base = state.reports[0];
    state.reports = Array.from({ length: 25 }, (_, i) => ({ ...base, report_id: 'fixture-' + i, road_name: 'Fixture ' + i, selection: 'pending', active_batch_id: null, current_attempt_id: null }));
    state.filter = 'all'; state.inboxPage = 1; renderInbox();
  })()`);
  assert.equal(await sessA.evaluate(`document.querySelectorAll('.report').length`), 10);
  assert.equal(await sessA.evaluate(`document.querySelector('#inbox-page-label').textContent`), 'Halaman 1 dari 3');
  await sessA.evaluate(`document.querySelector('#inbox-jump').value = '3'; document.querySelector('#inbox-jump-form').requestSubmit()`);
  assert.equal(await sessA.evaluate(`document.querySelectorAll('.report').length`), 5);
  await sessA.evaluate(`document.querySelector('#inbox-jump').value = '4'; document.querySelector('#inbox-jump-form').requestSubmit()`);
  assert.equal(await sessA.evaluate(`document.querySelector('#inbox-jump').getAttribute('aria-invalid')`), 'true');
  assert.equal(await sessA.evaluate(`state.inboxPage`), 3);
  await sessA.evaluate(`state.reports = state.reports.slice(0, 11); renderInbox()`);
  assert.equal(await sessA.evaluate(`state.inboxPage`), 2);
  assert.equal(await sessA.evaluate(`document.querySelectorAll('.report').length`), 1);
  assert.equal(await sessA.evaluate(`document.querySelector('#inbox-jump-error').textContent`), 'Masukkan nomor halaman 1 sampai 2.', 'validation range updates after report count shrinks');
  await sessA.evaluate(`document.querySelector('[data-status-filter="pending"]').click()`);
  assert.equal(await sessA.evaluate(`state.inboxPage`), 1);
  await sessA.evaluate(`state.reports = window.__p07OriginalReports; state.detailData = window.__p07OriginalDetail; state.filter = 'all'; state.inboxPage = 1; renderInbox()`);
  clickThrough.push('pagination fixture: 25 rows, direct jump, invalid input, shrink clamp, filter reset');
  await sessA.evaluate(`document.querySelector('#logout-btn').click()`);
  await sessA.waitFor(`!!document.querySelector('#admin-login-form') && !document.querySelector('#admin-workspace')`, 10000, 'logout returns to login form');
  clickThrough.push('close-batch button hidden + logout -> returned to login gate');

  for (const s of activeSessions) {
    assert.deepEqual(s.pageErrors, [], `[${s.name}] Page errors: ${JSON.stringify(s.pageErrors)}`);
    assert.deepEqual(s.consoleErrors, [], `[${s.name}] Console errors: ${JSON.stringify(s.consoleErrors)}`);
    assert.deepEqual(s.failedResponses, [], `[${s.name}] HTTP 5xx responses: ${JSON.stringify(s.failedResponses)}`);
  }

  const minContrast = Math.min(...allContrast.map((x) => x.ratio));
  console.log(JSON.stringify({
    e2e_ok: true,
    screenshots: fs.readdirSync(shotDir).sort(),
    contrast_samples: allContrast.length,
    contrast_failures: 0,
    min_contrast_ratio: minContrast,
    large_text_rule: '>=24px || (weight>=700 && >=18.67px)',
    states_scanned: [...new Set(allContrast.map((x) => x.view))],
    viewports_checked_no_overflow: [320, 390, 768, 1440],
    tap_target_audit_390_checked: conflictTapCount + resultsTapCount,
    video_continuity_verified: true,
    restart_persistence_verified: restartVerified,
    reduced_motion_transition_duration: reducedDur,
    click_through_log: clickThrough,
  }, null, 2));
} finally {
  for (const s of activeSessions) {
    try {
      await callBrowser('Target.disposeBrowserContext', { browserContextId: s.browserContextId });
    } catch (_err) {
      // Ignore context cleanup errors when browser is shutting down.
    }
  }
  ws.close();
}
