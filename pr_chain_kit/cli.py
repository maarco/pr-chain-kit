"""`pr-chain` entry point: init, board, loop, janitor, path; anything else goes to bin/pr-chain."""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
KIT = HERE / "kit" if (HERE / "kit" / "bin").is_dir() else HERE.parent  # installed wheel, else a clone
SCRIPTS = {"board": "pr-chain-board", "loop": "pr-chain-loop", "janitor": "worktree-janitor"}
USAGE = """usage: pr-chain <command> [args]

  init [options] [DIR]     write the configuration (default ~/.config/pr-chain/config); --detect, --yes; see init --help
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


def output(*argv):
    """stdout of a read-only command, or "" when it is absent, fails or hangs."""
    try:
        p = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return text_of(p)


def text_of(p):
    out = getattr(p, "stdout", None)
    return out.strip() if getattr(p, "returncode", 1) == 0 and isinstance(out, str) else ""


def init_path(value, label):
    try:
        return Path(value).expanduser()
    except RuntimeError:
        sys.exit(f"{label} refers to an unknown home directory: {value}")


def gh_run(*argv, env=None):
    """One gh call through the kit's runner (the rate-limit guard); None when it cannot start."""
    import github  # chain/ is on sys.path by the time init calls this
    try:
        return github.run(argv, env=env, timeout=20, rate_guard=False)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, subprocess.SubprocessError, github.Limited):  # detection is best effort: a failed read is an empty value, never a crash
        return None


def parse_init(args):
    ap = argparse.ArgumentParser(prog="pr-chain init", description="Write the configuration. Every question has an option; "
                                 "what is not given is detected from the checkout and GitHub.")
    ap.add_argument("directory", nargs="?", metavar="DIR")
    ap.add_argument("--dry-run", action="store_true", help="check and preview, write nothing")
    ap.add_argument("--detect", action="store_true", help="print what was found as JSON, write nothing")
    ap.add_argument("--yes", action="store_true", help="never ask; fail and name whatever is missing")
    ap.add_argument("--repo", help="owner/name")
    ap.add_argument("--checkout", help="local clone of the repo")
    ap.add_argument("--default-branch")
    ap.add_argument("--author", help="account that opens PRs")
    ap.add_argument("--approver", help="second account that approves and merges")
    ap.add_argument("--checks", help="required CI checks, comma-separated or a JSON array")
    ap.add_argument("--landing", choices=("pr", "batch"), help="land PRs one at a time, or in batches")
    ap.add_argument("--ui", choices=("on", "off"), help="screenshot review of UI changes")
    ap.add_argument("--shared", action="store_true", help=argparse.SUPPRESS)  # old spelling of DIR
    opts = ap.parse_args(args)
    if opts.default_branch is not None:
        branch_ref = f"refs/heads/{opts.default_branch}"
        if output("git", "check-ref-format", "--normalize", branch_ref) != branch_ref:
            ap.error("--default-branch must be a valid Git branch name")
    if opts.shared and not opts.directory:
        ap.error("--shared needs a folder")
    return opts


def detect(opts):
    """What this machine already knows. Every value may be empty; nothing is written."""
    checkout = opts.checkout or output("git", "rev-parse", "--show-toplevel")
    git = ("git", "-C", str(init_path(checkout, "--checkout"))) if checkout else None
    remote = output(*git, "remote", "get-url", "origin") if git else ""
    found = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", remote)
    slug = opts.repo or (found[1] if found else "")
    head = output(*git, "symbolic-ref", "refs/remotes/origin/HEAD") if git else ""
    # gh api can refresh expiring credentials; use a no-refresh token override for these reads.
    api_env = dict(os.environ)
    if not api_env.get("GH_TOKEN"):
        token = text_of(gh_run("auth", "token", "--no-refresh"))
        if token:
            api_env["GH_TOKEN"] = token
        else:
            api_env = None
    branch = opts.default_branch or ""
    if not branch and slug and api_env:
        branch = text_of(gh_run("api", f"repos/{slug}", "--jq", ".default_branch", env=api_env))
    if not branch:
        branch = head.removeprefix("refs/remotes/origin/")
    author = opts.author or (text_of(gh_run("api", "user", "--jq", ".login", env=api_env)) if api_env else "")
    status = text_of(gh_run("auth", "status", "--no-refresh"))
    others = [a for a in dict.fromkeys(re.findall(r"Logged in to \S+ (?:account|as) (\S+)", status))
              if a.casefold() != author.casefold()]
    required, seen = [], []
    if slug and branch and api_env:
        encoded_branch = quote(branch, safe="")
        try:
            rules = json.loads(text_of(gh_run("api", f"repos/{slug}/rules/branches/{encoded_branch}", env=api_env)) or "[]")
            required = [c["context"] for rule in rules if rule.get("type") == "required_status_checks"
                        for c in rule["parameters"]["required_status_checks"]]
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        try:
            protection = json.loads(text_of(gh_run(
                "api", f"repos/{slug}/branches/{encoded_branch}/protection/required_status_checks", env=api_env)) or "{}")
            required += protection.get("contexts", [])
            required += [check["context"] for check in protection.get("checks", [])]
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        if not required:
            names = text_of(gh_run("api", f"repos/{slug}/commits/{encoded_branch}/check-runs", "--jq",
                                   ".check_runs[].name", env=api_env))
            seen = sorted(set(names.splitlines()))
    return {"repo": slug, "checkout": checkout, "default_branch": branch, "author": author,
            "other_accounts": others, "checks": list(dict.fromkeys(required)), "seen_checks": seen}


