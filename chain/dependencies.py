"""Dependency-bot PR classification, guidance, and unfixable-metadata checks (#186).

Pure stdlib logic with no GitHub or git calls so both the chain engine and board can reuse it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_DEP_AUTHORS: tuple[str, ...] = (
    "dependabot[bot]",
    "app/dependabot",
    "renovate[bot]",
    "app/renovate",
)
VALID_LAND_POLICIES: tuple[str, ...] = ("auto", "major_human", "always_human")

_VERSION_TOKEN = r"`?v?(?P<old>[0-9A-Za-z][0-9A-Za-z._+-]*)`?\s+to\s+`?v?(?P<new>[0-9A-Za-z][0-9A-Za-z._+-]*)`?"
_BUMP_RE = re.compile(
    r"\b(?:bumps?|updates?)\s+"
    r"(?:`(?P<pkg_bt>[^`\s]+)`|\[(?P<pkg_md>[^\]]+)\]\([^)]+\)|(?P<pkg_plain>[A-Za-z0-9_.@/-]+))"
    r"\s+from\s+" + _VERSION_TOKEN,
    re.IGNORECASE,
)
_RENOVATE_ROW_RE = re.compile(
    r"\|\s*(?:\[(?P<pkg_md>[^\]]+)\]\([^)]+\)|`?(?P<pkg_plain>[A-Za-z0-9_.@/-]+)`?)\s*\|[^|]*\|[^|]*"
    r"`?v?(?P<old>\d+(?:\.\d+)*[^`\s|]*)`?\s*(?:->|→)\s*`?v?(?P<new>\d+(?:\.\d+)*[^`\s|]*)`?",
)
_DETAILS_TAG_RE = re.compile(r"<\s*(?P<closing>/)?\s*details\b[^>]*>", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?(?:-->|$)", re.DOTALL)
_UPDATE_COUNT_RE = re.compile(r"\b(?P<count>\d+)\s+updates?\b", re.IGNORECASE)
_SEMVER_RE = re.compile(r"^[vV]?(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?(?:\.(0|[1-9][0-9]*))?$")
_MAX_VERSION_COMPONENT_DIGITS = 4300
_LINKED_ISSUE_RE = re.compile(
    r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?|references?|refs?)\s+#(?P<number>\d+)",
    re.IGNORECASE,
)
_MAX_LINKED_ISSUE_NUMBER = "9223372036854775807"
_DIGEST_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{7,64}$", re.IGNORECASE)
_META_LOC_RE = re.compile(r"^(?:pr\.md|pr\s+body|pr\s+description|pr\s+text|gates)(?::\d+(?:-\d+)?)?$", re.IGNORECASE)
_BUMP_SEVERITY = {"major": 4, "unknown": 3, "minor": 2, "patch": 1, "digest": 0}


def _linked_issue_numbers(body: str | None) -> set[int]:
    issue_numbers: set[int] = set()
    for match in _LINKED_ISSUE_RE.finditer(body or ""):
        digits = match.group("number").lstrip("0") or "0"
        if len(digits) > len(_MAX_LINKED_ISSUE_NUMBER) or (
            len(digits) == len(_MAX_LINKED_ISSUE_NUMBER)
            and digits > _MAX_LINKED_ISSUE_NUMBER
        ):
            continue
        issue_numbers.add(int(digits))
    return issue_numbers


@dataclass(frozen=True)
class DepInfo:
    is_dep: bool
    bump: str = ""
    needs_human: bool = False
    human_reason: str = ""
    packages: tuple[tuple[str, str, str], ...] = ()

    def to_dict(self) -> dict:
        return {
            "is_dep": self.is_dep,
            "bump": self.bump,
            "needs_human": self.needs_human,
            "human_reason": self.human_reason,
            "packages": [{"name": p, "from": old, "to": new} for p, old, new in self.packages],
        }


def normalize_login(login: str) -> str:
    """Normalize GitHub GraphQL (`app/dependabot`) and REST (`dependabot[bot]`) bot logins."""
    raw = (login or "").strip().casefold()
    if raw.startswith("app/"):
        return f"{raw[4:]}[bot]"
    return raw


def _clean_version(raw: str) -> str:
    version = raw.strip("`.,;:()[]")
    if len(version) > 1 and version[0] in "vV" and version[1].isdigit():
        version = version[1:]
    return version


def _inline_code_spans(text: str) -> tuple[tuple[int, int], ...]:
    runs_list: list[tuple[int, int, int, bool]] = []
    for match in re.finditer(r"`+", text):
        slash_start = match.start()
        while slash_start and text[slash_start - 1] == "\\":
            slash_start -= 1
        runs_list.append(
            (
                match.start(),
                match.end(),
                match.end() - match.start(),
                (match.start() - slash_start) % 2 == 1,
            )
        )
    runs = tuple(runs_list)
    next_runs: list[int | None] = [None] * len(runs)
    nearest_by_length: dict[int, int] = {}
    for index in range(len(runs) - 1, -1, -1):
        next_runs[index] = nearest_by_length.get(runs[index][2])
        nearest_by_length[runs[index][2]] = index

    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(runs):
        if runs[index][3]:
            index += 1
            continue
        closing = next_runs[index]
        if closing is None:
            index += 1
            continue
        spans.append((runs[index][0], runs[closing][1]))
        index = closing + 1
    return tuple(spans)


def _outside_details(text: str) -> str:
    visible_lines: list[str] = []
    fence_char = ""
    fence_length = 0
    fence_base_indent = 0
    list_content_indents: list[int] = []
    for line in text.splitlines(keepends=True):
        line_text = line.rstrip("\r\n")
        indent_match = re.match(r"[ \t]*", line_text)
        indent_text = indent_match.group(0)
        indent = len(indent_text.expandtabs(4))
        line_content = line_text[len(indent_text):]
        inside_fence = bool(fence_char)
        if fence_char:
            closing_indent = indent - fence_base_indent
            closing = (
                re.fullmatch(rf"{re.escape(fence_char)}{{{fence_length},}}[ \t]*", line_content)
                if 0 <= closing_indent <= 3
                else None
            )
            if closing:
                fence_char = ""
                fence_length = 0
                fence_base_indent = 0
        else:
            if line_text.strip():
                while list_content_indents and list_content_indents[-1] > indent:
                    list_content_indents.pop()
            content_indent = next(
                (value for value in reversed(list_content_indents) if value <= indent),
                None,
            )
            opening_allowed = (
                indent <= 3
                if content_indent is None
                else 0 <= indent - content_indent <= 3
            )
            opening = re.match(r"(`{3,}|~{3,})(.*)$", line_content) if opening_allowed else None
            if opening and (opening.group(1)[0] != "`" or "`" not in opening.group(2)):
                fence_char = opening.group(1)[0]
                fence_length = len(opening.group(1))
                fence_base_indent = content_indent or 0
                inside_fence = True
            else:
                list_marker = re.match(r"(?:[-+*]|\d+[.)])([ \t]+)", line_content)
                if list_marker and (indent <= 3 or content_indent is not None):
                    content_indent = indent
                    for char in list_marker.group(0):
                        content_indent += 4 - content_indent % 4 if char == "\t" else 1
                    list_content_indents.append(content_indent)
                    indented_code = False
                else:
                    indented_code = (
                        indent >= (content_indent + 4 if content_indent is not None else 4)
                    )
        if inside_fence or (not fence_char and indented_code):
            visible_lines.append("".join("\n" if char == "\n" else "\r" if char == "\r" else " " for char in line))
        else:
            visible_lines.append(line)
    visible_text = "".join(visible_lines)

    code_spans = _inline_code_spans(visible_text)
    comment_spans: list[tuple[int, int]] = []
    code_span_index = 0
    for comment in _HTML_COMMENT_RE.finditer(visible_text):
        while code_span_index < len(code_spans) and code_spans[code_span_index][1] <= comment.start():
            code_span_index += 1
        if code_span_index < len(code_spans) and code_spans[code_span_index][0] <= comment.start() < code_spans[code_span_index][1]:
            continue
        comment_spans.append(comment.span())
    if comment_spans:
        visible_chars = list(visible_text)
        for start, end in comment_spans:
            for index in range(start, end):
                if visible_chars[index] not in "\r\n":
                    visible_chars[index] = " "
        visible_text = "".join(visible_chars)

    pieces: list[str] = []
    depth = 0
    start = 0
    inline_code_spans = iter(_inline_code_spans(visible_text))
    inline_code_span = next(inline_code_spans, None)
    for match in _DETAILS_TAG_RE.finditer(visible_text):
        while inline_code_span and inline_code_span[1] <= match.start():
            inline_code_span = next(inline_code_spans, None)
        if inline_code_span and inline_code_span[0] <= match.start() < inline_code_span[1]:
            continue
        if match.group(0).rstrip().endswith("/>"):
            continue
        if match.group("closing"):
            if depth:
                depth -= 1
                if not depth:
                    start = match.end()
        elif not depth:
            pieces.append(visible_text[start:match.start()])
            depth += 1
        else:
            depth += 1
    if not depth:
        pieces.append(visible_text[start:])
    return "".join(pieces)


def _table_cells(line: str) -> tuple[str, ...]:
    cells = line.strip().split("|")
    if cells and not cells[0].strip():
        cells.pop(0)
    if cells and not cells[-1].strip():
        cells.pop()
    if len(cells) != 3:
        return ()
    return tuple(cell.strip() for cell in cells)


def _package_table_rows(text: str) -> tuple[tuple[str, str, str], ...]:
    packages: list[tuple[str, str, str]] = []
    lines = text.splitlines()
    line_starts: list[int] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        line_starts.append(offset)
        offset += len(line)
    multiline_code_spans = tuple(
        span for span in _inline_code_spans(text) if len(text[span[0]:span[1]].splitlines()) > 1
    )
    inline_code_lines: set[int] = set()
    span_index = 0
    for line_index, line_start in enumerate(line_starts):
        while span_index < len(multiline_code_spans) and multiline_code_spans[span_index][1] <= line_start:
            span_index += 1
        if span_index < len(multiline_code_spans):
            span_start, span_end = multiline_code_spans[span_index]
            if span_start <= line_start < span_end:
                inline_code_lines.add(line_index)
    index = 0
    while index < len(lines):
        if index in inline_code_lines:
            index += 1
            continue
        if tuple(cell.casefold() for cell in _table_cells(lines[index])) != ("package", "from", "to"):
            index += 1
            continue
        index += 1
        while index < len(lines):
            if index in inline_code_lines:
                break
            cells = _table_cells(lines[index])
            if not cells:
                break
            if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
                index += 1
                continue
            raw_pkg = cells[0].strip("` ")
            link = re.fullmatch(r"\[([^\]]+)\]\([^)]+\)", raw_pkg)
            pkg = (link.group(1) if link else raw_pkg).strip("` ")
            old = _clean_version(cells[1])
            new = _clean_version(cells[2])
            if pkg and old and new:
                packages.append((pkg, old, new))
            index += 1
        index += 1
    return tuple(packages)


def _extract_packages(title: str, body: str) -> tuple[tuple[str, str, str], ...]:
    found: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for text in (title or "", _outside_details(body or "")):
        inline_code_spans = _inline_code_spans(text)
        span_index = 0
        for match in _BUMP_RE.finditer(text):
            while span_index < len(inline_code_spans) and inline_code_spans[span_index][1] <= match.start():
                span_index += 1
            if span_index < len(inline_code_spans):
                start, end = inline_code_spans[span_index]
                if start <= match.start() and match.end() <= end:
                    continue
            pkg = (match.group("pkg_bt") or match.group("pkg_md") or match.group("pkg_plain") or "").strip()
            old = _clean_version(match.group("old"))
            new = _clean_version(match.group("new"))
            if not pkg or pkg.lower() in {"the", "a", "an"} or not old or not new:
                continue
            item = (pkg, old, new)
            if item not in seen:
                seen.add(item)
                found.append(item)
        span_index = 0
        for match in _RENOVATE_ROW_RE.finditer(text):
            while span_index < len(inline_code_spans) and inline_code_spans[span_index][1] <= match.start():
                span_index += 1
            if span_index < len(inline_code_spans):
                start, end = inline_code_spans[span_index]
                if start <= match.start() and match.end() <= end:
                    continue
            pkg = (match.group("pkg_md") or match.group("pkg_plain") or "").strip()
            old = _clean_version(match.group("old"))
            new = _clean_version(match.group("new"))
            if not pkg or not old or not new:
                continue
            item = (pkg, old, new)
            if item not in seen:
                seen.add(item)
                found.append(item)
        for item in _package_table_rows(text):
            if item not in seen:
                seen.add(item)
                found.append(item)
    return tuple(found)


def _declares_more_updates(title: str, body: str, package_count: int) -> bool:
    first_line = (body or "").splitlines()[0] if body else ""
    found_count = str(package_count)
    for text in (title or "", first_line):
        for match in _UPDATE_COUNT_RE.finditer(text):
            count = match.group("count").lstrip("0") or "0"
            if len(count) > len(found_count) or (len(count) == len(found_count) and count > found_count):
                return True
    return False


def _compare_versions(old: str, new: str) -> str:
    # Check pure hex digests first when both tokens contain hex letters or sha256 prefix
    # (pure integers like "4" -> "7" are major GitHub Action tags, not digests).
    if _DIGEST_RE.fullmatch(old) and _DIGEST_RE.fullmatch(new) and (
        re.search(r"[a-f:]", old, re.IGNORECASE) or re.search(r"[a-f:]", new, re.IGNORECASE)
    ):
        return "digest"
    m_old = _SEMVER_RE.match(old)
    m_new = _SEMVER_RE.match(new)
    if not m_old or not m_new:
        return "unknown"
    if any(
        len(part) > _MAX_VERSION_COMPONENT_DIGITS
        for part in (*m_old.groups(), *m_new.groups())
        if part is not None
    ):
        return "unknown"
    v_old = tuple((len(part or "0"), part or "0") for part in m_old.groups())
    v_new = tuple((len(part or "0"), part or "0") for part in m_new.groups())
    if v_new < v_old:
        return "unknown"
    if v_new == v_old:
        return "unknown"
    if v_new[0] != v_old[0]:
        return "major"
    if v_new[1] != v_old[1]:
        return "minor"
    return "patch"


def _package_summary(packages: tuple[tuple[str, str, str], ...]) -> str:
    if not packages:
        return ""
    shown = ", ".join(f"{name} {old} -> {new}" for name, old, new in packages[:3])
    if len(packages) > 3:
        shown += f" (+{len(packages) - 3} more)"
    return shown


def classify_dependency_pr(info: dict, cfg) -> DepInfo:
    """Classify a PR as a dependency-bot update and decide whether landing needs human approval."""
    author = (info.get("author") or {}).get("login", "") if isinstance(info.get("author"), dict) else str(info.get("author") or "")
    configured = {normalize_login(a) for a in (getattr(cfg, "dep_authors", ()) or ()) if a}
    if not author or normalize_login(author) not in configured:
        return DepInfo(is_dep=False)

    title = str(info.get("title") or "")
    body = str(info.get("body") or "")
    packages = _extract_packages(title, body)
    package_count = len({name.casefold() for name, _, _ in packages})
    if _declares_more_updates(title, body, package_count):
        bump = "unknown"
    elif packages:
        kinds = [_compare_versions(old, new) for _, old, new in packages]
        bump = max(kinds, key=lambda k: _BUMP_SEVERITY[k])
    else:
        bump = "unknown"

    policy = getattr(cfg, "dep_land_policy", "major_human") or "major_human"
    paths_re = getattr(cfg, "dep_human_paths_re", "") or ""
    matched_paths: list[str] = []
    if paths_re:
        rx = re.compile(paths_re)
        for entry in info.get("files") or ():
            path = entry.get("path", "") if isinstance(entry, dict) else str(entry)
            if path and rx.search(path):
                matched_paths.append(path)

    summary = _package_summary(packages)
    if policy == "always_human":
        reason = f"dependency policy always_human ({summary})" if summary else "dependency policy always_human"
        return DepInfo(is_dep=True, bump=bump, needs_human=True, human_reason=reason, packages=packages)
    if matched_paths:
        detail = f"touches protected path ({matched_paths[0]})"
        if summary:
            detail += f" with {bump} bump ({summary})"
        return DepInfo(is_dep=True, bump=bump, needs_human=True, human_reason=detail, packages=packages)
    if policy == "major_human" and bump in ("major", "unknown"):
        if bump == "major":
            reason = f"major version bump ({summary})" if summary else "major version bump"
        else:
            reason = "could not classify dependency bump semver safely; holding for human approval"
        return DepInfo(is_dep=True, bump=bump, needs_human=True, human_reason=reason, packages=packages)
    return DepInfo(is_dep=True, bump=bump, needs_human=False, human_reason="", packages=packages)


def dependency_pr_guidance(dep: DepInfo, info: dict) -> str:
    """Brief addendum for reviewers, gate auditors, and fixers handling a dependency-bot PR."""
    if not dep.is_dep:
        return ""
    pr_num = info.get("number")
    summary = _package_summary(dep.packages) or str(info.get("title") or "dependency update")
    self_ref = f"`Refs #{pr_num}`" if pr_num else "`Refs #<PR>`"
    lines = [
        "",
        "## Dependency-update PR workflow",
        f"This is an automated dependency-update PR ({dep.bump or 'unknown'} bump: {summary}).",
        "- Do NOT fail this PR for having no linked issue (`No linked issue.`), no `Fixes #N`/`Refs #N`, no `## Fix brief`, no `docs/specs/*.md`, or no `changes/` fragment unless CI itself fails on it.",
        f"- Never add a self-referencing issue link such as {self_ref} to `new-pr-body.md`.",
        "- Verify lockfile and strict install integrity (for example hash-locked installs across supported runtimes, consistent manifest and lock pins, no dropped transitive pins).",
        "- Check callers of the updated package(s) in the repository against the release notes for removed, renamed, or breaking APIs and run the nearest unit/integration tests.",
        "- Skip the red-first code-restore check unless a fixer added a regression test for a lockfile or compatibility fix.",
    ]
    if dep.needs_human:
        lines.append(
            "- This update will pause for human approval after audit (`AWAIT-HUMAN`). Include a concise breaking-change and compatibility summary in your `Accepts:` / `Reason:` lines."
        )
    return "\n".join(lines) + "\n"


def unfixable_gate_reason(items: list[str] | tuple[str, ...], info: dict, dep: DepInfo) -> str:
    """Return a NEEDS-PERSON stop reason when DoD gate items require external GitHub actions a fixer cannot perform."""
    linked_items = []
    for raw in items or ():
        text = str(raw).strip()
        if text.startswith("- "):
            text = text[2:].strip()
        if text.upper().startswith("WARNING "):
            text = text[8:].strip()
        if text.lower().startswith("linked_issue:"):
            linked_items.append(text)
    if not linked_items:
        return ""
    pr_num = info.get("number")
    closing = [
        ref.get("number")
        for ref in (info.get("closingIssuesReferences") or ())
        if isinstance(ref, dict) and ref.get("number") and ref.get("number") != pr_num
    ]
    body_references = _linked_issue_numbers(str(info.get("body") or ""))
    if closing or any(number != pr_num for number in body_references):
        return ""
    if dep.is_dep:
        return (
            f"merge gate dod/ready-for-review failed on {linked_items[0]} for dependency PR "
            "(fixers have no GitHub access to create issues); configure linked_issue_exempt_authors "
            "in .github/pr-gates.toml or link a tracking issue"
        )
    return (
        f"merge gate dod/ready-for-review failed on {linked_items[0]} and no separate linked issue exists on GitHub "
        "(fixers have no GitHub access to create issues); add a valid Fixes/Refs #<issue> link to the PR body "
        "and remove chain/needs-person"
    )


def metadata_only_findings(findings: str | list[str] | tuple[str, ...]) -> bool:
    """True when every blocking finding (P0-P2 or unlabeled) targets PR metadata (pr.md / PR body / gates) rather than repo files."""
    if isinstance(findings, str):
        body = findings.split("Findings:", 1)[-1].split("Follow-up:", 1)[0]
        lines = body.splitlines()
    else:
        lines = [str(line) for line in findings]

    blocking_locs: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line.startswith("- "):
            continue
        content = line[2:].strip()
        m = re.match(r"P([0-3])\b\s*(.*)", content)
        level, rest = (int(m.group(1)), m.group(2)) if m else (None, content)
        if level == 3:
            continue
        parts = re.split(r"\s+[-—–]\s+", rest, maxsplit=1)
        loc = parts[0].strip().strip("`") if parts else ""
        if not loc:
            return False
        blocking_locs.append(loc)
    return bool(blocking_locs) and all(bool(_META_LOC_RE.match(loc)) for loc in blocking_locs)
