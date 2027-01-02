import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { spawn } from 'node:child_process';

const root = process.cwd();
const screenshot = resolve(root, 'docs/images/issue-453-merged-pr-issue-open.png');
const profile = resolve('/tmp', `prc453-chrome-${process.pid}`);
const longBranch = `fix/issue-453-${'very-long-branch-name-'.repeat(3)}`;
const issue = {
  n: 453,
  title: 'Leftover issue branch whose PR merged',
  author: 'example',
  state: 'OPEN',
  reason: '',
  labels: ['bug'],
  who: [],
  at: '2026-12-16T00:00:00Z',
  created: '2026-12-15T00:00:00Z',
  closed: null,
  prs: [{ n: 900, state: 'MERGED', branch: longBranch }],
  branch_status: `${longBranch}: Merged PR #900 · Issue Open`,
  branch_status_row: `Merged PR #900 · Issue Open · ${longBranch}`,
  chain: '',
};

const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/api/issues') {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ state: 'open', issues: [issue], age: 0, warning: '' }));
    return;
  }
  if (url.pathname === '/api/actions') {
    res.setHeader('Content-Type', 'application/json');
    res.end('[]');
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.setHeader('Content-Type', 'application/json');
    res.end('{}');
    return;
  }
  const files = new Set(['issues.html', 'cache.js', 'actions.js', 'runs.js', 'repo.js']);
  const file = url.pathname === '/issues' ? 'issues.html' : url.pathname.slice(1);
  if (!files.has(file)) { res.writeHead(404).end(); return; }
  try {
    let body = await readFile(resolve(root, 'chain/board', file), 'utf8');
    if (file === 'cache.js') body = body.replace('__BOARD_REPO_SCOPE__', JSON.stringify('example/repo'));
    res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'text/javascript' : 'text/html' });
    res.end(body);
  }
  catch { res.writeHead(404).end(); }
});

await new Promise((done) => server.listen(0, '127.0.0.1', done));
try {
  const child = spawn(process.env.CHROMIUM || 'chromium', [
    '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--enable-logging=stderr', '--window-size=1440,900',
    `--user-data-dir=${profile}`, '--virtual-time-budget=3000', `--screenshot=${screenshot}`, '--dump-dom',
    `http://127.0.0.1:${server.address().port}/issues`,
  ], { stdio: ['ignore', 'pipe', 'pipe'] });
  let dom = '';
  let errors = '';
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { dom += chunk; });
  child.stderr.on('data', (chunk) => { errors += chunk; });
  const code = await new Promise((done, reject) => {
    child.on('error', reject);
    child.on('exit', done);
  });
  assert.equal(code, 0, `Chromium exited with ${code}: ${errors}`);
  const expected = `Merged PR #900 · Issue Open · ${longBranch}`;
  assert.ok(dom.includes(expected), `the Issues board did not put merged PR and open issue status before the long branch name; found title=${dom.includes(issue.title)}`);
  console.log('Saved issue-453-merged-pr-issue-open.png');
} finally {
  server.close();
}
