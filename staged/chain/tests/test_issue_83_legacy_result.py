"""A legacy in-flight record without an output boundary cannot prove success."""
import hashlib
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery

with tempfile.TemporaryDirectory(prefix='issue83-legacy-result-') as tmp:
    outdir = pathlib.Path(tmp)
    (outdir / 'out.jsonl').write_text('{"type":"result","is_error":false,"subtype":"success"}\n')
    command = ['example-agent']
    (outdir / 'run.json').write_text(json.dumps({
        'status': 'starting', 'template_version': hashlib.sha256(b'example-agent').hexdigest()}))
    action, record = recovery.prepare(outdir, command, outdir, outdir, owner_waited=True)
    assert action == 'launch' and record['recreated'], (action, record)
print('issue 83 legacy result: PASS')
