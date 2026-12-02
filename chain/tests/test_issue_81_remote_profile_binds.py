"""Remote runners must remove controller-only writable sandbox binds."""
import pathlib
import sys
import tarfile
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners  # noqa: E402


def test_remote_runners_drop_controller_profile_binds(monkeypatch, tmp_path):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    host_output = tmp_path / "controller-output"
    host_home = tmp_path / "controller-home"
    host_output.mkdir()
    host_home.mkdir()
    command = ["/usr/bin/bwrap", "--ro-bind", "/", "/", "--bind", str(host_output),
               str(host_output), "--bind", str(host_home), str(host_home), "--", "agent"]
    ssh_commands = []

    def fake_ssh(args, **kwargs):
        remote_command = args[-1]
        ssh_commands.append(remote_command)
        if "tar -czf -" in remote_command:
            with tarfile.open(fileobj=kwargs["stdout"], mode="w:gz"):
                pass
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runners.subprocess, "run", fake_ssh)
    assert runners.SSHTransport().run("host", command, workspace, {}, 10) == 0
    ssh_stage = next(value for value in ssh_commands if "cd " in value)
    assert str(host_output) not in ssh_stage and str(host_home) not in ssh_stage, ssh_stage

    with mock.patch.object(runners.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        result = runners.ContainerRunner(runners.RunnerTemplate(image="agent:latest")).run(
            command, workspace, {}, 10
        )
    assert result == 0
    container_args = run.call_args.args[0]
    assert str(host_output) not in container_args and str(host_home) not in container_args, container_args


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
