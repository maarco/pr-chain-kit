import { createServer } from 'node:http';
import { mkdtemp, mkdir, readFile, rm } from 'node:fs/promises';
import { dirname, extname, resolve } from 'node:path';
import { spawn } from 'node:child_process';

const root = resolve(import.meta.dirname, '..');
const source = await readFile(resolve(root, 'bin/pr-chain-board'), 'utf8');
const pageMatch = source.match(/PAGE = r"""([\s\S]*?)"""/);
if (!pageMatch) throw new Error('could not find the board page in bin/pr-chain-board');
const pageHtml = pageMatch[1].replaceAll('__BUILD__', 'issue-927-proof');
const proofScript = `<style>*{animation-duration:0s!important;transition-duration:0s!important}</style><script>
const check=()=>{if(document.querySelector('#meta')?.textContent.includes('Computer busy waits 2'))document.body.dataset.proof='pass'};
new MutationObserver(check).observe(document.querySelector('#meta'),{childList:true,subtree:true,characterData:true});
check();setTimeout(()=>{if(!document.body.dataset.proof)document.body.dataset.proof='fail'},5000);
</script>`;
const checkHtml = pageHtml.replace('</body></html>', `${proofScript}</body></html>`);
const apiState = {
  now: '12:00:00', loop_on: true, chain_on: false, stop: false, steps: [], current: null,
  queue: [], pick_age: 0, threads: 1, processes: [], tok: { today: 0, usd: null, runs: 0, missing: 0 },
  problems: [], ended: [], drift_today: 0, live: [], lanes: [], build_lanes: [], computer_busy_waits: 2,
};
const server = createServer(async (req, res) => {
  const pathname = new URL(req.url, 'http://127.0.0.1').pathname;
  const send = (type, body) => { res.writeHead(200, { 'content-type': type }); res.end(body); };
  if (pathname === '/') return send('text/html; charset=utf-8', checkHtml);
  if (pathname === '/three/three.module.js') {
    return send('text/javascript', await readFile(resolve(root, 'vendor/three/three.module.js')));
  }
  if (['/repo.js', '/actions.js', '/upgrade.js'].includes(pathname)) {
    return send('text/javascript', await readFile(resolve(root, `chain/board/${pathname.slice(1)}`)));
  }
  if (pathname === '/cache.js') {
    const cache = (await readFile(resolve(root, 'chain/board/cache.js'), 'utf8'))
      .replace('__BOARD_REPO_SCOPE__', JSON.stringify('fixture/repo'));
    return send('text/javascript', cache);
  }
  if (pathname === '/api/state') return send('application/json', JSON.stringify(apiState));
  if (pathname === '/api/repo') return send('application/json', JSON.stringify({ repo: 'fixture/repo', prs: 0, issues: 0 }));
  if (pathname === '/api/prs') return send('application/json', JSON.stringify({ prs: [] }));
  if (pathname === '/api/issues') return send('application/json', JSON.stringify({ issues: [] }));
  if (pathname === '/api/activity') {
    const hours = Array.from({ length: 24 }, (_, i) => ({ at: `${i}:00`, merged: 0, issues_started: 0, pr_runs: 0, issues_estimated: 0 }));
    return send('application/json', JSON.stringify({ hours, merges_available: true, merges_age: 0 }));
  }
  if (pathname === '/api/actions') return send('application/json', '[]');
  if (pathname === '/api/batch') return send('application/json', JSON.stringify({ open: null, ready: [], recent: [] }));
  return send('application/json', '{}');
});

await new Promise((done) => server.listen(0, '127.0.0.1', done));
const outputArg = process.argv[2];
const output = outputArg ? resolve(outputArg) : resolve(root, 'docs/images');
const screenshot = output.endsWith('.png') ? output : resolve(output, 'issue-927-busy-waits.png');
await mkdir(dirname(screenshot), { recursive: true });
const profile = await mkdtemp('/tmp/issue-927-board-proof-');
let stdout = '';
let stderr = '';
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode',
  `--user-data-dir=${profile}`, '--virtual-time-budget=6000', `--screenshot=${screenshot}`, '--dump-dom',
  `http://127.0.0.1:${server.address().port}/`,
], { stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, HOME: profile, TMPDIR: profile } });
browser.stdout.setEncoding('utf8').on('data', (chunk) => { stdout += chunk; });
browser.stderr.setEncoding('utf8').on('data', (chunk) => { stderr += chunk; });
try {
  const code = await new Promise((done, reject) => {
    browser.on('error', reject);
    browser.on('exit', done);
  });
  if (code !== 0) throw new Error(`Chromium exited with ${code}: ${stderr.slice(-1200)}`);
  if (!stdout.includes('data-proof="pass"')) {
    throw new Error(`the busy-wait count did not render: ${stdout.includes('data-proof="fail"') ? 'proof timed out' : stderr.slice(-1200)}`);
  }
  console.log(`PASS: board shows two computer-busy waits; screenshot saved: ${screenshot}`);
} finally {
  server.close();
  await rm(profile, { recursive: true, force: true });
}
