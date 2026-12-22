const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/admin.js', 'utf8');
const start = source.indexOf('async function submitReviewForReport(');
const end = source.indexOf('\nconst DISPOSITION_OPTIONS', start);
assert.ok(start >= 0 && end > start, 'submitReviewForReport slice not found');

function makeHarness(opts = {}) {
  const draft = {
    attemptId: 'a1', baseReviewId: 'rev0', editGeneration: 0,
    disposition: 'confirmed', note: 'n', judgments: {}, dirty: true, conflict: null,
  };
  const initialDetail = {
    report_id: 'r', review_eligible: true,
    current_result: { attempt_id: 'a1' }, review_history: [{ review_id: 'rev0' }],
    review_block_reason: null,
  };
  const state = {
    detailData: initialDetail,
    detailLoadSeq: opts.detailLoadSeq ?? 5,
    draftsByReport: { r: draft },
    selectedReportId: 'r',
    saveSeq: 0,
    acknowledgedSaveByReport: new Map(),
    inFlightSave: null,
    pollDetailSeq: 0,
    lastSignatures: {},
  };
  const calls = { renderDetail: 0, postBody: null };
  let resolveRecovery;
  const recoveryPromise = new Promise((resolve, reject) => { resolveRecovery = { resolve, reject }; });

  const apiJson = (url, init) => {
    if (init && init.method === 'POST') {
      calls.postBody = JSON.parse(init.body);
      return Promise.reject({ status: 409, detail: 'Konflik revisi', message: 'conflict' });
    }
    if (url.endsWith('/results')) {
      if (opts.recoveryDelay) return opts.recoveryDelay(recoveryPromise, state, draft);
      return recoveryPromise;
    }
    throw new Error('unexpected apiJson ' + url);
  };

  const context = {
    state,
    document: { querySelector: () => null, activeElement: null, body: {} },
    apiJson,
    syncReviewFeedbackAndConflict: () => {},
    renderDetail: () => { calls.renderDetail += 1; },
    showToast: () => {},
    refreshWorkspace: async () => {},
    loadDetail: async () => {},
    formatWib: () => '',
    formatReviewError: () => ({ title: 't', text: 'x' }),
    buildConflictState: (resolved, curDraft) => ({
      kind: 'review_changed', serverReviewId: 'server-1', serverAttemptId: 'a1',
      requiresResolution: false, resolvedFor: resolved && resolved.report_id, draftAttempt: curDraft.attemptId,
    }),
    getServerAttemptId: (detail) => detail && detail.current_result ? detail.current_result.attempt_id : null,
    console,
  };
  vm.createContext(context);
  vm.runInContext(source.slice(start, end), context);
  return { context, state, draft, initialDetail, calls, resolveRecovery };
}

async function waitForRecovery(state) {
  assert.ok(state.inFlightSave, 'save must start synchronously');
  const spins = 50;
  for (let i = 0; i < spins && state.inFlightSave; i += 1) await Promise.resolve();
  assert.equal(state.inFlightSave, null, 'save lock released before recovery fetch resolves');
}

async function testNavigatedAway() {
  const h = makeHarness();
  const pending = h.context.submitReviewForReport('r', null);
  await waitForRecovery(h.state);
  h.state.detailLoadSeq += 1; // user navigated to another report
  h.resolveRecovery.resolve({ report_id: 'other', review_history: [] });
  await pending;
  assert.equal(h.state.inFlightSave, null, 'save lock released');
  assert.equal(h.draft.conflict && h.draft.conflict.kind, 'server_state_unknown',
    'navigation must not resolve or downgrade the lock');
  assert.equal(h.draft.conflict.requiresResolution, undefined, 'stale recovery must not mark resolvable');
  assert.equal(h.state.detailData, h.initialDetail, 'detail data untouched after navigation');
  assert.equal(h.state.pollDetailSeq, 0, 'no poll invalidation when nav changed');
}

async function testDraftReplaced() {
  const h = makeHarness();
  const pending = h.context.submitReviewForReport('r', null);
  await waitForRecovery(h.state);
  const replacement = { attemptId: 'a1', baseReviewId: 'rev0', editGeneration: 0, dirty: false, conflict: null };
  h.state.draftsByReport.r = replacement;
  h.resolveRecovery.resolve({ report_id: 'r', review_eligible: true, current_result: { attempt_id: 'a1' }, review_history: [{ review_id: 'rev0' }] });
  await pending;
  assert.equal(h.draft.conflict.kind, 'server_state_unknown', 'orphaned draft stays locked');
  assert.equal(replacement.conflict, null, 'replacement draft must not inherit the failure');
}

async function testAttemptChangedDuringRecovery() {
  const h = makeHarness();
  const pending = h.context.submitReviewForReport('r', null);
  await waitForRecovery(h.state);
  h.draft.attemptId = 'a2';
  h.resolveRecovery.resolve({ report_id: 'r', review_eligible: true, current_result: { attempt_id: 'a2' }, review_history: [] });
  await pending;
  assert.equal(h.draft.conflict.kind, 'server_state_unknown', 'attempt change must not auto-resolve');
  assert.equal(h.draft.conflict.requiresResolution, undefined, 'no resolution without same-attempt proof');
}

