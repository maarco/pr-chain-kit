#!/usr/bin/env python3
"""pr-gates: definition-of-done check for pull requests (#724).

A PR entering review must have its basics done so reviewers spend rounds on
correctness, not hygiene. This tool evaluates a configurable set of
definition-of-done checks and reports every failed item in exactly one
GitHub check run (configurable name, default ``dod/ready-for-review``).
It never posts comments, so repeated pushes never spam a thread.

Two modes:

- Local (agents run it pre-push / pre-review)::

      python scripts/pr_gates_dod.py --repo OWNER/REPO --pr 123

  Collects PR data with the ``gh`` CLI, evaluates, prints the report, and
  exits 1 when an enabled check fails.

- CI (``--post``)::

      python scripts/pr_gates_dod.py --repo ... --pr ... --head-sha ... --post

  Additionally posts one check run whose conclusion carries the verdict.
  The workflow job itself exits 0 after a successful post so exactly one
  check (the posted one) reports the outcome.

Configuration lives in ``.github/pr-gates.toml`` and is repo-agnostic:

.. code-block:: toml

   [pr_gates.dod]
   enabled = false                                  # default: off
   check_name = "dod/ready-for-review"              # posted check name
   checks = ["signed_commits", "docs_paths", "threads_resolved",
             "base_current", "conventional_title", "linked_issue",
             "regression_test", "spec_or_fix_brief"] # each toggleable
   spec_or_fix_brief_mode = "warn"                    # warn or block

   [pr_gates.dod.docs_paths]
   "^packages/" = ["CHANGELOG.md"]                  # regex -> required docs

   [pr_gates.dod.regression_profile]
   finding_id_pattern = "\\bF\\d+\\b"               # generic finding ids
   test_paths = ["tests/"]                          # where tests live

Turning ``enabled`` off fully disables the feature: nothing is posted and
every exit code is 0. DoD is a hygiene gate, not a correctness verdict.
"""

from __future__ import annotations

import argparse
import base64
import binascii
from bisect import bisect_right
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# --- constants ---------------------------------------------------------------

ALL_CHECKS: tuple[str, ...] = (
    "signed_commits",
    "docs_paths",
    "threads_resolved",
    "base_current",
    "conventional_title",
    "linked_issue",
    "regression_test",
    "spec_or_fix_brief",
)

DEFAULT_CHECK_NAME = "dod/ready-for-review"
# Generic finding-id shape (F14, F2, ...) -- not tied to any one review
# convention. Repos configure their own via regression_profile.
DEFAULT_FINDING_PATTERN = r"\bF\d+\b"
DEFAULT_TEST_PATHS: list[str] = ["tests/"]
# Suppressions stay unavailable unless the protected base-branch config names
# trusted accounts explicitly.
DEFAULT_TRUSTED_REVIEWERS: tuple[str, ...] = ()
SUPPRESSION_MARKER_PREFIX = "<!-- pr-gates-ignore-reference:v1"
SUPPRESSION_MARKER_SUFFIX = "-->"
SUPPRESSION_FIELDS = {
    "source_kind",
    "source_id",
    "source_body_sha256",
    "finding_id",
    "occurrence",
    "reason",
}

CONVENTIONAL_TITLE_RE = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(\([^)]+\))?!?:\s+.+"
)
LINKED_ISSUE_RE = re.compile(
    r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?|references?|refs?)\s+#(?P<number>\d+)",
    re.IGNORECASE,
)
_MAX_LINKED_ISSUE_NUMBER = "9223372036854775807"


def _linked_issue_numbers(body: str | None) -> set[int]:
    issue_numbers: set[int] = set()
    for match in LINKED_ISSUE_RE.finditer(body or ""):
        digits = match.group("number").lstrip("0") or "0"
        if len(digits) > len(_MAX_LINKED_ISSUE_NUMBER) or (
            len(digits) == len(_MAX_LINKED_ISSUE_NUMBER)
            and digits > _MAX_LINKED_ISSUE_NUMBER
        ):
            continue
        issue_numbers.add(int(digits))
    return issue_numbers


TOKEN_RE = re.compile(r"(ghp_|github_pat_)[A-Za-z0-9_]+")
# Ruff's pyflakes rules share the finding-id shape (F63, F7, F82). The code list a
# lint flag selects or ignores (ruff check --select E9,F63,F7,F82) names rules,
# not findings (#1024). Only that flag context counts: the same list in prose can
# be either, so it stays findings.
RULE_SELECTION_RE = re.compile(
    r"--(?:extend-)?(?:select|ignore)(?:=|\s+)['\"]?([A-Z]+\d*(?:,[A-Z]+\d*)*)"
)


class ConfigError(Exception):
    """Raised when pr-gates.toml contains values this tool cannot use."""


# --- configuration ------------------------------------------------------------


@dataclass(frozen=True)
class RegressionProfile:
    """Generic finding-id -> test mapping profile (repo-agnostic, #721)."""

    finding_id_pattern: str = DEFAULT_FINDING_PATTERN
    test_paths: list[str] = field(default_factory=lambda: list(DEFAULT_TEST_PATHS))
    trusted_reviewers: list[str] = field(
        default_factory=lambda: list(DEFAULT_TRUSTED_REVIEWERS)
    )


@dataclass(frozen=True)
class DodConfig:
    enabled: bool = False
    checks: list[str] = field(default_factory=lambda: list(ALL_CHECKS))
    docs_paths: dict[str, list[str]] = field(default_factory=dict)
    check_name: str = DEFAULT_CHECK_NAME
    regression: RegressionProfile = field(default_factory=RegressionProfile)
    spec_or_fix_brief_mode: str = "block"
    linked_issue_exempt_authors: tuple[str, ...] = ()
    linked_issue_exempt_batch_authors: tuple[str, ...] = ()


def _normalize_author_login(login: str) -> str:
    """Normalize GitHub GraphQL (`app/dependabot`) and REST (`dependabot[bot]`) bot logins."""
    raw = (login or "").strip().casefold()
    if raw.startswith("app/"):
        return f"{raw[4:]}[bot]"
    return raw


def _as_unique_logins(value: Any, what: str) -> tuple[str, ...]:
    items = _as_str_tuple(value, what)
    normalized = [_normalize_author_login(login) for login in items]
    if any(not login for login in normalized):
        raise ConfigError(f"{what} cannot contain empty logins")
    if len(set(normalized)) != len(normalized):
        raise ConfigError(f"{what} cannot contain duplicate logins")
    return items


