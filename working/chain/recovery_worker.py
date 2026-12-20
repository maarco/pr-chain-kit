"""Supervise an opted-in stage and persist its actual exit status after controller death."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from atomic import write_json_atomic


def main(args):
    outdir, attempt, lock_fd, *command = args
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, check=False, pass_fds=(int(lock_fd),))
        rc = completed.returncode
    except OSError as exc:
        print(f'could not start stage agent: {exc}', file=sys.stderr)
        rc = 127
    write_json_atomic(Path(outdir) / 'exit.json', {'attempt_id': attempt, 'rc': rc})
    return rc if rc >= 0 else 128 - rc


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
