"""An idle loop must restart on a newly activated release before launching another job."""
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
try:
    from pr_chain_kit import updates
except ImportError:
    updates = None


def main():
    target_fn = getattr(updates, "loop_restart_target", None)
    assert callable(target_fn), "loop has no pre-launch adoption decision for an activated release"
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        old = root / "releases" / "v1"
        new = root / "releases" / "v2"
        old.mkdir(parents=True)
        new.mkdir()
        (root / "current").symlink_to(pathlib.Path("releases/v2"))
        assert target_fn(root, old, idle=True) == new
        assert target_fn(root, old, idle=False) is None
        assert target_fn(root, new, idle=True) is None
    test_launch_is_serialized_with_activation()
    test_launch_is_blocked_during_drain()
    test_scoped_drain_allows_other_repo_and_resume()
    print("updates loop adoption: idle selection and launch serialization: ok")


def test_launch_is_serialized_with_activation():
    import threading
    import time

    launch_if_current = getattr(updates, "launch_if_current", None)
    assert callable(launch_if_current), "managed launch has no activation lock"
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        old = root / "releases" / "v1"
        new = root / "releases" / "v2"
        old.mkdir(parents=True)
        new.mkdir()
        (root / "state").mkdir()
        (root / "current").symlink_to(pathlib.Path("releases/v1"))
        launch_started = threading.Event()
        writer_attempting = threading.Event()
        calls = []

        def activate():
            assert launch_started.wait(1)
            writer_attempting.set()
            with (root / "state" / "update.lock").open("a") as lock:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
                updates._activate(root, "v2")

        writer = threading.Thread(target=activate)

        def launch():
            calls.append("old-release-work")
            launch_started.set()
            assert writer_attempting.wait(1)
            time.sleep(0.05)
            assert (root / "current").resolve() == old, "activation crossed an in-flight launch"
            return "started"

        writer.start()
        result = launch_if_current(root, old, launch)
        writer.join(2)
        assert not writer.is_alive(), "activation remained blocked after launch"
        assert result == "started" and calls == ["old-release-work"]
        assert (root / "current").resolve() == new
        assert launch_if_current(root, old, lambda: calls.append("stale-work")) is None
        assert calls == ["old-release-work"], "stale release launched after activation"


def test_launch_is_blocked_during_drain():
    launch_if_current = getattr(updates, "launch_if_current", None)
    assert callable(launch_if_current), "managed launch has no activation lock"
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        old = root / "releases" / "v1"
        old.mkdir(parents=True)
        (root / "state").mkdir()
        (root / "current").symlink_to(pathlib.Path("releases/v1"))
        (root / "state" / "upgrade-request.json").write_text(
            '{"state":"draining","target_version":"v2"}', encoding="utf-8"
        )
        calls = []
        result = launch_if_current(root, old, lambda: calls.append("new-chain"))
        assert result is None and calls == [], "new chain launched after drain request"


def test_scoped_drain_allows_other_repo_and_resume():
    launch_if_current = getattr(updates, "launch_if_current", None)
    assert callable(launch_if_current), "managed launch has no activation lock"
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        old = root / "releases" / "v1"
        old.mkdir(parents=True)
        (root / "state").mkdir()
        (root / "current").symlink_to(pathlib.Path("releases/v1"))
        (root / "state" / "upgrade-request.json").write_text(
            '{"state":"draining","target_version":"v2","repo_slug":"org/app"}', encoding="utf-8"
        )
        calls = []
        other = launch_if_current(
            root, old, lambda: calls.append("other-repo") or "started", repo_slug="org/long"
        )
        assert other == "started" and calls == ["other-repo"], "another repo was blocked by a scoped drain"
        blocked = launch_if_current(root, old, lambda: calls.append("new-chain"), repo_slug="org/app")
        assert blocked is None and calls == ["other-repo"], "draining repo launched new work"
        resumed = launch_if_current(
            root, old, lambda: calls.append("resume") or "started", repo_slug="org/app", allow_during_drain=True
        )
        assert resumed == "started" and calls == ["other-repo", "resume"], "resume was blocked during a drain"


if __name__ == "__main__":
    main()
