"""Batch scenarios release their own scratch repos, including on failure."""
import ast
import contextlib
import pathlib
import shutil
import tempfile
import types

root = pathlib.Path(__file__).resolve().parents[2]
tree = ast.parse((root / 'chain/tests/test_batch_land.py').read_text())
section = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'section')
with tempfile.TemporaryDirectory(prefix='issue145-scratch-') as raw:
    tmp = pathlib.Path(raw)
    world = types.SimpleNamespace(count=0)
    failures = []
    env = {'contextlib': contextlib, 'shutil': shutil, 'tmp': tmp, 'World': world, 'fails': failures, 'KNOWN_GAPS': set(), 'gaps': []}
    exec(compile(ast.Module(body=[section], type_ignores=[]), '<batch section>', 'exec'), env)  # noqa: S102 - local test fixture
    with env['section']('outer'):
        world.count += 1
        (tmp / 'world1').mkdir()
        with env['section']('inner'):
            world.count += 1
            (tmp / 'world2').mkdir()
            raise RuntimeError('fake scenario failure')
        assert (tmp / 'world1').is_dir(), 'inner cleanup removed an outer scenario'
        assert not (tmp / 'world2').exists(), 'failed scenario retained its scratch repository'
    assert not (tmp / 'world1').exists(), 'completed scenario retained its scratch repository'
    assert failures == ['inner']
print('issue 145 bounded batch scratch: PASS')
