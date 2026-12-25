"""A finished attempt is recovered even if restart acquires its lock immediately."""
import hashlib
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery

with tempfile.TemporaryDirectory(prefix='issue151-delayed-') as tmp:
    outdir = pathlib.Path(tmp)
    prior = {'status': 'running', 'template_version': hashlib.sha256(b'agent').hexdigest(),
             'attempt_id': 'attempt-1', 'output_start': 0, 'instance_id': recovery.instance_id(),
             'checkout': {'path': tmp, 'head': ''}, 'cwd': tmp, 'recreated': False, 'updated': 1.0,
             'agent_session': {'pid': 4242, 'start': 'marker'}}
    (outdir / 'run.json').write_text(json.dumps(prior))
    (outdir / 'exit.json').write_text(json.dumps({'attempt_id': 'attempt-1', 'rc': 1}))
    action, result = recovery.prepare(outdir, ['agent'], outdir, outdir, owner_waited=False)
    assert action == 'complete' and result['rc'] == 1, (action, result)
print('issue 151 delayed recovery: PASS')
