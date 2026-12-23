import { createServer } from 'node:http';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { resolve } from 'node:path';
import { spawn } from 'node:child_process';

const root = process.cwd();
const repo = 'sample/repo';
const now = new Date().toISOString();
const issue = {
  n: 21,
  title: 'fix: steward timeline appears before a build',
  state: 'OPEN',
  author: 'sample-bot',
  created: now,
  at: now,
  labels: [],
  who: [],
  prs: [],
};
const detail = {
  ...issue,
  url: 'https://github.com/sample/repo/issues/21',
  thread: [],
  body: 'A sample issue for the steward board proof.',
  closed: null,
  milestone: '',
  chain: null,
};

let timelineServed = false;
const server = createServer(async (request, response) => {
  const url = new URL(request.url, 'http://127.0.0.1');
  const json = (value) => {
    response.writeHead(200, { 'content-type': 'application/json' });
    response.end(JSON.stringify(value));
  };
  if (url.pathname === '/api/issues') {
    json({ state: url.searchParams.get('state') || 'open', issues: [issue], age: 0 });
    return;
  }
  if (url.pathname === '/api/issue/21') {
    json(detail);
    return;
  }
  if (url.pathname === '/api/issue/21/runs') {
    timelineServed = true;
    json({
      groups: [],
      timeline: [[now.slice(0, 19), 'ledger', 'steward job=type_labels role=steward status=report label=bug']],
    });
    return;
  }
  if (url.pathname === '/api/repo') {
    json({ repo, issues: 1, prs: 0 });
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    json([]);
    return;
  }

  const assets = {
    '/issues': 'chain/board/issues.html',
    '/cache.js': 'chain/board/cache.js',
    '/actions.js': 'chain/board/actions.js',
    '/runs.js': 'chain/board/runs.js',
    '/repo.js': 'chain/board/repo.js',
    '/upgrade.js': 'chain/board/upgrade.js',
  };
  const file = assets[url.pathname];
  if (!file) {
    response.writeHead(404).end('not found');
    return;
  }
  let body = await readFile(resolve(root, file), 'utf8');
  if (url.pathname === '/cache.js') body = body.replace('__BOARD_REPO_SCOPE__', JSON.stringify(repo));
  response.writeHead(200, {
    'content-type': file.endsWith('.js') ? 'text/javascript; charset=utf-8' : 'text/html; charset=utf-8',
  });
  response.end(body);
});

await new Promise((done) => server.listen(0, '127.0.0.1', done));
const profile = await mkdtemp('/tmp/ps-');
try {
  const screenshot = resolve(root, 'docs/images/507-steward-board.png');
  const browser = spawn(process.env.CHROMIUM || 'chromium', [
    '--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--hide-scrollbars', '--window-size=1440,500', '--force-dark-mode', '--virtual-time-budget=5000',
    `--user-data-dir=${profile}`, `--screenshot=${screenshot}`,
    `http://127.0.0.1:${server.address().port}/issues#21`,
  ], { stdio: ['ignore', 'ignore', 'pipe'], env: { ...process.env, TMPDIR: '/tmp' } });
  let stderr = '';
  browser.stderr.setEncoding('utf8');
  browser.stderr.on('data', (chunk) => { stderr = (stderr + chunk).slice(-1200); });
  const exit = await new Promise((done, reject) => {
    browser.on('error', reject);
    browser.on('exit', (code, signal) => done({ code, signal }));
  });
  if (exit.code !== 0) throw new Error(`Chromium exited with ${exit.code ?? exit.signal}: ${stderr}`);
  if (!timelineServed) throw new Error('the browser did not request the staged steward timeline');
  console.log('PASS screenshot: docs/images/507-steward-board.png');
} finally {
  server.close();
  await rm(profile, { recursive: true, force: true });
}
