"""A GitHub source tarball lists its top-level folder as its own entry; the updater must accept it (#318)."""
import io
import pathlib
import sys
import tarfile
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pr_chain_kit import updates

TOP = "owner-pr-chain-kit-abc1234"


def tarball(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


with tempfile.TemporaryDirectory() as tmp:
    dest = pathlib.Path(tmp) / "stage"
    dest.mkdir()
    # Shaped like GitHub's tarball: the top folder, a subfolder, then files.
    updates._extract(tarball([(TOP + "/", None), (TOP + "/pr_chain_kit/", None),
                              (TOP + "/pr_chain_kit/__init__.py", b'__version__ = "9.9.9"\n')]), dest)
    assert (dest / "pr_chain_kit" / "__init__.py").read_text() == '__version__ = "9.9.9"\n'

with tempfile.TemporaryDirectory() as tmp:
    dest = pathlib.Path(tmp) / "stage"
    dest.mkdir()
    # A regular file named like the top folder is still refused.
    try:
        updates._extract(tarball([(TOP, b"x"), (TOP + "/a.txt", b"a")]), dest)
    except RuntimeError as exc:
        assert "unsafe entry" in str(exc), exc
    else:
        raise AssertionError("a file named like the top folder was accepted")

print("update archive root checks passed")
