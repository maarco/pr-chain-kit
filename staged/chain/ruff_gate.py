"""Check Ruff findings that overlap staged added lines."""
import json
import re
import subprocess
import sys
from pathlib import Path


def staged_findings(root, command):
    merge_head = subprocess.run(
        ["git", "rev-parse", "--git-path", "MERGE_HEAD"], cwd=root,
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if Path(root, merge_head).exists():
        return []
    names = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    names = [name for name in names if name.endswith(".py")]
    if not names:
        return []
    diff = subprocess.run(
        ["git", "diff", "--cached", "--unified=0", "--", *names],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout
    spans = {}
    current = None
    for line in diff.splitlines():
        if line.startswith("+++") and "/" in line:
            current = line.split("/", 1)[1]
            spans.setdefault(current, [])
        elif current and line.startswith("@@"):
            match = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if match:
                start, count = int(match.group(1)), int(match.group(2) or 1)
                spans[current].append((start, start + count - 1))
    bad = []
    for name, line_spans in spans.items():
        staged = subprocess.run(
            ["git", "show", f":{name}"], cwd=root,
            capture_output=True, text=True, check=False,
        )
        if staged.returncode:
            detail = (staged.stderr or staged.stdout).strip()
            return [f"Could not read staged file {name}: {detail}"]
        result = subprocess.run(
            [*command, "check", "--output-format", "json", "--stdin-filename", name, "-"],
            cwd=root, input=staged.stdout, capture_output=True, text=True, check=False,
        )
        if result.returncode not in (0, 1):
            return ["Ruff could not run: " + (result.stderr or result.stdout).strip()]
        if result.returncode == 1 and not result.stdout.strip():
            detail = (result.stderr or "exit status 1 without JSON output").strip()
            return ["Ruff could not run: " + detail]
        try:
            findings = json.loads(result.stdout or "[]")
        except ValueError:
            return ["Ruff output unreadable: " + (result.stdout or result.stderr).strip()]
        for finding in findings:
            row = (finding.get("location") or {}).get("row", 0)
            if any(start <= row <= end for start, end in line_spans):
                bad.append(f"{name}:{row} {finding.get('code')} {finding.get('message')}")
    return bad


# Agent commits are public text and carry no co-author, generated-by or session-link footer.
ATTRIBUTION = re.compile(
    r"(?im)^\W*(?:co-authored-by:|generated (?:with|by) .+|"
    r"[\w.-]*session(?:[-_ ]?(?:url|link))?:\s*[a-z][a-z0-9+.-]*://\S+).*$"
)


def attribution(message):
    """The footer lines a commit message may not have. Git drops lines that start with #."""
    return [m.group(0).strip() for m in ATTRIBUTION.finditer(re.sub(r"(?m)^#.*$", "", message))]


def install_hook(root, python, script):
    subprocess.run(["git", "config", "extensions.worktreeConfig", "true"], cwd=root, check=True)
    git_dir = subprocess.run(
        ["git", "rev-parse", "--absolute-git-dir"], cwd=root,
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    hooks_dir = Path(git_dir, "pr-chain-hooks")
    subprocess.run(["git", "config", "--worktree", "core.hooksPath", str(hooks_dir)], cwd=root, check=True)
    hook = hooks_dir / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        f'exec "{python}" -B "{script}" --staged -- "{python}" -m ruff\n'
    )
    hook.chmod(0o755)
    message_hook = hooks_dir / "commit-msg"
    message_hook.write_text(f'#!/bin/sh\nexec "{python}" -B "{script}" --commit-msg "$1"\n')
    message_hook.chmod(0o755)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--commit-msg":
        if found := attribution(Path(sys.argv[2]).read_text(errors="replace")):
            raise SystemExit("commit message has an attribution footer; remove it and commit again:\n" + "\n".join(found))
        return
    if len(sys.argv) < 3 or sys.argv[1] != "--staged" or "--" not in sys.argv:
        raise SystemExit("usage: ruff_gate.py --staged -- <python> -m ruff")
    separator = sys.argv.index("--")
    findings = staged_findings(Path.cwd(), sys.argv[separator + 1:])
    if findings:
        print("Ruff findings on staged added lines:", file=sys.stderr)
        print("\n".join(findings), file=sys.stderr)
        raise SystemExit(1)
    print("ruff added lines: clean")


if __name__ == "__main__":
    main()
