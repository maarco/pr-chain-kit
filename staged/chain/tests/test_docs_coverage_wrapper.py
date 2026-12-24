"""The documentation gate includes commands implemented by the CLI wrapper."""
import ast
import pathlib
import re

root = pathlib.Path(__file__).resolve().parents[2]
tree = ast.parse((root / 'pr_chain_kit/cli.py').read_text())
usage = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == 'USAGE' for target in node.targets))
commands = set(re.findall(r'^  ([a-z][a-z-]+)\b', usage, re.MULTILINE))
assert {'init', 'board', 'loop', 'janitor', 'updates', 'path'} <= commands
coverage = (root / 'chain/tests/test_docs_coverage.py').read_text()
assert 'pr_chain_kit/cli.py' in coverage, 'documentation gate ignores wrapper commands'
docs = (root / 'README.md').read_text() + (root / 'docs/OPERATOR.md').read_text()
missing = sorted(cmd for cmd in commands if not re.search(rf'pr-chain {re.escape(cmd)}\b', docs))
assert not missing, f'undocumented wrapper commands: {missing}'
print('wrapper command documentation: PASS')
