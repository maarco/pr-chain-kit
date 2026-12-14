"""`pr-chain` entry point: init, board, loop, janitor, path; anything else goes to bin/pr-chain."""
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE / "kit" if (HERE / "kit" / "bin").is_dir() else HERE.parent  # installed wheel, else a clone
SCRIPTS = {"board": "pr-chain-board", "loop": "pr-chain-loop", "janitor": "worktree-janitor"}
USAGE = """usage: pr-chain <command> [args]

  init [--force] [--dry-run]  configure pr-chain and check setup requirements
  pick                 read-only: which PR would run next
  run <pr> [--land] [--dry-run]   walk one PR through the chain
  board [port]         the read-only board (default http://127.0.0.1:8790)
  loop                 run continuously
  janitor              remove worktrees of finished PRs
  updates              status | check | upgrade | cancel | enable | disable | install <directory>
  permissions          check GitHub credential permissions for the configured repository
  path                 print where the kit's files live
  <other>              any bin/pr-chain subcommand (pr-chain help lists them)
"""


def ask(label, default=""):
    v = input(f"{label}" + (f" [{default}]" if default else "") + ": ").strip()
    return v or default


def init(args):
    sys.path.insert(0, str(KIT / "chain"))
    import config

    USER_CFG = config.user_config_path()
    dry_run = "--dry-run" in args
    force = "--force" in args
    if USER_CFG.exists() and not force and not dry_run:
        sys.exit(f"{USER_CFG} already exists; edit it, or rerun with --force to replace it")
    if USER_CFG.exists() and not force and dry_run:
        print(f"dry run: {USER_CFG} already exists; a real run needs --force to replace it")
    print("pr-chain needs two GitHub accounts: one opens PRs, the other approves and merges them.")
    while True:
        slug = ask("GitHub repo (owner/name)")
        if config.SLUG_RE.fullmatch(slug) and slug != config.TEMPLATE_SLUG:
            break
        print("Enter a valid GitHub repo as owner/name (the placeholder owner/name is not allowed).")
    checkout = ask("Local checkout of that repo", f"~/dev/{slug.split('/')[-1]}" if "/" in slug else "")
    author = ask("Account that opens PRs (you)")
    merger = ask("Account that approves and merges (a bot or second account)")
    checks = config.parse_checks(ask('Required CI checks, comma separated or json:["tests (linux, 3.11)"]', "ci/tests"))
    if not (checkout and author and merger):
        sys.exit("repo, checkout and both accounts are required")
    if not Path(checkout).expanduser().is_absolute():
        checkout = str(Path(checkout).absolute())
    text = (KIT / "pr-chain.toml").read_text()
    q = lambda xs: "[" + ", ".join(json.dumps(x.strip()) for x in xs if x.strip()) + "]"
    for a, b in (('slug = "owner/name"', f"slug = {json.dumps(slug)}"),
                 ('checkout = "~/dev/name"', f"checkout = {json.dumps(checkout)}"),
                 ('authors = ["you", "your-bot"]', f"authors = {q([author, merger])}"), ('trusted = ["you"]', f"trusted = {q([author])}"),
                 ('merger = "your-bot"', f"merger = {json.dumps(merger)}"),
                 ('approver_of = { "your-bot" = "you" }',
                  f"approver_of = {{ {json.dumps(merger)} = {json.dumps(author)}, {json.dumps(author)} = {json.dumps(merger)} }}"),
                 ('checks = ["ci/tests"]', f"checks = {json.dumps(checks, ensure_ascii=False)}"),
                 ('models_file = ""  ', f"models_file = {json.dumps(str(USER_CFG.parent / 'models.json'))}  "),
                 ('# daily_token_cap = 500000', 'daily_token_cap = 500000')):
        assert a in text, a
        text = text.replace(a, b, 1)
    if dry_run:
        print("dry run: would write pr-chain.toml, models.json, commands.json, and profiles.json")
        print("dry run: would check Python 3.11+, git, GitHub CLI login, an agent CLI, and the local checkout")

    missing = []
    # Keep this check for source installs that bypass the package's Python-version guard.
    if sys.version_info < (3, 11):  # noqa: UP036
        missing.append("Python 3.11+ (install Python 3.11 or newer)")
    if not shutil.which("git"):
        missing.append("git (install Git)")
    gh = shutil.which("gh")
    if not gh:
        missing.append("GitHub CLI (install gh)")
    elif subprocess.run([gh, "auth", "status"], check=False, capture_output=True).returncode:
        missing.append("GitHub login (run gh auth login)")
    if not (shutil.which("claude") or shutil.which("codex")):
        missing.append("claude or codex CLI (install an agent CLI)")
    if not Path(checkout).expanduser().is_dir():
        clone_url = shlex.quote(f"https://github.com/{slug}.git")
        clone_path = ("~/" + shlex.quote(checkout[2:]) if checkout.startswith("~/")
                      else shlex.quote(str(Path(checkout).expanduser())))
        missing.append(f"local checkout (git clone {clone_url} {clone_path})")
    print("missing: " + "; ".join(missing) if missing else "Python, GitHub CLI login, git, agent CLI, and checkout found")
    if dry_run:
        print("dry run complete; no files were written")
    if missing:
        print("resolve the missing requirements and rerun pr-chain init")
        sys.exit(1)
    if not dry_run:
        USER_CFG.parent.mkdir(parents=True, exist_ok=True)
        for f in ("models.json", "commands.json", "profiles.json"):  # editable copies the board writes; they survive upgrades
            if not (USER_CFG.parent / f).exists():
                shutil.copy(KIT / "chain" / f, USER_CFG.parent / f)
        USER_CFG.write_text(text)
        print(f"wrote {USER_CFG} (and models.json, commands.json, profiles.json beside it)")
        print("next: pr-chain pick")


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    if cmd in ("", "-h", "--help"):
        print(USAGE)
        return
    if cmd == "init":
        return init(args[1:])
    if cmd == "path":
        print(KIT)
        return
    if cmd == "updates":
        from . import updates
        action = args[1] if len(args) > 1 else "status"
        if action == "install" and len(args) == 3:
            version = updates.install(Path(args[2]), KIT, HERE)
            print(f"managed installation ready at {Path(args[2]).expanduser().absolute()} ({version}); add its bin directory to PATH")
            return
        root = updates.root_for(HERE)
        if action == "enable":
            if root is None:
                sys.exit("release updates require an explicit managed installation; run `pr-chain updates install <directory>` first")
            updates.set_enabled(True)
            print("stable release updates enabled; managed loops check at most every 6 hours")
            return
        if action == "disable":
            updates.set_enabled(False)
            print("stable release updates disabled")
            return
        if root is None:
            sys.exit("release updates require an explicit managed installation; run `pr-chain updates install <directory>`")
        cfg_path = updates.default_config_path()
        if action == "check":
            result = updates.check(root, config_path=cfg_path, activate=False)
        elif action == "upgrade":
            try:
                result = updates.request_upgrade(root, requested_by="cli", config_path=cfg_path)
                done = updates.complete_upgrade_if_drained(root, config_path=cfg_path)
                if done and done.get("state") == "done":
                    result = updates.status(root, config_path=cfg_path)
            except ValueError as exc:
                sys.exit(str(exc))
        elif action == "cancel":
            try:
                result = updates.cancel_upgrade(root)
            except ValueError as exc:
                sys.exit(str(exc))
        elif action == "status":
            result = updates.status(root, config_path=cfg_path)
        else:
            sys.exit("usage: pr-chain updates [status|check|upgrade|cancel|enable|disable|install <directory>]")
        available = result.get("available_version") or ("none" if result.get("status") == "no-release" else "unknown")
        extra = ""
        if result.get("breaking"):
            extra += " breaking=true"
        if result.get("status") == "draining":
            extra += f" active_chains={result.get('active_chains', 0)}"
        if result.get("error"):
            extra += f" error={result['error']}"
        print(f"installed={result.get('installed_version', '?')} available={available} "
              f"status={result.get('status', 'unknown')}{extra}")
        return
    script = KIT / "bin" / SCRIPTS.get(cmd, "pr-chain")
    rest = args[1:] if cmd in SCRIPTS else args
    os.execv(sys.executable, [sys.executable, "-B", str(script), *rest])


if __name__ == "__main__":
    main()
