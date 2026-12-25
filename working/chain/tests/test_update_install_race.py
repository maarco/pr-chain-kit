#!/usr/bin/env python3
"""Concurrent creation of one managed root must preserve the winning install."""
import pathlib
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT))
from pr_chain_kit import updates


def main():
    parent = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-install-race-")).resolve()
    root = parent / "managed"
    barrier = threading.Barrier(2)
    replace = updates.os.replace
    errors = []

    def synchronized_replace(source, target):
        if pathlib.Path(target) == root:
            barrier.wait(timeout=60)
        return replace(source, target)

    def install():
        try:
            updates.install(root, ROOT, ROOT / "pr_chain_kit")
        except Exception as exc:
            errors.append(exc)

    updates.os.replace = synchronized_replace
    threads = [threading.Thread(target=install) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    finally:
        updates.os.replace = replace
    assert all(not thread.is_alive() for thread in threads), "install calls did not finish"
    assert (root / "current").is_symlink(), f"winning installation was removed: {errors!r}"
    assert (root / "bin" / "pr-chain").is_file()
    print("test_update_install_race: concurrent install preserves published root: ok")


if __name__ == "__main__":
    main()
