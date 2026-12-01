import fs from 'node:fs';
const page = fs.readFileSync(new URL('../board/prs.html', import.meta.url), 'utf8');
const source = page.slice(page.indexOf('function attn(d)'), page.indexOf('function kv('));
const attn = new Function('attention', 'blockerLabel', 'esc', 'since', `${source}; return attn;`)(
  /^(NEEDS-PERSON)$/, s => s, s => s, () => 'a moment ago');
const panel = attn({state: 'OPEN', head: 'samehead', n: 15, checks: {}, issues: [{n: 1}], url: 'https://example.test',
  chain: {status: 'NEEDS-PERSON', head: 'samehead', why: 'budget exceeded', updated: '2026-01-01'}});
if (!panel.includes('budget exceeded') || panel.includes('lifted STUCK twice') || panel.includes('filed design issue')) {
  throw new Error(`the panel invented an unrelated cause: ${panel}`);
}
console.log('PASS: NEEDS-PERSON does not invent a cause');
