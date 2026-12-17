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

  init [--dry-run] [DIR]   write the configuration (default ~/.config/pr-chain/config) and check setup requirements
  migrate-config OLD.toml NEW_DIR   one-time: turn an old pr-chain.toml into a configuration folder
  validate-config FILE [--github-fields]   validate a configuration; optionally check its GitHub issue fields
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

GITHUB_ISSUE_FIELDS_QUERY = """query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    issueFields(first: 100, after: $endCursor) {
      nodes {
        ... on IssueFieldNumber { name fullDatabaseId dataType }
        ... on IssueFieldText { name fullDatabaseId dataType }
        ... on IssueFieldMultiSelect { name fullDatabaseId dataType }
        ... on IssueFieldSingleSelect { name fullDatabaseId dataType }
        ... on IssueFieldDate { name fullDatabaseId dataType }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}"""


def shared_config_module():
    sys.path.insert(0, str(KIT / "chain"))
    import shared_config
    return shared_config


def read_github_issue_fields(settings, loader):
    """Read the configured repository's issue field catalog through the shared gh resolver."""
    sys.path.insert(0, str(KIT / "chain"))
    import config
    import github

    repo = settings.get("repo", {})
    if not isinstance(repo, dict):
        raise TypeError("settings.repo must be an object")
    # These are the two values Cfg.load() uses for GitHub reads. Resolve them directly so this read-only
    # validator does not initialize unrelated runtime settings (which can invoke local helper commands).
    slug = os.environ.get("KIT_REPO") or repo.get("slug", "")
    if not isinstance(slug, str) or not config.SLUG_RE.fullmatch(slug) or slug == config.TEMPLATE_SLUG:
        raise ValueError("effective repo must name a configured GitHub repository as owner/name")
    tools = settings.get("tools", {})
    if not isinstance(tools, dict):
        raise TypeError("settings.tools must be an object")
    configured_gh = str(tools.get("gh") or "")
    owner, name = slug.split("/", 1)
    args = ["api", "graphql", "--paginate", "--slurp", "-f", f"query={GITHUB_ISSUE_FIELDS_QUERY}",
            "-F", f"owner={owner}", "-F", f"name={name}"]
    # github.run() owns the repository's guarded gh execution path. Its binary resolver reads config.CFG.gh,
    # so temporarily provide the effective settings' tool value without configuring or writing local state.
    previous_gh = config.CFG.gh
    config.CFG.gh = configured_gh
    try:
        try:
            proc = github.run(args, check=False, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError(f"GitHub issue fields could not be read for {slug}; check gh login and repository visibility") from None
    finally:
        config.CFG.gh = previous_gh
    if proc.returncode:
        raise ValueError(f"GitHub issue fields could not be read for {slug} (gh api graphql exited {proc.returncode}); "
                         "check gh login and repository visibility")
    return slug, loader.parse_github_issue_field_pages(proc.stdout or "")


def print_github_issue_field_validation(loader, github_config, slug, fields):
    print(f"GitHub issue fields for {slug}:")
    for field in fields:
        database_id = str(field["database_id"]) if field["database_id"] is not None else "unavailable"
        print(f"  {json.dumps(field['name'], ensure_ascii=False)} | {field['type']} | id {database_id}")

    mappings = loader.github_issue_field_mappings(github_config)
    if not mappings:
        print("No non-null GitHub issue field ID mappings are configured; catalog only.")
        return True

    errors = loader.check_github_issue_field_mappings(github_config, fields)
    if errors:
        for error in errors:
            print(f"GitHub field mapping error: {error}", file=sys.stderr)
        return False

    fields_by_id = {field["database_id"]: field for field in fields if field["database_id"] is not None}
    for name, database_id in sorted(mappings.items()):
        field = fields_by_id[database_id]
        print(f"Verified github.{name}_field_id={database_id} -> "
              f"{json.dumps(field['name'], ensure_ascii=False)} ({field['type']})")
    return True


def ask(label, default=""):
    v = input(f"{label}" + (f" [{default}]" if default else "") + ": ").strip()
    return v or default


def init(args):
    sys.path.insert(0, str(KIT / "chain"))
    from config import user_config_path
    config = sys.modules["config"]
    USER_CFG = user_config_path()
    dry_run = "--dry-run" in args
    if "--force" in args:
        sys.exit("--force replaced a pr-chain.toml, which pr-chain no longer writes (#458); pass a new folder instead")
    # one kind of configuration (#458): a folder holding config.json. `--shared DIR` is the old spelling of `DIR`.
    rest = [arg for arg in args if arg not in ("--dry-run", "--shared")]
    if len(rest) > 1 or (rest and rest[0].startswith("-")) or ("--shared" in args and not rest):
        sys.exit("usage: pr-chain init [--dry-run] [DIR]")
    shared = (Path(rest[0]).expanduser() if rest else config.user_manifest_path().parent).resolve()
    if shared.exists() and not dry_run:
        sys.exit(f"{shared} already exists; edit the files in it, or pass a new folder: pr-chain init DIR")
    if shared.exists() and dry_run:
        print(f"dry run: {shared} already exists; a real run needs a new folder")
    print("pr-chain needs two GitHub accounts: one opens PRs, the other approves and merges them.")
    while True:
        slug = ask("GitHub repo (owner/name)")
        if config.SLUG_RE.fullmatch(slug) and slug != config.TEMPLATE_SLUG:
            break
        print("Enter a valid GitHub repo as owner/name (the placeholder owner/name is not allowed).")
    checkout = ask("Local checkout of that repo", f"~/dev/{slug.split('/')[-1]}" if "/" in slug else "")
    author = ask("Account that opens PRs (you)")
    merger = ask("Account that approves and merges (a bot or second account)")
    check_input = ask("Required CI checks (comma-separated or a JSON array for names containing commas)", "ci/tests")
    if check_input.startswith("["):
        check_input = "json:" + check_input
    try:
        checks = config.parse_required_checks(check_input, strict_json=check_input.startswith("json:["))
    except ValueError as error:
        sys.exit(str(error))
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
                 ('checks = ["ci/tests"]', f"checks = {json.dumps(checks)}"),
                 ('models_file = ""  ', f"models_file = {json.dumps(str(USER_CFG.parent / 'models.json'))}  "),
                 ('# daily_token_cap = 500000', 'daily_token_cap = 500000')):
        assert a in text, a
        text = text.replace(a, b, 1)
    if dry_run:
        print(f"dry run: would write the configuration in {shared}")
        print("dry run: would check Python 3.14+, git, GitHub CLI login, an agent CLI, and the local checkout")

    missing = []
    # Keep this check for source installs that bypass the package's Python-version guard.
    if sys.version_info < (3, 14):  # noqa: UP036
        missing.append("Python 3.14+ (install Python 3.14 or newer)")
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
        import tomllib
        settings = tomllib.loads(text)
        settings.get("paths", {}).pop("models_file", None)
        manifest = shared_config_module().create_manifest(shared, KIT, settings)
        print(f"wrote {manifest}")
        if manifest != config.user_manifest_path().resolve():
            print(f"select it with export PR_CHAIN_CONFIG={shlex.quote(str(manifest))}")
        print("next: pr-chain validate-config " + shlex.quote(str(manifest)))


