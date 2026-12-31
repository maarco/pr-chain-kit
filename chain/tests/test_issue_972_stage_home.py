"""A per-stage HOME must not follow a symlink outside the configured work folder."""
import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

root = pathlib.Path(tempfile.mkdtemp(prefix="stage-home-symlink--"))
work = root / "work"
outside = root / "outside"
work.mkdir()
outside.mkdir()
(work / "stage-home").symlink_to(outside, target_is_directory=True)
old_work, old_agent_home = config.CFG.work, config.CFG.agent_home
home = None
try:
    config.CFG.work = work
    config.CFG.agent_home = "per-stage"
    try:
        home = config.make_stage_home()
    except RuntimeError:
        pass
    else:
        assert home.resolve().is_relative_to(work.resolve()), (
            f"stage HOME resolved outside configured work: {home.resolve()}"
        )
finally:
    config.remove_stage_home(home)
    config.CFG.work, config.CFG.agent_home = old_work, old_agent_home
    shutil.rmtree(root)

race_root = pathlib.Path(tempfile.mkdtemp(prefix="stage-home-race--"))
race_work = race_root / "work"
race_base = race_work / "stage-home"
race_moved = race_work / "stage-home-moved"
race_outside = race_root / "outside"
race_base.mkdir(parents=True)
race_outside.mkdir()
old_work, old_agent_home = config.CFG.work, config.CFG.agent_home
real_mkdtemp = config.tempfile.mkdtemp
race_home = None


def swap_base_then_create(*, prefix, dir):
    race_base.rename(race_moved)
    race_base.symlink_to(race_outside, target_is_directory=True)
    return real_mkdtemp(prefix=prefix, dir=dir)


try:
    config.CFG.work = race_work
    config.CFG.agent_home = "per-stage"
    config.tempfile.mkdtemp = swap_base_then_create
    try:
        race_home = config.make_stage_home()
    except RuntimeError as exc:
        assert "symlink" in str(exc), exc
    else:
        assert race_home.resolve().is_relative_to(race_work.resolve()), (
            f"stage HOME escaped work after base replacement: {race_home.resolve()}"
        )
finally:
    config.tempfile.mkdtemp = real_mkdtemp
    config.remove_stage_home(race_home)
    config.CFG.work, config.CFG.agent_home = old_work, old_agent_home
    shutil.rmtree(race_root)

transient_root = pathlib.Path(tempfile.mkdtemp(prefix="stage-home-transient-race--"))
transient_work = transient_root / "work"
transient_base = transient_work / "stage-home"
transient_moved = transient_work / "stage-home-moved"
transient_outside = transient_root / "outside"
transient_base.mkdir(parents=True)
transient_outside.mkdir()
old_work, old_agent_home = config.CFG.work, config.CFG.agent_home
real_mkdir = config.os.mkdir
transient_home = None


def swap_base_only_during_create(path, mode=0o777, *, dir_fd=None):
    should_swap = dir_fd is not None or pathlib.Path(path).parent == transient_base
    if should_swap:
        transient_base.rename(transient_moved)
        transient_base.symlink_to(transient_outside, target_is_directory=True)
        try:
            if dir_fd is None:
                created = real_mkdir(path, mode)
            else:
                created = real_mkdir(path, mode, dir_fd=dir_fd)
        finally:
            transient_base.unlink()
            transient_moved.rename(transient_base)
        return created
    if dir_fd is None:
        return real_mkdir(path, mode)
    return real_mkdir(path, mode, dir_fd=dir_fd)


try:
    config.CFG.work = transient_work
    config.CFG.agent_home = "per-stage"
    config.os.mkdir = swap_base_only_during_create
    transient_home = config.make_stage_home()
    assert transient_home.is_dir() and not list(transient_outside.iterdir()), (
        f"returned HOME missing or temp directory escaped: home={transient_home}, "
        f"outside={list(transient_outside.iterdir())}"
    )
finally:
    config.os.mkdir = real_mkdir
    config.remove_stage_home(transient_home)
    config.CFG.work, config.CFG.agent_home = old_work, old_agent_home
    shutil.rmtree(transient_root)
