"""Missing or malformed result usage must not become zero for issue budgets."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue-73-usage-") as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader("prchain_usage_test", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    log = Path(tmp) / "out.jsonl"
    for event in ({"type": "result", "is_error": True},
                  {"type": "result", "usage": {"input_tokens": 4}},
                  {"type": "result", "usage": {"input_tokens": "4", "output_tokens": 2}}):
        log.write_text(json.dumps(event) + "\n")
        assert pc.agent_tokens(tmp, "claude") is None, event
    log.write_text(json.dumps({"type": "result", "usage": {"input_tokens": 4, "output_tokens": 2,
                        "cache_creation_input_tokens": 3, "cache_read_input_tokens": 7}}) + "\n")
    assert pc.agent_tokens(tmp, "claude") == 16
    (Path(tmp) / "err.txt").write_text("tokens used\n1,234\n")
    assert pc.agent_tokens(tmp, "codex") == 1234
print("issue 73 unknown agent usage: PASS")
