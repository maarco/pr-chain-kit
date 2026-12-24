"""Exercise cache ordering and repository isolation when Node is available."""
import pathlib
import shutil
import subprocess

root = pathlib.Path(__file__).resolve().parents[2]
node = shutil.which('node')
if node:
    subprocess.run([node, str(root / 'chain/tests/board_cache_test.js')], cwd=root, check=True)
else:
    print('SKIP: Node is not installed')
