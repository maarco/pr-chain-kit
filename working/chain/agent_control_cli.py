"""Agent-side access to an existing per-run control mailbox."""
import argparse
import json
import sys

from agent_mailbox import AgentMailbox, MailboxError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--run', required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('poll')
    for name in ('ack', 'complete', 'fail'):
        command = sub.add_parser(name)
        command.add_argument('request')
        if name != 'ack':
            command.add_argument('--detail', default='')
    args = parser.parse_args(argv)
    try:
        mailbox = AgentMailbox(args.root, args.run, create=False)
        if args.action == 'poll':
            value = mailbox.pending()
        else:
            status = {'ack': 'acknowledged', 'complete': 'completed', 'fail': 'failed'}[args.action]
            value = mailbox.advance(args.request, status, getattr(args, 'detail', ''))
    except (MailboxError, OSError) as exc:
        print(f'agent control: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(value))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
