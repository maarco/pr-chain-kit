"""#287: every agent the chain launches takes its model from a stage setting the board shows; none is fixed in code."""
import json
import re
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPT = (KIT / "bin" / "pr-chain").read_text()
BOARD = (KIT / "bin" / "pr-chain-board").read_text()
CONFIG_PAGE = (KIT / "chain" / "board" / "config.html").read_text()
NEW = ("redesign", "escalate", "addendum")


def roles(src, name):
    m = re.search(name + r" = (\{[^}]*\})", src)
    assert m, name
    return set(re.findall(r'"(\w+)":', m.group(1)))


def check(label, got, want):
    assert got == want, f"{label}: got {got!r}, want {want!r}"
    print(f"ok  {label}")


script_roles = roles(SCRIPT, "MODEL_ROLES")
check("the script has a stage setting for redesign, escalate and addendum", set(NEW) <= script_roles, True)
check("the board knows the same stages as the script", roles(BOARD, "BUILTIN_MODELS"), script_roles)
page = set(re.findall(r'"(\w+)"', re.search(r"const ROLES=\[([^\]]*)\]", CONFIG_PAGE).group(1)))
check("the Per Stage page shows every stage", page, script_roles)
check("no stage model is a command name fixed in the script", re.findall(r'^\w+_MODEL = "cmd:[^"]+"', SCRIPT, re.MULTILINE), [])
check("the escalation agent does not borrow the gate model", 'getattr(a, "gate_model", None)' in SCRIPT, False)
check("the addendum agent does not borrow the gate model", '"addendum", a.gate_model' in SCRIPT, False)
for f in ("chain/models.json", "examples/kollab/models.json"):
    check(f"{f} sets every stage", set(json.loads((KIT / f).read_text())) >= script_roles, True)
for f in ("chain/models.json", "examples/kollab/models.json"):
    check(f"{f} keeps the redesign model it had before", json.loads((KIT / f).read_text())["redesign"], "cmd:codex-sol-high")
check("the Per Stage page copy does not count six stages", "six stage" in CONFIG_PAGE, False)
label_col = re.search(r"\.pf dl\{[^}]*grid-template-columns:(\d+)px", CONFIG_PAGE)
check("profile stage labels fit the longest stage name (addendum)", int(label_col.group(1)) >= 64, True)
print("issue 287 stage models: ok")
