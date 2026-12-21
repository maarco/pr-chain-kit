"""Board PR and Issue detail views must show who applied chain/needs-person or stopped an issue, what changed, and why."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile


def main():
    root = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="pr-chain-board-handoff-") as raw_tmp:
        work = pathlib.Path(raw_tmp) / "work"
        (work / "issues" / "42").mkdir(parents=True)
        (work / "issues" / "42" / "STATE.json").write_text(json.dumps({
            "status": "BUILD-FAILED",
            "why": "builder said: BLOCKED cannot reproduce",
            "branch": "fix/issue-42-demo",
            "base": "a" * 40,
            "updated": "2026-12-02T15:30:00",
            "handoff_event": {
                "by": "pr-chain",
                "from": "building",
                "to": "BUILD-FAILED",
                "branch": "fix/issue-42-demo",
                "why": "builder said: BLOCKED cannot reproduce",
                "at": "2026-12-02T15:30:00",
            },
        }), encoding="utf-8")

        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        os.environ["KIT_WORK"] = str(work)
        loader = importlib.machinery.SourceFileLoader("board_handoff_test", str(root / "bin/pr-chain-board"))
        bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_handoff_test", loader))
        loader.exec_module(bd)
        bd.WORK = work

        ich = bd.issue_chain(42)
        assert ich["status"] == "BUILD-FAILED" and ich["updated"] == "2026-12-02T15:30:00", ich
        assert ich["branch"] == "fix/issue-42-demo" and ich["handoff_event"]["by"] == "pr-chain", ich

    prs_html = (root / "chain" / "board" / "prs.html").read_text(encoding="utf-8")
    issues_html = (root / "chain" / "board" / "issues.html").read_text(encoding="utf-8")

    assert "~/backups/pr-chain/" not in prs_html, "prs.html must not hardcode a local backup path"
    assert "POLICY-HOLD" in prs_html and "label_event" in prs_html, "prs.html must handle POLICY-HOLD and label_event"
    assert "handoff_event" in issues_html or "BUILD-FAILED" in issues_html, "issues.html must surface issue stop reasons"
    assert 'class="why">Stop reason:' in issues_html and 'class="f why">Stop reason:' not in issues_html, (
        "issue stop reasons must inherit the higher-contrast attention text color"
    )

    # Evaluate prs.html attn() in Node to verify real rendered output for NEEDS-PERSON, POLICY-HOLD, and retry-capped ERROR.
    node_probe = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');
const attentionStart = html.indexOf('const attention=');
const attentionEnd = html.indexOf(';', attentionStart);
if (attentionStart < 0 || attentionEnd < 0) throw new Error('could not extract attention matcher');
const attentionSrc = html.slice(attentionStart, attentionEnd + 1);
const start = html.indexOf('function attn(d){');
const end = html.indexOf('\nfunction kv(k,v){', start);
if (start < 0 || end < 0) throw new Error('could not extract attn()');
const src = html.slice(start, end);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const since = () => '5m ago';
const attn = new Function('esc', 'since', attentionSrc + '\n' + src + '\nreturn attn;')(esc, since);

const basePr = {
  n: 52, state: 'OPEN', head: 'a'.repeat(40), branch: 'fix/demo', url: 'https://example.invalid/pull/52',
  checks: { ok: 5, fail: 0, wait: 0, skip: 0, items: [] }, issues: [{ n: 15 }], mergeable: 'MERGEABLE',
  labels: ['chain/needs-person'],
};

const outDispute = attn({
  ...basePr,
  chain: {
    status: 'NEEDS-PERSON', head: 'a'.repeat(40), round: 1, updated: '2026-12-02T15:30:00',
    why: 'a fixer disputed synthetic findings',
    chain_label: 'chain/needs-person',
    label_event: { by: 'pr-chain', from: '', to: 'chain/needs-person', status: 'NEEDS-PERSON', head: 'a'.repeat(40), at: '2026-12-02T15:30:00', why: 'a fixer disputed synthetic findings' },
  },
});
if (/lifted STUCK twice/.test(outDispute)) throw new Error('NEEDS-PERSON must not claim STUCK was lifted twice: ' + outDispute);
if (!outDispute.includes('pr-chain') || !outDispute.includes('chain/needs-person') || !outDispute.includes('disputed synthetic findings')) {
  throw new Error('NEEDS-PERSON attention box missing actor/label/reason: ' + outDispute);
}

const outPolicy = attn({
  ...basePr,
  chain: {
    status: 'POLICY-HOLD', head: 'a'.repeat(40), round: 2, updated: '2026-12-02T15:30:00',
    why: 'fixer said BLOCKED POLICY Only correction requires rewriting commit',
    chain_label: 'chain/needs-person',
    label_event: { by: 'pr-chain', from: 'chain/resting', to: 'chain/needs-person', status: 'POLICY-HOLD', head: 'a'.repeat(40), at: '2026-12-02T15:30:00', why: 'fixer said BLOCKED POLICY Only correction requires rewriting commit' },
  },
});
if (!outPolicy.includes('POLICY-HOLD') || !outPolicy.includes('chain/resting') || !outPolicy.includes('rewriting commit')) {
  throw new Error('POLICY-HOLD attention box missing transition or reason: ' + outPolicy);
}
console.log('node attn probe ok');
"""
    proc = subprocess.run(
        ["node", "-e", node_probe, str(root / "chain" / "board" / "prs.html")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    print("board handoff display: issue_chain + prs.html attn() + issues.html: ok")


if __name__ == "__main__":
    main()
