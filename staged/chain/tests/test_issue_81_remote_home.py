"""Remote read-only sandboxes retain a writable agent home."""
import pathlib
import sys
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners


def test_container_maps_readonly_sandbox_home(tmp_path):
    workspace = tmp_path / "worktree"
    host_home = tmp_path / "controller-home"
    workspace.mkdir()
    host_home.mkdir()
    command = ["bwrap", "--ro-bind", "/", "/", "--bind", str(host_home), str(host_home), "--", "agent"]
    with mock.patch.object(runners.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        runners.ContainerRunner(runners.RunnerTemplate("agent:latest")).run(command, workspace, {}, 10)
    args = run.call_args.args[0]
    assert any(args[index:index + 3] == ["--bind", "/tmp/pr-chain-home", "/tmp/pr-chain-home"]
               for index in range(len(args) - 2)), args


def test_ssh_maps_readonly_sandbox_home(monkeypatch, tmp_path):
    workspace = tmp_path / "worktree"
    host_home = tmp_path / "controller-home"
    workspace.mkdir()
    host_home.mkdir()
    command = ["bwrap", "--ro-bind", "/", "/", "--bind", str(host_home), str(host_home), "--", "agent"]
    commands = []

    def fake_ssh(args, **kwargs):
        commands.append(args[-1])
        if "tar -czf -" in args[-1]:
            import tarfile
            with tarfile.open(fileobj=kwargs["stdout"], mode="w:gz"):
                pass
        return SimpleNamespace(returncode=0, stdout="/home/remote-user\n")

    monkeypatch.setattr(runners.subprocess, "run", fake_ssh)
    runners.SSHTransport().run("host", command, workspace, {}, 10)
    stage = next(value for value in commands if value.startswith("cd "))
    assert "--bind /home/remote-user /home/remote-user" in stage, stage
    assert "HOME=/home/remote-user" in stage, stage
