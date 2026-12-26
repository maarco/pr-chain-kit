"""Issue #749: the Wiki's hand-written diagram names every step and every model role the program has, each once."""
import hashlib
import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WIKI = (ROOT / "chain" / "board" / "wiki.html").read_text(encoding="utf-8")
STEPS = WIKI[WIKI.index("const STEPS={"):WIKI.index("const LANES=")]
CARDS = {m[1]: m[2] for m in re.finditer(r"^ (\w+):\{(.*?)(?=^ \w+:\{|^\};)", STEPS, re.MULTILINE | re.DOTALL)}
LANE_IDS = re.findall(r"'([^']+)'", " ".join(re.findall(r"\['\w+','[^']+',\[([^\]]*)\]\]", WIKI)))


def names(card):
    listed = re.search(r"\bn:\[([^\]]*)\]", CARDS[card])
    return re.findall(r"'([^']+)'", listed[1]) if listed else []


def render_wiki():
    root = Path(os.environ.get("REVIEW_ROOT", ROOT))
    script = textwrap.dedent(
        """\
        import fs from 'node:fs';
        import vm from 'node:vm';
        const root = process.argv[1];
        const cardIds = JSON.parse(process.argv[2]);
        const html = fs.readFileSync(`${root}/chain/board/wiki.html`, 'utf8');
        const source = html.match(/<script>([\\s\\S]*?)<\\/script>/)[1];
        const elements = new Map();
        const document = {
          getElementById(id) {
            if (!elements.has(id)) {
              elements.set(id, {
                innerHTML: '', value: '', setAttribute() {}, querySelectorAll() { return []; },
              });
            }
            return elements.get(id);
          },
        };
        const roles = ['build', 'review', 'gate', 'ui', 'fix', 'redesign', 'escalate', 'addendum'];
        const config = {
          threads: 1,
          build_issues: true,
          land_mode: 'one',
          labels: Object.fromEntries(roles.map(role => [role, `MODEL-${role}`])),
          models: Object.fromEntries(roles.map(role => [role, [`MODEL-${role}`, 'source']])),
          prompts: [],
          named: {},
        };
        config.labels.build = '模型 <build>';
        const workflow = JSON.parse(fs.readFileSync(
          `${root}/docs/specs/github-coordination/proposed/workflow.json`, 'utf8',
        ));
        const fetch = async url => ({
          json: async () => url === '/api/config' ? config : url === '/api/state' ? { loop_on: false } : workflow,
        });
        vm.runInNewContext(source, { document, fetch });
        await new Promise(resolve => setTimeout(resolve, 0));
        const flow = elements.get('flow').innerHTML;
        const details = {};
        for (const id of cardIds) {
          elements.get('flow').onclick({
            target: { closest: selector => selector === '[data-s]' ? { dataset: { s: id } } : null },
          });
          details[id] = elements.get('detail').innerHTML;
        }
        console.log(JSON.stringify({ flow, details }));
        """
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, str(root), json.dumps(list(CARDS))],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def test_every_step_of_the_program_is_on_exactly_one_card():
    stock = json.loads((ROOT / "chain" / "flow.json").read_text(encoding="utf-8"))["nodes"]
    shipped = json.loads((ROOT / "docs/specs/github-coordination/proposed/workflow.json").read_text(encoding="utf-8"))
    program = set(stock) | set(shipped.get("flow", shipped)["nodes"])
    drawn = [step for card in CARDS for step in names(card)]
    assert not program - set(drawn), f"steps of the program that no Wiki card names: {sorted(program - set(drawn))}"
    assert not set(drawn) - program, f"Wiki cards name steps the program does not have: {sorted(set(drawn) - program)}"
    twice = sorted({step for step in drawn if drawn.count(step) > 1})
    assert not twice, f"steps on more than one Wiki card: {twice}"


def test_every_model_role_is_on_a_card():
    models = json.loads((ROOT / "chain" / "models.json").read_text(encoding="utf-8"))
    roles = set(models.get("role_models", models))
    shown = set(re.findall(r"\brole:'(\w+)'", STEPS)) | {r for m in re.findall(r"\balso:\[([^\]]*)\]", STEPS) for r in re.findall(r"'(\w+)'", m)}
    assert not roles - shown, f"model roles that no Wiki card names: {sorted(roles - shown)}"
    owners = {}
    for card, body in CARDS.items():
        assigned = re.findall(r"\brole:'(\w+)'", body)
        for group in re.findall(r"\balso:\[([^\]]*)\]", body):
            assigned.extend(re.findall(r"'(\w+)'", group))
        for role in assigned:
            owners.setdefault(role, []).append(card)
    incorrect = {role: owners.get(role, []) for role in roles if len(owners.get(role, [])) != 1}
    assert not incorrect, f"model roles must appear on exactly one Wiki card: {incorrect}"


def test_additional_model_roles_appear_in_rendered_cards():
    rendered = render_wiki()
    for card, body in CARDS.items():
        secondary = [
            role
            for group in re.findall(r"\balso:\[([^\]]*)\]", body)
            for role in re.findall(r"'([^']+)'", group)
        ]
        if not secondary:
            continue
        card_markup = re.search(
            rf'<button\b[^>]*data-s="{re.escape(card)}"[^>]*>(.*?)</button>',
            rendered["flow"],
            re.DOTALL,
        )
        assert card_markup, f"{card} card is missing from the rendered Wiki flow"
        role_markup = re.search(r"<i>(.*?)</i>", card_markup[1])
        assert role_markup and all(role in role_markup[1] for role in secondary), (
            f"secondary model roles are not visible on rendered {card} card: {secondary}"
        )


def test_each_card_links_to_its_program_rows():
    assert "own.map(link)" in WIKI
    assert re.search(r"const link=t=>`<a href=\"#\$\{F\.nodes\[t\]\?'n':'e'\}-\$\{esc\(t\)\}\">", WIKI)
    assert '<tr id="n-${esc(n)}">' in WIKI


def test_each_card_links_to_its_program_rows_after_rendering():
    root = Path(os.environ.get("REVIEW_ROOT", ROOT))
    workflow = json.loads(
        (root / "docs/specs/github-coordination/proposed/workflow.json").read_text(encoding="utf-8")
    )
    nodes = set(workflow.get("flow", workflow)["nodes"])
    rendered = render_wiki()
    missing = {
        card: [name for name in names(card) if name in nodes and f'href="#n-{name}"' not in rendered["details"][card]]
        for card in CARDS
    }
    missing = {card: rows for card, rows in missing.items() if rows}
    assert not missing, f"rendered Wiki cards are missing links to program rows: {missing}"


def test_checked_in_wiki_screenshot_matches_approved_digest():
    image = ROOT / "docs" / "images" / "loop-wiki.png"
    expected_path = image.with_suffix(".png.sha256")
    assert expected_path.is_file(), "Wiki screenshot digest fixture is missing"
    expected = expected_path.read_text(encoding="utf-8").strip()
    actual = hashlib.sha256(image.read_bytes()).hexdigest()
    assert actual == expected, "checked-in Wiki screenshot is stale"


def test_every_card_is_in_one_lane():
    assert sorted(LANE_IDS) == sorted(CARDS), sorted(set(LANE_IDS) ^ set(CARDS))


if __name__ == "__main__":
    test_every_step_of_the_program_is_on_exactly_one_card()
    test_every_model_role_is_on_a_card()
    test_additional_model_roles_are_visible_on_the_card()
    test_each_card_links_to_its_program_rows()
    test_checked_in_wiki_screenshot_matches_approved_digest()
    test_every_card_is_in_one_lane()
    print("the Wiki diagram covers the program")
