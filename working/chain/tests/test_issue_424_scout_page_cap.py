"""#424: the scout's all-state issue read must reach its limit when pull requests fill most of each page."""
import ast
import importlib
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")
github = importlib.import_module("github")

TREE = ast.parse((ROOT / "bin" / "pr-chain").read_text())
SCOUT = next(node for node in TREE.body if isinstance(node, ast.FunctionDef) and node.name == "scout")
CALL = next(node for node in ast.walk(SCOUT) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and node.func.attr == "issues")
# the limits are [tuning] settings (#727): evaluate the call's arguments at their defaults
ARGS = {kw.arg: eval(compile(ast.Expression(kw.value), "scout", "eval"), {"config": config, "math": math}) for kw in CALL.keywords}

# GitHub's issues endpoint mixes pull requests in: here 3 of every 5 numbers are pull requests, 2000 numbers in all.
ROWS = [{"number": n, **({"pull_request": {}} if n % 5 < 3 else {})} for n in range(2000, 0, -1)]


class Pages(github.Client):
    def __init__(self):  # no gh login or cache: every page comes from ROWS
        self.repo = "o/r"

    def _get(self, path, max_age, project, stale):
        m = re.search(r"[?&]page=(\d+)", path)
        page = int(m.group(1)) if m else 1
        body = ROWS[(page - 1) * 100:page * 100]
        link = f'<https://api.github.com/{path.split("&page=")[0]}&page={page + 1}>; rel="next"' \
            if page * 100 < len(ROWS) else ""
        return {"body": project(body) if project else body, "link": link}


got = Pages().issues(**ARGS)
assert len(got) == ARGS["limit"], (len(got), ARGS)
assert all(row["number"] % 5 >= 3 for row in got), "pull requests must not count as issues"
print(f"ok scout reads {len(got)} issues through PR-heavy pages")
