const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/admin.js', 'utf8');
const start = source.indexOf('async function submitReviewForReport(');
const end = source.indexOf('\nconst DISPOSITION_OPTIONS', start);
assert.ok(start >= 0 && end > start);
async function checkConflictSurvivesSave(kind, newerEdit) {
  let resolve;
  const pendingApi = new Promise(r => { resolve = r; });
  const draft = {attemptId:'old', baseReviewId:'rev0', editGeneration:0, disposition:'confirmed', note:'old', judgments:{}, dirty:true, conflict:null};
  const state = {detailData:{report_id:'r',review_eligible:true,current_result:{attempt_id:'old'}}, draftsByReport:{r:draft}, selectedReportId:'r', saveSeq:0, inFlightSave:null};
  const document = {querySelector: () => null, activeElement:null, body:{}};
  const context = {state, document, apiJson:()=>pendingApi, syncReviewFeedbackAndConflict:()=>{}, renderDetail:()=>{}, showToast:()=>{}, refreshWorkspace:async()=>{}, loadDetail:async()=>{}, formatWib:()=>'', formatReviewError:()=>({}), console};
  vm.createContext(context);
  vm.runInContext(source.slice(start, end), context);
  const pending = context.submitReviewForReport('r', null);
  draft.conflict = {kind, serverAttemptId:'new', serverReviewId:'rev-old'};
  if (newerEdit) { draft.editGeneration++; draft.note = 'new edit'; }
  resolve({review_id:'rev-old', disposition:'confirmed', reviewed_at:'now'});
  await pending;
  assert.equal(draft.conflict?.kind, kind);
  assert.equal(draft.dirty, true);
  if (newerEdit) assert.equal(draft.note, 'new edit');
}
async function check(outcome) {
  let settle;
  const pendingApi = new Promise((resolve, reject) => { settle = outcome === 'ok' ? resolve : reject; });
  const oldDraft = {attemptId:'old', baseReviewId:'rev0', editGeneration:0, disposition:'confirmed', note:'old', judgments:{}, dirty:true};
  const state = {detailData:{report_id:'r',review_eligible:true,current_result:{attempt_id:'old'}}, draftsByReport:{r:oldDraft}, selectedReportId:'r', saveSeq:0, inFlightSave:null};
  const document = {querySelector: () => null, activeElement:null, body:{}};
  const context = {state, document, apiJson:()=>pendingApi, syncReviewFeedbackAndConflict:()=>{}, renderDetail:()=>{}, showToast:()=>{}, refreshWorkspace:async()=>{}, loadDetail:async()=>{}, formatWib:()=>'', formatReviewError:()=>({title:'error',text:'error'}), console};
  vm.createContext(context);
  vm.runInContext(source.slice(start, end), context);
  const pending = context.submitReviewForReport('r', null);
  const newDraft = {attemptId:'new', baseReviewId:'rev-new', editGeneration:1, disposition:'confirmed', note:'new draft', judgments:{}, dirty:false, feedback:null, conflict:null};
  state.draftsByReport.r = newDraft;
  state.detailData = {report_id:'r',review_eligible:true,current_result:{attempt_id:'new'}};
  if (outcome === 'ok') settle({review_id:'rev-old', disposition:'confirmed', reviewed_at:'now'});
  else settle(Object.assign(new Error('failure'), {status: outcome === 'conflict' ? 409 : 500}));
  await pending;
  assert.equal(newDraft.note, 'new draft');
  assert.equal(newDraft.dirty, false, `${outcome}: old attempt must not dirty the current draft`);
  assert.equal(newDraft.conflict, null, `${outcome}: old attempt must not create a current conflict`);
  assert.equal(newDraft.feedback, null, `${outcome}: old attempt must not modify current feedback`);
}
(async()=> { for (const kind of ['attempt_changed','review_blocked']) for (const newer of [false,true]) await checkConflictSurvivesSave(kind,newer); for (const outcome of ['ok','conflict','error']) await check(outcome); console.log('Save attempt race regression passed'); })().catch(e => {console.error(e); process.exitCode=1;});
