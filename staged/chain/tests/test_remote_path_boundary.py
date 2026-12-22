"""Remote runners must use remote paths and keep controller config out of stage environments."""
import io
import pathlib
import sys
import tarfile
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners


def test_ssh_restores_results_and_drops_controller_temp_paths(monkeypatch, tmp_path):
    worktree = tmp_path / "actual-worktree"
    worktree.mkdir()
    target = worktree / "edited.txt"
    target.write_text("before")
    deleted = worktree / "deleted.txt"
    deleted.write_text("before")
    remote_files = {"edited.txt": b"after"}
    commands = []

    def fake_run(args, **kwargs):
        command = args[-1]
        commands.append(command)
        if "tar -czf -" in command:
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w:gz") as archive:
                for name, content in remote_files.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(content)
                    archive.addfile(info, io.BytesIO(content))
            kwargs["stdout"].write(data.getvalue())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runners.subprocess, "run", fake_run)
    runners.SSHTransport().run(
        "test-host", ["agent"], worktree,
        {"TMPDIR": "/controller/wt.tmp", "TMP": "/controller/tmp", "TEMP": "/controller/temp"}, 10,
    )

    assert target.read_text() == "after"
    assert not deleted.exists()
    stage_command = next(command for command in commands if command.startswith("cd "))
    assert all(key not in stage_command for key in ("TMPDIR=", "TMP=", "TEMP="))


def test_ssh_drops_controller_readonly_binds(monkeypatch, tmp_path):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    commands = []

    def fake_run(args, **kwargs):
        command = args[-1]
        commands.append(command)
        if "tar -czf -" in command:
            with tarfile.open(fileobj=kwargs["stdout"], mode="w:gz"):
                pass
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runners.subprocess, "run", fake_run)
    controller_checkout = str(tmp_path / "controller-checkout")
    command = ["/usr/bin/bwrap", "--ro-bind", "/", "/",
               "--ro-bind", controller_checkout, controller_checkout,
               "--ro-bind", str(workspace), str(workspace), "--", "agent"]
    runners.SSHTransport().run("test-host", command, workspace, {}, 10)

    stage_command = next(command for command in commands if command.startswith("cd "))
    assert controller_checkout not in stage_command, stage_command
    assert "--ro-bind / /" in stage_command, stage_command
    assert str(workspace) not in stage_command, stage_command


def test_container_does_not_mount_controller_gh_config(tmp_path):
    gh_config = tmp_path / "controller-gh"
    gh_config.mkdir()
    (gh_config / "hosts.yml").write_text("oauth_token: controller-secret")
    with mock.patch.object(runners.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        runners.ContainerRunner(runners.RunnerTemplate(image="agent:latest")).run(
            ["agent"], tmp_path, {"GH_CONFIG_DIR": str(gh_config)}, 10
        )
    args = run.call_args.args[0]
    assert not any(str(gh_config) in arg for arg in args)


def test_container_remaps_controller_readonly_bind_sources(tmp_path):
    workspace = tmp_path / "review-worktree"
    workspace.mkdir()
    command = ["/usr/bin/bwrap", "--ro-bind", "/controller/repo", "/controller/repo",
               "--ro-bind", "/controller/worktrees", "/controller/worktrees",
               "--ro-bind", str(workspace), str(workspace), "--", "agent"]
    with mock.patch.object(runners.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        runners.ContainerRunner(runners.RunnerTemplate(image="agent:latest")).run(command, workspace, {}, 10)
    args = run.call_args.args[0]
    assert "/controller/repo" not in args and "/controller/worktrees" not in args, args


def test_container_preserves_readonly_root_bind(tmp_path):
    command = ["/usr/bin/bwrap", "--ro-bind", "/", "/", "--", "agent"]
    with mock.patch.object(runners.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        runners.ContainerRunner(runners.RunnerTemplate(image="agent:latest")).run(command, tmp_path, {}, 10)
    args = run.call_args.args[0]
    assert any(args[i:i + 3] == ["--ro-bind", "/", "/"] for i in range(len(args) - 2)), args


def test_container_preserves_readonly_worktree_when_parent_bind_is_removed(tmp_path):
    workspace = tmp_path / "worktrees" / "review"
    workspace.mkdir(parents=True)
    parent = str(workspace.parent)
    command = ["/usr/bin/bwrap", "--dev-bind", "/", "/", "--ro-bind", parent, parent,
               "--", "agent"]
    with mock.patch.object(runners.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        runners.ContainerRunner(runners.RunnerTemplate(image="agent:latest")).run(command, workspace, {}, 10)
    args = run.call_args.args[0]
    assert any(args[i:i + 3] == ["--ro-bind", "/workspace", "/workspace"] for i in range(len(args) - 2)), args


if __name__ == "__main__":  # CI runs every test file as a script
    import pytest

    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
