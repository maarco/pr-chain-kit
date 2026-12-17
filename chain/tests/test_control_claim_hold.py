"""An unverified agent scope must keep its PR claim even if the owner dies."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='control-claim-hold-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader('control_claim_test', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.WORK = Path(tmp)
    pc.CLAIMS = pc.WORK / 'claims'
    assert pc.claim(42)
    claim = pc.CLAIMS / '42'
    hold = claim / 'control-hold.json'
    hold.write_text('{}')
    pc.release(42)
    assert hold.exists()
    (claim / 'pid').write_text('999999999')
    assert not pc.claim(42) and hold.exists()
    hold.unlink()
    assert pc.claim(42)
    pc.release(42)
    assert not claim.exists()
print('control claim hold: PASS')
