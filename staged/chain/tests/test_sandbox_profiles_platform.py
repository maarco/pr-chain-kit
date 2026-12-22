"""The real bubblewrap probe is Linux-only even when command discovery is mocked."""
import os
import pathlib
import runpy
import shutil
import subprocess
import sys
import tempfile

test_path = pathlib.Path(__file__).with_name("test_sandbox_profiles.py")
real_platform = sys.platform
real_run = subprocess.run
real_tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="sandbox-profile-temp--"))
alias_tmpdir = real_tmpdir.with_name(real_tmpdir.name + "-alias")
alias_tmpdir.symlink_to(real_tmpdir, target_is_directory=True)
old_tmpdir = os.environ.get("TMPDIR")
old_tempdir = tempfile.tempdir


def reject_bwrap_on_macos(command, *args, **kwargs):
    if command and command[0] == "/usr/bin/bwrap":
        raise AssertionError("macOS must skip the Linux-only bubblewrap probe")
    return real_run(command, *args, **kwargs)


sys.platform = "darwin"
subprocess.run = reject_bwrap_on_macos
os.environ["TMPDIR"] = str(alias_tmpdir)
tempfile.tempdir = None
try:
    runpy.run_path(str(test_path), run_name="__main__")
finally:
    subprocess.run = real_run
    sys.platform = real_platform
    if old_tmpdir is None:
        os.environ.pop("TMPDIR", None)
    else:
        os.environ["TMPDIR"] = old_tmpdir
    tempfile.tempdir = old_tempdir
    alias_tmpdir.unlink()
    shutil.rmtree(real_tmpdir)

print("macOS sandbox profile probe skipped")
