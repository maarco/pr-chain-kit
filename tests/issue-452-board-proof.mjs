import {createServer} from 'node:http';
import {mkdtemp, readFile} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const pageHtml = await readFile(resolve(boardRoot, 'issues.html'), 'utf8');
const now = new Date().toISOString().slice(0, 19);
const cases = [
  {n: 101, title: 'Independently verified issue', why: 'independent verification did not reproduce the issue', labels: ['status/needs-repro'], retry: {on_issue_edit: false, on_main_change: false, auto_retry: false, retries_left: 0}, verification: {result: 'NOT REPRODUCED', attempt: 2, runs: 20, passed: 20, failed: 0}},
  {n: 102, title: 'Cannot reproduce without fingerprint', why: 'builder said: BLOCKED cannot reproduce', retry: {on_issue_edit: true, on_main_change: true, main_change_hours: 24, retries_left: 2, cooldown_seconds: 0}},
  {n: 103, title: 'Ruff failure', why: 'builder said: ruff check failed', retry: {on_issue_edit: false, on_main_change: false, main_change_hours: null, retries_left: 0, cooldown_seconds: 0}},
  {n: 104, title: 'Already built', why: '', retry: null},
];
const issues = cases.map(item => ({
  n: item.n, title: item.title, author: 'reporter', state: 'OPEN', reason: '', labels: item.labels || [], who: [], at: now,
  created: now, closed: null, prs: [], chain: item.n === 104 ? 'PR-OPENED' : 'BUILD-FAILED', chain_why: item.why,
  detail: {n: item.n, title: item.title, author: 'reporter', state: 'OPEN', labels: item.labels || [], who: [], at: now, created: now,
    url: `https://example.invalid/issues/${item.n}`, body: 'A seeded issue for the board proof.', thread: [], prs: [], tok: 0, usd: 0,
    milestone: '', chain: item.n === 104 ? {status: 'PR-OPENED', why: '', updated: now} : {
      status: 'BUILD-FAILED', why: item.why, updated: now, retry: item.retry, verification: item.verification,
    }},
}));
const proofScript = `<script>
const checkBoardProof=()=>{
 const header=document.querySelector('#dh');
 const verification=[...(header?.querySelectorAll('dl div')||[])].find(row=>row.querySelector('dt')?.textContent==='Verification');
 const text=verification?.querySelector('dd')?.textContent||'';
 const ok=header?.querySelector('h1 .num')?.textContent==='#101'&&text.includes('NOT REPRODUCED')&&text.includes('20 runs (20 passed, 0 failed)')&&header.textContent.includes('status/needs-repro')&&header.textContent.includes('will not retry this issue automatically');
 if(ok){document.body.dataset.proof='pass';clearInterval(boardProofTimer)}
};
const boardProofTimer=setInterval(checkBoardProof,50);
setTimeout(()=>{if(!document.body.dataset.proof)document.body.dataset.proof='fail'},4500);
</script>`;
const seededPage = pageHtml
  .replace('<script src="/cache.js">', '<script>localStorage.setItem("issues.prefs", JSON.stringify({flt: {failed: true}}));</script><script src="/cache.js">')
  .replace('</body></html>', `${proofScript}</body></html>`);

const server = createServer(async (req, res) => {
  const pathname = new URL(req.url, 'http://localhost').pathname;
  const send = (type, body) => { res.writeHead(200, {'content-type': type}); res.end(body); };
  if (pathname === '/issues') return send('text/html', seededPage);
  if (pathname === '/cache.js') return send('text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8')).replace('__BOARD_REPO_SCOPE__', '"example/repo"'));
  if (['/actions.js', '/runs.js', '/repo.js', '/upgrade.js'].includes(pathname)) {
    return send('text/javascript', await readFile(resolve(boardRoot, pathname.slice(1)), 'utf8'));
  }
  if (pathname === '/api/actions') return send('application/json', '[]');
  if (pathname === '/api/repo') return send('application/json', JSON.stringify({repo: 'example/repo', issues: 4, prs: 0}));
  if (pathname === '/api/issues') return send('application/json', JSON.stringify({state: 'open', issues, age: 0, warning: ''}));
  const detail = pathname.match(/^\/api\/issue\/(\d+)$/);
  if (detail) return send('application/json', JSON.stringify(issues.find(issue => issue.n === Number(detail[1]))?.detail || {error: 'missing issue'}));
  if (/^\/api\/issue\/\d+\/runs$/.test(pathname)) return send('application/json', JSON.stringify({runs: []}));
  return send('application/json', '{}');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const screenshot = process.argv[2] || resolve(root, 'docs/images/issue-452-verification.png');
const profile = await mkdtemp('/tmp/pc446-');
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode', `--user-data-dir=${profile}`,
  '--virtual-time-budget=6000', `--screenshot=${screenshot}`, '--dump-dom',
  `http://127.0.0.1:${server.address().port}/issues#101`,
], {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile, CHROMIUM_USER_FLAGS: ''}});
let output = '';
let errors = '';
browser.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
browser.stderr.setEncoding('utf8').on('data', chunk => { errors += chunk; });
try {
  const code = await new Promise((resolveExit, reject) => {
    const timer = setTimeout(() => { browser.kill('SIGTERM'); reject(new Error('browser proof timed out')); }, 20000);
    browser.on('error', error => { clearTimeout(timer); reject(error); });
    browser.on('exit', code => { clearTimeout(timer); resolveExit(code); });
  });
  if (code !== 0) throw new Error(`Chromium exited with ${code}: ${errors.slice(-800)}`);
  if (!output.includes('data-proof="pass"')) throw new Error(`Browser proof did not pass: ${output.includes('data-proof="fail"') ? 'seeded list or retry text did not render' : errors.slice(-800)}`);
  console.log(`PASS: issue verification board proof; screenshot saved: ${screenshot}`);
} finally {
  server.close();
  console.log(`Browser profile: ${profile}`);
}
