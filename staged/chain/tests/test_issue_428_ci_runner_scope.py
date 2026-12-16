"""Keep repository-only macOS runners away from reusable workflow callers."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
workflow = (ROOT / ".github/workflows/ci.yml").read_text()
expected = (
    "    runs-on: ${{ (matrix.os == 'macos-latest' && github.repository == 'maarco/pr-chain-kit' && "
    "(github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name == github.repository)) && "
    "fromJSON('[\"self-hosted\",\"macOS\",\"ARM64\",\"synthyo-macos-arm64\"]') || matrix.os }}"
)
assert expected in workflow, "external workflow_call jobs must keep GitHub-hosted macOS runners"
print("CI runner scope: ok")