async function testRecoveryFetchFails() {
  const h = makeHarness();
  const pending = h.context.submitReviewForReport('r', null);
  await waitForRecovery(h.state);
  h.resolveRecovery.reject(new Error('network down'));
  await pending;
  assert.equal(h.draft.conflict.kind, 'server_state_unknown', 'failed recovery stays fail-closed');
  assert.equal(h.draft.conflict.fallbackMessage, 'Konflik revisi', 'keeps the 409 detail for the operator');
  assert.ok(!h.draft.feedback || h.draft.feedback.kind !== 'ok', 'no success feedback on failed recovery');
  assert.equal(h.state.inFlightSave, null, 'lock released even when recovery fails');
}

async function testPollUpdatesIncomparable() {
  const h = makeHarness();
  const pending = h.context.submitReviewForReport('r', null);
  await waitForRecovery(h.state);
  // A poll replaced detailData with a snapshot whose history diverges from /results.
  h.state.detailData = {
    report_id: 'r', review_eligible: true, current_result: { attempt_id: 'a1' },
    review_history: [{ review_id: 'poll-only' }], review_block_reason: null,
  };
  h.resolveRecovery.resolve({
    report_id: 'r', review_eligible: true, current_result: { attempt_id: 'a1' },
    review_history: [{ review_id: 'rev0' }], review_block_reason: null,
  });
  await pending;
  assert.equal(h.draft.conflict.kind, 'server_state_unknown', 'incomparable snapshots stay locked');
  assert.equal(h.draft.conflict.requiresResolution, undefined, 'must not claim resolution');
  assert.equal(h.state.pollDetailSeq, 0, 'no poll invalidation when not applied');
}

async function testHappyRecovery() {
  const h = makeHarness();
  const pending = h.context.submitReviewForReport('r', null);
  await waitForRecovery(h.state);
  const latest = {
    report_id: 'r', review_eligible: true, current_result: { attempt_id: 'a1' },
    review_history: [{ review_id: 'rev0' }, { review_id: 'rev1' }], review_block_reason: null,
  };
  h.resolveRecovery.resolve(latest);
  await pending;
  assert.equal(h.draft.conflict.kind, 'review_changed', 'recovery builds a resolvable conflict');
  assert.equal(h.draft.conflict.requiresResolution, true, 'recovery requires explicit resolution');
  assert.equal(h.state.detailData, latest, 'resolved detail applied');
  assert.equal(h.state.pollDetailSeq, 1, 'poll responses started before recovery rejected');
  assert.equal(h.state.lastSignatures.detailReportId, 'r');
  assert.equal(h.draft.dirty, true, 'draft still dirty until user resolves');
  assert.ok(h.calls.renderDetail >= 1, 'conflict rendered');
  assert.equal(h.calls.postBody.attempt_id, 'a1', 'POST scoped to the saved attempt');
  assert.equal(h.calls.postBody.expected_review_id, 'rev0', 'POST used draft base review id');
}

async function testDelayedConflictPreservesTypingFocus() {
  const h = makeHarness();
  const doc = h.context.document;
  const save = {};
  const note = { selectionStart: 4, selectionEnd: 4 };
  const conflict = { focus: () => { doc.activeElement = conflict; } };
  doc.activeElement = save;
  doc.querySelector = (selector) => selector === '#review-conflict' ? conflict : null;
  let rejectPost;
  const originalApi = h.context.apiJson;
  h.context.apiJson = (url, init) => init?.method === 'POST'
    ? new Promise((_, reject) => { rejectPost = reject; }) : originalApi(url, init);
  const pending = h.context.submitReviewForReport('r', save);
  doc.activeElement = note;
  h.draft.note = 'newer note';
  h.draft.editGeneration += 1;
  rejectPost({ status: 409 });
  await waitForRecovery(h.state);
  h.resolveRecovery.resolve(h.initialDetail);
  await pending;
  assert.equal(h.draft.conflict.kind, 'review_changed');
  assert.equal(h.draft.note, 'newer note');
  assert.equal(doc.activeElement, note, 'late recovery must not move focus away from typing');
  assert.equal(note.selectionStart, 4);
}

