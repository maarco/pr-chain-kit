"""Unknown model prices keep the pre-compute Spend display when compute is disabled."""
import pathlib
import subprocess

root = pathlib.Path(__file__).resolve().parents[2]
probe = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const html = fs.readFileSync('chain/board/spend.html', 'utf8');
const usdSource = html.match(/const usd=n=>[^;]+;/)?.[0];
const modelUsdSource = html.match(/const modelUsd=n=>[^;]+;/)?.[0];
assert.ok(modelUsdSource, 'Spend must format unknown model prices separately');
const usd = Function(`return (${usdSource.slice('const usd='.length, -1)})`)();
const modelUsd = Function('D', 'usd', `return (${modelUsdSource.slice('const modelUsd='.length, -1)})`);
assert.equal(modelUsd({compute_enabled:false}, usd)(null), '', 'disabled compute must preserve the blank model price');
assert.equal(modelUsd({compute_enabled:true}, usd)(null), 'unknown', 'enabled compute must keep unknown model prices explicit');
for (const use of [
  'model ${modelUsd(D.usd_today)}', 'model ${modelUsd(D.usd)}',
  '${modelUsd(d.usd)}', '${modelUsd(m.usd)}', 'modelUsd(e[1][1])',
  'model ${modelUsd(p[g])}', 'model ${modelUsd(i[g])}',
]) assert.ok(html.includes(use), `model display must use modelUsd: ${use}`);
console.log('PASS disabled Spend keeps unknown model prices blank');
'''
subprocess.run(["node", "-e", probe], cwd=root, check=True)
