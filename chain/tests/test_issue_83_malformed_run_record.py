import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery


def test_non_object_run_record_is_replaced_as_malformed(tmp_path):
    outdir = tmp_path / "stage"
    outdir.mkdir()
    (outdir / "run.json").write_text("[]")

    action, record = recovery.prepare(outdir, ["agent", "--run"], tmp_path, tmp_path)

    assert action == "launch"
    assert record["status"] == "starting"
    assert record["recreated"] is False
    assert json.loads((outdir / "run.json").read_text()) == record


def test_non_object_json_output_is_not_a_successful_result(tmp_path):
    (tmp_path / "out.jsonl").write_text("[]\n")

    assert recovery.result_rc(tmp_path) == 1