async function testAcknowledgedSaveSurvivesRefreshFailure() {
  const h = makeHarness();
  const toasts = [];
  const button = {};
  const feedback = {};
  const region = {
    querySelector: (selector) => ({ '#review-feedback': feedback, '#save-review-btn': button }[selector] ?? null),
  };
  h.context.document.querySelector = (selector) => selector === '#detail [data-region="review"]' ? region : null;
  h.context.NO_REVIEW_TOKEN = 'none';
  h.context.renderFeedbackBox = (element, draft) => { element.kind = draft.feedback?.kind; };
  h.context.updateReviewTabBadge = () => {};
  vm.runInContext(source.slice(source.indexOf('function syncReviewFeedbackAndConflict('), start), h.context);
  h.context.showToast = (message) => toasts.push(message);
  h.context.apiJson = async () => ({ review_id: 'rev1', disposition: 'confirmed', note: 'n' });
  h.context.refreshWorkspace = async () => { throw new Error('refresh offline'); };
  let detailReads = 0;
  // Same-report detail failure is handled without rendering a replacement form.
  h.context.loadDetail = async () => { detailReads += 1; };
  const saving = h.context.submitReviewForReport('r', button);
  assert.equal(button.disabled, true, 'save must start with a disabled button');
  assert.equal(button.textContent, 'Menyimpan tinjauan...');
  await saving;
  assert.equal(detailReads, 1);
  assert.equal(button.disabled, false, 'acknowledged save must release the form without a detail render');
  assert.equal(button.textContent, 'Perbarui tinjauan (catat riwayat baru)');
  assert.equal(feedback.kind, 'ok', 'the mounted form must show save success');
  assert.equal(h.draft.baseReviewId, 'rev1');
  assert.equal(h.state.inFlightSave, null);
  assert.equal(h.draft.dirty, false, 'refresh rejection must not undo an acknowledged save');
  assert.equal(h.draft.feedback.kind, 'ok');
  assert.equal(toasts.length, 2, 'refresh failure must be reported separately');
}

async function testOlderDetailCannotUndoNewerAcknowledgment() {
  const h = makeHarness();
  const posts = [];
  const reads = [];
  const revisions = [];
  let finishSecondQueueRefresh;
  let queueRefreshes = 0;
  h.context.NO_REVIEW_TOKEN = 'none';
  h.context.syncReportUrl = () => {};
  h.context.showInboxFeedback = () => {};
  h.context.refreshWorkspace = () => ++queueRefreshes === 2
    ? new Promise((resolve) => { finishSecondQueueRefresh = resolve; }) : Promise.resolve();
  h.context.apiJson = (_url, init) => {
    if (init?.method === 'POST') {
      const body = JSON.parse(init.body);
      posts.push(body);
      const review = { review_id: `rev${posts.length}`, disposition: body.disposition, note: body.note };
      revisions.push(review);
      return Promise.resolve(review);
    }
    return new Promise((resolve, reject) => { reads.push({ resolve, reject }); });
  };
  const draftStart = source.indexOf('function getServerReviewId(');
  const draftEnd = source.indexOf('\nfunction markDraftDirty(', draftStart);
  const loadStart = source.indexOf('async function loadDetail(');
  const loadEnd = source.indexOf('\nfunction scheduleNextPoll(', loadStart);
  vm.runInContext(source.slice(draftStart, draftEnd) + '\n' + source.slice(loadStart, loadEnd), h.context);

  const until = async (ready) => {
    for (let i = 0; i < 50 && !ready(); i += 1) await Promise.resolve();
    assert.ok(ready(), 'expected async stage did not start');
  };
  const saveA = h.context.submitReviewForReport('r', null);
  await until(() => reads.length === 1);
  h.draft.note = 'note B';
  h.draft.dirty = true;
  h.draft.editGeneration += 1;
  const saveB = h.context.submitReviewForReport('r', null);
  await until(() => Boolean(finishSecondQueueRefresh));
  assert.equal(posts[1].expected_review_id, 'rev1');
  assert.equal(h.draft.baseReviewId, 'rev2', 'B was acknowledged before A detail returned');
  reads[0].resolve({ ...h.initialDetail, current_review: revisions[0] });
  await saveA;
  finishSecondQueueRefresh();
  await until(() => reads.length === 2);
  reads[1].reject(new Error('B detail offline'));
  await saveB;

  assert.equal(h.state.draftsByReport.r.note, 'note B', 'A detail must not roll back the acknowledged note');
  assert.equal(h.state.draftsByReport.r.baseReviewId, 'rev2');
  assert.equal(h.calls.renderDetail, 0, 'the stale detail must not render');
  const saveC = h.context.submitReviewForReport('r', null);
  assert.equal(posts[2].expected_review_id, 'rev2', 'the next POST must use B as its base');
  await until(() => reads.length === 3);
  reads[2].resolve({ ...h.initialDetail, current_review: revisions[2] });
  await saveC;
  assert.equal(h.state.detailData.current_review.review_id, 'rev3', 'a fresh detail still applies');
}

(async () => {
  await testNavigatedAway();
  await testDraftReplaced();
  await testAttemptChangedDuringRecovery();
  await testRecoveryFetchFails();
  await testPollUpdatesIncomparable();
  await testHappyRecovery();
  await testDelayedConflictPreservesTypingFocus();
  await testAcknowledgedSaveSurvivesRefreshFailure();
  await testOlderDetailCannotUndoNewerAcknowledgment();
  console.log('409 recovery regression passed');
})().catch((e) => { console.error(e); process.exitCode = 1; });
