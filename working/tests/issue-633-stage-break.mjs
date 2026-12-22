import {createServer} from 'node:http';
import {mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const boardSource = await readFile(resolve(root, 'bin/pr-chain-board'), 'utf8');
const page = boardSource.match(/^PAGE = r"""([\s\S]*?)"""/m)?.[1];
if (!page) throw new Error('Could not extract the board page from bin/pr-chain-board');

let retryRequests = 0;
const requests = [];
const retryKey = '633abcde12345678';
const state = {
  loop_on: true, chain_on: false, threads: 1, processes: [], queue: [], ended: [], log: [],
  tok: {today: 0, usd: 0, runs: 0, missing: 0}, live: [], lanes: [], now: 'proof', drift_today: 0,
  problems: [{kind: 'stage-broken', key: retryKey, what: 'Review is paused: same machine-caused reason on PRs #101, #102, and #103', action: 'Retry one item now'}],
};
const proofScript = `<script>
const proofTimer=setInterval(async()=>{
 const button=document.querySelector('.stage-retry');
 if(!button)return;
 clearInterval(proofTimer);
 if(!button.textContent.includes('Retry one item now')||!button.closest('tr')?.textContent.includes('PRs #101, #102, and #103')){document.body.dataset.proof='bad-row';return}
 button.click();
 await new Promise(resolve=>setTimeout(resolve,150));
 document.body.dataset.proof=button.disabled&&button.textContent==='Retry queued'?'pass':'bad-click';
},50);
setTimeout(()=>{if(!document.body.dataset.proof)document.body.dataset.proof='no-button'},5000);
</script>`;
const proofPage = page.replace('__BUILD__', '633-proof')
  .replace('</body></html>', `${proofScript}</body></html>`);

const server = createServer(async (req, res) => {
  const pathname = new URL(req.url, 'http://localhost').pathname;
  requests.push(`${req.method} ${pathname}`);
  const send = (type, body) => { res.writeHead(200, {'content-type': type}); res.end(body); };
  if (req.method === 'POST' && pathname === '/api/stage-breaks/retry') {
    let raw = '';
    for await (const chunk of req) raw += chunk;
    const body = JSON.parse(raw || '{}');
    if (body.key !== retryKey) { res.writeHead(400, {'content-type': 'application/json'}); res.end(JSON.stringify({error: 'wrong key'})); return; }
    retryRequests++;
    return send('application/json', JSON.stringify({saved: 'Retry queued for Review on pr #101'}));
  }
  if (pathname === '/') return send('text/html', proofPage);
  if (pathname === '/api/state') return send('application/json', JSON.stringify(state));
  if (pathname === '/api/prs' || pathname === '/api/issues') return send('application/json', JSON.stringify({prs: [], issues: []}));
  if (pathname === '/api/actions') return send('application/json', '[]');
  if (pathname === '/api/batch') return send('application/json', JSON.stringify({open: null, ready: [], recent: []}));
  if (pathname === '/api/activity') return send('application/json', JSON.stringify({hours: []}));
  if (pathname.endsWith('.js')) {
    try {
      let script = await readFile(resolve(boardRoot, pathname.slice(1)), 'utf8');
      if (pathname === '/cache.js') script = script.replace('__BOARD_REPO_SCOPE__', '"example/repo"');
      return send('text/javascript', script);
    }
    catch { res.writeHead(404); res.end(); return; }
  }
  res.writeHead(404); res.end();
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const screenshot = process.argv[2] || resolve(root, 'docs/images/633-stage-break.png');
const profile = await mkdtemp('/tmp/pc633-');
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode',
  `--user-data-dir=${profile}`, '--virtual-time-budget=6000', `--screenshot=${screenshot}`, '--dump-dom',
  `http://127.0.0.1:${server.address().port}/`,
], {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile, CHROMIUM_USER_FLAGS: ''}});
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
  if (!output.includes('data-proof="pass"')) throw new Error(`Browser proof did not pass: ${errors.slice(-800)}\nRequests: ${requests.join(', ')}\n${output.slice(-1800)}`);
  if (retryRequests !== 1) throw new Error(`Expected one retry request, saw ${retryRequests}`);
  console.log(`PASS: stage-break board proof; screenshot saved: ${screenshot}`);
} finally {
  server.close();
  await rm(profile, {recursive: true, force: true});
}
