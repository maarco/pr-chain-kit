"""Dead worker roots are reclaimed without disturbing live workers."""
from __future__ import annotations

import fcntl
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain.shared_worker import (  # noqa: E402
    _hold_folder,
    _sweep_dead_workers,
    isolated_command,
)


class DeadWorkerFoldersTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="issue-659-test-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.tmp = self.base / "tmp"
        self.tmp.mkdir()
        self.patch = patch.object(tempfile, "tempdir", str(self.tmp))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def worker(self):
        return isolated_command(["true"], self.workspace, backend="host")

    def install_fake_docker(self, containers, *, hang=False):
        home = self.base / "docker-home"
        home.mkdir()
        state_path = home / "containers.json"
        docker_socket = self.base / "d"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(docker_socket))
        state_path.write_text(json.dumps({
            "containers": containers, "hang": hang, "context_host": f"unix://{docker_socket}",
        }), encoding="utf-8")
        fake_bin = self.base / "fake-bin"
        fake_bin.mkdir()
        docker = fake_bin / "docker"
        docker.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "state_path = Path.home() / 'containers.json'\n"
            "state = json.loads(state_path.read_text(encoding='utf-8'))\n"
            "args = sys.argv[1:]\n"
            "with (Path.home() / 'calls').open('a') as log:\n"
            "    log.write(args[0] + '\\n')\n"
            "if state.get('hang') is True or state.get('hang') == args[0]:\n"
            "    time.sleep(30)\n"
            "elif len(args) >= 3 and args[:3] == ['context', 'inspect', '--format']:\n"
            "    print(state['context_host'])\n"
            "elif args == ['ps', '-aq']:\n"
            "    print('\\n'.join(state['containers']))\n"
            "elif len(args) >= 4 and args[:3] == ['inspect', '--format', '{{.Id}}\\t{{json .Mounts}}']:\n"
            "    gone = [key for key in args[3:] if state['containers'][key].get('gone')]\n"
            "    for key in args[3:]:\n"
            "        container = state['containers'][key]\n"
            "        mounts = container.get('mounts_json') or json.dumps(container['mounts'])\n"
            "        if key not in gone:\n"
            "            print(key + '\\t' + mounts)\n"
            "    raise SystemExit(1 if gone else 0)  # as Docker does: it prints the others and still fails\n"
            "elif len(args) == 3 and args[:2] == ['rm', '-f']:\n"
            "    container = state['containers'].pop(args[2], None)\n"
            "    if container is None:\n"
            "        raise SystemExit(1)\n"
            "    state_path.write_text(json.dumps(state), encoding='utf-8')\n"
            "    print(args[2])\n"
            "else:\n"
            "    raise SystemExit(2)\n",
            encoding="utf-8",
        )
        docker.chmod(0o755)
        self.docker_state_path = state_path
        patcher = patch.dict(os.environ, {
            "HOME": str(home),
            "PATH": os.pathsep.join((str(fake_bin), os.environ.get("PATH", ""))),
            "DOCKER_HOST": f"unix://{docker_socket}",
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_docker_state(self):
        return json.loads(self.docker_state_path.read_text(encoding="utf-8"))

    def write_fake_docker_state(self, state):
        self.docker_state_path.write_text(json.dumps(state), encoding="utf-8")

    def test_close_removes_only_containers_mounted_under_its_worker_root(self):
        self.install_fake_docker({})
        worker = self.worker()
        self.addCleanup(worker.close)
        live_root = self.tmp / "pr-chain-worker-live"
        live_root.mkdir()
        live_lock = _hold_folder(live_root)
        self.addCleanup(live_lock.close)
        sibling = Path(f"{worker.root}-other")
        state = self.fake_docker_state()
        state["containers"] = {
            "own": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
            "live": {"mounts": [{"Type": "bind", "Source": str(live_root / "workspace")}]},
            "unmounted": {"mounts": []},
            "prefix-only": {"mounts": [{"Type": "bind", "Source": str(sibling / "workspace")}]},
            "volume": {"mounts": [{"Type": "volume", "Name": "data", "Source": str(worker.root / "workspace")}]},
        }
        self.write_fake_docker_state(state)

        log = io.StringIO()
        with patch("chain.shared_worker.sys.stderr", log):
            worker.close()

        remaining = self.fake_docker_state()["containers"]
        self.assertEqual(set(remaining), {"live", "unmounted", "prefix-only", "volume"})
        self.assertFalse(worker.root.exists())
        self.assertEqual(len(log.getvalue().splitlines()), 1)
        self.assertIn("own", log.getvalue())

    def test_close_removes_container_when_worker_parent_contains_comma(self):
        comma_parent = self.base / "tmp,with-comma"
        comma_parent.mkdir()
        tempdir_patcher = patch.object(tempfile, "tempdir", str(comma_parent))
        tempdir_patcher.start()
        self.addCleanup(tempdir_patcher.stop)
        self.install_fake_docker({})

        worker = self.worker()
        self.addCleanup(worker.close)
        self.write_fake_docker_state({"containers": {
            "own": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
        }})

        worker.close()

        self.assertEqual(self.fake_docker_state()["containers"], {})
        self.assertFalse(worker.root.exists())

    def test_close_cleans_up_when_another_container_disappears_during_the_scan(self):
        self.install_fake_docker({})
        worker = self.worker()
        self.addCleanup(worker.close)
        self.write_fake_docker_state({"containers": {
            "just-removed": {"gone": True, "mounts": []},
            "own": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
        }})
        worker.close()
        self.assertEqual(set(self.fake_docker_state()["containers"]), {"just-removed"})

    def test_startup_sweep_removes_mounts_from_missing_roots_only(self):
        stale_root = self.tmp / "pr-chain-worker-already-gone"
        live_root = self.tmp / "pr-chain-worker-still-running"
        live_root.mkdir()
        live_lock = _hold_folder(live_root)
        self.addCleanup(live_lock.close)
        self.install_fake_docker({
            "stale": {"mounts": [{"Type": "bind", "Source": str(stale_root / "workspace")}]},
            "live": {"mounts": [{"Type": "bind", "Source": str(live_root / "workspace")}]},
            "unmounted": {"mounts": []},
        })

        worker = self.worker()
        self.addCleanup(worker.close)

        self.assertEqual(set(self.fake_docker_state()["containers"]), {"live", "unmounted"})
        self.assertTrue(live_root.is_dir())

    def test_startup_sweep_keeps_container_when_worker_parent_is_not_searchable(self):
        parent = self.tmp / "private-parent"
        root = parent / "pr-chain-worker-other-user"
        (root / "workspace").mkdir(parents=True)
        self.install_fake_docker({
            "live": {"mounts": [{"Type": "bind", "Source": str(root / "workspace")}]},
        })

        parent.chmod(0)
        try:
            try:
                _sweep_dead_workers(parent)
            except PermissionError:
                pass
        finally:
            parent.chmod(0o700)

        self.assertEqual(set(self.fake_docker_state()["containers"]), {"live"})

    def test_inspect_skips_mounts_with_oversized_json_integer(self):
        self.install_fake_docker({})
        worker = self.worker()
        self.addCleanup(worker.close)
        state = self.fake_docker_state()
        state["containers"] = {
            "oversized": {"mounts": [], "mounts_json": "[" + "9" * 5000 + "]"},
            "valid": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
        }
        self.write_fake_docker_state(state)

        worker.close()

        self.assertEqual(set(self.fake_docker_state()["containers"]), {"oversized"})
        self.assertFalse(worker.root.exists())

    def test_hung_docker_inspect_does_not_hold_worker_close_open(self):
        self.install_fake_docker({})
        worker = self.worker()
        self.addCleanup(worker.close)
        state = self.fake_docker_state()
        state["containers"] = {
            "own": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
        }
        state["hang"] = "inspect"
        self.write_fake_docker_state(state)
        real_run = subprocess.run

        def run_with_short_timeout(*args, **kwargs):
            self.assertIsNotNone(kwargs.get("timeout"))
            kwargs["timeout"] = 0.05
            return real_run(*args, **kwargs)

        started = time.monotonic()
        with patch("chain.shared_worker.subprocess.run", side_effect=run_with_short_timeout):
            worker.close()

        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(set(self.fake_docker_state()["containers"]), {"own"})
        self.assertFalse(worker.root.exists())

    def docker_calls(self):
        return (self.docker_state_path.parent / "calls").read_text(encoding="utf-8").split()

    def test_scan_uses_one_batched_inspect_for_any_number_of_containers(self):
        self.install_fake_docker({})
        worker = self.worker()
        self.addCleanup(worker.close)
        (self.docker_state_path.parent / "calls").unlink(missing_ok=True)
        state = self.fake_docker_state()
        state["containers"] = {
            "own": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
            **{f"other-{index}": {"mounts": [{"Type": "bind", "Source": f"/srv/{index}"}]}
              for index in range(6)},
        }
        self.write_fake_docker_state(state)

        worker.close()

        self.assertEqual(set(self.fake_docker_state()["containers"]), {f"other-{index}" for index in range(6)})
        self.assertEqual(self.docker_calls(), ["ps", "inspect", "rm"])

    def test_docker_desktop_names_a_mount_with_its_own_prefix(self):
        self.install_fake_docker({})
        worker = self.worker()
        self.addCleanup(worker.close)
        state = self.fake_docker_state()
        state["containers"] = {
            "own": {"mounts": [{"Type": "bind", "Source": f"/host_mnt{worker.root.resolve()}/workspace"}]},
            "other": {"mounts": [{"Type": "bind", "Source": "/host_mnt/srv/x"}]},
        }
        self.write_fake_docker_state(state)
        worker.close()
        self.assertEqual(set(self.fake_docker_state()["containers"]), {"other"})

    def test_close_keeps_host_path_that_only_starts_with_desktop_prefix(self):
        self.install_fake_docker({})
        worker = self.worker()
        self.addCleanup(worker.close)
        state = self.fake_docker_state()
        state["containers"] = {
            "own": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
            "prefix-only": {"mounts": [{"Type": "bind", "Source": "/host_mntfoo/pr-chain-worker-prefix/workspace"}]},
        }
        self.write_fake_docker_state(state)

        with patch("chain.shared_worker.os.path.isdir", return_value=False):
            worker.close()

        self.assertEqual(set(self.fake_docker_state()["containers"]), {"prefix-only"})

    def test_close_batches_one_scan_for_the_root_and_the_dependency_copy(self):
        worker = self.worker()
        self.addCleanup(worker.close)
        private = self.tmp / "copies" / worker.root.name
        private.mkdir(parents=True)
        worker.dependency_copy = (private, _hold_folder(private))
        self.install_fake_docker({
            "in-root": {"mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]},
            "in-copy": {"mounts": [{"Type": "bind", "Source": "/srv/x"},
                                   {"Type": "bind", "Source": str(private / "node_modules")}]},
            "other": {"mounts": [{"Type": "bind", "Source": "/srv/x"}]},
        })
        worker.close()
        self.assertEqual(set(self.fake_docker_state()["containers"]), {"other"})
        self.assertEqual(self.docker_calls().count("ps"), 1)
        self.assertEqual(self.docker_calls().count("inspect"), 1)
        self.assertFalse(private.exists())

    def test_removal_without_an_answer_is_tried_once_and_again_at_the_next_sweep(self):
        parent = self.tmp / "hung-removal"
        parent.mkdir()
        containers = {}
        for index in range(3):
            folder = parent / f"pr-chain-worker-stale-{index}"
            folder.mkdir()
            (folder / "lock").touch()
            containers[f"stale-{index}"] = {"mounts": [{"Type": "bind", "Source": str(folder / "workspace")}]}
        self.install_fake_docker(containers)
        state = self.fake_docker_state()
        self.write_fake_docker_state(state | {"hang": "rm"})
        with patch("chain.shared_worker._WORKER_DOCKER_CLEANUP_TIMEOUT", 1, create=True):
            _sweep_dead_workers(parent)
        self.assertEqual(list(parent.iterdir()), [])

        self.write_fake_docker_state(state)
        _sweep_dead_workers(parent)
        self.assertEqual(self.fake_docker_state()["containers"], {})

    def test_startup_sweep_finishes_when_docker_is_unavailable(self):
        parent = self.tmp / "startup-sweep"
        parent.mkdir()
        for index in range(3):
            folder = parent / f"pr-chain-worker-stale-{index}"
            folder.mkdir()
            (folder / "lock").touch()

        with patch("chain.shared_worker.shutil.which", return_value=None):
            _sweep_dead_workers(parent)

        self.assertEqual(list(parent.iterdir()), [])

    def test_00_killed_controller_root_is_removed(self):
        code = ("import sys; from chain.shared_worker import isolated_command; "
                "w = isolated_command(['true'], sys.argv[1], backend='host'); "
                "print(w.root, flush=True); sys.stdin.read()")
        process = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.workspace)],
                                   cwd=ROOT, env={**os.environ, "TMPDIR": str(self.tmp)},
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.stdout.close)
        root = Path(process.stdout.readline().strip())
        self.assertTrue(root.is_dir())
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=120)
        self.assertTrue(root.is_dir())
        with self.worker():
            self.assertFalse(root.exists())

    def test_agent_that_outlives_its_controller_keeps_both_folders(self):
        from chain.shared_worker import _sweep_dead_workers

        (self.workspace / ".gitignore").write_text("modules/\n", encoding="utf-8")
        for args in (["init", "-q"], ["add", ".gitignore"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"]):
            subprocess.run(["git", "-C", str(self.workspace), *args], check=True)
        installed = self.workspace / "modules"
        installed.mkdir()
        (installed / "package").write_text("x", encoding="utf-8")
        copies = self.base / "copies"
        code = ("import subprocess, sys; from chain.shared_worker import isolated_command; "
                "w = isolated_command(['true'], sys.argv[1], backend='host', dependency_dir='modules', dependency_copies=sys.argv[2]); "
                "agent = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdout=subprocess.DEVNULL, pass_fds=w.pass_fds); "
                "print(w.root, w.dependency_copy[0], flush=True); agent.wait()")
        process = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.workspace), str(copies)],
                                   cwd=ROOT, env={**os.environ, "TMPDIR": str(self.tmp)},
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        self.addCleanup(lambda: process.stdin.closed or process.stdin.close())
        folders = [Path(p) for p in process.stdout.readline().split()]
        self.assertEqual(len(folders), 2)
        process.kill()
        process.wait(timeout=120)
        for parent in (self.tmp, copies):
            _sweep_dead_workers(parent)
        self.assertEqual([f.is_dir() for f in folders], [True, True])
        process.stdin.close()  # the agent ends
        process.stderr.read()  # its copy of the pipe closes when it is gone
        for parent in (self.tmp, copies):
            _sweep_dead_workers(parent)
        self.assertEqual([f.exists() for f in folders], [False, False])

    def test_live_root_survives(self):
        with self.worker() as live:
            with self.worker():
                self.assertTrue(live.root.is_dir())

    def test_folder_held_only_by_the_supervisor_survives(self):
        from chain.shared_worker import _container_supervisor, _hold_folder, _sweep_dead_workers

        root = self.tmp / "pr-chain-worker-orphan"
        root.mkdir()
        _hold_folder(root).close()  # the controller is gone
        spec = self.base / "spec.json"
        spec.write_text(json.dumps({"sandbox_root": str(root)}), encoding="utf-8")
        seen = []

        def next_worker(_fd, _operation, real=fcntl.flock):
            real(_fd, _operation)
            if not seen and _operation & fcntl.LOCK_SH and _operation & fcntl.LOCK_NB:
                seen.append(True)
                _sweep_dead_workers(self.tmp)
                self.assertTrue(root.is_dir())

        with patch.object(fcntl, "flock", next_worker), self.assertRaises(KeyError):
            _container_supervisor(spec)  # stops at the first missing field, after it took the lock
        self.assertTrue(seen)
        _sweep_dead_workers(self.tmp)
        self.assertFalse(root.exists())

    def test_legacy_age_uses_newest_top_level_change(self):
        old = self.tmp / "pr-chain-worker-old"
        fresh = self.tmp / "pr-chain-worker-fresh"
        recent_child = self.tmp / "pr-chain-worker-recent-child"
        for path in (old, fresh, recent_child):
            path.mkdir()
        child = recent_child / "output"
        child.write_text("in use", encoding="utf-8")
        past = time.time() - 25 * 60 * 60
        os.utime(old, (past, past))
        os.utime(recent_child, (past, past))
        with self.worker():
            self.assertFalse(old.exists())
            self.assertTrue(fresh.is_dir())
            self.assertTrue(recent_child.is_dir())

    def test_link_is_not_followed(self):
        target = self.base / "target"
        target.mkdir()
        (target / "keep").write_text("keep", encoding="utf-8")
        link = self.tmp / "pr-chain-worker-link"
        link.symlink_to(target, target_is_directory=True)
        with self.worker():
            self.assertTrue(link.is_symlink())
            self.assertTrue((target / "keep").is_file())

    def test_recent_nested_legacy_write_keeps_root(self):
        root = self.tmp / "pr-chain-worker-legacy"
        output = root / "workspace" / "results.txt"
        output.parent.mkdir(parents=True)
        output.write_text("started", encoding="utf-8")
        old = time.time() - 25 * 60 * 60
        os.utime(root, (old, old))
        os.utime(output.parent, (old, old))
        output.write_text("worker still running", encoding="utf-8")
        with self.worker():
            self.assertTrue(root.is_dir(), "recent worker output was deleted with its no-lock root")

    def test_active_legacy_root_survives(self):
        from chain.shared_worker import _sweep_dead_workers

        root = self.tmp / "pr-chain-worker-active-legacy"
        work = root / "workspace"
        work.mkdir(parents=True)
        (work / "input").write_text("worker data", encoding="utf-8")
        old = time.time() - 25 * 60 * 60
        for path in (root, work, work / "input"):
            os.utime(path, (old, old))
        worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=work)

        def stop_worker():
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=120)

        self.addCleanup(stop_worker)
        _sweep_dead_workers(self.tmp)
        self.assertIsNone(worker.poll())
        self.assertTrue(root.is_dir(), "an active legacy worker lost its idle root")


if __name__ == "__main__":
    unittest.main()
