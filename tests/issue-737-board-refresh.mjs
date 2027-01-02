import {createServer} from 'node:http';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {spawn} from 'node:child_process';
import {dirname, resolve} from 'node:path';

const root = resolve(import.meta.dirname, '..');
const boardRoot = resolve(root, 'chain/board');
const screenshotRoot = resolve(process.env.ISSUE737_SCREENSHOT_DIR || resolve(root, 'docs/images'));
const screenshot = resolve(screenshotRoot, 'issue-737-board-refresh.png');
const issueListScreenshot = resolve(screenshotRoot, 'issue-737-issue-list-refresh.png');
const detailPendingScreenshot = resolve(screenshotRoot, 'issue-737-issue-detail-pending.png');
const detailScreenshot = resolve(screenshotRoot, 'issue-737-issue-detail-refresh.png');
const pullTitle = 'fix(board): poll stale lists after refresh starts (#737)';
const issueTitle = 'The board shows pull requests up to two minutes late';
const pull = (state = 'OPEN') => ({
  n: 1112, title: pullTitle, author: 'maarco', branch: 'fix/issue-737-the-board-shows-pull-requests-up-to-two', draft: true, state, merge: 'CLEAN', review: 'CHANGES_REQUESTED',
  labels: [], at: new Date().toISOString(), add: 1, rem: 0, files: 1, ok: 0, fail: 0, wait: 0, chain: '', head: 'a'.repeat(40),
});
const issue = () => ({
  n: 737, title: issueTitle, author: 'maarco', state: 'OPEN', reason: '', labels: ['bug', 'status/ready-for-agent', 'priority/p2', 'pr-chain/review'], who: [], at: new Date().toISOString(), created: new Date().toISOString(),
  closed: null, prs: [], chain: '', chain_why: '', tok: 0, usd: 0,
});
let listRequests = 0;
let githubReads = 0;
let switchScenario = false;
let slowScenario = false;
let slowPrRequests = 0;
let slowIssueRequests = 0;
let issueListRequests = 0;
let issueDetailRequests = 0;
let slowPrReady = false;
let slowIssueReady = false;
let stateRequests = {};
const server = createServer(async (req, res) => {
  const pathname = new URL(req.url, 'http://localhost').pathname;
  const send = (type, body) => { res.writeHead(200, {'content-type': type}); res.end(body); };
  if (pathname === '/prs' || pathname === '/issues') {
    const page = pathname.slice(1);
    let html = await readFile(resolve(boardRoot, `${page}.html`), 'utf8');
    if (page === 'prs' && switchScenario) html += `<script>setTimeout(()=>document.querySelector('#sw a[data-s="closed"]').click(),3500)</script>`;
    html = html.replace('</body>', `<script>
      const checkOverflow=()=>{const value=document.documentElement.scrollWidth>innerWidth?'true':'false';if(document.documentElement.dataset.boardOverflow!==value)document.documentElement.dataset.boardOverflow=value;const brand=document.querySelector('.brand');const nav=brand&&brand.scrollWidth>brand.clientWidth?'true':'false';if(document.documentElement.dataset.brandOverflow!==nav)document.documentElement.dataset.brandOverflow=nav};
      new MutationObserver(checkOverflow).observe(document.documentElement,{childList:true,subtree:true});checkOverflow();
    </script></body>`);
    return send('text/html', html);
  }
  if (pathname === '/cache.js') {
    return send('text/javascript', (await readFile(resolve(boardRoot, 'cache.js'), 'utf8'))
      .replace('__BOARD_REPO_SCOPE__', '"maarco/pr-chain-kit"'));
  }
  if (['/actions.js', '/runs.js', '/repo.js', '/upgrade.js'].includes(pathname)) {
    return send('text/javascript', await readFile(resolve(boardRoot, pathname.slice(1)), 'utf8'));
  }
  if (pathname === '/api/actions') return send('application/json', '[]');
  if (pathname === '/api/repo') return send('application/json', JSON.stringify({repo: 'maarco/pr-chain-kit'}));
  if (pathname === '/api/prs') {
    listRequests++;
    if (switchScenario) {
      const state = new URL(req.url, 'http://localhost').searchParams.get('state');
      stateRequests[state] = (stateRequests[state] || 0) + 1;
      const updated = state === 'closed' && stateRequests[state] > 1;
      return send('application/json', JSON.stringify({state, prs: [pull(state === 'closed' ? 'CLOSED' : 'OPEN')],
        age: updated ? 0 : 61, refreshing: !updated}));
    }
    if (slowScenario) {
      slowPrRequests++;
      if (slowPrRequests === 1) githubReads++;
      if (slowPrRequests === 2) {
        const snapshot = {state: 'open', prs: [pull()], age: 65, refreshing: true};
        await new Promise(done => setTimeout(done, 300));
        slowPrReady = true;
        return send('application/json', JSON.stringify(snapshot));
      }
      return send('application/json', JSON.stringify({state: 'open', prs: [pull()],
        age: slowPrReady ? 0 : 61, refreshing: !slowPrReady}));
    }
    if (listRequests === 1) {
      githubReads++;
      return send('application/json', JSON.stringify({state: 'open', prs: [pull()], age: 61, refreshing: true}));
    }
    return send('application/json', JSON.stringify({state: 'open', prs: [pull()], age: 0, refreshing: false}));
  }
  if (pathname === '/api/issues') {
    issueListRequests++;
    slowIssueRequests++;
    if (slowIssueRequests === 1) githubReads++;
    if (slowIssueRequests === 2) {
      const snapshot = {state: 'open', issues: [issue()], age: 95, refreshing: true};
      await new Promise(done => setTimeout(done, 300));
      slowIssueReady = true;
      return send('application/json', JSON.stringify(snapshot));
    }
    return send('application/json', JSON.stringify({state: 'open', issues: [issue()],
      age: slowIssueReady ? 0 : 91, refreshing: !slowIssueReady}));
  }
  if (pathname === '/api/issue/737') {
    issueDetailRequests++;
    const ready = issueDetailRequests > 1;
    return send('application/json', JSON.stringify({
      n: 737, title: issueTitle, state: 'OPEN', reason: '', author: 'maarco',
      labels: ['bug', 'status/ready-for-agent', 'priority/p2', 'pr-chain/review'], who: ['maarco'], prs: [], chain: null, chain_why: '', tok: 0, usd: 0, at: new Date().toISOString(),
      created: new Date().toISOString(), closed: null, thread: [], url: 'https://github.com/maarco/pr-chain-kit/issues/737',
      body: 'The board can show a pull request as it was up to two minutes ago.\n\nThe page asks for the list every 60 seconds. The server answers with its saved copy of GitHub\'s list at once and refreshes that copy behind the answer.', age: 0,
      branch_status: ready ? 'Open PR #1112' : '', branch_status_age: ready ? 0 : null,
      branch_status_refreshing: !ready, branch_status_warning: '',
    }));
  }
  return send('application/json', '{}');
});

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
const profile = await mkdtemp('/tmp/pc737-');
async function browser(budget, outputScreenshot, page = 'prs') {
  const args = [
    '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars',
    `--window-size=${process.env.ISSUE737_VIEWPORT || '1440,900'}`, '--force-dark-mode',
    `--user-data-dir=${profile}`, `--virtual-time-budget=${budget}`,
  ];
  if (outputScreenshot) args.push(`--screenshot=${outputScreenshot}`);
  args.push('--dump-dom', `http://127.0.0.1:${server.address().port}/${page}`);
  const child = spawn(process.env.CHROMIUM || 'chromium', args, {
    stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env, HOME: profile, TMPDIR: profile,
      XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile, CHROMIUM_USER_FLAGS: ''},
  });
  let output = '';
  let errors = '';
  child.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
  child.stderr.setEncoding('utf8').on('data', chunk => { errors += chunk; });
  const code = await new Promise((resolveExit, reject) => {
    child.on('error', reject);
    child.on('exit', resolveExit);
  });
  if (code !== 0) throw new Error(`Chromium exited with ${code}: ${errors.slice(-800)}`);
  return output;
}

