"""Run the browser-independent NEEDS-PERSON rendering regression in CI."""
import pathlib
import shutil
import subprocess

node = shutil.which('node')
if node:
    subprocess.run([node, str(pathlib.Path(__file__).with_suffix('.mjs'))], check=True)
else:
    print('SKIP: node is unavailable')
