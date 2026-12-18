"""Host storage exhaustion parks merge checks without sending a fixer."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
import types
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue145-fold-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp,
                      PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
    loader = importlib.machinery.SourceFileLoader('prchain_issue145', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    fixture_config.start_at_pr_steps()  # runs begin at the per-PR steps, not at the GitHub pick steps
    import chain_steps
    pc.pr_info = lambda pr: {}
    pc.fold = lambda *a: (_ for _ in ()).throw(pc.FoldRed(
        "python-suite: fatal: cannot copy git template to /tmp/test: Disk quota exceeded"))
    problem = pc.fold_or_red(1)
    assert type(problem).__name__ == "FoldResource", problem
    ctx = types.SimpleNamespace(pc=pc, pr=1, counts={'rounds': 1}, why='')
    assert chain_steps.fold_main(ctx, {}) == 'resource_hold'
    assert 'quota' in ctx.why.lower()
    assert pc.FLOW['nodes']['fold']['next']['resource_hold'] == 'NEEDS-PERSON'
    pc.DRY = False
    pc.OUR_AUTHORS = ['owner']
    pc.pr_info = lambda pr: {'state': 'OPEN', 'author': {'login': 'owner'}, 'files': [], 'headRefName': 'topic'}
    pc.branch_head = lambda _: 'a' * 40
    pc.claim = lambda pr: True
    pc.set_state = lambda *a, **kw: None
    pc.chain_label = lambda *a: None
    pc.batch_pr_reason = lambda *a: None
    logged = []
    pc.log = lambda *a: logged.append(' '.join(str(x) for x in a))
    pc.ledger = lambda **kw: None
    pc.die = lambda pr, status, why: (status, why)
    pc.fix = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('resource failure sent to fixer'))
    result = pc.run_chain(1, types.SimpleNamespace(max_rounds=4, vision_ok=False))
    assert result == 'NEEDS-PERSON' and any('quota' in line.lower() for line in logged), (result, logged)
    pc.fold = lambda *a: (_ for _ in ()).throw(pc.FoldRed('AssertionError: expected "Disk quota exceeded"'))
    assert type(pc.fold_or_red(1)) is pc.FoldRed, 'a normal assertion must not become an infrastructure hold'
print('issue 145 fold resource hold: PASS')
