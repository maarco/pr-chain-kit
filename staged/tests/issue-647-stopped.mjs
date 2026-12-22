import {createServer} from 'node:http';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, resolve} from 'node:path';
import {tmpdir} from 'node:os';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const pageHtml = await readFile(resolve(boardRoot, 'prs.html'), 'utf8');
const attentionMatch = pageHtml.match(/const attention=(\/\^.*?\/);/);
if (!attentionMatch) throw new Error('Pull-request attention matcher is missing');
const attention = new Function(`return ${attentionMatch[1]}`)();
const labelStart = pageHtml.indexOf('const blockerLabel=s=>');
const labelEnd = pageHtml.indexOf(';', labelStart) + 1;
const blockerLabel = new Function(`${pageHtml.slice(labelStart, labelEnd)}; return blockerLabel;`)();
const attnSource = pageHtml.slice(pageHtml.indexOf('function attn(d)'), pageHtml.indexOf('function kv('));
const attn = new Function('attention', 'blockerLabel', 'esc', 'since', `${attnSource}; return attn;`)(
  attention, blockerLabel, value => String(value), () => 'just now');
const panel = attn({state: 'OPEN', head: 'a'.repeat(40), n: 647, checks: {}, issues: [], chain: {
  status: 'STOPPED', head: 'a'.repeat(40), why: 'STOP file', updated: '2026-12-22T00:00:00Z', round: 1,
}});
if (!panel.includes('Operator Stopped') || !panel.includes('operator stop switch ended this chain run') || !panel.includes('Remove the STOP file')) {
  throw new Error(`STOPPED attention detail did not explain the operator hold: ${panel}`);
}
const recoveredPanel = attn({state: 'OPEN', head: 'b'.repeat(40), n: 648, checks: {}, issues: [], chain: {
  status: 'STOPPED', head: 'b'.repeat(40), why: 'doctor: the chain process is gone (killed or stopped); free for the next run', updated: '2026-12-22T00:00:00Z', round: 1,
}});
if (recoveredPanel.includes('Operator Stopped') || recoveredPanel.includes('operator stop switch ended this chain run') ||
    recoveredPanel.includes('Remove the STOP file') || !recoveredPanel.includes('doctor: the chain process is gone')) {
  throw new Error(`non-operator STOPPED attention detail was misclassified: ${recoveredPanel}`);
}
const now = new Date().toISOString().slice(0, 19);
const head = 'a'.repeat(40);
const pr = {
  n: 647, title: 'Operator stopped example', author: 'author', branch: 'operator-stop', base: 'main',
  head, state: 'OPEN', draft: false, add: 1, rem: 0, at: now, labels: [], issues: [], checks: {},
  url: 'https://example.invalid/pull/647', created: now, updated: now, thread: [], files: [],
  chain: {status: 'STOPPED', why: 'STOP file', updated: now, head, round: 1},
};
const row = {
  n: pr.n, title: pr.title, author: pr.author, branch: pr.branch, state: pr.state, draft: pr.draft,
  add: pr.add, rem: pr.rem, at: now, head, chain: 'STOPPED', chain_why: 'STOP file', chain_head: head,
};
const listCache = JSON.stringify({state: 'open', prs: [row], age: 0, warning: ''});
const detailCache = JSON.stringify(pr);
const proofScript = `<script>
const boardProof=()=>{
 const row=document.querySelector('.row[data-n="647"]'),filter=document.querySelector('#tools a[data-f="human"]');
 const ok=row?.textContent.includes('Operator Stopped')&&row.textContent.includes('STOP file')&&filter?.classList.contains('on')&&
   document.querySelector('#list .blocker')?.textContent.includes('Operator Stopped');
 document.body.dataset.proofDetails=[row?.textContent,filter?.className].join(' | ');
 if(ok){document.body.dataset.proof='pass';clearInterval(boardProofTimer)}
};
const boardProofTimer=setInterval(boardProof,50);
setTimeout(()=>{if(!document.body.dataset.proof)document.body.dataset.proof='fail'},8000);
</script>`;
const seededPage = pageHtml
  .replace('<script src="/cache.js">', `<script>
localStorage.setItem('prs.prefs', JSON.stringify({flt: {human: true}}));
sessionStorage.setItem('pr-chain.cache.example/repo.prs:list:open', ${JSON.stringify(listCache)});
sessionStorage.setItem('pr-chain.cache.example/repo.pr:647', ${JSON.stringify(detailCache)});
</script><script src="/cache.js">`)
  .replace('</body></html>', `${proofScript}</body></html>`);

const server = createServer(async (req, res) => {
  const pathname = new URL(req.url, 'http://localhost').pathname;
  const send = (type, body) => { res.writeHead(200, {'content-type': type}); res.end(body); };
  if (pathname === '/prs') return send('text/html', seededPage);
  if (pathname === '/cache.js') return send('text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8')).replace('__BOARD_REPO_SCOPE__', '"example/repo"'));
  if (['/actions.js', '/runs.js', '/repo.js', '/upgrade.js'].includes(pathname)) {
    return send('text/javascript', await readFile(resolve(boardRoot, pathname.slice(1)), 'utf8'));
  }
  if (pathname === '/api/actions') return send('application/json', '[]');
  if (pathname === '/api/repo') return send('application/json', JSON.stringify({repo: 'example/repo', issues: 0, prs: 1}));
  if (pathname === '/api/prs') return send('application/json', JSON.stringify({state: 'open', prs: [row], age: 0, warning: ''}));
  if (pathname === '/api/pr/647') return send('application/json', JSON.stringify(pr));
  if (pathname === '/api/pr/647/runs') return send('application/json', JSON.stringify({runs: []}));
  return send('application/json', '{}');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const screenshot = process.argv[2] || resolve(tmpdir(), 'pr-chain-issue-647-stopped.png');
await mkdir(dirname(screenshot), {recursive: true});
const profile = await mkdtemp('/tmp/pc647-');
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode', `--user-data-dir=${profile}`,
  '--virtual-time-budget=10000', `--screenshot=${screenshot}`, '--dump-dom',
  `http://127.0.0.1:${server.address().port}/prs#647`,
], {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile, CHROMIUM_USER_FLAGS: ''}});
let output = '';
let errors = '';
browser.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
browser.stderr.setEncoding('utf8').on('data', chunk => { errors += chunk; });
const timeout = setTimeout(() => browser.kill('SIGKILL'), 15000);
try {
  const code = await new Promise((resolveExit, reject) => {
    browser.on('error', reject);
    browser.on('exit', resolveExit);
  });
  if (code !== 0) throw new Error(`Chromium exited with ${code}: ${errors.slice(-800)}`);
  if (!output.includes('data-proof="pass"')) throw new Error(`Browser proof did not pass: ${output.match(/data-proof-details="([^"]*)"/)?.[1] || errors.slice(-800)}`);
  console.log(`PASS: STOPPED appears in the pull-request attention panel; screenshot saved: ${screenshot.split(/[\\/]/).pop()}`);
} finally {
  clearTimeout(timeout);
  server.close();
  await rm(profile, {recursive: true, force: true});
}
