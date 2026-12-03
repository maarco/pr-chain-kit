import io
import runpy
import tarfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "chain" / "tests"
EXPECTED_MEMBER = "maarco-pr-chain-kit-fixture/chain/procs.py"


def archive_members(fixture_path: Path) -> set[str]:
    namespace = runpy.run_path(str(fixture_path), run_name=f"fixture_{fixture_path.stem}")
    archive_data = namespace["make_archive"]()
    with tarfile.open(fileobj=io.BytesIO(archive_data), mode="r:gz") as archive:
        return set(archive.getnames())


def main() -> None:
    for fixture_name in ("test_board_upgrades.py", "test_upgrade_drain.py"):
        members = archive_members(FIXTURE_DIR / fixture_name)
        assert EXPECTED_MEMBER in members, fixture_name
    print("board upgrade fixtures: runtime dependencies: ok")


if __name__ == "__main__":
    main()
