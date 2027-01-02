"""A timed-out command must not leave its ordinary descendants running."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import time

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(),
                      KIT_WORK=str(work / 'work'), PR_CHAIN_WT_ROOT=str(work / 'wt'))
    loader = importlib.machinery.SourceFileLoader('pc161', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    p = pc.sh(sys.executable, '-c', 'import sys; print("out"); print("err", file=sys.stderr)')
    assert (p.returncode, p.stdout.strip(), p.stderr.strip()) == (0, 'out', 'err')
    assert pc.sh(sys.executable, '-c', 'raise SystemExit(4)').returncode == 4
    try:
        pc.sh(sys.executable, '-c', 'raise SystemExit(4)', check=True)
    except RuntimeError:
        pass
    else:
        raise AssertionError('nonzero command with check=True did not fail')
    assert pc.sh(str(work / 'missing')).returncode == 127
    try:
        pc.sh(str(work / 'missing'), check=True)
    except RuntimeError:
        pass
    else:
        raise AssertionError('missing command with check=True did not fail')
    ready, marker = work / 'ready', work / 'after-timeout'
    child = (f'import pathlib,time; pathlib.Path({str(ready)!r}).write_text("ready"); '
             f'time.sleep(3); pathlib.Path({str(marker)!r}).write_text("survived")')
    parent = f'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",{child!r}]); time.sleep(30)'
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'])
    try:
        try:
            pc.sh(sys.executable, '-c', parent, timeout=1.5)
        except RuntimeError as exc:
            assert 'timed out' in str(exc), exc
        else:
            raise AssertionError('command did not time out')
        assert ready.exists(), 'descendant did not start before timeout'
        assert unrelated.poll() is None, 'timeout killed an unrelated process'
        time.sleep(2)
        assert not marker.exists(), 'descendant continued after timeout'
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=120)
    real_kill_group = pc.procs.kill_group
    def failed_cleanup(pgid, sig):
        real_kill_group(pgid, sig)
        raise PermissionError('simulated failure')
    pc.procs.kill_group = failed_cleanup
    try:
        try:
            pc.sh(sys.executable, '-c', 'import time; time.sleep(30)', timeout=.2)
        except RuntimeError as exc:
            assert 'cleanup failed' in str(exc), exc
        else:
            raise AssertionError('cleanup failure was hidden')
    finally:
        pc.procs.kill_group = real_kill_group
print('command timeout process-group checks passed')
