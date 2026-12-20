"""Restore an agent's filtered environment after systemd-run enters its scope."""
import json
import os
import sys


def main():
    fd = int(sys.argv[1])
    command = sys.argv[2:]
    if not command:
        raise SystemExit('missing agent command')
    with os.fdopen(fd, 'r', encoding='utf-8') as stream:
        environment = json.load(stream)
    if not isinstance(environment, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in environment.items()):
        raise SystemExit('invalid agent environment')
    os.execvpe(command[0], command, environment)


if __name__ == '__main__':
    main()
