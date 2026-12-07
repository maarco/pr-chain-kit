"""#255: in the kollab example config, web UI test files are not UI paths; real UI files still are."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
src = root / "bin/pr-chain"
cfg = root / "examples/kollab/pr-chain.toml"
paths = {
    "packages/kollabor-webui/frontend/src/plugins/tagged-text.test.ts": False,
    "packages/kollabor-webui/frontend/src/components/Foo.spec.tsx": False,
    "packages/kollabor-webui/frontend/src/lib/x.test.mjs": False,
    "packages/kollabor-webui/frontend/tests/refresh-2140.test.tsx": False,
    "packages/kollabor-webui/frontend/src/App.tsx": True,
    "packages/kollabor-webui/frontend/src/lib/api.ts": True,
    "packages/kollabor-webui/frontend/src/styles.css": True,
    "packages/kollabor-webui/frontend/index.html": True,
    "packages/kollabor-webui/frontend/src/test-utils.ts": True,
}
probe = ("import importlib.machinery as m, importlib.util as u, json, sys; "
         f"l = m.SourceFileLoader('p', {str(src)!r}); p = u.module_from_spec(u.spec_from_loader('p', l)); l.exec_module(p); "
         "print(json.dumps({q: bool(p.UI_RE.search(q)) for q in json.loads(sys.argv[1])}))")
with tempfile.TemporaryDirectory(prefix="i255--prc") as tmp:
    env = {**os.environ, "PR_CHAIN_CONFIG": str(cfg), "KIT_WORK": f"{tmp}/work", "PR_CHAIN_WT_ROOT": f"{tmp}/wt"}
    r = subprocess.run([sys.executable, "-B", "-c", probe, json.dumps(list(paths))], check=False, env=env,
                       capture_output=True, text=True)
if r.returncode:
    print(r.stdout, r.stderr)
    sys.exit("FAIL: bin/pr-chain did not load with examples/kollab/pr-chain.toml")
got = json.loads(r.stdout.strip().splitlines()[-1])
fails = [q for q, want in paths.items() if got[q] != want]
for q, want in paths.items():
    print(("ok   " if got[q] == want else "FAIL ") + f"{q}: UI path {got[q]}, want {want}")
print("\nFAILED: " + ", ".join(fails) if fails else "\nall #255 checks passed")
sys.exit(1 if fails else 0)
