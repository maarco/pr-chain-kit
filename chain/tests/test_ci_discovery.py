"""CI rejects unregistered pytest tests and propagates pytest failures."""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_test_discovery as guard

assert guard.missing_tests('def test_not_run(tmp_path):\n    pass\n') == {'test_not_run'}
assert guard.missing_tests('def test_called():\n    pass\ntest_called()\n') == set()
assert guard.missing_tests('import pytest\ndef test_run(tmp_path):\n    pass\nif __name__ == "__main__":\n    pytest.main([__file__])\n') == set()
assert guard.missing_tests('def test_run(): pass\ndef main(): test_run()\nmain()\n') == set()
assert guard.missing_tests('def test_skipped(): pass\ndef helper(): test_skipped()\n') == {'test_skipped'}
assert guard.missing_tests('class TestCases:\n    def test_case(self): pass\n') == {'TestCases'}
assert guard.missing_tests('import unittest\nclass TestCases(unittest.TestCase): pass\nunittest.main()\n') == set()
assert guard.missing_tests('import unittest\nclass TestCases: pass\nunittest.main()\n') == {'TestCases'}
with tempfile.TemporaryDirectory(prefix='ci-discovery-') as tmp:
    test = Path(tmp) / 'test_unregistered.py'
    test.write_text('def test_skipped(tmp_path):\n    assert False\n')
    assert guard.check(Path(tmp)) == {'test_unregistered.py': ['test_skipped']}
    issue_353_modules = {'test_issue_353_limit_status.py', 'test_issue_353_merge_flow_client.py'}
    assert issue_353_modules <= guard.PYTEST_MODULES, issue_353_modules - guard.PYTEST_MODULES
    assert 'test_validate_config_github.py' in guard.PYTEST_MODULES
    assert 'test_issue_379_merge_check_timeout.py' in guard.PYTEST_MODULES
    assert 'test_issue_496_host_check_slots.py' in guard.PYTEST_MODULES
    lock_test = Path(guard.__file__).parent / 'tests' / 'test_issue_72_board_locks.py'
    assert guard.missing_tests(lock_test.read_text()) == set()
    issue_395_test = Path(guard.__file__).parent / 'tests' / 'test_issue_395_blank_ui_screenshots.py'
    if issue_395_test.exists():
        assert guard.missing_tests(issue_395_test.read_text()) == set(), 'issue #395 has unrun tests'
    assert guard.check(Path(guard.__file__).parent / 'tests') == {}
    script = Path(tmp) / 'check_test_discovery.py'
    script.write_text(Path(guard.__file__).read_text())
    test_dir = Path(tmp) / 'tests'
    test_dir.mkdir()
    (test_dir / test.name).write_text(test.read_text())
    result = subprocess.run([sys.executable, '-B', str(script)], capture_output=True, text=True, check=False)
    assert result.returncode != 0 and 'test_unregistered.py' in result.stderr
    result = subprocess.run([sys.executable, '-m', 'pytest', '-q', str(test)], capture_output=True, text=True, check=False)
    assert result.returncode != 0 and 'test_skipped' in result.stdout
print('CI discovery guard: PASS')
