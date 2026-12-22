import {createServer} from 'node:http';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, resolve} from 'node:path';
import {tmpdir} from 'node:os';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const pageHtml = await readFile(resolve(boardRoot, 'prs.html'), 'utf8');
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
const proofScript = `<script>
const boardProof=()=>{
 const row=document.querySelector('.row[data-n="647"]'),filter=document.querySelector('#tools a[data-f="human"]'),panel=document.querySelector('#det .at');
 const ok=row?.textContent.includes('Operator Stopped')&&row.textContent.includes('STOP file')&&filter?.classList.contains('on')&&
   panel?.textContent.includes('STOPPED')&&panel.textContent.includes('operator stop switch ended this chain run')&&panel.textContent.includes('Remove the STOP file');
 if(ok){document.body.dataset.proof='pass';clearInterval(boardProofTimer)}
};
const boardProofTimer=setInterval(boardProof,50);
setTimeout(()=>{if(!document.body.dataset.proof)document.body.dataset.proof='fail'},4500);
</script>`;
const seededPage = pageHtml
  .replace('<script src="/cache.js">', '<script>localStorage.setItem("prs.prefs", JSON.stringify({flt: {human: true}}));</script><script src="/cache.js">')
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
  '--virtual-time-budget=6000', `--screenshot=${screenshot}`, '--dump-dom',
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
  if (!output.includes('data-proof="pass"')) throw new Error(`Browser proof did not pass: ${output.includes('data-proof="fail"') ? 'STOPPED attention did not render' : errors.slice(-800)}`);
  console.log(`PASS: STOPPED appears in the pull-request attention panel; screenshot saved: ${screenshot.split(/[\\/]/).pop()}`);
} finally {
  clearTimeout(timeout);
  server.close();
  await rm(profile, {recursive: true, force: true});
}
