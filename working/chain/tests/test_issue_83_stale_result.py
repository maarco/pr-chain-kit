"""A recreated run must not inherit a result from a previous attempt."""
import hashlib
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery

with tempfile.TemporaryDirectory(prefix='issue83-stale-result-') as tmp:
    outdir = pathlib.Path(tmp)
    old = b'{"type":"result","subtype":"success","is_error":false}\n'
    (outdir / 'out.jsonl').write_bytes(old)
    command = ['example-agent']
    prior = {'status': 'starting', 'template_version': hashlib.sha256(b'example-agent').hexdigest(),
             'output_start': len(old)}
    (outdir / 'run.json').write_text(json.dumps(prior))
    action, record = recovery.prepare(outdir, command, outdir, outdir, owner_waited=True)
    assert action == 'launch' and record['recreated'], (action, record)
print('issue 83 stale result: PASS')
