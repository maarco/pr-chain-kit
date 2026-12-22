"""Only an integer exit code from the matching attempt is recoverable."""
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery

with tempfile.TemporaryDirectory(prefix='issue151-record-') as tmp:
    outdir = pathlib.Path(tmp)
    record = {'attempt_id': 'attempt-1'}
    path = outdir / 'exit.json'
    assert recovery.recorded_rc(outdir, record) is None
    for bad in ({'attempt_id': 'other', 'rc': 0}, {'attempt_id': 'attempt-1', 'rc': True},
                {'attempt_id': 'attempt-1', 'rc': '0'}, []):
        path.write_text(json.dumps(bad))
        assert recovery.recorded_rc(outdir, record) is None, bad
    path.write_text(json.dumps({'attempt_id': 'attempt-1', 'rc': -9}))
    assert recovery.recorded_rc(outdir, record) == -9
print('issue 151 exit record validation: PASS')
