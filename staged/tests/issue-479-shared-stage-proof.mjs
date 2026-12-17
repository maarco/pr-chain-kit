import assert from 'node:assert/strict';
import { mkdir, mkdtemp, rm } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { spawn } from 'node:child_process';

const root = resolve(import.meta.dirname, '..');
const screenshot = resolve(root, 'docs/images/issue-479-shared-stage.png');
const setup = String.raw`
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root / "chain/tests"))
import fixture_config

os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
work = pathlib.Path(tempfile.mkdtemp(prefix="board-stage-proof--"))
os.environ["KIT_WORK"] = str(work)
loader = importlib.machinery.SourceFileLoader("board_stage_proof", str(root / "bin/pr-chain-board"))
spec = importlib.util.spec_from_loader(loader.name, loader)
board = importlib.util.module_from_spec(spec)
loader.exec_module(board)
board.WORK = work
board.refresh_pick = lambda: None
board.ledger_rows = list
board.spend = lambda *args: {"today": 0, "today_usd": 0, "today_runs": 0, "today_missing": 0,
                             "by_end": {}, "by_end_usd": {}, "cur": 0, "cur_usd": 0, "cur_runs": []}
board.alive = lambda pid: True
board.subprocess.run = lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, stdout="")
board.procs.proc_cwds = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("process working folders unavailable"))
board.pr_list = lambda which, fresh=False: {"state": which, "prs": [], "age": 0}
board.issue_list = lambda which, fresh=False: {"state": which, "issues": [], "age": 0}
board.activity_view = lambda: {"hours": []}
board.batch_view = lambda: {"open": None, "ready": [], "recent": []}
board.repo_view = lambda: {"repo": "fixture/repo"}
board.shared_activity.process_start = lambda pid: "proof-process"
(work / "logs").mkdir(parents=True)
(work / "active-runs").mkdir(parents=True)
run_log = work / "logs" / "run-123.log"
previous_line = "[00:00:00] #123 previous run output that belongs only to the previous invocation"
run_log.write_text(previous_line + "\n")
log_offset = run_log.stat().st_size
started = time.time()
generation = "proof-run"
(work / "active-runs" / "123.json").write_text(json.dumps({
    "kind": "pr", "number": 123, "started": started, "node": "review", "generation": generation,
    "log_offset": log_offset,
    "host": board.shared_activity.host_session(), "pid": os.getpid(), "process_start": "proof-process",
}))
run = work / "prs" / "123" / "r1-review"
run.mkdir(parents=True)
(run / "brief.md").write_text("review prompt")
(run / ".shared-run").write_text(generation)
os.utime(run, (started - 0.005, started - 0.005))
current_line = "[00:00:00] #123 review started"
with run_log.open("a") as log:
    log.write(current_line + "\n")
os.utime(run_log, (started - 0.005, started - 0.005))
state = board.state()
assert state["current"]["agent"]["dir"] == "r1-review", state
assert previous_line not in state["log"], state["log"]
assert state["log"] == [current_line], state["log"]
server = board.BoardHTTPServer(("127.0.0.1", 0), board.H)
print(server.server_port, flush=True)
server.serve_forever()
`;

const server = spawn(process.env.PYTHON || 'python3', ['-B', '-u', '-c', setup, root], {
  cwd: root,
  env: process.env,
  stdio: ['ignore', 'pipe', 'inherit'],
});
let pending = '';
const port = await new Promise((resolvePort, reject) => {
  server.stdout.on('data', chunk => {
    pending += chunk;
    const lineEnd = pending.indexOf('\n');
    if (lineEnd >= 0) resolvePort(Number(pending.slice(0, lineEnd)));
  });
  server.once('error', reject);
  server.once('exit', code => reject(new Error(`Board server exited with ${code}`)));
});

async function chromium(args) {
  const profile = await mkdtemp(join('/tmp', 'pr-chain-stage-proof-'));
  const child = spawn(process.env.CHROMIUM || 'chromium', [
    '--headless', '--no-sandbox', '--disable-dev-shm-usage', '--enable-webgl', '--use-gl=angle',
    '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--hide-scrollbars',
    `--user-data-dir=${profile}`, '--window-size=1440,900', '--virtual-time-budget=4000', ...args,
  ], { env: { ...process.env, HOME: profile, XDG_CONFIG_HOME: profile, TMPDIR: profile }, stdio: ['ignore', 'pipe', 'pipe'] });
  let output = '';
  let errors = '';
  child.stdout.on('data', chunk => { output += chunk; });
  child.stderr.on('data', chunk => { errors += chunk; });
  try {
    const result = await new Promise((resolveCode, reject) => {
      child.once('error', reject);
      child.once('exit', (code, signal) => resolveCode({ code, signal }));
    });
    if (result.code !== 0) throw new Error(`Chromium exited with ${result.code ?? result.signal}: ${errors.slice(-1000)}`);
    return output;
  } finally {
    await rm(profile, { recursive: true, force: true });
  }
}

try {
  await mkdir(dirname(screenshot), { recursive: true });
  const url = `http://127.0.0.1:${port}/`;
  const dom = await chromium(['--dump-dom', url]);
  assert.match(dom, /id="who"[^>]*>r1-review/, 'the current stage should be visible');
  assert.match(dom, /No agent output yet\./, 'the feed should be visible before the first transcript');
  await chromium([`--screenshot=${screenshot}`, url]);
  console.log('PASS shared stage is visible before agent output; saved issue-479-shared-stage.png');
} finally {
  server.kill('SIGTERM');
}
