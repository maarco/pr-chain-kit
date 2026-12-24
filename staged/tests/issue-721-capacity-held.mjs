import {mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const source = await readFile(resolve(root, 'bin/pr-chain-board'), 'utf8');
const page = source.match(/^PAGE = r"""([\s\S]*?)"""/m)?.[1];
if (!page) throw new Error('could not read the Board page template');
const css = page.match(/<style>([\s\S]*?)<\/style>/)?.[1];
if (!css) throw new Error('could not read the Board styles');
const showProblems = page.match(/^\s*\$\('problems-panel'\)\.hidden=.*$/m)?.[0];
const paintProblems = page.match(/^\s*\$\('problems'\)\.innerHTML=.*$/m)?.[0];
if (!showProblems || !paintProblems) throw new Error('could not read the Board Problems renderer');
const problem = {
  kind: 'capacity-held',
  what: 'All 12 focus slots are held by claims with stale heartbeats; pending effects remain unresolved: PR #3033 (stage-comment)',
  action: 'reconcile the pending effects before capacity can be released',
};
const script = `<script>
const s={problems:${JSON.stringify([problem])}};
const $=id=>document.getElementById(id),esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
${showProblems}
${paintProblems}
document.body.dataset.proof=$('problems').textContent.includes('All 12 focus slots')&&$('problems').textContent.includes('stage-comment')?'pass':'fail';
</script>`;
const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>${css}
main{max-width:1020px;min-height:0;padding:32px 40px;display:block}.grid{display:block!important}.side{display:block!important;max-width:940px}
#problems-panel{display:block!important}
</style></head><body><main><div class="grid"><div class="side"><div id="problems-panel"><h2>Problems</h2><div id="problems"></div></div></div></div></main>${script}</body></html>`;
const screenshot = process.argv[2] || resolve(root, 'docs/images/issue-721-capacity-held.png');
const profile = await mkdtemp('/tmp/pc721-');
const server = await import('node:http').then(({createServer}) => createServer((req, res) => {
  if (req.url === '/') {
    res.writeHead(200, {'content-type': 'text/html; charset=utf-8'});
    res.end(html);
    return;
  }
  res.writeHead(404);
  res.end();
}));
await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1100,260',
  `--user-data-dir=${profile}`, `--screenshot=${screenshot}`, '--dump-dom',
  `http://127.0.0.1:${server.address().port}/`,
], {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile}});
let output = '';
let errors = '';
browser.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
browser.stderr.setEncoding('utf8').on('data', chunk => { errors += chunk; });
try {
  const code = await new Promise((resolveExit, reject) => {
    browser.on('error', reject);
    browser.on('exit', resolveExit);
  });
  if (code !== 0) throw new Error(`Chromium exited with ${code}: ${errors.slice(-800)}`);
  if (!output.includes('data-proof="pass"')) {
    throw new Error(`Board capacity proof did not render: ${errors.slice(-800)}`);
  }
  console.log(`PASS: stale pending capacity is visible on the Board; screenshot saved: ${screenshot}`);
} finally {
  server.close();
  await rm(profile, {recursive: true, force: true});
}
