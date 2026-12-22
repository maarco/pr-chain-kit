import fs from 'node:fs';

const page = fs.readFileSync(new URL('../board/issues.html', import.meta.url), 'utf8');
const filterStart = page.indexOf('const FLT=');
const filterEnd = page.indexOf(';', filterStart);
const filters = new Function(`return ${page.slice(filterStart + 'const FLT='.length, filterEnd)}`)();
const failedFilter = filters.find(([key, label]) => label === 'Build Failed');
if (!failedFilter) throw new Error('Build Failed filter is missing');

const listSource = page.slice(page.indexOf('function listHtml()'), page.indexOf('let listStarted'));
const rows = [
  {n: 101, title: 'Cannot reproduce with fingerprint', author: 'reporter', labels: [], who: [], prs: [], state: 'OPEN', at: '2026-01-03', created: '2026-01-01', chain: 'BUILD-FAILED', chain_why: 'builder said: BLOCKED cannot reproduce'},
  {n: 102, title: 'Cannot reproduce without fingerprint', author: 'reporter', labels: [], who: [], prs: [], state: 'OPEN', at: '2026-01-02', created: '2026-01-01', chain: 'BUILD-FAILED', chain_why: 'builder said: BLOCKED cannot reproduce'},
  {n: 103, title: 'Ruff failure', author: 'reporter', labels: [], who: [], prs: [], state: 'OPEN', at: '2026-01-01', created: '2026-01-01', chain: 'BUILD-FAILED', chain_why: 'builder said: ruff check failed'},
  {n: 104, title: 'Already built', author: 'reporter', labels: [], who: [], prs: [], state: 'OPEN', at: '2026-01-01', created: '2026-01-01', chain: 'PR-OPENED', chain_why: ''},
];

function renderList(query) {
  const elements = {q: {value: query}, tools: {}, list: {}, sw: {}};
  const listHtml = new Function('P', 'items', 'which', 'sel', 'FLT', 'BoardActions', 'SORT', 'save', 'seen', '$', 'document', 'esc', 'low', 'money', 'tk', 'us', 'ago', 'vcls', 'markSeen',
    `${listSource}; return listHtml;`)({flt: {[failedFilter[0]]: true}, sort: 'updated'}, rows, 'open', null, filters,
    {buttons: () => ''}, {updated: 'Updated'}, () => {}, {}, key => elements[key], {querySelectorAll: () => []},
    value => String(value), value => String(value), () => '', value => String(value), () => '', () => '', () => '', () => {});
  listHtml();
  return [...elements.list.innerHTML.matchAll(/data-n="(\d+)"/g)].map(match => Number(match[1]));
}

const failed = renderList('');
if (failed.length !== 3 || ![101, 102, 103].every(number => failed.includes(number)) || failed.includes(104)) {
  throw new Error(`Build Failed filter returned ${failed.join(', ')}`);
}
const reasonSearch = renderList('ruff check failed');
if (reasonSearch.length !== 1 || reasonSearch[0] !== 103) throw new Error(`failure reason search returned ${reasonSearch.join(', ')}`);
const statusSearch = renderList('BUILD-FAILED');
if (statusSearch.length !== 3) throw new Error(`build status search returned ${statusSearch.join(', ')}`);

const attentionSource = page.slice(page.indexOf('function issueAttn(d)'), page.indexOf('function detHtml()'));
const issueAttn = new Function('esc', 'since', `${attentionSource}; return issueAttn;`)(value => String(value), value => String(value));
const details = [
  {n: 101, chain: {status: 'BUILD-FAILED', why: 'builder said: BLOCKED cannot reproduce', updated: '2026-01-01T00:00:00', retry: {on_issue_edit: true, edit_scope: 'text', on_main_change: true, main_change_hours: null, retries_left: 2, cooldown_seconds: 0}}},
  {n: 102, chain: {status: 'BUILD-FAILED', why: 'builder said: BLOCKED cannot reproduce', updated: '2026-01-01T00:00:00', retry: {on_issue_edit: true, edit_scope: 'any_update', on_main_change: true, main_change_hours: 24, retries_left: 2, cooldown_seconds: 0}}},
  {n: 103, chain: {status: 'BUILD-FAILED', why: 'builder said: ruff check failed', updated: '2026-01-01T00:00:00', retry: {on_issue_edit: false, on_main_change: false, main_change_hours: null, retries_left: 2, cooldown_seconds: 0}}},
  {n: 104, chain: null, labels: ['chain/needs-person']},
  {n: 105, chain: {status: 'BUILD-FAILED', why: 'builder said: ruff check failed', updated: '2026-01-01T00:00:00', retry: null}},
  {n: 106, chain: {status: 'BUILD-ERROR', why: 'builder said: NO-REPORT', updated: '2026-01-01T00:00:00', retry: {auto_retry: true, on_issue_edit: false, on_main_change: false, main_change_hours: null, retries_left: null, cooldown_seconds: 600}}},
].map(issue => ({state: 'OPEN', labels: [], ...issue}));
const boxes = details.map(issue => issueAttn(issue));
if (!boxes[0].includes('title or description changes') || !boxes[0].includes('2 retries remain') || !boxes[0].includes('pr-chain issue 101')) {
  throw new Error('fingerprinted cannot-reproduce issue does not explain its edit retry and manual command');
}
if (!boxes[1].includes('when the GitHub issue is updated (a comment, label or edit)') || boxes[1].includes('title or description') || !boxes[1].includes('2 retries remain') || !boxes[1].includes('main branch change can also trigger a retry within 24 hours') || !boxes[1].includes('pr-chain issue 102')) {
  throw new Error('legacy cannot-reproduce issue does not explain its issue-edit and main-change retry triggers and manual command');
}
if (!boxes[2].includes('will not retry this issue automatically') || !boxes[2].includes('pr-chain issue 103')) {
  throw new Error('ruff failure does not explain that it needs a manual retry');
}
if (!boxes[3].includes('No failed build is recorded for this issue') || !boxes[3].includes('pr-chain issue 104') || boxes[3].includes('unavailable')) {
  throw new Error('attention row without a build record does not say how to start one');
}
if (!boxes[4].includes('automatic retry policy is unavailable') || !boxes[4].includes('pr-chain issue 105')) {
  throw new Error('failed build without a retry policy does not say the policy is unavailable');
}
if (!boxes[2].includes('>Needs Your Attention<')) {
  throw new Error('manual-retry build lost its Needs Your Attention header');
}
if (!boxes[5].includes('>Retry Pending<') || boxes[5].includes('Needs Your Attention') || !boxes[5].includes('can retry this issue automatically')) {
  throw new Error('auto-retry build is not labelled Retry Pending');
}

console.log('PASS: failed issue filter, search, and retry guidance');
