import {createServer} from 'node:http';
import {mkdtemp, readFile, rm} from 'node:fs/promises';
import {resolve} from 'node:path';
import {spawn} from 'node:child_process';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const targets = [
  {path: '/issues', page: 'issues.html', api: '/api/issues', items: 'issues', label: 'issue', empty: 'No closed issues.'},
  {path: '/prs', page: 'prs.html', api: '/api/prs', items: 'prs', label: 'pull request', empty: 'No closed pull requests.'},
];
const pages = new Map();
for (const target of targets) {
  const proofScript = `<script>
const staleListObserver=new MutationObserver(()=>{
 const closed=document.querySelector('#sw a[data-s="closed"]')?.classList.contains('on');
 const list=document.querySelector('#list')?.textContent||'';
 const meta=document.querySelector('#meta')?.textContent||'';
 if(closed&&(list.includes('Could not load closed')||meta.includes('Open request failed'))){
  document.body.dataset.proof='stale';staleListObserver.disconnect();
 }
});
staleListObserver.observe(document.querySelector('#list'),{childList:true,subtree:true,characterData:true});
staleListObserver.observe(document.querySelector('#meta'),{childList:true,subtree:true,characterData:true});
setTimeout(()=>{
 const text=document.querySelector('#list')?.textContent||'';
 if(!document.body.dataset.proof)document.body.dataset.proof=text.includes(${JSON.stringify(target.empty)})?'pass':'unsettled';
 staleListObserver.disconnect();
},2500);
</script>`;
  const html = await readFile(resolve(boardRoot, target.page), 'utf8');
  const switcher = `<script>
const proofFetch=window.fetch.bind(window);
window.fetch=(input,...args)=>{
 const url=new URL(input,location.href),response=proofFetch(input,...args);
 if(url.pathname===${JSON.stringify(target.api)}&&url.searchParams.get('state')==='open')document.querySelector('#sw a[data-s="closed"]')?.click();
 return response;
};
</script>`;
  const switched = html.replace('<script>\nconst $=', `${switcher}<script>\nconst $=`);
  if (switched === html) throw new Error(`could not install list switch proof for ${target.label}`);
  pages.set(target.path, switched.replace('</body></html>', `${proofScript}</body></html>`));
}
const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  const send = (type, body) => { res.writeHead(200, {'content-type': type}); res.end(body); };
  if (pages.has(url.pathname)) return send('text/html', pages.get(url.pathname));
  if (url.pathname === '/cache.js') {
    return send('text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8'))
      .replace('__BOARD_REPO_SCOPE__', '"example/repo"'));
  }
  if (['/actions.js', '/runs.js', '/repo.js', '/upgrade.js'].includes(url.pathname)) {
    return send('text/javascript', await readFile(resolve(boardRoot, url.pathname.slice(1)), 'utf8'));
  }
  if (url.pathname === '/api/actions') return send('application/json', '[]');
  if (url.pathname === '/api/repo') return send('application/json', '{"repo":"example/repo","issues":0,"prs":0}');
  const target = targets.find(item => item.api === url.pathname);
  if (target) {
    if (url.searchParams.get('state') === 'open') {
      await new Promise(resolveDelay => setTimeout(resolveDelay, 500));
      return send('application/json', '{"error":"Open request failed"}');
    }
    return send('application/json', JSON.stringify({state: 'closed', [target.items]: [], age: 0}));
  }
  return send('application/json', '{}');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const failures = [];
try {
  for (const target of targets) {
    const profile = await mkdtemp('/tmp/pc1022-stale-');
    try {
      const browser = spawn(process.env.CHROMIUM || 'chromium', [
        '--headless', '--no-sandbox', '--disable-gpu', '--window-size=390,844',
        `--user-data-dir=${profile}`, '--virtual-time-budget=6000', '--dump-dom',
        `http://127.0.0.1:${server.address().port}${target.path}`,
      ], {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile,
        TMPDIR: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile}});
      let output = '';
      let errors = '';
      browser.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
      browser.stderr.setEncoding('utf8').on('data', chunk => { errors += chunk; });
      const code = await new Promise((resolveExit, reject) => {
        browser.on('error', reject);
        browser.on('exit', resolveExit);
      });
      if (code !== 0) failures.push(`${target.label} list: Chromium exited with ${code}: ${errors.slice(-500)}`);
      else if (!output.includes('data-proof="pass"')) {
        const state = output.match(/data-proof="(stale|unsettled)"/)?.[1] || 'missing';
        failures.push(`${target.label} list: expected ${target.empty}, got ${state}`);
      }
    } finally {
      await rm(profile, {recursive: true, force: true});
    }
  }
  if (failures.length) throw new Error(`stale list request proof failed: ${failures.join('; ')}`);
  console.log('PASS: stale list request errors are ignored after switching states');
} finally {
  server.close();
}
