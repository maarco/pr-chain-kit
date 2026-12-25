import {createServer} from 'node:http';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, extname, resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const pageHtml = await readFile(resolve(boardRoot, 'issues.html'), 'utf8');
const now = new Date().toISOString().slice(0, 19);
const issue = {
  n: 752,
  title: 'Ready bug needs reproduction details',
  author: 'reporter',
  state: 'OPEN',
  labels: ['bug', 'status/ready-for-agent', 'status/needs-repro'],
  who: [],
  at: now,
  created: now,
  closed: null,
  prs: [],
  chain: '',
  chain_why: '',
};
const issues = [issue];
const proofScript = `<script>
const checkBoardProof=()=>{
 const row=document.querySelector('.row[data-n="752"]');
 const visible=row?.querySelector('.s')?.textContent.includes('status/needs-repro');
 if(visible){document.body.dataset.proof='pass';clearInterval(boardProofTimer)}
};
const boardProofTimer=setInterval(checkBoardProof,50);
setTimeout(()=>{if(!document.body.dataset.proof)document.body.dataset.proof='fail'},4500);
</script>`;
const seededPage = pageHtml.replace('</body></html>', `${proofScript}</body></html>`);
const server = createServer(async (req, res) => {
  const pathname = new URL(req.url, 'http://localhost').pathname;
  const send = (type, body) => { res.writeHead(200, {'content-type': type}); res.end(body); };
  if (pathname === '/issues') return send('text/html', seededPage);
  if (pathname === '/cache.js') {
    return send('text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8'))
      .replace('__BOARD_REPO_SCOPE__', '"example/repo"'));
  }
  if (['/actions.js', '/runs.js', '/repo.js', '/upgrade.js'].includes(pathname)) {
    return send('text/javascript', await readFile(resolve(boardRoot, pathname.slice(1)), 'utf8'));
  }
  if (pathname === '/api/actions') return send('application/json', '[]');
  if (pathname === '/api/repo') return send('application/json', JSON.stringify({repo: 'example/repo', issues: 1, prs: 0}));
  if (pathname === '/api/issues') {
    return send('application/json', JSON.stringify({state: 'open', issues, age: 0, warning: ''}));
  }
  if (/^\/api\/issue\/\d+\/runs$/.test(pathname)) return send('application/json', JSON.stringify({runs: []}));
  return send('application/json', '{}');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const outputArg = process.argv[2];
const screenshot = outputArg
  ? resolve(outputArg, extname(outputArg) ? '' : 'issue-752-ready-bug-skipped.png')
  : resolve(root, 'docs/images/issue-752-ready-bug-skipped.png');
await mkdir(dirname(screenshot), {recursive: true});
const profile = await mkdtemp('/tmp/pc752-');
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode',
  `--user-data-dir=${profile}`, '--virtual-time-budget=6000', `--screenshot=${screenshot}`, '--dump-dom',
  `http://127.0.0.1:${server.address().port}/issues`,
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
  if (!output.includes('data-proof="pass"')) {
    throw new Error(`Skipped issue label did not render: ${output.includes('data-proof="fail"') ? 'proof timed out' : errors.slice(-800)}`);
  }
  console.log(`PASS: ready bug skip label renders on the issue board; screenshot saved: ${screenshot}`);
} finally {
  server.close();
  await rm(profile, {recursive: true, force: true});
}
