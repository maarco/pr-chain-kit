import {createServer} from 'node:http';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const targets = [
  {path: '/issues', page: 'issues.html', label: 'issue', loading: 'Loading issues from GitHub…', api: '/api/issues', collection: 'issues'},
  {path: '/prs', page: 'prs.html', label: 'pull request', loading: 'Loading pull requests from GitHub…', api: '/api/prs', collection: 'prs'},
];
const proofScript = target => `<script>
const proofTarget=${JSON.stringify(target.api)};
const runBoardProof=async()=>{
 const stale=loadList();
 let held=false;
 const deadline=Date.now()+2000;
 while(Date.now()<deadline){
  held=await (await fetch('/proof/held?target='+encodeURIComponent(proofTarget))).json();
  if(held)break;
  await new Promise(resolve=>setTimeout(resolve,10));
 }
 if(!held)throw Error('older list response was not held');
 await loadList(true);
 const errorVisible=()=>{
  const listError=document.querySelector('#list [role="alert"]');
  const banner=document.querySelector('#meta')?.textContent||'';
  return banner.includes('Fixture newer request failed')&&listError?.textContent.includes('Fixture newer request failed');
 };
 if(!errorVisible())throw Error('newer request error did not render');
 await fetch('/proof/release?target='+encodeURIComponent(proofTarget));
 await stale;
 const list=document.querySelector('#list');
 const ok=window.matchMedia('(max-width:520px)').matches&&errorVisible()&&!list.textContent.includes(${JSON.stringify(target.loading)});
 if(!ok)throw Error('older success cleared the newer request error');
 document.body.dataset.proof='pass';
};
runBoardProof().catch(error=>{
 document.body.dataset.proof='fail';
 document.body.dataset.proofMessage=error.message;
});
setTimeout(()=>{if(!document.body.dataset.proof){document.body.dataset.proof='fail';document.body.dataset.proofMessage='list response race did not finish'}},4500);
</script>`;
const pages = new Map();
for (const target of targets) {
  const html = await readFile(resolve(boardRoot, target.page), 'utf8');
  const withoutInitialLoad = html.replace('BoardActions.load(listHtml);loadList();fromHash();detHtml();', 'BoardActions.load(listHtml);fromHash();detHtml();');
  pages.set(target.path, withoutInitialLoad.replace('</body></html>', `${proofScript(target)}</body></html>`));
}
const listRequests = new Map();
const heldResponses = new Map();
const server = createServer(async (req, res) => {
  const requestUrl = new URL(req.url, 'http://localhost');
  const pathname = requestUrl.pathname;
  const send = (type, body) => { res.writeHead(200, {'content-type': type}); res.end(body); };
  if (pages.has(pathname)) return send('text/html', pages.get(pathname));
  if (pathname === '/cache.js') {
    return send('text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8'))
      .replace('__BOARD_REPO_SCOPE__', '"example/repo"'));
  }
  if (['/actions.js', '/runs.js', '/repo.js', '/upgrade.js'].includes(pathname)) {
    return send('text/javascript', await readFile(resolve(boardRoot, pathname.slice(1)), 'utf8'));
  }
  if (pathname === '/api/actions') return send('application/json', '[]');
  if (pathname === '/api/repo') return send('application/json', JSON.stringify({repo: 'example/repo', issues: 0, prs: 0}));
  if (pathname === '/proof/held') {
    return send('application/json', JSON.stringify(heldResponses.has(requestUrl.searchParams.get('target'))));
  }
  if (pathname === '/proof/release') {
    const target = requestUrl.searchParams.get('target');
    const release = heldResponses.get(target);
    if (release) {
      heldResponses.delete(target);
      release();
    }
    return send('application/json', '{}');
  }
  if (pathname === '/api/issues' || pathname === '/api/prs') {
    const count = (listRequests.get(pathname) || 0) + 1;
    listRequests.set(pathname, count);
    if (count === 1) {
      const collection = pathname === '/api/issues' ? 'issues' : 'prs';
      const body = JSON.stringify({state: requestUrl.searchParams.get('state'), age: 1, [collection]: []});
      return new Promise(resolveResponse => {
        heldResponses.set(pathname, () => {
          send('application/json', body);
          resolveResponse();
        });
      });
    }
    return send('application/json', JSON.stringify({error: 'Fixture newer request failed'}));
  }
  return send('application/json', '{}');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const screenshot = resolve(process.argv[2] || resolve(root, 'docs/images/issue-1022-api-error-mobile-dark.png'));
await mkdir(dirname(screenshot), {recursive: true});
const failures = [];
try {
  for (const [index, target] of targets.entries()) {
    const profile = await mkdtemp('/tmp/pc1022-');
    const browserArgs = [
      '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=390,844', '--force-device-scale-factor=1', '--force-dark-mode',
      `--user-data-dir=${profile}`, '--virtual-time-budget=6000', '--dump-dom',
    ];
    if (index === 0) browserArgs.push(`--screenshot=${screenshot}`);
    browserArgs.push(`http://127.0.0.1:${server.address().port}${target.path}`);
    const browser = spawn(process.env.CHROMIUM || 'chromium', browserArgs, {
      stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile,
        XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile, CHROMIUM_USER_FLAGS: ''},
    });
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
        const proofMessage = output.match(/data-proof-message="([^"]*)"/)?.[1];
        throw new Error(output.includes('data-proof="fail"') ? proofMessage || 'list response race failed' : errors.slice(-800));
      }
    } catch (error) {
      failures.push(`${target.label} list: ${error.message}`);
    } finally {
      await rm(profile, {recursive: true, force: true});
    }
  }
  if (failures.length) throw new Error(`API error list proof did not pass: ${failures.join('; ')}`);
  console.log(`PASS: issue and pull request API errors render in their lists; screenshot saved: ${screenshot.split(/[\\/]/).pop()}`);
} finally {
  server.close();
}
