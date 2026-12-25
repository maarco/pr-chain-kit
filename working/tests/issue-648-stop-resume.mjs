import {createServer} from 'node:http';
import {mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const source = await readFile(resolve(root, 'bin/pr-chain-board'), 'utf8');
const match = source.match(/^PAGE = r"""([\s\S]*?)\n"""/m);
if (!match) throw new Error('could not read the board page');
const page = match[1].replaceAll('__BUILD__', 'issue-648-proof');
const proofScript = `<script>(async()=>{try{const until=Date.now()+5000;let button;while(Date.now()<until){button=document.querySelector('.meta button[onclick="startLoop(this)"]');if(button)break;await new Promise(resolve=>setTimeout(resolve,50))}if(!button)throw Error('Resume Loop button was not rendered');button.click();while(Date.now()<until&&document.querySelector('.meta .warn'))await new Promise(resolve=>setTimeout(resolve,50));document.body.dataset.proof=document.querySelector('.meta .warn')?'fail':'pass'}catch(e){document.body.dataset.proof='fail';document.body.dataset.reason=e.message}})()</script>`;
let stop = true;
let resumeCalls = 0;
const state = () => ({
  now: '12:00:00', loop_on: true, chain_on: false, stop, steps: [], log: [], current: null, queue: [],
  pick_age: 0, threads: 1, processes: [], loop_command: 'pr-chain-loop', building: null, drift_today: 0,
  tok: {today: 0, usd: 0, runs: 0, missing: 0}, github_paused_until: null, ended: [], problems: [], lanes: [],
});
const server = createServer(async (req, res) => {
  const path = new URL(req.url, 'http://localhost').pathname;
  const send = (status, type, body) => { res.writeHead(status, {'content-type': type}); res.end(body); };
  if (path === '/' || path === '/verify') return send(200, 'text/html', path === '/verify' ? page.replace('</body></html>', `${proofScript}</body></html>`) : page);
  if (path === '/repo.js' || path === '/actions.js') return send(200, 'text/javascript', await readFile(resolve(boardRoot, path.slice(1)), 'utf8'));
  if (path === '/cache.js') return send(200, 'text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8')).replace('__BOARD_REPO_SCOPE__', '"example/repo"'));
  if (path === '/api/state') return send(200, 'application/json', JSON.stringify(state()));
  if (path === '/api/loop' && req.method === 'POST') {
    resumeCalls++;
    stop = false;
    return send(200, 'application/json', JSON.stringify({saved: 'loop already running; stop request cleared'}));
  }
  if (path === '/api/actions') return send(200, 'application/json', '[]');
  if (path === '/api/prs') return send(200, 'application/json', JSON.stringify({state: 'open', prs: [], age: 0}));
  if (path === '/api/issues') return send(200, 'application/json', JSON.stringify({state: 'open', issues: [], age: 0}));
  if (path === '/api/activity') return send(200, 'application/json', JSON.stringify({hours: []}));
  if (path === '/api/batch') return send(200, 'application/json', JSON.stringify({open: null, ready: [], recent: []}));
  if (path === '/api/repo') return send(200, 'application/json', JSON.stringify({repo: 'example/repo', issues: 0, prs: 0}));
  return send(404, 'text/plain', 'not found');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const screenshot = resolve(process.argv[2] || resolve(root, 'docs/images/issue-648-stop-resume.png'));
const profile = await mkdtemp('/tmp/pc648-');
const launch = args => new Promise((resolveBrowser, reject) => {
  const browser = spawn(process.env.CHROMIUM || 'chromium', [
    '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode',
    `--user-data-dir=${profile}`, ...args,
  ], {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile}});
  let output = '';
  let errors = '';
  browser.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
  browser.stderr.setEncoding('utf8').on('data', chunk => { errors += chunk; });
  browser.on('error', reject);
  browser.on('exit', code => code === 0 ? resolveBrowser(output) : reject(new Error(`Chromium exited with ${code}: ${errors.slice(-800)}`)));
});
try {
  const url = `http://127.0.0.1:${server.address().port}`;
  await launch(['--virtual-time-budget=3000', `--screenshot=${screenshot}`, `${url}/`]);
  const output = await launch(['--virtual-time-budget=7000', '--dump-dom', `${url}/verify`]);
  if (!output.includes('data-proof="pass"')) throw new Error(`running-loop resume proof failed: ${output.match(/data-reason="([^"]*)"/)?.[1] || 'STOP stayed visible'}`);
  if (resumeCalls !== 1 || stop) throw new Error('Resume Loop did not clear the staged stop request');
  console.log(`PASS running-loop resume proof; screenshot saved: ${screenshot}`);
} finally {
  server.close();
  await rm(profile, {recursive: true, force: true});
}
