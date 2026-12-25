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
const stale = attn({state: 'OPEN', head: 'newhead123456', n: 15, checks: {}, url: 'https://example.test',
  chain: {status: 'NEEDS-PERSON', head: 'oldhead123456', why: 'stuck after repeat pushes', updated: '2026-01-01'}});
if (!stale.includes('Earlier Head') || /Remove the label|does not run again until the label is removed/i.test(stale)) {
  throw new Error(`stale NEEDS-PERSON detail suggests a current-head action: ${stale}`);
}
console.log('PASS: NEEDS-PERSON does not invent a cause');
