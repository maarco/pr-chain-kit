import os
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery


def test_recovery_lock_wait_times_out(tmp_path):
    lock_path = tmp_path / "run.lock"
    holder_code = "import fcntl,sys,time; f=open(sys.argv[1], 'a'); fcntl.flock(f, fcntl.LOCK_EX); print('ready', flush=True); time.sleep(5)"
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(lock_path)],
        stdout=subprocess.PIPE,
        text=True,
        env=dict(os.environ, HOME="/home/almazan/pr-chain/pr-chain-kit/work/scratch-home"),
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        with pytest.raises(TimeoutError, match="stage lock"):
            recovery.acquire_stage_lock(tmp_path, timeout=0.15)
    finally:
        holder.terminate()
        holder.wait(timeout=2)


def test_recovery_lock_accepts_unlimited_wait_when_uncontended(tmp_path):
    lock, waited = recovery.acquire_stage_lock(tmp_path, timeout=None)
    try:
        assert waited is False
    finally:
        lock.close()
