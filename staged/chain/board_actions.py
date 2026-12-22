"""Explicitly configured board commands; never interpret browser input as a shell command."""
import re

BUILTINS = (
    {'id': 'pick', 'label': 'Pick next PR', 'scope': 'global', 'help': 'Refresh the next eligible pull request.'},
    {'id': 'run', 'label': 'Run chain', 'scope': 'pr', 'help': 'Review and fix this PR; do not request landing.'},
    {'id': 'land', 'label': 'Land PR', 'scope': 'pr', 'help': 'Skip the initial review and run the landing audit; it can approve and merge this PR.'},
    {'id': 'build', 'label': 'Build issue', 'scope': 'issue', 'help': 'Build this issue and open a draft PR.'},
    {'id': 'accept', 'label': 'Accept issue', 'scope': 'issue', 'help': 'Add the status/accepted label so the background loop builds this issue in its normal order.'},
)


def catalog(configured):
    out = list(BUILTINS)
    seen = {a['id'] for a in out}
    if not isinstance(configured, list):
        return out
    for item in configured:
        if not isinstance(item, dict):
            continue
        name, label, scope, argv = (item.get(k) for k in ('id', 'label', 'scope', 'argv'))
        if (not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,39}', name) or name in seen
                or not isinstance(label, str) or not label.strip() or len(label) > 80
                or scope not in ('global', 'pr', 'issue') or not isinstance(argv, list) or not argv
                or any(not isinstance(x, str) or not x or len(x) > 1000 for x in argv)):
            continue
        allowed = {'{pr}'} if scope == 'pr' else {'{issue}'} if scope == 'issue' else set()
        if any(('{' in x or '}' in x) and x not in allowed for x in argv):
            continue
        seen.add(name)
        out.append({'id': name, 'label': label, 'scope': scope, 'help': 'Run a configured local command.', 'argv': argv})
    return out


def command(configured, name, number, chain, python):
    action = next((a for a in catalog(configured) if a['id'] == name), None)
    if not action:
        raise ValueError('unknown action')
    scope = action['scope']
    if scope != 'global' and (isinstance(number, bool) or not isinstance(number, int) or number < 1):
        raise ValueError('a positive item number is required')
    if scope == 'global' and number is not None:
        raise ValueError('this action does not take an item number')
    if name == 'pick':
        argv = [python, '-B', chain, 'pick', '--all']
    elif name in ('run', 'land'):
        argv = [python, '-B', chain, name, str(number)]
        if name == 'land':
            argv.append('--land')
    elif name == 'build':
        argv = [python, '-B', chain, 'issue', str(number)]
    elif name == 'accept':
        argv = [python, '-B', chain, 'accept', str(number)]
    else:
        argv = [str(number) if x in ('{pr}', '{issue}') else x for x in action['argv']]
    return action, argv