def migrate_config(args):
    """One-time move from a pr-chain.toml to a configuration folder (#458). The old file is left as it is."""
    if len(args) != 2:
        sys.exit("usage: pr-chain migrate-config OLD.toml NEW_DIR")
    import tomllib
    old = Path(args[0]).expanduser().resolve()
    try:
        settings = tomllib.loads(old.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        sys.exit(f"cannot read {old}: {exc}")
    loader = shared_config_module()
    models_file = settings.get("paths", {}).pop("models_file", None)
    try:
        manifest = loader.create_manifest(Path(args[1]), KIT, settings)
    except ValueError as exc:
        sys.exit(str(exc))
    if models_file:  # the old models.json, commands.json and profiles.json become the one models.json
        source = Path(models_file).expanduser()
        source = source if source.is_absolute() else old.parent / source
        target = manifest.parent / "models.json"
        data = loader.read_object(target)
        for key, name in (("role_models", source.name), ("commands", "commands.json"), ("profiles", "profiles.json")):
            if (source.parent / name).is_file():
                data[key] = loader.read_object(source.parent / name)
        loader.write_json_atomic(target, data, indent=2, newline=True)
    print(f"wrote {manifest}")
    try:
        sections, _, _, _ = loader.load_manifest(manifest)
        loader.validate_workflow(sections["workflow"])
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        print(f"the new configuration does not validate yet: {exc}")
    print("before the first run: paths.work and paths.worktree_root in settings.json still name the old folders; "
          "point them at new empty folders, and rewrite any relative path (it now resolves against the new folder)")
    print(f"then: export PR_CHAIN_CONFIG={shlex.quote(str(manifest))}")


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    if cmd in ("", "-h", "--help"):
        print(USAGE)
        return
    if cmd == "init":
        return init(args[1:])
    if cmd == "migrate-config":
        return migrate_config(args[1:])
    if cmd == "validate-config":
        if len(args) not in (2, 3) or (len(args) == 3 and args[2] != "--github-fields"):
            sys.exit("usage: pr-chain validate-config FILE [--github-fields]")
        github_fields = len(args) == 3
        loader = shared_config_module()

        try:
            manifest = Path(args[1]).expanduser().resolve()
            sections, _, _, _ = loader.load_manifest(manifest)
            flow = sections["workflow"]
            loader.validate_workflow(flow)
            sys.path.insert(0, str(KIT / "chain"))
            import config
            config.CFG.load(sections["settings"], env=dict(os.environ), near=manifest.parent,
                            fallback=config.ROOT, check_branch_prefix=False)
        except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
            sys.exit(f"invalid configuration: {exc}")
        if github_fields:
            try:
                slug, fields = read_github_issue_fields(sections["settings"], loader)
            except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
                sys.exit(f"GitHub field validation failed: {exc}")
            if not print_github_issue_field_validation(loader, sections["github"], slug, fields):
                sys.exit(1)
        print(f"Valid shared configuration: {len(flow['nodes'])} workflow nodes, "
              f"{len(sections['models']['profiles'])} complete model profiles")
        return
    if cmd == "path":
        print(KIT)
        return
    if cmd == "updates":
        action = args[1] if len(args) > 1 else "status"
        usage = "usage: pr-chain updates [status|check|upgrade|cancel|enable|disable|install <directory>]"
        if action == "install":
            if len(args) != 3:
                sys.exit(usage)
        elif action == "status":
            if len(args) not in (1, 2):
                sys.exit(usage)
        elif action in ("check", "upgrade", "cancel", "enable", "disable"):
            if len(args) != 2:
                sys.exit(usage)
        else:
            sys.exit(usage)
        from . import updates
        if action == "install":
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
            sys.exit(usage)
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
