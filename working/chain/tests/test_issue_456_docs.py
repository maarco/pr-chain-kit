"""The adoption docs distinguish this repository from a target repository."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_sdlc_identifies_template_and_avoids_missing_document_links():
    lifecycle = (ROOT / "SOFTWARE_DEVELOPMENT_LIFECYCLE.md").read_text().lower()
    opening = "\n".join(lifecycle.splitlines()[:12])

    assert "template for repositories adopting pr-chain" in opening
    assert "not the process this repository runs" in opening
    for missing_page in (
        "docs/release-process.md",
        "docs/productization.md",
        "docs/product-ready-checklist.md",
        "docs/operations/",
    ):
        assert missing_page not in lifecycle


def test_starter_pack_does_not_require_queue_for_pr_chain_land():
    starter = (ROOT / "starter-pack" / "README.md").read_text().lower()
    settings = starter.split("## repo settings to switch on", 1)[1]

    assert "require merge queue" not in settings
    assert "leave github's merge queue disabled when using `pr-chain --land`" in starter
    assert "does not wait for a queued pr to merge" in starter


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
