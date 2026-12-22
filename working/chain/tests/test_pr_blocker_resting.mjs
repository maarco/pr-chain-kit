import fs from 'node:fs';

const page = fs.readFileSync(new URL('../board/prs.html', import.meta.url), 'utf8');
const source = page.slice(page.indexOf('function listHtml()'), page.indexOf('async function loadList'));
const matcher = page.match(/const attention=(\/\^.*?\/);/);
if (!matcher) throw new Error('Needs Human status matcher is missing');
const attention = new Function(`return ${matcher[1]}`)();
const elements = {q: {value: ''}, tools: {}, list: {}};
const listHtml = new Function('P', 'prs', '$', 'document', 'esc', 'ago', 'ck', 'vcls', 'low', 'tk', 'us', 'which', 'sel', 'seen', 'attention', 'blockerLabel',
  `${source}; return listHtml;`)({flt: {human: true}, sort: 'updated'}, [
  {n: 15, title: 'Resting pull request', branch: 'topic', author: 'author', chain: 'RESTING', chain_why: 'round cap', state: 'OPEN', add: 1, rem: 0, at: 'now'},
], id => elements[id], {querySelectorAll: () => []}, s => String(s), () => 'now', () => 'no checks', () => 'dim', s => s, () => '', () => '', 'open', null, {},
  attention, s => s);
listHtml();
if (!elements.list.innerHTML.includes('Resting pull request') || !elements.list.innerHTML.includes('round cap')) {
  throw new Error('Needs Human hides a RESTING pull request or its recorded reason');
}
const closedElements = {q: {value: ''}, tools: {}, list: {}};
const closedListHtml = new Function('P', 'prs', '$', 'document', 'esc', 'ago', 'ck', 'vcls', 'low', 'tk', 'us', 'which', 'sel', 'seen', 'attention', 'blockerLabel',
  `${source}; return listHtml;`)({flt: {human: true}, sort: 'updated'}, [
  {n: 16, title: 'Closed policy hold', branch: 'old-topic', author: 'author', chain: 'POLICY-HOLD', chain_why: 'already closed', state: 'CLOSED', add: 1, rem: 0, at: 'now'}
], id => closedElements[id], {querySelectorAll: () => []}, s => String(s), () => 'now', () => 'no checks', () => 'dim', s => s, () => '', () => '', 'closed', null, {},
  attention, s => s);
closedListHtml();
if (closedElements.list.innerHTML.includes('Closed policy hold')) {
  throw new Error('Needs Human includes a closed policy hold without an actionable blocker');
}
console.log('PASS: Needs Human shows RESTING pull requests');
