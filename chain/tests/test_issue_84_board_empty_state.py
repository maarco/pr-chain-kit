"""Board lists show empty states only after a successful empty response."""
import pathlib

root = pathlib.Path(__file__).resolve().parents[2]
for relative, state in (("issues", "issues"), ("prs", "pull requests")):
    page = (root / f"chain/board/{relative}.html").read_text()
    expected = f"listHtml.loaded?'No '+which+' {state}.':'Loading {state} from GitHub…'"
    assert expected in page, f"{relative} list does not distinguish loading from empty"
print("PASS issue and pull request lists distinguish loading from empty")