try {
  await mkdir(screenshotRoot, {recursive: true});
  if (process.env.CAPTURE_UI_ONLY === '1') {
    const pulls = await browser(1000, screenshot, 'prs');
    if (!pulls.includes('data-board-overflow="false"')) throw new Error('Pull Requests page overflows horizontally');
    if (!pulls.includes('data-brand-overflow="false"')) throw new Error('Pull Requests navigation overflows horizontally');
    issueListRequests = 0;
    slowIssueRequests = 0;
    slowIssueReady = false;
    const issues = await browser(1000, issueListScreenshot, 'issues');
    if (!issues.includes('refresh in progress') || !issues.includes(issueTitle) || issueListRequests !== 1) {
      throw new Error(`Issue list pending state did not render once: ${issueListRequests} list reads`);
    }
    if (!issues.includes('data-board-overflow="false"')) throw new Error('Issues page overflows horizontally');
    if (!issues.includes('data-brand-overflow="false"')) throw new Error('Issues navigation overflows horizontally');
    issueDetailRequests = 0;
    const pending = await browser(1000, detailPendingScreenshot, 'issues#737');
    if (!pending.includes('checking issue branch…') || issueDetailRequests !== 1) {
      throw new Error(`Issue branch pending state did not render once: ${issueDetailRequests} detail reads`);
    }
    if (!pending.includes('data-board-overflow="false"')) throw new Error('Pending issue details overflow horizontally');
    if (!pending.includes('data-brand-overflow="false"')) throw new Error('Issue navigation overflows horizontally');
    issueDetailRequests = 0;
    const complete = await browser(8000, detailScreenshot, 'issues#737');
    if (!complete.includes('Open PR #1112') || issueDetailRequests !== 2) {
      throw new Error(`Issue branch completion did not render after polling: ${issueDetailRequests} detail reads`);
    }
    if (!complete.includes('data-board-overflow="false"')) throw new Error('Complete issue details overflow horizontally');
    if (!complete.includes('data-brand-overflow="false"')) throw new Error('Issue navigation overflows horizontally');
    console.log(`PASS: visual states captured in ${screenshotRoot}`);
  } else {
  listRequests = 0;
  githubReads = 0;
  const refreshing = await browser(1000, screenshot);
    if (!refreshing.includes('refresh in progress') || !refreshing.includes(pullTitle)) {
    throw new Error('The stale list age and active refresh status did not render');
  }
  if (listRequests !== 1 || githubReads !== 1) throw new Error(`Expected one cached response and one GitHub read; got ${listRequests} list requests and ${githubReads} GitHub reads`);

  listRequests = 0;
  githubReads = 0;
  const updated = await browser(5000);
  if (!updated.includes(pullTitle) || !updated.includes('GitHub read just now')) throw new Error('The one follow-up did not show the refreshed pull request');
  if (listRequests !== 2 || githubReads !== 1) throw new Error(`Expected one follow-up and one GitHub read; got ${listRequests} list requests and ${githubReads} GitHub reads`);

  slowScenario = true;
  listRequests = 0;
  githubReads = 0;
  slowPrRequests = 0;
  slowPrReady = false;
  const slowPr = await browser(8000);
  if (!slowPr.includes(pullTitle) || !slowPr.includes('GitHub read just now')) throw new Error('A slow PR refresh stayed cached after its first follow-up');
  if (listRequests !== 3 || githubReads !== 1) throw new Error(`Expected two follow-ups and one GitHub read for a slow PR refresh; got ${listRequests} list requests and ${githubReads} GitHub reads`);

  issueListRequests = 0;
  githubReads = 0;
  slowIssueRequests = 0;
  slowIssueReady = false;
  const slowIssues = await browser(8000, null, 'issues');
  if (!slowIssues.includes(issueTitle) || !slowIssues.includes('GitHub read just now')) throw new Error('A slow issue refresh stayed cached after its first follow-up');
  if (issueListRequests !== 3 || githubReads !== 1) throw new Error(`Expected two follow-ups and one GitHub read for a slow issue refresh; got ${issueListRequests} list requests and ${githubReads} GitHub reads`);
  slowScenario = false;

  issueDetailRequests = 0;
  const pendingDetail = await browser(1000, detailPendingScreenshot, 'issues#737');
  if (!pendingDetail.includes('checking issue branch…') || issueDetailRequests !== 1) {
    throw new Error(`Issue details did not show a pending branch check: ${issueDetailRequests} detail reads`);
  }
  issueDetailRequests = 0;
  const issueDetail = await browser(8000, detailScreenshot, 'issues#737');
  if (!issueDetail.includes('Open PR #1112')) throw new Error('Issue details did not show the completed branch status');
  if (!issueDetail.includes('Details updated just now') || issueDetailRequests !== 2) {
    throw new Error(`Expected one detail refresh poll, got ${issueDetailRequests} issue detail reads`);
  }

  switchScenario = true;
  stateRequests = {};
  const switched = await browser(10000);
  if (!switched.includes(pullTitle) || !switched.includes('GitHub read just now')) throw new Error('Switching lists did not show the refreshed closed pull request');
  if (stateRequests.open !== 2 || stateRequests.closed !== 2) {
    throw new Error(`Expected one open follow-up and one closed follow-up; got open=${stateRequests.open || 0}, closed=${stateRequests.closed || 0}`);
  }
  console.log(`PASS: stale list and issue detail refresh; screenshots saved: ${screenshot}, ${detailPendingScreenshot}, ${detailScreenshot}`);
  }
} finally {
  server.close();
  await rm(profile, {recursive: true, force: true});
}
