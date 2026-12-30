import {createServer} from 'node:http';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const pageHtml = await readFile(resolve(boardRoot, 'issues.html'), 'utf8');
const proofScript = `<script>
const checkBoardProof=()=>{
 const list=document.querySelector('#list'),listError=list?.querySelector('[role="alert"]');
 const banner=document.querySelector('#meta')?.textContent||'';
 const ok=window.innerWidth===390&&banner.includes('Fixture board request failed')&&
  listError?.textContent.includes('Fixture board request failed')&&
  !list.textContent.includes('Loading issues from GitHub…');
 if(ok){document.body.dataset.proof='pass';clearInterval(boardProofTimer)}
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
  if (pathname === '/api/repo') return send('application/json', JSON.stringify({repo: 'example/repo', issues: 0, prs: 0}));
  if (pathname === '/api/issues') {
    return send('application/json', JSON.stringify({error: 'Fixture board request failed'}));
  }
  return send('application/json', '{}');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const screenshot = resolve(process.argv[2] || resolve(root, 'docs/images/issue-1022-api-error-mobile-dark.png'));
await mkdir(dirname(screenshot), {recursive: true});
const profile = await mkdtemp('/tmp/pc1022-');
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=390,844', '--force-dark-mode',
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
    throw new Error(`API error list proof did not pass: ${output.includes('data-proof="fail"') ? 'list error state did not render' : errors.slice(-800)}`);
  }
  console.log(`PASS: issue API errors render in the mobile issue list; screenshot saved: ${screenshot.split(/[\\/]/).pop()}`);
} finally {
  server.close();
  await rm(profile, {recursive: true, force: true});
}
