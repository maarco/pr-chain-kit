import fs from 'node:fs';

const page = fs.readFileSync(new URL('../board/prs.html', import.meta.url), 'utf8');
const source = page.slice(page.indexOf('function listHtml()'), page.indexOf('async function loadList'));
const elements = {q: {value: ''}, tools: {}, list: {}};
const listHtml = new Function('P', 'prs', '$', 'document', 'esc', 'ago', 'ck', 'vcls', 'low', 'tk', 'us', 'which', 'sel', 'seen', 'attention', 'blockerLabel',
  `${source}; return listHtml;`)({flt: {human: true}, sort: 'updated'}, [
  {n: 15, title: 'Resting pull request', branch: 'topic', author: 'author', chain: 'RESTING', chain_why: 'round cap', state: 'OPEN', add: 1, rem: 0, at: 'now'}
], id => elements[id], {querySelectorAll: () => []}, s => String(s), () => 'now', () => 'no checks', () => 'dim', s => s, () => '', () => '', 'open', null, {},
  /^(AWAIT-HUMAN|NEEDS-PERSON|STUCK|POLICY-HOLD|HOLD-UI|LAND-STOPPED|CI-TIMEOUT|ERROR|MAIN-MOVING|UI-FAILED)$/, s => s);
listHtml();
if (!elements.list.innerHTML.includes('Resting pull request')) throw new Error('Needs Human hides a RESTING pull request');
console.log('PASS: Needs Human shows RESTING pull requests');
