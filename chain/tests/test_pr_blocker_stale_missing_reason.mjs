import fs from 'node:fs';

const page = fs.readFileSync(new URL('../board/prs.html', import.meta.url), 'utf8');
const source = page.slice(page.indexOf('function attn(d)'), page.indexOf('function kv('));
const attn = new Function('attention', 'blockerLabel', 'esc', 'since', `${source}; return attn;`)(
  /^(POLICY-HOLD)$/, s => s, s => s, () => 'a moment ago');
for (const why of ['', undefined]) {
  const panel = attn({state: 'OPEN', head: 'newhead123456', n: 15, checks: {}, chain: {
    status: 'POLICY-HOLD', head: 'oldhead123456', why, updated: '2026-01-01T00:00:00Z'
  }});
  if (!panel.includes('Earlier Head') || !panel.includes('No reason recorded.')) {
    throw new Error(`stale detail omits missing-reason fallback for ${String(why)}: ${panel}`);
  }
}
console.log('PASS: stale detail shows a fallback for empty and missing reasons');
