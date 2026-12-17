"""Unknown spend remains visibly unknown in all board spend totals."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
os.environ.setdefault("KIT_WORK", "/tmp/provider-spend-test")
loader = importlib.machinery.SourceFileLoader("board77spend", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77spend", loader))
loader.exec_module(bd)
bd.spend_table = lambda: {"prs": [{"n": 7, "usd": 0.0, "unpriced": 1}],
                          "issues": [{"n": 8, "usd": 0.0, "unpriced": 1}]}
assert bd.usd_maps() == ({7: None}, {8: None})
page = (ROOT / "chain/board/spend.html").read_text()
assert "modelUsd(p[g],p.unpriced>0)" in page
assert "modelUsd(e[1][1],e[1][2]>0)" in page
assert "usd(i[g],i.unpriced>0)" in page
print("PASS")
