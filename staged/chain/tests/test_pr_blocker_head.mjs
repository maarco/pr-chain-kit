import fs from 'node:fs';

const page = fs.readFileSync(new URL('../board/prs.html', import.meta.url), 'utf8');
const source = page.slice(page.indexOf('function attn(d)'), page.indexOf('function kv('));
const attn = new Function('attention', 'blockerLabel', 'esc', 'since', `${source}; return attn;`)(
  /^(AWAIT-HUMAN|NEEDS-PERSON|STUCK|POLICY-HOLD|HOLD-UI|LAND-STOPPED|CI-TIMEOUT|ERROR|MAIN-MOVING|UI-FAILED)$/,
  s => s, s => s, () => 'a moment ago');
const panel = attn({state: 'OPEN', head: 'newhead123456', n: 15, checks: {}, issues: [], chain: {
  status: 'NEEDS-PERSON', head: 'oldhead123456', why: 'stuck after repeat pushes', updated: '2026-01-01T00:00:00Z', round: 3
}});
if (!panel.includes('Earlier Head')) throw new Error(`stale NEEDS-PERSON detail was rendered as current: ${panel}`);
console.log('PASS: stale NEEDS-PERSON detail is labeled Earlier Head');
