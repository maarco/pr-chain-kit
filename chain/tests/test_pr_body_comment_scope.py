"""HTML comments inside list items stop at the list container boundary (#599)."""
from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load_gate():
    path = ROOT / "starter-pack/scripts/pr_gates_dod.py"
    spec = importlib.util.spec_from_file_location("pr_body_comment_scope_gate", path)
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    return gate


def test_unclosed_list_comment_stops_at_container_boundary() -> None:
    body = (
        "- Preamble\n\n"
        "  <!-- unclosed comment inside the list item\n\n"
        "## Fix brief\n"
        "Root cause: visible behavior\n"
        "Regression test: test_example.py\n"
    )
    gate = _load_gate()
    assert gate._has_fix_brief(body), "a list-scoped comment crossed its container boundary"


def main() -> None:
    test_unclosed_list_comment_stops_at_container_boundary()
    print("PR body list comment scope: ok")


if __name__ == "__main__":
    main()
