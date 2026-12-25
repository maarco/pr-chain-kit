import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const upgradeScript = await readFile(resolve(root, 'chain/board/upgrade.js'), 'utf8');
const updates = {
  managed: true,
  running_version: 'v0.1.0',
  installed_version: 'v0.1.0',
  available_version: 'v0.2.0',
  staged_version: 'v0.2.0',
  status: 'draining',
  active_chains: 2,
  upgrade_request: { repo_slug: 'example/app', requested_at: Math.floor(Date.now() / 1000) - 14 * 60 },
  loops: [
    { slug: 'example/app', active_chains: 2 },
    { slug: 'example/long-run', active_chains: 1 },
  ],
};
const server = createServer((req, res) => {
  const path = new URL(req.url, 'http://localhost').pathname;
  if (path === '/') {
    res.writeHead(200, { 'content-type': 'text/html' });
    res.end('<!doctype html><html><head></head><body><header class="top">Board</header><script src="/upgrade.js"></script></body></html>');
    return;
  }
  if (path === '/upgrade.js') {
    res.writeHead(200, { 'content-type': 'text/javascript' });
    res.end(upgradeScript);
    return;
  }
  if (path === '/api/updates') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(updates));
    return;
  }
  res.writeHead(404);
  res.end('not found');
});

await new Promise(done => server.listen(0, '127.0.0.1', done));
const screenshot = process.argv[2] || '/tmp/issue-363-upgrade-drain.png';
const profile = await mkdtemp('/tmp/pc363-');
const launch = args => new Promise((resolveBrowser, reject) => {
  const browser = spawn(process.env.CHROMIUM || 'chromium', [
    '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', '--force-dark-mode',
    `--user-data-dir=${profile}`, ...args,
  ], { stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, HOME: profile, TMPDIR: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile } });
  let output = '';
  let errors = '';
  browser.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
  browser.stderr.setEncoding('utf8').on('data', chunk => { errors += chunk; });
  browser.on('error', reject);
  browser.on('exit', code => code === 0 ? resolveBrowser(output) : reject(new Error(`Chromium exited with ${code}: ${errors.slice(-800)}`)));
});
try {
  const url = `http://127.0.0.1:${server.address().port}`;
  await launch(['--virtual-time-budget=3000', `--screenshot=${screenshot}`, url]);
  const output = await launch(['--virtual-time-budget=3000', '--dump-dom', url]);
  assert.match(output, /example\/app/i, 'draining banner must name its repository');
  assert.match(output, /2 active chains/i, 'draining banner must show active chain count');
  assert.match(output, /14 min/i, 'draining banner must show elapsed drain time');
  assert.doesNotMatch(output, /example\/long-run/i, 'draining banner must exclude other repositories');
  console.log(`PASS drain board proof; screenshot saved: ${screenshot}`);
} finally {
  server.close();
  await rm(profile, { recursive: true, force: true });
}
