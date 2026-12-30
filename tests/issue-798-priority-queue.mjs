import {createServer} from 'node:http';
import {mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const source = await readFile(resolve(root, 'bin/pr-chain-board'), 'utf8');
const match = source.match(/^PAGE = r"""([\s\S]*?)\n"""/m);
if (!match) throw new Error('could not read the board page');
const page = match[1].replaceAll('__BUILD__', 'issue-798-proof');
const proofScript = `<script>
const checkQueueProof=()=>{
 const row=document.querySelector('#queue tr.next');
 const text=row?.textContent||'';
 const ok=text.includes('after 2 urgent issues (#20, #21)');
 if(ok){document.body.dataset.proof='pass';clearInterval(boardProofTimer)}
};
const boardProofTimer=setInterval(checkQueueProof,50);
setTimeout(()=>{if(!document.body.dataset.proof)document.body.dataset.proof='fail'},5000);
</script>`;
const seededPage = page.replace('</body></html>', `${proofScript}</body></html>`);
const state = {
  now: '12:00:00', loop_on: true, chain_on: false, stop: false, steps: [], log: [], current: null,
  queue: [{pr: 7, size: 12, state: 'CLEAN', ui: false, author: 'builder', owner: 'FREE'}],
  issue_ahead_pr: 7, issue_ahead: [20, 21], pick_age: 0, threads: 1, processes: [],
  loop_command: 'pr-chain-loop', building: null, drift_today: 0,
  tok: {today: 0, usd: 0, runs: 0, missing: 0}, github_paused_until: null, ended: [], problems: [], lanes: [],
};
const server = createServer(async (req, res) => {
  const path = new URL(req.url, 'http://localhost').pathname;
  const send = (status, type, body) => { res.writeHead(status, {'content-type': type}); res.end(body); };
  if (path === '/' || path === '/verify') return send(200, 'text/html', seededPage);
  if (path === '/repo.js' || path === '/actions.js') return send(200, 'text/javascript', await readFile(resolve(boardRoot, path.slice(1)), 'utf8'));
  if (path === '/cache.js') return send(200, 'text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8'))
    .replace('__BOARD_REPO_SCOPE__', '"example/repo"'));
  if (path === '/three/three.module.js') return send(200, 'text/javascript', await readFile(resolve(root, 'vendor/three/three.module.js'), 'utf8'));
  if (path === '/api/state') return send(200, 'application/json', JSON.stringify(state));
  if (path === '/api/actions') return send(200, 'application/json', '[]');
  if (path === '/api/prs') return send(200, 'application/json', JSON.stringify({state: 'open', prs: [], age: 0}));
  if (path === '/api/issues') return send(200, 'application/json', JSON.stringify({state: 'open', issues: [], age: 0}));
  if (path === '/api/activity') return send(200, 'application/json', JSON.stringify({hours: []}));
  if (path === '/api/batch') return send(200, 'application/json', JSON.stringify({open: null, ready: [], recent: []}));
  if (path === '/api/repo') return send(200, 'application/json', JSON.stringify({repo: 'example/repo', issues: 0, prs: 0}));
  return send(404, 'text/plain', 'not found');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const screenshot = resolve(process.argv[2] || resolve(root, 'docs/images/issue-798-priority-queue.png'));
const profile = await mkdtemp('/tmp/pc798-');
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode',
  `--user-data-dir=${profile}`, '--virtual-time-budget=7000', `--screenshot=${screenshot}`, '--dump-dom',
  `http://127.0.0.1:${server.address().port}/verify`,
], {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile,
  XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile, CHROMIUM_USER_FLAGS: ''}});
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
  if (!output.includes('data-proof="pass"')) throw new Error(`Urgent issue count did not render: ${errors.slice(-800)}`);
  console.log(`PASS: board shows the two urgent issues ahead of PR #7; screenshot saved: ${screenshot.split(/[\\/]/).pop()}`);
} finally {
  server.close();
  await rm(profile, {recursive: true, force: true});
}
