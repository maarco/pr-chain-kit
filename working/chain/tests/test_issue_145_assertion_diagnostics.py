"""Quoted resource diagnostics in assertion failures are not host resource failures."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue145-assertion-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader('pc145assertion', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    for text in ("AssertionError: expected error: Disk quota exceeded",
                 "E AssertionError: OSError: [Errno 28] No space left on device"):
        assert not pc.fold_resource_error(text), text
    for text in ("python-suite: fatal: cannot copy template: Disk quota exceeded",
                 "E OSError: [Errno 28] No space left on device"):
        assert pc.fold_resource_error(text), text
print('issue 145 resource diagnostics: PASS')
