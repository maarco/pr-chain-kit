"""Remote stages must write reports to the controller's stage output directory."""
import io
import pathlib
import sys
import tarfile
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners


def test_container_mounts_stage_output_and_maps_writable_bind(tmp_path):
    workspace = tmp_path / "worktree"
    output = tmp_path / "stage-output"
    workspace.mkdir()
    output.mkdir()
    command = ["/usr/bin/bwrap", "--dev-bind", "/", "/", "--bind", str(output), str(output), "--", "agent"]
    with mock.patch.object(runners.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        runners.ContainerRunner(runners.RunnerTemplate("agent:latest")).run(
            command, workspace, {"PR_CHAIN_RUNNER_OUTPUT_DIR": str(output)}, 10
        )
    args = run.call_args.args[0]
    assert "/pr-chain-output" in args
    assert any(args[index:index + 2] == ["--volume", f"{output}:/pr-chain-output"]
               for index in range(len(args) - 1))
    assert any(args[index:index + 3] == ["--bind", "/pr-chain-output", "/pr-chain-output"]
               for index in range(len(args) - 2))


def test_ssh_stages_and_restores_output_files(tmp_path, monkeypatch):
    workspace = tmp_path / "worktree"
    output = tmp_path / "stage-output"
    workspace.mkdir()
    output.mkdir()
    (output / "old.txt").write_text("before")
    command = ["/usr/bin/bwrap", "--dev-bind", "/", "/", "--bind", str(output), str(output), "--", "agent"]
    uploaded_output = False
    def fake_ssh(args, **kwargs):
        nonlocal uploaded_output
        if "tar -xzf -" in args[-1]:
            with tarfile.open(fileobj=kwargs["stdin"], mode="r:gz") as archive:
                uploaded_output = any(name.startswith("stage-output/") for name in archive.getnames())
        if "tar -czf -" in args[-1] and "stage-output" in args[-1]:
            with tarfile.open(fileobj=kwargs["stdout"], mode="w:gz") as archive:
                data = b"review verdict"
                info = tarfile.TarInfo("verdict.md")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        elif "tar -czf -" in args[-1]:
            with tarfile.open(fileobj=kwargs["stdout"], mode="w:gz"):
                pass
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runners.subprocess, "run", fake_ssh)
    runners.SSHTransport().run("host", command, workspace,
                               {"PR_CHAIN_RUNNER_OUTPUT_DIR": str(output)}, 10)
    assert uploaded_output
    assert (output / "verdict.md").read_text() == "review verdict"