def _as_str_tuple(value: Any, what: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{what} must be a list of strings, got: {value!r}")
    return tuple(value)


def load_config(path: str | os.PathLike[str]) -> DodConfig:
    """Load pr-gates config; a missing file means fully-default (off)."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return DodConfig()
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc

    section = data.get("pr_gates", {}).get("dod", {})
    if not isinstance(section, dict):
        raise ConfigError("pr_gates.dod must be a table")

    enabled = bool(section.get("enabled", False))
    check_name = str(section.get("check_name", DEFAULT_CHECK_NAME))

    checks = _as_str_tuple(
        section.get("checks", list(ALL_CHECKS)), "pr_gates.dod.checks"
    )
    unknown = [c for c in checks if c not in ALL_CHECKS]
    if unknown:
        raise ConfigError(
            f"unknown checks in pr_gates.dod.checks: {', '.join(unknown)} "
            f"(known: {', '.join(ALL_CHECKS)})"
        )

    raw_docs = section.get("docs_paths", {})
    if not isinstance(raw_docs, dict):
        raise ConfigError("pr_gates.dod.docs_paths must be a table of regex -> [paths]")
    docs_paths: dict[str, list[str]] = {}
    for pattern, required in raw_docs.items():
        docs_paths[str(pattern)] = list(
            _as_str_tuple(required, f"pr_gates.dod.docs_paths[{pattern!r}]")
        )

    spec_or_fix_brief_mode = section.get("spec_or_fix_brief_mode", "block")
    if not isinstance(spec_or_fix_brief_mode, str) or spec_or_fix_brief_mode not in {
        "warn",
        "block",
    }:
        raise ConfigError(
            "pr_gates.dod.spec_or_fix_brief_mode must be 'warn' or 'block'"
        )

    raw_profile = section.get("regression_profile", {})
    if not isinstance(raw_profile, dict):
        raise ConfigError("pr_gates.dod.regression_profile must be a table")
    pattern = str(raw_profile.get("finding_id_pattern", DEFAULT_FINDING_PATTERN))
    test_paths = list(
        _as_str_tuple(
            raw_profile.get("test_paths", list(DEFAULT_TEST_PATHS)),
            "pr_gates.dod.regression_profile.test_paths",
        )
    )
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ConfigError(
            f"pr_gates.dod.regression_profile.finding_id_pattern is not a "
            f"valid regex ({pattern!r}): {exc}"
        ) from exc
    trusted_reviewers = list(
        _as_str_tuple(
            raw_profile.get("trusted_reviewers", list(DEFAULT_TRUSTED_REVIEWERS)),
            "pr_gates.dod.regression_profile.trusted_reviewers",
        )
    )
    normalized_reviewers = [reviewer.casefold() for reviewer in trusted_reviewers]
    if any(not reviewer for reviewer in normalized_reviewers):
        raise ConfigError(
            "pr_gates.dod.regression_profile.trusted_reviewers cannot contain empty logins"
        )
    if len(set(normalized_reviewers)) != len(normalized_reviewers):
        raise ConfigError(
            "pr_gates.dod.regression_profile.trusted_reviewers cannot contain duplicates"
        )
    regression = RegressionProfile(
        finding_id_pattern=pattern,
        test_paths=test_paths,
        trusted_reviewers=trusted_reviewers,
    )

    linked_issue_exempt_authors = _as_unique_logins(
        section.get("linked_issue_exempt_authors", []),
        "pr_gates.dod.linked_issue_exempt_authors",
    )
    linked_issue_exempt_batch_authors = _as_unique_logins(
        section.get("linked_issue_exempt_batch_authors", []),
        "pr_gates.dod.linked_issue_exempt_batch_authors",
    )

    return DodConfig(
        enabled=enabled,
        checks=list(checks),
        docs_paths=docs_paths,
        check_name=check_name,
        regression=regression,
        spec_or_fix_brief_mode=spec_or_fix_brief_mode,
        linked_issue_exempt_authors=linked_issue_exempt_authors,
        linked_issue_exempt_batch_authors=linked_issue_exempt_batch_authors,
    )


# --- PR data -------------------------------------------------------------------


@dataclass(frozen=True)
class Commit:
    sha: str
    message: str
    verified: bool


@dataclass(frozen=True)
class PRData:
    """Everything the checks need; collectors fill it, tests build it."""

    title: str
    body: str
    commits: tuple[Commit, ...]
    changed_files: tuple[str, ...]
    unresolved_threads: int
    review_comment_bodies: tuple[str, ...]
    default_branch: str
    default_branch_head: str
    merge_base_sha: str
    commits_behind_base: int
    changed_file_contents: dict[str, str] = field(default_factory=dict)
    comments: tuple["PRComment", ...] = ()
    reviews: tuple["PRReview", ...] = ()
    pull_author_login: str = ""
    head_sha: str = ""
    linked_issue_bodies: dict[int, str] = field(default_factory=dict)
    pull_number: int = 0
    head_ref: str = ""
    is_cross_repository: bool = False


@dataclass(frozen=True)
class PRComment:
    kind: str  # "issue_comment" or "review_comment"
    comment_id: int
    body: str
    author_login: str
    created_at: str = ""
    review_id: int = 0
    api_url: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class PRReview:
    review_id: int
    author_login: str
    state: str
    commit_id: str
    submitted_at: str


@dataclass(frozen=True)
class FindingSuppression:
    source_kind: str
    source_id: int
    source_body_sha256: str
    finding_id: str
    occurrence: int
    reason: str
    reviewer_login: str
    approval_review_id: int


@dataclass(frozen=True)
class DoDReport:
    ran: bool
    evaluated: list[str]
    failed: list[tuple[str, str]]  # (check name, detail)
    audit_notes: list[FindingSuppression] = field(default_factory=list)
    warnings: list[tuple[str, str]] = field(default_factory=list)

    @property
    def outcome(self) -> str:
        return "failure" if self.failed else "success"

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0

    def failed_names(self) -> list[str]:
        return [name for name, _ in self.failed]

    def detail_for(self, name: str) -> str:
        for check, detail in self.failed:
            if check == name:
                return detail
        return ""

    def summary(self) -> str:
        if not self.ran:
            return "pr-gates DoD: disabled; no checks ran."
        if not self.failed:
            names = ", ".join(self.evaluated) or "none"
            lines = [f"pr-gates DoD: all enabled checks passed ({names})."]
        else:
            lines = [f"pr-gates DoD: {len(self.failed)} failed item(s):"]
            for name, detail in self.failed:
                lines.append(f"- {name}: {detail}")
        if self.warnings:
            lines.append(f"Warnings: {len(self.warnings)} item(s) need attention:")
            lines.extend(f"- WARNING {name}: {detail}" for name, detail in self.warnings)
        if self.audit_notes:
            lines.append("Audited finding-reference suppressions:")
            lines.extend(
                f"- {note.finding_id} occurrence {note.occurrence} in "
                f"{note.source_kind} {note.source_id}; reviewer={note.reviewer_login} "
                f"review={note.approval_review_id}; reason={note.reason}"
                for note in self.audit_notes
            )
        return "\n".join(lines)


# --- individual checks ------------------------------------------------------------


def _check_signed_commits(data: PRData) -> str:
    unsigned = [c.sha[:10] for c in data.commits if not c.verified]
    if unsigned:
        return f"unsigned commits: {', '.join(unsigned)}"
    return ""


def _check_docs_paths(cfg: DodConfig, data: PRData) -> str:
    changed = set(data.changed_files)
    missing: list[str] = []
    for pattern, required in cfg.docs_paths.items():
        regex = re.compile(pattern)
        if not any(regex.search(path) for path in changed):
            continue
        absent = [doc for doc in required if doc not in changed]
        if absent:
            missing.extend(absent)
    if missing:
        uniq = sorted(set(missing))
        return f"docs required by changed paths not updated: {', '.join(uniq)}"
    return ""


def _check_threads_resolved(data: PRData) -> str:
    if data.unresolved_threads:
        return f"{data.unresolved_threads} unresolved review thread(s)"
    return ""


def _check_base_current(data: PRData) -> str:
    if data.merge_base_sha != data.default_branch_head:
        return (
            f"PR head is {data.commits_behind_base} commit(s) behind "
            f"{data.default_branch} head {data.default_branch_head[:10]} "
            f"(merge-base {data.merge_base_sha[:10]}); update the branch from main"
        )
    return ""


def _check_conventional_title(data: PRData) -> str:
    if not CONVENTIONAL_TITLE_RE.match(data.title.strip()):
        return f"title is not a Conventional Commit: {data.title!r}"
    return ""


def _is_exempt_merge_flow_batch(cfg: DodConfig, data: PRData) -> bool:
    """Allow trusted non-fork merge-flow batch PRs that carry a valid merge-flow payload."""
    if not cfg.linked_issue_exempt_batch_authors or data.is_cross_repository:
        return False
    if not data.head_ref.startswith("merge-flow/"):
        return False
    allowed = {_normalize_author_login(a) for a in cfg.linked_issue_exempt_batch_authors}
    if _normalize_author_login(data.pull_author_login) not in allowed:
        return False
    body = data.body or ""
    marker = "<!-- merge-flow "
    start = body.find(marker)
    if start < 0:
        return False
    end = body.find("-->", start + len(marker))
    if end < 0:
        return False
    try:
        payload = json.loads(body[start + len(marker) : end].strip())
    except ValueError:
        return False
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("base"), str)
        and bool(payload["base"])
        and isinstance(payload.get("heads"), dict)
        and bool(payload["heads"])
    )


def _check_linked_issue(cfg: DodConfig, data: PRData) -> str:
    issue_numbers = _linked_issue_numbers(data.body)
    if data.pull_number and data.pull_number in issue_numbers:
        return f"body must reference an issue other than PR #{data.pull_number}"
    if data.pull_author_login:
        exempt = {_normalize_author_login(a) for a in cfg.linked_issue_exempt_authors}
        if _normalize_author_login(data.pull_author_login) in exempt:
            return ""
        if _is_exempt_merge_flow_batch(cfg, data):
            return ""
    if not issue_numbers:
        return "no 'Fixes #N' / 'Closes #N' / 'Refs #N' link in the body"
    return ""


def _has_feature_spec(data: PRData) -> bool:
    if any(re.fullmatch(r"docs/specs/[^/]+\.md", path) for path in data.changed_files):
        return True
    return any(
        re.search(r"docs/specs/[^\s)>\]]+\.md", body, re.IGNORECASE)
        for body in data.linked_issue_bodies.values()
    )


def _strip_container_code(text: str) -> str:
    """Hide code blocks nested in Markdown blockquotes and lists."""
    visible: list[str] = []
    fence_state: tuple[str, int, int, int] | None = None
    html_state: tuple[int, int] | None = None
    comment_state: tuple[int, int] | None = None
    indent_state: int | None = None
    list_context: list[tuple[int, int]] = []
    for raw_line in text.splitlines(keepends=True):
        has_newline = raw_line.endswith("\n")
        line = raw_line[:-1] if has_newline else raw_line
        content = line
        quote_depth = 0
        while match := re.match(r"^ {0,3}>[ \t]?", content):
            quote_depth += 1
            content = content[match.end() :]

        if comment_state is not None:
            expected_quote_depth, list_indent = comment_state
            if quote_depth < expected_quote_depth:
                comment_state = None
            else:
                comment_content = line
                for _ in range(expected_quote_depth):
                    quote_prefix = re.match(r"^ {0,3}>[ \t]?", comment_content)
                    if quote_prefix is None:
                        break
                    comment_content = comment_content[quote_prefix.end() :]
                if not comment_content.strip():
                    visible.append("\n" if has_newline else "")
                    continue
                consumed = 0
                offset = 0
                while offset < len(comment_content) and consumed < list_indent:
                    if comment_content[offset] == " ":
                        consumed += 1
                    elif comment_content[offset] == "\t":
                        consumed += 4 - consumed % 4
                    else:
                        break
                    offset += 1
                if consumed < list_indent:
                    comment_state = None
                else:
                    if "-->" in comment_content[offset:]:
                        comment_state = None
                    visible.append("\n" if has_newline else "")
                    continue

        if indent_state is not None:
            if quote_depth < indent_state:
                indent_state = None
            else:
                indented_content = line
                for _ in range(indent_state):
                    quote_prefix = re.match(r"^ {0,3}>[ \t]?", indented_content)
                    if quote_prefix is None:
                        break
                    indented_content = indented_content[quote_prefix.end() :]
                if not indented_content.strip():
                    visible.append("\n" if has_newline else "")
                    continue
                indentation = 0
                for char in indented_content:
                    if char == " ":
                        indentation += 1
                    elif char == "\t":
                        indentation += 4 - indentation % 4
                    else:
                        break
                if indentation >= 4:
                    visible.append("\n" if has_newline else "")
                    continue
                indent_state = None

        if html_state is not None:
            expected_quote_depth, list_indent = html_state
            if quote_depth < expected_quote_depth:
                html_state = None
            else:
                html_content = line
                for _ in range(expected_quote_depth):
                    quote_prefix = re.match(r"^ {0,3}>[ \t]?", html_content)
                    if quote_prefix is None:
                        break
                    html_content = html_content[quote_prefix.end() :]
                if not html_content.strip():
                    html_state = None
                    visible.append("\n" if has_newline else "")
                    continue
                consumed = 0
                offset = 0
                while offset < len(html_content) and consumed < list_indent:
                    if html_content[offset] == " ":
                        consumed += 1
                    elif html_content[offset] == "\t":
                        consumed += 4 - consumed % 4
                    else:
                        break
                    offset += 1
                if consumed < list_indent:
                    html_state = None
                else:
                    visible.append("\n" if has_newline else "")
                    continue

        if fence_state is not None:
            fence_char, fence_length, expected_quote_depth, list_indent = fence_state
            if quote_depth < expected_quote_depth:
                fence_state = None
            else:
                close_content = line
                for _ in range(expected_quote_depth):
                    quote_prefix = re.match(r"^ {0,3}>[ \t]?", close_content)
                    if quote_prefix is None:
                        break
                    close_content = close_content[quote_prefix.end() :]
                if list_indent:
                    if not close_content.strip():
                        visible.append("\n" if has_newline else "")
                        continue
                    consumed = 0
                    offset = 0
                    while offset < len(close_content) and consumed < list_indent:
                        if close_content[offset] == " ":
                            consumed += 1
                        elif close_content[offset] == "\t":
                            consumed += 4 - consumed % 4
                        else:
                            break
                        offset += 1
                    if consumed < list_indent:
                        fence_state = None
                    else:
                        close_content = close_content[offset:]
                if fence_state is not None:
                    closer = re.fullmatch(
                        rf" {{0,3}}{re.escape(fence_char)}{{{fence_length},}}[ \t]*",
                        close_content,
                    )
                    visible.append("\n" if has_newline else "")
                    if closer:
                        fence_state = None
                    continue

        list_match = re.match(r"^( {0,3})([-+*]|\d{1,9}[.)])([ \t]+)(.*)$", content)
        list_indent = 0
        if list_match:
            list_indent = (
                len(list_match.group(1))
                + len(list_match.group(2))
                + len(list_match.group(3).expandtabs(4))
            )
            while list_context and (
                quote_depth < list_context[-1][0]
                or (quote_depth == list_context[-1][0] and list_indent <= list_context[-1][1])
            ):
                list_context.pop()
            list_context.append((quote_depth, list_indent))
        else:
            while list_context and quote_depth < list_context[-1][0]:
                list_context.pop()
            if content.strip():
                indentation = 0
                for char in content:
                    if char == " ":
                        indentation += 1
                    elif char == "\t":
                        indentation += 4 - indentation % 4
                    else:
                        break
                while (
                    list_context
                    and quote_depth == list_context[-1][0]
                    and indentation < list_context[-1][1]
                ):
                    list_context.pop()
            if list_context and quote_depth >= list_context[-1][0]:
                list_indent = list_context[-1][1]

        if quote_depth and re.match(r"^(?: {4,}|\t)", content):
            indent_state = quote_depth
            visible.append("\n" if has_newline else "")
            continue

        if list_match:
            content = list_match.group(4)
        elif list_indent:
            consumed = 0
            offset = 0
            while offset < len(content) and consumed < list_indent:
                if content[offset] == " ":
                    consumed += 1
                elif content[offset] == "\t":
                    consumed += 4 - consumed % 4
                else:
                    break
                offset += 1
            if consumed >= list_indent:
                content = content[offset:]
        comment = re.match(r"^ {0,3}<!--", content) if quote_depth or list_indent else None
        if comment and "-->" not in content[comment.end() :]:
            comment_state = (quote_depth, list_indent)
            visible.append("\n" if has_newline else "")
            continue
        if list_indent and not comment:
            html = re.match(
                r"^ {0,3}(?:<\?|<![A-Z]|<!\[CDATA\[|</?[A-Za-z][A-Za-z0-9-]*(?=[ \t/>]|$))",
                content,
            )
            if html:
                html_state = (quote_depth, list_indent)
                visible.append("\n" if has_newline else "")
                continue
        if quote_depth or list_indent:
            opener = re.match(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$", content)
            if opener:
                run = opener.group("fence")
                info = opener.group("info")
                if run[0] != "`" or "`" not in info:
                    fence_state = (run[0], len(run), quote_depth, list_indent)
                    visible.append("\n" if has_newline else "")
                    continue
        visible.append(raw_line)
    return "".join(visible)


def _strip_inline_code_and_comments(text: str) -> str:
    """Hide complete inline code spans and HTML comments without regex backtracking."""
    runs: list[tuple[int, int]] = []
    runs_by_length: dict[int, list[tuple[int, int]]] = {}
    index = 0
    while index < len(text):
        if text[index] != "`":
            index += 1
            continue
        start = index
        while index < len(text) and text[index] == "`":
            index += 1
        run = (start, index)
        runs.append(run)
        runs_by_length.setdefault(index - start, []).append(run)

    run_starts = [start for start, _ in runs]
    visible = list(text)
    block_boundary = re.compile(
        r"\n[ \t]*\n|"
        r"\n(?: {0,3}(?:#{1,6}[ \t]|`{3,}|~{3,}|>|<(?:[A-Za-z/!?])|"
        r"(?:[*+-]|\d{1,9}[.)])[ \t])| {4,}|\t)",
        re.MULTILINE,
    )
    comment_block_boundary = re.compile(
        r"\n[ \t]*\n|"
        r"\n {0,3}(?:#{1,6}[ \t]|`{3,}|~{3,}|>|"
        r"(?:[*+-]|\d{1,9}[.)])[ \t]|"
        r"(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|=+[ \t]*$|"
        r"<!--|<\?|<![A-Z]|<!\[CDATA\[|"
        r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|"
        r"dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|"
        r"h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|meta|noframes|"
        r"ol|optgroup|option|p|param|pre|script|section|source|style|summary|table|tbody|td|"
        r"textarea|tfoot|th|thead|title|tr|track|ul)(?=[ \t/>]|$))",
        re.MULTILINE,
    )

    def mask(start: int, end: int) -> None:
        for position in range(start, end):
            if text[position] != "\n":
                visible[position] = " "

    cursor = 0
    run_index = 0
    while cursor < len(text):
        comment_start = text.find("<!--", cursor)
        tick_start = runs[run_index][0] if run_index < len(runs) else -1
        if comment_start >= 0 and (tick_start < 0 or comment_start < tick_start):
            slash_count = 0
            slash = comment_start - 1
            while slash >= 0 and text[slash] == "\\":
                slash_count += 1
                slash -= 1
            if slash_count % 2:
                cursor = comment_start + len("<!--")
                continue
            comment_end = text.find("-->", comment_start + len("<!--"))
            if comment_end < 0:
                line_start = text.rfind("\n", 0, comment_start) + 1
                line_prefix = text[line_start:comment_start].strip()
                if line_prefix and not re.fullmatch(r"\\+", line_prefix):
                    cursor = comment_start + len("<!--")
                    continue
                end = len(text)
            else:
                line_start = text.rfind("\n", 0, comment_start) + 1
                line_prefix = text[line_start:comment_start].strip()
                line_end = text.find("\n", comment_start)
                line = text[line_start : line_end if line_end >= 0 else len(text)]
                if line_prefix and (
                    re.match(r"^ {0,3}#{1,6}[ \t]", line)
                    and (line_end < 0 or comment_end > line_end)
                    or comment_block_boundary.search(
                        text, comment_start + len("<!--"), comment_end
                    )
                ):
                    cursor = comment_start + len("<!--")
                    continue
                end = comment_end + len("-->")
            mask(comment_start, end)
            cursor = end
            run_index = bisect_right(run_starts, end - 1)
            continue

        if tick_start < 0:
            break
        start, tick_end = runs[run_index]
        if start < cursor:
            run_index += 1
            continue
        slash_count = 0
        slash = start - 1
        while slash >= 0 and text[slash] == "\\":
            slash_count += 1
            slash -= 1
        if slash_count % 2:
            cursor = tick_end
            run_index += 1
            continue

        same_length_runs = runs_by_length[tick_end - start]
        close_index = bisect_right(same_length_runs, (start, len(text) + 1))
        if close_index >= len(same_length_runs):
            cursor = tick_end
            run_index += 1
            continue
        close_start, close_end = same_length_runs[close_index]
        if block_boundary.search(text, tick_end, close_start):
            cursor = tick_end
            run_index += 1
            continue
        mask(start, close_end)
        cursor = close_end
        run_index = bisect_right(run_starts, close_end - 1)

    return "".join(visible)


def _has_fix_brief(text: str) -> bool:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _strip_container_code(text)
    syntax = re.compile(
        r"(?sm)(?P<fenced>^ {0,3}(?P<fence_char>`|~)(?P<fence>(?P=fence_char){2,})[^\n]*\n.*?"
        r"(?:^ {0,3}(?P=fence_char)(?P=fence)(?P=fence_char)*[ \t]*$|\Z))|"
        r"(?P<indented>(?:^ {0,3}\t|^ {4,})[^\n]*(?:\n|\Z)"
        r"(?:(?:^ {0,3}\t|^ {4,}|^[ \t]*$)[^\n]*(?:\n|\Z))*)|"
        r"(?P<html_comment>^ {0,3}<!--.*?(?:-->|\Z))|"
        r"(?P<raw_html>(?is:^ {0,3}<(?P<html_tag>script|pre|style|textarea)\b[^>]*>"
        r".*?(?:</(?P=html_tag)\s*>|\Z)))|"
        r"(?P<block_html>(?m:^ {0,3}(?:"
        r"(?:</?(?i:address|article|aside|base|basefont|blockquote|body|caption|center|"
        r"col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|"
        r"form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|"
        r"menuitem|meta|noframes|ol|optgroup|option|p|param|section|source|summary|table|"
        r"tbody|td|tfoot|th|thead|title|tr|track|ul)(?=[ \t/>]|$)|"
        r"<\?|<![A-Z]|<!\[CDATA\[)[^\n]*"
        r"|(?P<generic_html_tag></?[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[^>\n]*)?[ \t]*/?>)[ \t]*)"
        r"(?:\n(?:(?!^[ \t]*$)[^\n]*(?:\n|\Z))*)?))"
    )  # only Markdown-visible lines can satisfy the brief
    visible: list[str] = []
    cursor = 0
    scan = 0
    while match := syntax.search(text, scan):
        generic_html_tag = match.group("generic_html_tag")
        if generic_html_tag:
            line_start = text.rfind("\n", 0, match.start("generic_html_tag")) + 1
            previous_lines = text[:line_start].splitlines()
            context_line = previous_lines[-1] if previous_lines else ""
            while context_line:
                quote = re.match(r"^ {0,3}>[ \t]?", context_line)
                if quote:
                    context_line = context_line[quote.end() :]
                    continue
                list_item = re.match(r"^( {0,3})([-+*]|\d{1,9}[.)])([ \t]+)(.*)$", context_line)
                if list_item:
                    context_line = list_item.group(4)
                    continue
                break
            context_line_starts_block = bool(
                re.match(
                    r"^(?: {4,}| {0,3}\t| {0,3}(?:#{1,6}[ \t]|`{3,}|~{3,}|<!--|<\?|<![A-Z]|<!\[CDATA\[))",
                    context_line,
                )
                or re.match(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$", context_line)
                or re.match(r"^ {0,3}(?:=+|-+)[ \t]*$", context_line)
            )
            if context_line.strip() and not context_line_starts_block:
                scan = match.end("generic_html_tag")
                continue
        if match.group("fenced") and match.group("fence_char") == "`":
            fence_end = match.start("fence") + len(match.group("fence"))
            opener_end = text.find("\n", fence_end, match.end())
            if opener_end >= 0 and "`" in text[fence_end:opener_end]:
                scan = fence_end
                continue
        visible.append(text[cursor : match.start()])
        visible.append("\n" * match.group(0).count("\n"))
        cursor = match.end()
        scan = cursor
    visible.append(text[cursor:])
    text = _strip_inline_code_and_comments("".join(visible))
    heading = re.search(r"(?im)^ {0,3}(?P<level>#{1,6})[ \t]+fix brief[ \t]*:?[ \t]*$", text)
    if not heading:
        return False
    level = len(heading.group("level"))
    next_section = re.search(rf"(?m)^ {{0,3}}#{{1,{level}}}[ \t]+\S.*$", text[heading.end() :])
    end = heading.end() + next_section.start() if next_section else len(text)
    section = text[heading.end() : end]
    return bool(
        re.search(r"(?im)^ {0,3}Root cause:", section)
        and re.search(r"(?im)^ {0,3}Regression test:", section)
    )


def _check_spec_or_fix_brief(data: PRData) -> str:
    title_type = re.match(r"^([a-z]+)(?:\([^)]*\))?!?:", data.title.strip())
    if not title_type:
        return ""
    if title_type.group(1) == "feat" and not _has_feature_spec(data):
        return "feature PR needs a changed docs/specs/*.md file or a linked issue that links one"
    if title_type.group(1) == "fix":
        sources = (data.body or "", *data.linked_issue_bodies.values())
        if not any(_has_fix_brief(source) for source in sources):
            return "fix PR needs a Fix brief section with Root cause and Regression test"
    return ""


def _mentions_finding(content: str, finding: str) -> bool:
    # Underscore separates, so test_f14_bypass names F14; conf1g and f12 do not
    # name F1.
    pattern = rf"(?<![a-z0-9]){re.escape(finding)}(?![a-z0-9])"
    return re.search(pattern, content, re.IGNORECASE) is not None


def _finding_matches(pattern: re.Pattern[str], body: str) -> list[re.Match[str]]:
    """Finding-id matches in body, outside lint flag rule selections (#1024)."""
    selections = [run.span(1) for run in RULE_SELECTION_RE.finditer(body)]
    return [
        match
        for match in pattern.finditer(body)
        if not any(start <= match.start() < end for start, end in selections)
    ]


def _json_object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate annotation field {key!r}")
        result[key] = value
    return result


def _parse_suppression_marker(comment: PRComment) -> dict[str, Any] | None:
    """Parse a marker-only issue comment; malformed markers have no authority."""
    if comment.kind != "issue_comment":
        return None
    body = (comment.body or "").strip()
    if not body.startswith(SUPPRESSION_MARKER_PREFIX):
        return None
    if not body.endswith(SUPPRESSION_MARKER_SUFFIX):
        return None
    payload_text = body[len(SUPPRESSION_MARKER_PREFIX) : -len(SUPPRESSION_MARKER_SUFFIX)].strip()
    if "-->" in payload_text or "<!--" in payload_text:
        return None
    try:
        payload = json.loads(payload_text, object_pairs_hook=_json_object_without_duplicate_keys)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict) or set(payload) != SUPPRESSION_FIELDS:
        return None
    source_kind = payload.get("source_kind")
    if not isinstance(source_kind, str) or source_kind not in {
        "issue_comment",
        "review_comment",
    }:
        return None
    if type(payload.get("source_id")) is not int or payload["source_id"] <= 0:
        return None
    if type(payload.get("occurrence")) is not int or payload["occurrence"] <= 0:
        return None
    finding_id = payload.get("finding_id")
    if not isinstance(finding_id, str) or not finding_id:
        return None
    body_hash = payload.get("source_body_sha256")
    if not isinstance(body_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", body_hash):
        return None
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        return None
    if "\n" in reason or "\r" in reason:
        return None
    return payload


def _latest_current_head_review(
    data: PRData, reviewer_login: str
) -> PRReview | None:
    """Return only an unambiguous latest submitted review by this actor/head."""
    if not data.head_sha or not reviewer_login:
        return None
    actor = reviewer_login.casefold()
    relevant = [
        review
        for review in data.reviews
        if review.author_login.casefold() == actor and review.commit_id == data.head_sha
    ]
    if not relevant:
        return None
    dated: list[tuple[datetime, PRReview]] = []
    for review in relevant:
        # GitHub's PENDING reviews are drafts, not submitted review events, and
        # have no submitted_at. They do not supersede the latest submitted vote.
        if review.state.upper() == "PENDING":
            continue
        if not review.submitted_at:
            return None
        try:
            submitted = datetime.fromisoformat(review.submitted_at.replace("Z", "+00:00"))
        except ValueError:
            return None
        if submitted.tzinfo is None:
            return None
        dated.append((submitted, review))
    if not dated:
        return None
    latest_time = max(item[0] for item in dated)
    latest = [review for submitted, review in dated if submitted == latest_time]
    if len(latest) != 1 or latest[0].state.upper() != "APPROVED":
        return None
    if latest[0].review_id <= 0:
        return None
    return latest[0]


def _finding_suppressions(
    cfg: DodConfig, data: PRData, pattern: re.Pattern[str]
) -> tuple[set[tuple[str, int, str, int]], set[int], list[FindingSuppression]]:
    """Validate exact-occurrence annotations from trusted current-head reviewers."""
    comments_by_key: dict[tuple[str, int], list[PRComment]] = {}
    for comment in data.comments:
        comments_by_key.setdefault((comment.kind, comment.comment_id), []).append(comment)

    candidates: dict[tuple[str, int, str, int], list[tuple[PRComment, PRReview, str]]] = {}
    for marker_comment in data.comments:
        annotation = _parse_suppression_marker(marker_comment)
        if annotation is None:
            continue
        reviewer_login = marker_comment.author_login
        if not reviewer_login or marker_comment.comment_id <= 0 or not data.pull_author_login:
            continue
        normalized = reviewer_login.casefold()
        configured = {login.casefold() for login in cfg.regression.trusted_reviewers}
        if normalized not in configured or normalized == data.pull_author_login.casefold():
            continue
        approval = _latest_current_head_review(data, reviewer_login)
        if approval is None:
            continue
        source_kind = annotation["source_kind"]
        source_id = annotation["source_id"]
        if source_id == marker_comment.comment_id and source_kind == marker_comment.kind:
            continue
        sources = comments_by_key.get((source_kind, source_id), [])
        if len(sources) != 1:
            continue
        source = sources[0]
        expected_hash = hashlib.sha256(source.body.encode("utf-8")).hexdigest()
        if annotation["source_body_sha256"] != expected_hash:
            continue
        finding_id = annotation["finding_id"]
        if pattern.fullmatch(finding_id) is None:
            continue
        occurrence = annotation["occurrence"]
        matches = [
            match.group(0)
            for match in _finding_matches(pattern, source.body)
            if match.group(0) == finding_id
        ]
        if occurrence > len(matches):
            continue
        key = (source_kind, source_id, finding_id, occurrence)
        reason = _redact(annotation["reason"].strip())
        candidates.setdefault(key, []).append((marker_comment, approval, reason))

    accepted: set[tuple[str, int, str, int]] = set()
    marker_comment_ids: set[int] = set()
    audit_notes: list[FindingSuppression] = []
    for key, entries in candidates.items():
        # Multiple annotations for one occurrence are ambiguous, so none wins.
        if len(entries) != 1:
            continue
        marker_comment, approval, reason = entries[0]
        accepted.add(key)
        marker_comment_ids.add(marker_comment.comment_id)
        source_kind, source_id, finding_id, occurrence = key
        source = comments_by_key[(source_kind, source_id)][0]
        audit_notes.append(
            FindingSuppression(
                source_kind=source_kind,
                source_id=source_id,
                source_body_sha256=hashlib.sha256(source.body.encode("utf-8")).hexdigest(),
                finding_id=finding_id,
                occurrence=occurrence,
                reason=reason,
                reviewer_login=marker_comment.author_login,
                approval_review_id=approval.review_id,
            )
        )
    return accepted, marker_comment_ids, audit_notes


def _check_regression_test(
    cfg: DodConfig, data: PRData
) -> tuple[str, list[FindingSuppression], str]:
    pattern = re.compile(cfg.regression.finding_id_pattern)
    findings: set[str] = set()
    finding_revisions: list[datetime] = []
    metadata_complete = bool(data.comments)
    if data.comments:
        metadata_matches = tuple(comment.body for comment in data.comments) == tuple(
            data.review_comment_bodies
        )
        if metadata_matches:
            suppressions, marker_comment_ids, audit_notes = _finding_suppressions(
                cfg, data, pattern
            )
            for comment in data.comments:
                if comment.comment_id in marker_comment_ids and comment.kind == "issue_comment":
                    continue
                occurrence_counts: dict[str, int] = {}
                for match in _finding_matches(pattern, comment.body or ""):
                    finding_id = match.group(0)
                    occurrence_counts[finding_id] = occurrence_counts.get(finding_id, 0) + 1
                    suppression_key = (
                        comment.kind,
                        comment.comment_id,
                        finding_id,
                        occurrence_counts[finding_id],
                    )
                    if suppression_key not in suppressions:
                        findings.add(finding_id)
                        # These are server comment timestamps, never Git dates.
                        created = _comment_time(comment.created_at)
                        updated = _comment_time(getattr(comment, "updated_at", "") or comment.created_at)
                        if created is None or updated is None or updated < created:
                            metadata_complete = False
                        else:
                            finding_revisions.append(updated)
        else:
            # Incomplete or mismatched metadata cannot authorize any exception.
            metadata_complete = False
            audit_notes = []
            for body in (*data.review_comment_bodies, *(c.body for c in data.comments)):
                findings.update(match.group(0) for match in _finding_matches(pattern, body or ""))
    else:
        # Legacy/local test callers have no comment metadata, so no annotation
        # can be trusted and every ID remains gate-relevant.
        audit_notes = []
        for body in data.review_comment_bodies or ():
            findings.update(match.group(0) for match in _finding_matches(pattern, body or ""))
    if not findings:
        return "", audit_notes, ""
    warning = (
        "red-first execution is not verified by this gate for finding id(s): "
        f"{', '.join(sorted(findings))}; the independent reviewer must verify "
        "failing-before/passing-after results, standalone test commit order, "
        "unchanged assertions, and finding-specific xfail removal. "
        "Approval records reviewer responsibility, not automated execution proof."
    )
    test_files = [
        (path, content)
        for path, content in (data.changed_file_contents or {}).items()
        if any(path.startswith(prefix) for prefix in cfg.regression.test_paths)
    ]
    uncovered: list[str] = []
    for finding in sorted(findings):
        covered = any(_mentions_finding(content, finding) for _path, content in test_files)
        if not covered:
            uncovered.append(finding)
    if uncovered:
        return (
            "no changed test text references finding id(s): "
            f"{', '.join(uncovered)} under {', '.join(cfg.regression.test_paths)}"
        ), audit_notes, warning
    if (
        metadata_complete and finding_revisions and data.pull_author_login
        and re.fullmatch(r"[0-9a-f]{40}", data.head_sha)
    ):
        for reviewer in cfg.regression.trusted_reviewers:
            if reviewer.casefold() == data.pull_author_login.casefold():
                continue
            approval = _latest_current_head_review(data, reviewer)
            if (
                approval is not None
                and datetime.fromisoformat(approval.submitted_at.replace("Z", "+00:00")) > max(finding_revisions)
            ):
                return "", audit_notes, warning
    return (
        "independent current-head approval required for finding id(s): "
        f"{', '.join(sorted(findings))}; approval must follow the latest finding revision"
    ), audit_notes, warning



def _comment_time(value: str) -> datetime | None:
    """Parse a server-provided comment timestamp, never contributor Git dates."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


# --- evaluation -----------------------------------------------------------------


def evaluate(cfg: DodConfig, data: PRData) -> DoDReport:
    """Run the enabled checks; disabled config runs nothing and passes."""
    if not cfg.enabled:
        return DoDReport(ran=False, evaluated=[], failed=[])
    failed: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    audit_notes: list[FindingSuppression] = []
    for name in cfg.checks:
        if name == "signed_commits":
            detail = _check_signed_commits(data)
        elif name == "docs_paths":
            detail = _check_docs_paths(cfg, data)
        elif name == "threads_resolved":
            detail = _check_threads_resolved(data)
        elif name == "base_current":
            detail = _check_base_current(data)
        elif name == "conventional_title":
            detail = _check_conventional_title(data)
        elif name == "linked_issue":
            detail = _check_linked_issue(cfg, data)
        elif name == "regression_test":
            detail, suppression_notes, manual_warning = _check_regression_test(cfg, data)
            audit_notes.extend(suppression_notes)
            if manual_warning:
                warnings.append((name, manual_warning))
        elif name == "spec_or_fix_brief":
            detail = _check_spec_or_fix_brief(data)
            if detail and cfg.spec_or_fix_brief_mode == "warn":
                warnings.append((name, detail))
                detail = ""
        else:  # load_config rejects unknowns; defensive here
            detail = f"unknown check {name!r}"
        if detail:
            failed.append((name, detail))
    return DoDReport(
        ran=True,
        evaluated=list(cfg.checks),
        failed=failed,
        audit_notes=audit_notes,
        warnings=warnings,
    )


# --- audit -----------------------------------------------------------------------


def _redact(value: str) -> str:
    return TOKEN_RE.sub(r"\1<redacted>", value)


def audit(action: str, **fields: Any) -> None:
    """Record one structured audit line; tokens never appear in output."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    parts = " ".join(f"{key}={_redact(str(value))}" for key, value in fields.items())
    line = f"{stamp} pr-gates action={action} {parts}".rstrip()
    print(line)
    target = os.environ.get("PR_GATES_DOD_AUDIT")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


# --- github api -------------------------------------------------------------------


def github_api(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST one JSON payload to {GITHUB_API_URL}{endpoint} with GITHUB_TOKEN."""
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    token = os.environ.get("GITHUB_TOKEN", "")
    request = urllib.request.Request(
        f"{base.rstrip('/')}{endpoint}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read().decode("utf-8")
    return json.loads(body) if body else {}


def post_check_run(
    cfg: DodConfig, report: DoDReport, *, repo: str, head_sha: str
) -> dict[str, Any]:
    """Post exactly ONE check run; never a comment (no comment spam)."""
    if not cfg.enabled or not report.ran:
        audit("post_check_run", repo=repo, skipped="disabled")
        return {}
    payload = {
        "name": cfg.check_name,
        "head_sha": head_sha,
        "status": "completed",
        "conclusion": "success" if not report.failed else "failure",
        "output": {
            "title": (
                "Definition of done: passed with warnings"
                if report.warnings and not report.failed
                else "Definition of done: passed"
                if not report.failed
                else f"Definition of done: {len(report.failed)} item(s) missing"
            ),
            "summary": report.summary(),
        },
    }
    result = github_api(f"/repos/{repo}/check-runs", payload)
    audit("post_check_run", repo=repo, name=cfg.check_name, outcome=report.outcome)
    return result


def main_post_if_enabled(cfg: DodConfig, report: DoDReport, **post_kwargs: Any) -> None:
    """Gate posting on the toggle; disabled means nothing is posted."""
    if cfg.enabled and report.ran:
        post_check_run(cfg, report, **post_kwargs)


# --- collectors (thin gh wrappers; the pure logic above is unit tested) -----------


def _gh(*args: str) -> Any:
    proc = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"gh {' '.join(args)} failed ({proc.returncode}): "
            f"{_redact(proc.stderr.strip())}"
        )
    return json.loads(proc.stdout) if proc.stdout.strip() else None


def _gh_blob(endpoint: str, max_output: int) -> Any:
    """Read bounded blob data with a deadline, without starting a worker."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        auth = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
        if auth.returncode != 0 or not auth.stdout.strip():
            raise RuntimeError("GitHub authentication unavailable; failing closed")
        token = auth.stdout.strip()
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    request = urllib.request.Request(f"{base}/{endpoint}", headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    deadline = time.monotonic() + 30
    output = bytearray()
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            while True:
                if time.monotonic() >= deadline:
                    raise RuntimeError("blob request timed out; failing closed")
                chunk = response.read1(min(65536, max_output + 1 - len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > max_output:
                    raise RuntimeError("blob response exceeds limit; failing closed")
        return json.loads(output)
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError("blob request failed or timed out; failing closed") from exc


PAGE_SIZE = 100
# Liveness bound: 50 full pages of 100 items (5000) is far above any real
# PR's commits, files, or comments. A gate script must hang never and
# silently truncate never: hitting the cap is a loud fail-closed error,
# never a silent stop and never an unbounded loop.
PAGINATION_MAX_PAGES = 50


def _gh_paginate(endpoint: str) -> list[dict[str, Any]]:
    """Collect every page of a REST list endpoint; fail closed, hang never.

    Normal termination is a short page. Two guards make the loop
    liveness-safe: identical consecutive pages (a server ignoring the page
    parameter) abort immediately, and the PAGINATION_MAX_PAGES bound stops
    any other runaway — both raise instead of looping forever.
    """
    items: list[dict[str, Any]] = []
    page = 1
    sep = "&" if "?" in endpoint else "?"
    previous_fingerprint: tuple[Any, ...] | None = None
    while True:
        if page > PAGINATION_MAX_PAGES:
            raise RuntimeError(
                f"{endpoint} exceeded {PAGINATION_MAX_PAGES} pages of "
                f"{PAGE_SIZE} items; failing closed instead of paginating forever"
            )
        batch = _gh("api", f"{endpoint}{sep}per_page={PAGE_SIZE}&page={page}")
        if not isinstance(batch, list):
            raise RuntimeError(
                f"expected a JSON list from {endpoint} page {page}; failing closed"
            )
        fingerprint = (
            len(batch),
            repr(batch[0]) if batch else None,
            repr(batch[-1]) if batch else None,
        )
        if fingerprint == previous_fingerprint:
            raise RuntimeError(
                f"{endpoint} returned an identical page at page {page}; "
                "the API is ignoring pagination — failing closed"
            )
        previous_fingerprint = fingerprint
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            return items
        page += 1


def collect_pr_data(
    repo: str,
    pr: int,
    *,
    root: str = ".",
    test_paths: tuple[str, ...] = ("tests/",),
    need_spec_or_fix_brief: bool = False,
) -> PRData:
    """Collect PR facts without checking out or executing PR-controlled code."""
    pull = _gh("api", f"repos/{repo}/pulls/{pr}")
    body = pull.get("body") or ""
    linked_issue_bodies: dict[int, str] = {}
    title = pull.get("title") or ""
    title_type = re.match(r"^([a-z]+)(?:\([^)]*\))?!?:", title.strip())
    if need_spec_or_fix_brief and title_type and title_type.group(1) in {"feat", "fix"}:
        issue_numbers = _linked_issue_numbers(body)
        for issue_number in sorted(issue_numbers):
            issue = _gh("api", f"repos/{repo}/issues/{issue_number}")
            issue_body = issue.get("body") if isinstance(issue, dict) else None
            if isinstance(issue_body, str):
                linked_issue_bodies[issue_number] = issue_body
    commits_raw = _gh_paginate(f"repos/{repo}/pulls/{pr}/commits")
    files_raw = _gh_paginate(f"repos/{repo}/pulls/{pr}/files")
    review_comments = _gh_paginate(f"repos/{repo}/pulls/{pr}/comments")
    issue_comments = _gh_paginate(f"repos/{repo}/issues/{pr}/comments")
    reviews_raw = _gh_paginate(f"repos/{repo}/pulls/{pr}/reviews")

    def login(entry: dict[str, Any]) -> str:
        user = entry.get("user") or {}
        return user.get("login", "") if isinstance(user, dict) else ""

    def comment_record(entry: dict[str, Any], kind: str) -> PRComment:
        body = entry.get("body")
        if not isinstance(body, str):
            raise RuntimeError(
                f"{kind} {entry.get('id', 'unknown')} has no textual body; failing closed"
            )
        comment_id = entry.get("id")
        return PRComment(
            kind=kind,
            comment_id=comment_id if type(comment_id) is int and comment_id > 0 else 0,
            body=body,
            author_login=login(entry),
            created_at=str(entry.get("created_at") or ""),
            updated_at=str(entry.get("updated_at") or entry.get("created_at") or ""),
            review_id=(
                entry.get("pull_request_review_id")
                if type(entry.get("pull_request_review_id")) is int
                else 0
            ),
            api_url=str(entry.get("url") or ""),
        )

    comment_records = tuple(
        [comment_record(entry, "review_comment") for entry in review_comments]
        + [comment_record(entry, "issue_comment") for entry in issue_comments]
    )
    reviews = tuple(
        PRReview(
            review_id=(entry.get("id") if type(entry.get("id")) is int else 0),
            author_login=login(entry),
            state=str(entry.get("state") or ""),
            commit_id=str(entry.get("commit_id") or ""),
            submitted_at=str(entry.get("submitted_at") or ""),
        )
        for entry in reviews_raw
    )

    default_branch = pull["base"]["ref"]
    branch_info = _gh("api", f"repos/{repo}/branches/{default_branch}")
    # base_current must judge the PR head, not two base-branch facts: a PR
    # cut from an old point passes or fails by its merge-base with the
    # target branch, so compare head against the branch tip.
    head_sha = pull["head"]["sha"]
    compare = _gh("api", f"repos/{repo}/compare/{default_branch}...{head_sha}")

    threads_query = (
        "query($owner: String!, $name: String!, $pr: Int!, $cursor: String) { "
        "repository(owner: $owner, name: $name) { "
        "pullRequest(number: $pr) { "
        "reviewThreads(first: 100, after: $cursor) { "
        "pageInfo { hasNextPage endCursor } nodes { isResolved } } } } }"
    )
    owner, name = repo.split("/", 1)
    thread_nodes: list[dict[str, Any]] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    pages = 0
    while True:
        pages += 1
        if pages > PAGINATION_MAX_PAGES:
            raise RuntimeError(
                f"reviewThreads pagination exceeded {PAGINATION_MAX_PAGES} pages; "
                "failing closed instead of paginating forever"
            )
        graphql_args: list[str] = [
            "api",
            "graphql",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            # -F (capital) coerces to a real Int; -f sends a string and the
            # query declares $pr as Int!.
            "-F",
            f"pr={pr}",
        ]
        if cursor:
            graphql_args += ["-f", f"cursor={cursor}"]
        graphql_args += ["-f", f"query={threads_query}"]
        graphql = _gh(*graphql_args)
        connection = graphql["data"]["repository"]["pullRequest"]["reviewThreads"]
        thread_nodes.extend(connection["nodes"])
        if not connection["pageInfo"]["hasNextPage"]:
            break
        next_cursor = connection["pageInfo"]["endCursor"]
        # Advancing requires a non-null, never-seen endCursor: a null or
        # repeated cursor with hasNextPage=true means the same page would
        # repeat forever — fail closed, never silently continue.
        if not next_cursor:
            raise RuntimeError(
                "reviewThreads pagination returned hasNextPage=true with a "
                "null endCursor; failing closed"
            )
        if next_cursor in seen_cursors:
            raise RuntimeError(
                "reviewThreads pagination returned a repeated endCursor "
                f"({next_cursor}); failing closed"
            )
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    unresolved = sum(1 for node in thread_nodes if not node.get("isResolved"))

    commits = tuple(
        Commit(
            sha=entry["sha"],
            message=entry["commit"]["message"],
            verified=bool(
                (entry.get("commit", {}).get("verification", {}) or {}).get("verified")
            ),
        )
        for entry in commits_raw
    )
    changed_files = tuple(entry["filename"] for entry in files_raw)
    comment_bodies = tuple(
        [entry["body"] for entry in review_comments]
        + [entry["body"] for entry in issue_comments]
    )

    # Use immutable trees to identify changed tests and their blob IDs. The
    # PR files endpoint is mutable during pagination and is not a snapshot.
    def test_tree(commit_sha: str) -> dict[str, dict[str, Any]]:
        tree = _gh("api", f"repos/{repo}/git/trees/{commit_sha}?recursive=1")
        if not isinstance(tree, dict) or tree.get("truncated") is not False or not isinstance(tree.get("tree"), list):
            raise RuntimeError("incomplete commit tree; failing closed")
        result: dict[str, dict[str, Any]] = {}
        for item in tree["tree"]:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise RuntimeError("invalid commit tree entry; failing closed")
            path = item["path"]
            if item.get("type") == "tree" or not any(path.startswith(prefix) for prefix in test_paths):
                continue
            if path in result or item.get("type") != "blob" or item.get("mode") not in {"100644", "100755"}:
                raise RuntimeError(f"unsupported test tree entry {path}; failing closed")
            result[path] = item
        return result

    base_tree = test_tree(compare["merge_base_commit"]["sha"])
    head_tree = test_tree(head_sha)
    changed_tests = [(path, entry) for path, entry in head_tree.items()
                     if path not in base_tree or (entry.get("sha"), entry.get("mode")) !=
                     (base_tree[path].get("sha"), base_tree[path].get("mode"))]
    if len(changed_tests) > 256:
        raise RuntimeError("too many changed test files; failing closed")
    total_bytes = 0
    contents: dict[str, str] = {}
    for path, entry in changed_tests:
        sha = entry.get("sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise RuntimeError(f"missing blob identity for {path}; failing closed")
        size = entry.get("size")
        if type(size) is not int or size < 0 or size > 1_000_000:
            raise RuntimeError(f"invalid test blob size for {path}; failing closed")
        total_bytes += size
        if total_bytes > 16_000_000:
            raise RuntimeError("changed test files exceed size limit; failing closed")
        blob = _gh_blob(f"repos/{repo}/git/blobs/{sha}", 2 * size + 8192)
        if (not isinstance(blob, dict) or blob.get("encoding") != "base64" or blob.get("sha") != sha
                or blob.get("size") != size or not isinstance(blob.get("content"), str)
                or len(blob["content"]) > 2 * size + 1024):
            raise RuntimeError(f"invalid blob response for {path}; failing closed")
        try:
            raw = base64.b64decode("".join(blob["content"].split()), validate=True)
            if len(raw) != size:
                raise ValueError("test blob size mismatch")
            contents[path] = raw.decode("utf-8")
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise RuntimeError(f"invalid test blob for {path}; failing closed") from exc

    # The files listing and the original head must describe the same PR state.
    current_pull = _gh("api", f"repos/{repo}/pulls/{pr}")
    if current_pull.get("head", {}).get("sha") != head_sha:
        raise RuntimeError("PR head changed while collecting facts; failing closed")

    head_repo = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
    base_repo = ((pull.get("base") or {}).get("repo") or {}).get("full_name")

    return PRData(
        title=title,
        body=body,
        commits=commits,
        changed_files=changed_files,
        unresolved_threads=unresolved,
        review_comment_bodies=comment_bodies,
        default_branch=default_branch,
        default_branch_head=branch_info["commit"]["sha"],
        merge_base_sha=compare["merge_base_commit"]["sha"],
        commits_behind_base=compare["behind_by"],
        changed_file_contents=contents,
        comments=comment_records,
        reviews=reviews,
        pull_author_login=login(pull),
        head_sha=head_sha,
        linked_issue_bodies=linked_issue_bodies,
        pull_number=pr,
        head_ref=str((pull.get("head") or {}).get("ref") or ""),
        is_cross_repository=not head_repo or not base_repo or head_repo != base_repo,
    )


# --- main --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="pr-gates definition-of-done check (#724)"
    )
    parser.add_argument("--config", default=".github/pr-gates.toml")
    parser.add_argument("--repo", help="OWNER/REPO")
    parser.add_argument("--pr", type=int, help="pull request number")
    parser.add_argument("--head-sha", help="expected PR head SHA (checked when supplied)")
    parser.add_argument(
        "--post", action="store_true", help="post one check run with the verdict"
    )
    args = parser.parse_args(argv)

    if not args.repo or args.pr is None:
        parser.error("--repo and --pr are required")

    try:
        cfg = load_config(args.config)
        if not cfg.enabled:
            print("pr-gates DoD is disabled (pr_gates.dod.enabled = false); exit 0.")
            return 0
        data = collect_pr_data(
            args.repo,
            args.pr,
            test_paths=tuple(cfg.regression.test_paths),
            need_spec_or_fix_brief="spec_or_fix_brief" in cfg.checks,
        )
        if args.post and args.head_sha and data.head_sha != args.head_sha:
            raise RuntimeError("event head differs from collected PR head; failing closed")
    except (ConfigError, RuntimeError, KeyError, ValueError) as exc:
        print(f"pr-gates DoD: error: {_redact(str(exc))}", file=sys.stderr)
        return 2

    report = evaluate(cfg, data)
    print(report.summary())
    for suppression in report.audit_notes:
        audit(
            "finding_reference_suppressed",
            finding_id=suppression.finding_id,
            occurrence=suppression.occurrence,
            source_kind=suppression.source_kind,
            source_id=suppression.source_id,
            source_body_sha256=suppression.source_body_sha256,
            reviewer=suppression.reviewer_login,
            approval_review_id=suppression.approval_review_id,
            reason=suppression.reason,
        )

    if args.post:
        # The posted check run carries the verdict; the job exits 0 so the
        # workflow's own check does not duplicate the outcome.
        main_post_if_enabled(cfg, report, repo=args.repo, head_sha=args.head_sha or data.head_sha)
        return 0

    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