def init(args):
    sys.path.insert(0, str(KIT / "chain"))
    from config import user_config_path
    config = sys.modules["config"]
    USER_CFG = user_config_path()
    if "--force" in args:
        sys.exit("--force replaced a pr-chain.toml, which pr-chain no longer writes (#458); pass a new folder instead")
    # one kind of configuration (#458): a folder holding config.json. `--shared DIR` is the old spelling of `DIR`.
    opts = parse_init(args)
    dry_run = opts.dry_run
    if opts.detect:
        print(json.dumps(detect(opts), indent=2))
        return
    shared = (init_path(opts.directory, "DIR") if opts.directory else config.user_manifest_path().parent).resolve()
    if shared.exists() and not dry_run:
        sys.exit(f"{shared} already exists; edit the files in it, or pass a new folder: pr-chain init DIR")
    if shared.exists() and dry_run:
        print(f"dry run: {shared} already exists; a real run needs a new folder")
    found = detect(opts)
    default_checks = json.dumps(found["checks"]) if found["checks"] else ""
    if opts.yes:
        slug, checkout, author = found["repo"], found["checkout"], found["author"]
        merger = opts.approver or ""
        check_input = opts.checks.strip() if opts.checks is not None else default_checks
        need = [flag for flag, value in (("--repo owner/name", slug), ("--checkout PATH", checkout),
                                         ("--default-branch BRANCH", found["default_branch"]), ("--author ACCOUNT", author),
                                         ("--approver ACCOUNT", merger), ("--checks NAMES", check_input)) if not value]
        if need:
            print("missing answers: " + ", ".join(need))
            if not merger:
                print("other logged-in accounts: " + (", ".join(found["other_accounts"]) or "none (run gh auth login)"))
            if not check_input:
                print(f"checks seen on {found['default_branch']}: " + (", ".join(found["seen_checks"]) or "none"))
            sys.exit(1)
        if not config.SLUG_RE.fullmatch(slug) or slug == config.TEMPLATE_SLUG:
            sys.exit(f"--repo must be owner/name, not {slug!r}")
    else:
        print("pr-chain needs two GitHub accounts: one opens PRs, the other approves and merges them.")
        while True:
            slug = opts.repo or ask("GitHub repo (owner/name)", found["repo"])
            if config.SLUG_RE.fullmatch(slug) and slug != config.TEMPLATE_SLUG:
                break
            if opts.repo:
                sys.exit(f"--repo must be owner/name, not {slug!r}")
            print("Enter a valid GitHub repo as owner/name (the placeholder owner/name is not allowed).")
        checkout = opts.checkout or ask("Local checkout of that repo",
                                        found["checkout"] or (f"~/dev/{slug.split('/')[-1]}" if "/" in slug else ""))
        author = opts.author or ask("Account that opens PRs (you)", found["author"])
        merger_default = found["other_accounts"][0] if found["other_accounts"] else ""
        merger = opts.approver or ask("Account that approves and merges (a bot or second account)", merger_default)
        check_input = opts.checks if opts.checks is not None else ask(
            "Required CI checks (comma-separated or a JSON array for names containing commas)", default_checks or "ci/tests")
    check_input = check_input.strip()
    if check_input.startswith("["):
        check_input = "json:" + check_input
    try:
        checks = config.parse_required_checks(check_input, strict_json=check_input.startswith("json:["))
    except ValueError as error:
        sys.exit(str(error))
    empty_json_array = False
    if check_input.startswith("json:"):
        try:
            parsed = json.loads(check_input[5:])
            empty_json_array = isinstance(parsed, list) and not parsed
        except ValueError:
            pass
    if not checks and not empty_json_array:
        sys.exit("--checks must name at least one required CI check or use an explicit JSON array")
    if not (checkout and author and merger):
        sys.exit("repo, checkout and both accounts are required")
    if author.casefold() == merger.casefold():
        sys.exit("the approver must be a different account: GitHub does not let an author approve their own PR")
    checkout_path = init_path(checkout, "--checkout")
    if not checkout_path.is_absolute():
        checkout = str(checkout_path.absolute())
    text = (KIT / "pr-chain.toml").read_text()
    def q(xs):
        return "[" + ", ".join(json.dumps(x.strip(), ensure_ascii=False) for x in xs if x.strip()) + "]"
    for a, b in (('slug = "owner/name"', f"slug = {json.dumps(slug, ensure_ascii=False)}"),
                 ('checkout = "~/dev/name"', f"checkout = {json.dumps(checkout, ensure_ascii=False)}"),
                 ('authors = ["you", "your-bot"]', f"authors = {q([author, merger])}"), ('trusted = ["you"]', f"trusted = {q([author])}"),
                 ('merger = "your-bot"', f"merger = {json.dumps(merger, ensure_ascii=False)}"),
                 ('approver_of = { "your-bot" = "you" }',
                  (f"approver_of = {{ {json.dumps(merger, ensure_ascii=False)} = {json.dumps(author, ensure_ascii=False)}, "
                   f"{json.dumps(author, ensure_ascii=False)} = {json.dumps(merger, ensure_ascii=False)} }}")),
                 ('checks = ["ci/tests"]', f"checks = {json.dumps(checks, ensure_ascii=False)}"),
                 ('models_file = ""  ', f"models_file = {json.dumps(str(USER_CFG.parent / 'models.json'), ensure_ascii=False)}  "),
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
    elif subprocess.run([gh, "auth", "status", "--no-refresh"], check=False, capture_output=True).returncode:
        missing.append("GitHub login (run gh auth login)")
    else:
        missing += [f"GitHub login for {account} (run gh auth login)" for account in (author, merger)
                    if subprocess.run([gh, "auth", "token", "--no-refresh", "--user", account], check=False,
                                      capture_output=True).returncode]
    if not (shutil.which("claude") or shutil.which("codex")):
        missing.append("claude or codex CLI (install an agent CLI)")
    if not init_path(checkout, "--checkout").is_dir():
        clone_url = shlex.quote(f"https://github.com/{slug}.git")
        clone_path = ("~/" + shlex.quote(checkout[2:]) if checkout.startswith("~/")
                      else shlex.quote(str(init_path(checkout, "--checkout"))))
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
        settings["repo"]["default_branch"] = found["default_branch"] or "main"
        if opts.landing:
            settings.setdefault("land", {})["mode"] = opts.landing
        if opts.ui:
            settings.setdefault("ui", {})["enabled"] = opts.ui == "on"
        try:
            manifest = shared_config_module().create_manifest(shared, KIT, settings)
        except FileExistsError:
            sys.exit(f"{shared} already exists; edit the files in it, or pass a new folder: pr-chain init DIR")
        print(f"wrote {manifest}")
        if manifest != config.user_manifest_path().resolve():
            print(f"select it with export PR_CHAIN_CONFIG={shlex.quote(str(manifest))}")
        print("next: pr-chain validate-config " + shlex.quote(str(manifest)))


def migrate_config(args):
    """One-time move from a pr-chain.toml to a configuration folder (#458). The old file is left as it is."""
    if len(args) != 2:
        sys.exit("usage: pr-chain migrate-config OLD.toml NEW_DIR")
    sys.path.insert(0, str(KIT / "chain"))
    import config
    manifest = config.migrate_legacy_config(Path(args[0]), Path(args[1]))
    print(f"wrote {manifest}")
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
            sections, _, _, _ = loader.load_manifest(Path(args[1]).expanduser())
            flow = sections["workflow"]
            loader.validate_workflow(flow)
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
