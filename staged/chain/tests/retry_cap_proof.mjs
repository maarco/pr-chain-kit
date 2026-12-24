// Render the board's real attention panel with a retry-capped PR and save a screenshot.
import { readFileSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';

const page = readFileSync('chain/board/prs.html', 'utf8');
const css = page.match(/<style>([\s\S]*?)<\/style>/)[1];
const attn = page.slice(page.indexOf('function attn(d)'), page.indexOf('\nfunction kv(', page.indexOf('function attn(d)')));
const fixture = {n: 42, state: 'OPEN', head: 'abc123456789', branch: 'fix-example', url: '#', issues: [{n: 1}], checks: {fail: 0}, labels: [], retry_capped: true, chain: {status: 'ERROR', head: 'abc123456789', why: 'GitHub API rate limited', retries: {abc123456789: 3}, chain_label_pending: 'chain/needs-person'}};
const html = `<style>${css}</style><div style="padding:30px;max-width:850px"><h1>Pull request #42</h1><div id="panel"></div></div><script>
const runMsg=null, runMore=12; const esc=x=>String(x), since=()=> 'just now';
${attn}
document.querySelector('#panel').innerHTML=attn(${JSON.stringify(fixture)});
</script>`;
const dir = mkdtempSync(join(tmpdir(), 'retry-proof-'));
try {
  const input = join(dir, 'proof.html');
  writeFileSync(input, html);
  const result = spawnSync('chromium', ['--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1100,700', `--screenshot=${resolve('retry-cap.png')}`, `file://${input}`], {encoding: 'utf8'});
  if (result.status !== 0) throw new Error(result.stderr);
  console.log('retry-cap.png saved');
} finally { rmSync(dir, {recursive: true, force: true}); }
