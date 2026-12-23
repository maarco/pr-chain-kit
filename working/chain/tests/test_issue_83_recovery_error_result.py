"""A failed agent result must not be recovered as a successful run."""
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery

with tempfile.TemporaryDirectory(prefix='issue83-error-result-') as tmp:
    output = pathlib.Path(tmp) / 'out.jsonl'
    for event in ({'type': 'result', 'is_error': True, 'subtype': 'error_during_execution'},
                  {'type': 'result', 'subtype': 'error_max_turns'}):
        output.write_text(json.dumps(event) + '\n')
        assert recovery.result_rc(pathlib.Path(tmp)) != 0, event
    output.write_text(json.dumps({'type': 'result', 'is_error': False, 'subtype': 'success'}) + '\n')
    assert recovery.result_rc(pathlib.Path(tmp)) == 0
print('issue 83 failed result recovery: PASS')
