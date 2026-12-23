#!/usr/bin/env python3
"""The update probe must not block on a reverse hostname lookup (macOS runners stall ~30 s in socket.getfqdn)."""

import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pr_chain_kit import updates  # noqa: E402


def main():
    base = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-no-fqdn-")).resolve()
    old_pythonpath = os.environ.get("PYTHONPATH")
    try:
        slow_dns = base / "slow-dns"
        slow_dns.mkdir()
        # The probe subprocess inherits PYTHONPATH, so this makes its getfqdn take longer than the probe's 15 s cap.
        (slow_dns / "sitecustomize.py").write_text(
            "import socket, time\n"
            "def slow_getfqdn(*args, **kwargs):\n"
            "    time.sleep(20)\n"
            "    return 'localhost'\n"
            "socket.getfqdn = slow_getfqdn\n"
        )
        os.environ["PYTHONPATH"] = str(slow_dns) + (os.pathsep + old_pythonpath if old_pythonpath else "")
        installed = updates.install(base / "managed", ROOT, ROOT / "pr_chain_kit")
        assert installed == "v0.1.0", installed
        print("test_issue_17_probe_no_fqdn: PASS")
    finally:
        if old_pythonpath is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = old_pythonpath
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    main()
