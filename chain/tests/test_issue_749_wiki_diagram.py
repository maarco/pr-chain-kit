"""Issue #749: the Wiki's hand-written diagram names every step and every model role the program has, each once."""
import hashlib
import html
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
        const roles = ['build', 'review', 'gate', 'ui', 'fix', 'redesign', 'escalate', 'addendum', 'scout'];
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
        const workflow = JSON.parse(fs.readFileSync(`${root}/chain/flow.json`, 'utf8'));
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
        const program = elements.get('prog').innerHTML;
        console.log(JSON.stringify({ flow, details, labels: config.labels, program }));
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


def test_run_chains_card_explains_claim_before_processing():
    rendered = render_wiki()
    description = re.search(
        r'<h3>Run Chains</h3><p>(.*?)</p>', rendered["details"]["run"], re.DOTALL
    )
    assert description, "rendered Run Chains description is missing"
    body = html.unescape(re.sub(r"<[^>]+>", " ", description[1]))
    assert "Each process picks and claims a PR or issue before taking it through its chain to an end state." in body


def test_every_card_and_model_role_label_is_visible_in_rendered_flow():
    rendered = render_wiki()
    buttons = list(
        re.finditer(
            r'<button\b[^>]*data-s="([^"]+)"[^>]*>(.*?)</button>',
            rendered["flow"],
            re.DOTALL,
        )
    )
    card_markup = {match[1]: match[2] for match in buttons}
    card_ids = [match[1] for match in buttons]
    assert len(card_ids) == len(set(card_ids)) and set(card_ids) == set(CARDS), (
        f"rendered Wiki cards differ from the card definitions: {card_ids}"
    )

    owners = {}
    for card, body in CARDS.items():
        assigned = re.findall(r"\brole:'(\w+)'", body)
        for group in re.findall(r"\balso:\[([^\]]*)\]", body):
            assigned.extend(re.findall(r"'(\w+)'", group))
        for role in assigned:
            owners[role] = card

    models = json.loads((ROOT / "chain" / "models.json").read_text(encoding="utf-8"))
    roles = set(models.get("role_models", models))
    assert set(owners) == roles, f"rendered role labels do not map one-to-one to roles: {owners}"
    for role in roles:
        label = html.escape(rendered["labels"][role], quote=False).replace('"', "&quot;")
        visible = [card for card, markup in card_markup.items() if label in markup]
        assert visible == [owners[role]], (
            f"configured model label for {role} is not visible on exactly its assigned card: {visible}"
        )


def test_each_card_links_to_its_program_rows_after_rendering():
    root = Path(os.environ.get("REVIEW_ROOT", ROOT))
    stock = json.loads((root / "chain" / "flow.json").read_text(encoding="utf-8"))
    workflow = json.loads(
        (root / "docs/specs/github-coordination/proposed/workflow.json").read_text(encoding="utf-8")
    )
    nodes = set(stock["nodes"]) | set(workflow.get("flow", workflow)["nodes"])
    rendered = render_wiki()
    missing = {
        card: [
            name
            for name in names(card)
            if name in nodes
            and (
                f'href="#n-{name}"' not in rendered["details"][card]
                or f'id="n-{name}"' not in rendered["program"]
            )
        ]
        for card in CARDS
    }
    missing = {card: rows for card, rows in missing.items() if rows}
    assert not missing, f"rendered Wiki cards are missing program rows or their links: {missing}"


def test_checked_in_wiki_screenshot_matches_approved_digest():
    image = ROOT / "docs" / "images" / "loop-wiki.png"
    expected_path = image.with_suffix(".png.sha256")
    assert expected_path.is_file(), "Wiki screenshot digest fixture is missing"
    expected = expected_path.read_text(encoding="utf-8").strip()
    actual = hashlib.sha256(image.read_bytes()).hexdigest()
    assert actual == expected, "checked-in Wiki screenshot is stale"


def test_every_card_is_in_one_lane():
    assert sorted(LANE_IDS) == sorted(CARDS), sorted(set(LANE_IDS) ^ set(CARDS))


def test_foreign_platform_ci_failures_show_person_hold_on_both_cards():
    flow = json.loads((ROOT / "chain" / "flow.json").read_text(encoding="utf-8"))
    assert flow["nodes"]["ci_red"]["next"]["platform_hold"] == "NEEDS-PERSON"
    rendered = render_wiki()
    for card in ("fold", "ci"):
        body = re.sub(r"<[^>]+>", " ", rendered["details"][card])
        assert all(
            phrase in body
            for phrase in (
                "unsupported platform",
                "self-hosted runner remains lost after a rerun",
                "platform_hold",
                "NEEDS-PERSON",
            )
        ), (
            f"{card} rendered card does not explain both CI hold routes"
        )


def test_shared_claim_spec_heading_names_running_workflow():
    readme = ROOT / "docs" / "specs" / "github-coordination" / "README.md"
    assert readme.is_file(), "coordination spec needs a running shared-claim workflow heading"
    content = readme.read_text(encoding="utf-8").lower()
    headings = [line for line in content.splitlines() if line.startswith("#")]
    assert any("running shared-claim workflow" in line for line in headings)
    assert "the kit runs the workflow" in content


def test_redesign_card_explains_failed_review_trigger():
    flow = json.loads((ROOT / "chain" / "flow.json").read_text(encoding="utf-8"))
    threshold = flow["limits"]["redesign_after_fails"]["value"]
    assert re.search(
        rf"\b{threshold}\s+consecutive\s+failed\s+reviews?\s+or\s+audits?\b",
        CARDS["redesign"],
        re.IGNORECASE,
    ), f"Redesign card does not explain its {threshold}-failure route: {CARDS['redesign']}"


if __name__ == "__main__":
    test_every_step_of_the_program_is_on_exactly_one_card()
    test_every_model_role_is_on_a_card()
    test_additional_model_roles_appear_in_rendered_cards()
    test_run_chains_card_explains_claim_before_processing()
    test_every_card_and_model_role_label_is_visible_in_rendered_flow()
    test_each_card_links_to_its_program_rows_after_rendering()
    test_checked_in_wiki_screenshot_matches_approved_digest()
    test_every_card_is_in_one_lane()
    test_foreign_platform_ci_failures_show_person_hold_on_both_cards()
    test_shared_claim_spec_heading_names_running_workflow()
    test_redesign_card_explains_failed_review_trigger()
    print("the Wiki diagram covers the program")
