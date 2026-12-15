"""A managed upgrade must exec the selected release and keep the board port (#327)."""
import http.client
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]


def make_archive(release, version):
    version_number = version.removeprefix("v")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in sorted(release.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            relative = path.relative_to(release)
            data = path.read_bytes()
            if relative.as_posix() == "pr_chain_kit/__init__.py":
                data = f'__version__ = "{version_number}"\n'.encode()
            info = tarfile.TarInfo(f"pr-chain-kit-test/{relative.as_posix()}")
            info.size = len(data)
            info.mode = path.stat().st_mode & 0o755
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def wait_for_version(port, expected, process, log_path, timeout=20):
    deadline = time.monotonic() + timeout
    last_response = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = log_path.read_text(encoding="utf-8")
            raise AssertionError(
                f"board exited with {process.returncode} before serving {expected}; output: {output!r}"
            )
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updates", timeout=1) as response:
                last_response = json.loads(response.read())
            if last_response.get("running_version") == expected:
                return last_response
        except (OSError, ValueError, http.client.HTTPException):
            pass
        time.sleep(0.1)
    raise AssertionError(f"board did not serve {expected}; last response: {last_response!r}")


def main():
    sys.path.insert(0, str(ROOT))
    from pr_chain_kit import updates

    with tempfile.TemporaryDirectory(prefix="board-restart-activation-") as raw_tmp:
        tmp = pathlib.Path(raw_tmp)
        root = tmp / "managed"
        work = tmp / "work"
        work.mkdir()
        config_path = tmp / "pr-chain.toml"
        config_path.write_text(
            '[repo]\nslug = "org/app"\n\n[updates]\nenabled = false\n',
            encoding="utf-8",
        )
        config_path.chmod(0o600)

        initial_version = updates.install(root, ROOT, ROOT / "pr_chain_kit")
        initial_release = (root / "current").resolve()
        version_parts = initial_version.removeprefix("v").split(".")
        version_parts[-1] = str(int(version_parts[-1]) + 1)
        target_version = "v" + ".".join(version_parts)
        archive = make_archive(initial_release, target_version)

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]

        environment = {
            **os.environ,
            "PR_CHAIN_CONFIG": str(config_path),
            "KIT_WORK": str(work),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        log_path = tmp / "board.log"
        original_latest_release = updates.latest_release
        process = None
        try:
            with log_path.open("w", encoding="utf-8") as output:
                process = subprocess.Popen(
                    [sys.executable, "-B", str(initial_release / "bin" / "pr-chain-board"), str(port)],
                    env=environment,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                )
                try:
                    before = wait_for_version(port, initial_version, process, log_path)
                    assert before["managed"] is True and before["installed_version"] == initial_version, before

                    updates.latest_release = lambda: (target_version, archive)
                    staged = updates.check(root, config_path=config_path)
                    assert staged["status"] == "available" and staged["staged_version"] == target_version, staged
                    requested = updates.request_upgrade(
                        root,
                        target_version,
                        requested_by="board-restart-test",
                        config_path=config_path,
                    )
                    assert requested["status"] == "draining", requested
                    activated = updates.complete_upgrade_if_drained(root, config_path=config_path)
                    assert activated and activated["state"] == "done", activated
                    assert (root / "current").resolve().name == target_version

                    after = wait_for_version(port, target_version, process, log_path)
                    assert after["managed"] is True and after["installed_version"] == target_version, after
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
        finally:
            updates.latest_release = original_latest_release

    print("board restart activation exec checks passed")


if __name__ == "__main__":
    main()
