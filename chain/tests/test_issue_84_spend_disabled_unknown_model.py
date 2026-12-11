"""Unknown model prices keep the pre-compute Spend display when compute is disabled."""
import pathlib
import subprocess

root = pathlib.Path(__file__).resolve().parents[2]
probe = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const html = fs.readFileSync('chain/board/spend.html', 'utf8');
const usdSource = html.match(/const usd=\(n,unknown=false\)=>[^;]+;/)?.[0];
const modelUsdSource = html.match(/const modelUsd=\(n,unknown=false\)=>[^;]+;/)?.[0];
assert.ok(modelUsdSource, 'Spend must format unknown model prices separately');
const usd = Function(`return (${usdSource.slice('const usd='.length, -1)})`)();
const modelUsd = Function('D', 'usd', `return (${modelUsdSource.slice('const modelUsd='.length, -1)})`);
assert.equal(modelUsd({compute_enabled:false}, usd)(null), '', 'disabled compute must preserve the blank model price');
assert.equal(modelUsd({compute_enabled:true}, usd)(null), 'unknown', 'enabled compute must keep unknown model prices explicit');
for (const use of [
  'model ${modelUsd(D.usd_today,D.unpriced_today>0)}', 'model ${modelUsd(D.usd,D.unpriced>0)}',
  '${modelUsd(d.usd,d.unpriced>0)}', '${modelUsd(m.usd,m.unpriced>0)}', 'modelUsd(e[1][1],e[1][2]>0)',
  'model ${modelUsd(p[g],p.unpriced>0)}', 'model ${modelUsd(i[g],i.unpriced>0)}',
]) assert.ok(html.includes(use), `model display must use modelUsd: ${use}`);
console.log('PASS disabled Spend keeps unknown model prices blank');
'''
subprocess.run(["node", "-e", probe], cwd=root, check=True)
