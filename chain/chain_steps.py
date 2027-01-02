"""pr-chain steps: one function per `do` in flow.json, each a slice of the old run_chain. A step does its work through
ctx.pc (bin/pr-chain's own helpers, read live so test stubs apply) and returns one outcome word; flow.json says where
that outcome goes. A step that ends the run sets ctx.why (the reason die() records) and returns the outcome that
flow.json routes to an end state."""
import json
import re
import time
from pathlib import Path

# What a failed landing says when the base branch moved under the pull request: land_pr.py's "#N is BEHIND" and GitHub's
# own refusal. The land step and the batch step fold the base in again on it instead of ending the run.
LAND_DRIFT = re.compile(r"is (BEHIND|DIRTY)\b|not up to date with the base branch")
# The "first" or "retry" marker agent-kit/land/fold.py writes when the fold time budget ran out before a test, or its rerun, started.
FOLD_BUDGET_NOT_RUN = "not run: fold time budget used up"
# The tail agent-kit/land/fold.py adds to a rerun's "timed out after N s" marker when the fold time budget, not the test's
# own timeout, stopped that rerun.
FOLD_BUDGET_CUT = "cut short by the fold time budget"
FIXER_DID_NOT_RUN = "fixer did not run:"
FIX_PUSHED = "the last fix is pushed and not reviewed yet"


def init(ctx):
    ctx.prev, ctx.info, ctx.st0, ctx.ui, ctx.first_head, ctx.rested = {}, None, {}, False, None, 0
    ctx.dep, ctx.summary_vp = None, None
    ctx.head = ctx.vp = ctx.verdict = ctx.fixed_in = ctx.prev_key = ctx.red_bad = ctx.carry_old = None
    ctx.src, ctx.extra, ctx.class_note, ctx.last_fix = "", "", "", "the last fixer pushed nothing"
    ctx.carried = ctx.covered = ctx.need_ui = False
    ctx.ui_vp = ctx.audited = ctx.uv = ctx.uvp = ctx.uhead = ctx.ui_tag = None
    ctx.reviewer = ctx.shot_head = ctx.cur = ctx.how = ctx.gp = None


def _head(ctx):
    return ctx.pc.branch_head(ctx.pc.pr_info(ctx.pr))


def _model(ctx, args):
    return getattr(ctx.a, f"{args.get('role', 'fix')}_model")


def _rnd(ctx):
    return ctx.counts["rounds"]


def _verdict(ctx):
    """What every verdict did in the old loop: log it, stop a dry run, record round/head/verdict. True = dry run ends."""
    pc = ctx.pc
    pc.log(f"#{ctx.pr} round {_rnd(ctx)} {ctx.src}: {ctx.verdict} at {ctx.head[:8] if ctx.head else '?'}")
    if pc.DRY:
        pc.log("[dry] stopping after the review launch line; no fixer, audit or land in a dry run")
        pc.release(ctx.pr)
        return True
    if ctx.verdict == "FETCH-FAILED":  # no review ran at this head, so it is not marked reviewed; _route ends the run
        return False
    pc.set_state(ctx.pr, round=_rnd(ctx), head=ctx.head, last_verdict=ctx.verdict, reviewed_head=ctx.head)
    return False


def _fetch_failed(ctx, head, why):
    """The remote fetch of the PR head failed before its worktree was made: a retryable end, counted at that head (#62)."""
    ctx.pc.set_state(ctx.pr, head=head)
    ctx.why = why
    return "fetch_failed"


def _route(ctx):
    if ctx.verdict == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.head, f"the remote fetch of {ctx.head[:8]} failed before its review; see the ledger")
    if ctx.verdict == "BEHIND":
        ctx.pc.ledger(pr=ctx.pr, stage="drift", where=f"review {_rnd(ctx)}", head=ctx.head)
        return "behind"
    if ctx.verdict is None:
        ctx.why = "reviewer wrote no PASS/FAIL line; see " + str(ctx.pc.WORK / "prs" / str(ctx.pr))
        return "no_verdict"
    return "pass" if ctx.verdict == "PASS" else "fail"


# ---------------------------------------------------------------- start of a run
def noop(ctx, args):
    return "ok"


def stop_file(ctx, args):
    pc = ctx.pc
    if pc.STOPFILE.exists():
        ctx.why = "STOP file" if _rnd(ctx) else f"STOP file present: {pc.STOPFILE.read_text().strip()[:100]}"
        return "stop"
    return "go"


def start_run(ctx, args):
    pc, sp = ctx.pc, ctx.pc.state_path(ctx.pr)
    ctx.prev = json.loads(sp.read_text()) if sp.exists() else {}  # how the last run ended
    if not pc.DRY:
        pc.set_state(ctx.pr, status="running", started=pc.now(), why="", last_verdict="", ci_wait="", ci_settled=False, operator_stopped=False)
        pc.chain_label(ctx.pr, None)  # the parked state clears while a chain runs; die() labels it again if it parks
    ctx.info = pc.pr_info(ctx.pr)
    return "ok"


def pr_open(ctx, args):
    pc, info = ctx.pc, ctx.info
    if info["state"] != "OPEN":
        ctx.why = f"PR is {info['state']}"
        return "closed"
    if not pc.is_our_author((info.get("author") or {}).get("login")):
        ctx.why = "outside contributor PR: the chain only works on PRs opened by our own accounts"
        return "not_ours"
    ctx.ui = any(pc.UI_RE.search(f["path"]) for f in info["files"])
    ctx.dep = pc.classify_dependency_pr(info)
    if ctx.dep.is_dep and not pc.DRY:
        pc.set_state(ctx.pr, dep_bump=ctx.dep.bump, dep_reason=ctx.dep.human_reason)
    ctx.first_head = pc.branch_head(info)
    sp = pc.state_path(ctx.pr)
    ctx.st0 = json.loads(sp.read_text()) if sp.exists() else {}
    ctx.rested = ctx.st0.get("rest_total") or 0
    return "ok"


def lift_or_release(ctx, args):
    pc, pr, prev, fh = ctx.pc, ctx.pr, ctx.prev, ctx.first_head
    if not pc.DRY and (prev.get("status") == "NEEDS-PERSON" or prev.get("chain_label") == pc.NEEDS_PERSON_LABEL):
        # a NEEDS-PERSON start passed the claim gate's release; a retry cap's head moved: start over
        fresh = (dict(retries={}, rest_total=0, rests={}, redesigns=0, stuck_lifts=0, stuck_head="")
                 if prev.get("status") == "NEEDS-PERSON" else dict(retries={}))
        pc.set_state(pr, **fresh)
        ctx.st0 = dict(ctx.st0, **fresh)
        ctx.rested = ctx.st0.get("rest_total") or 0
        pc.ledger(pr=pr, stage="needs-person-released", head=fh)
    elif not pc.DRY and prev.get("status") == "STUCK" and (prev.get("stuck_head") or prev.get("head")) not in (None, "", fh):
        pc.fetch(ctx.info)  # a STUCK from before 11-16 has no stuck_head: its last head stands in
        if not pc.main_only_move(prev.get("stuck_head") or prev["head"], fh):  # a real push, not only a merge of main
            lifts = (prev.get("stuck_lifts") or 0) + 1
            if lifts > pc.LIM["stuck_lifts_max"]:
                pc.set_state(pr, head=fh)
                ctx.why = (f"a new push lifted STUCK {lifts - 1} times and it came back each time; "
                           f"remove the {pc.NEEDS_PERSON_LABEL} label to let the chain try again")
                return "needs_person"
            pc.set_state(pr, rest_total=0, rests={}, redesigns=0, stuck_lifts=lifts, stuck_head="")
            ctx.st0, ctx.rested = dict(ctx.st0, rest_total=0, rests={}, redesigns=0), 0
            pc.log(f"#{pr} new push {fh[:8]} lifts STUCK ({lifts} of {pc.LIM['stuck_lifts_max']})")
            pc.ledger(pr=pr, stage="stuck-lifted", head=fh, n=lifts)
    return "ok"


def mode(ctx, args):
    ctx.need_ui = ctx.ui and not ctx.a.vision_ok  # a UI PR gets the vision review; --vision-ok says a person already did it
    ctx.head = ctx.first_head
    if ctx.approved:  # an approval skips all review
        ctx.head, ctx.need_ui = ctx.approved["gate_head"], False
        return "approved"
    if ctx.prev.get("status") == "WAITING-CI" and ctx.prev.get("ci_wait") == "land-audit":
        return "land"
    return "land" if ctx.from_gate else "run"  # `land` skips the review loop and goes straight to the audit


def standing_approval(ctx, args):
    pc = ctx.pc
    human_gated = ctx.ui or bool(ctx.dep and ctx.dep.needs_human)
    if ctx.seed is None and not pc.DRY and human_gated and ctx.st0.get("gate_head") and ctx.st0.get("gate_at"):
        ap = pc.standing_approval(ctx.pr, ctx.info, ctx.st0, ctx.first_head)
        if ap:
            ctx.approved, ctx.head, ctx.need_ui = ap, ap["gate_head"], False
            return "approved"
    return "none"


def failed_in_a_row(pc, pr):
    """Failed reviews and audits of this pull request since its last PASS, pushed redesign, lifted STUCK or release."""
    try:
        lines = pc.LEDGER.read_text(errors="replace").splitlines()
    except OSError:
        return 0
    rows = []
    for line in lines:
        if str(pr) not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("pr") != pr:
            continue
        rows.append(row)
    fails = 0
    for i in range(len(rows) - 1, -1, -1):
        row = rows[i]
        stage = row.get("stage")
        if stage == "verdict" and row.get("verdict") == "FAIL":
            fails += 1
        elif stage == "redesign":
            pushed = row.get("pushed")
            if pushed is None:
                prior = next((candidate for candidate in reversed(rows[:i]) if candidate.get("stage") == "verdict"), {})
                old_head = prior.get("head") if prior.get("verdict") == "FAIL" else None
                head = row.get("head")
                pushed = head not in (None, "DISPUTE", "FETCH-FAILED") and old_head is not None and head != old_head
            if pushed:
                break
        elif stage == "verdict" and row.get("verdict") == "PASS" or stage in ("stuck-lifted", "needs-person-released"):
            break
    return fails


def _redesign(ctx, repeats):
    ctx.repeats = repeats
    ctx.pc.log(f"#{ctx.pr} {repeats}")
    return "redesign" if (ctx.st0.get("redesigns") or 0) < ctx.pc.REDESIGN_TRIES else "stuck"


def rest_check(ctx, args):
    pc = ctx.pc
    if (ctx.rested < pc.REST_STOP or ctx.prev.get("reviewed_head") != ctx.first_head
            or ctx.prev.get("last_verdict") != "FAIL"):
        return "below"
    meta_only = getattr(pc, "metadata_only_findings", None)
    if callable(meta_only) and meta_only(pc.finding_history(ctx.pr)):
        ctx.why = ("repeated PR-metadata-only findings cannot be solved by code redesign; "
                   "update the PR description or linked issue manually and remove chain/needs-person")
        return "metadata_hold"
    return _redesign(ctx, f"came back {ctx.rested} times")


def agent_redesign(ctx, args):
    # whack-a-mole that the class note did not end: one strong agent redesigns the whole class before the PR is called STUCK
    pc, pr = ctx.pc, ctx.pr
    tries = (ctx.st0.get("redesigns") or 0) + 1
    hv = pc.WORK / "prs" / str(pr) / f"rd{tries}-history.md"
    hv.write_text(f"FAIL\nhead {ctx.head}\nFindings:\n" + "\n".join(pc.finding_history(pr, 25)) + "\n")
    selected = getattr(ctx.a, "redesign_model", None) or pc.REDESIGN_MODEL
    pc.log(f"#{pr} redesign {tries} of {pc.REDESIGN_TRIES} ({selected})")
    model = pc.resolve_cmd(selected) if not pc.DRY else selected
    new_head, note = pc.fix(pr, f"rd{tries}", model, hv, ctx.head, None, prompt="redesign.md")
    pushed = new_head not in (None, "DISPUTE", "FETCH-FAILED", ctx.head)
    pc.ledger(pr=pr, stage="redesign", n=tries, head=new_head, pushed=pushed, note=(note or "")[:160])
    if new_head is None and (note or "").startswith(FIXER_DID_NOT_RUN):
        ctx.why = note
        return "machine_failure"
    if new_head == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.head, note)
    pc.set_state(pr, redesigns=tries)
    if new_head and new_head != "DISPUTE":
        pc.set_state(pr, rest_total=0, rests={}, head=new_head)
        ctx.rested, ctx.first_head, ctx.head = 0, new_head, new_head
        return "landed"
    ctx.rested = pc.REST_STOP
    return "failed"


def stuck_report(ctx, args):
    pc, pr, fh = ctx.pc, ctx.pr, ctx.head
    hist = pc.finding_history(pr)
    if not ctx.st0.get("stuck_issue") and hist and not pc.DRY:
        c = pc.sh("gh", "issue", "create", "-R", pc.REPO, "--label", "bug", "--title",
                  f"Design needed: #{pr} keeps failing review in the same area"[:120],
                  "--body", pc.scrub(f"#{pr} {ctx.repeats}. Each fix closed one case and the next review found another, "
                                     "so the approach itself needs a decision (for example an allowlist instead of blocking cases one "
                                     "by one).\n\nFindings so far:\n" + "\n".join(hist)))
        m = re.search(r"/issues/(\d+)", c.stdout)
        if m:
            pc.set_state(pr, stuck_issue=int(m.group(1)))
    if not pc.DRY:  # parked at this head (owner_reason); a real new push lifts it at the top of the next run
        pc.set_state(pr, stuck_head=fh, head=fh)
        iss = json.loads(pc.state_path(pr).read_text()).get("stuck_issue")
        pc.sh("gh", "pr", "comment", str(pr), "-R", pc.REPO, "--body", pc.scrub(
            f"{pc.MARK}stuck head={fh} -->\nThe chain stopped on this PR: it {ctx.repeats} with new findings in "
            "the same area" + (f", so the approach needs a decision (#{iss})" if iss else "") + ". A new push that is more than a "
            f"merge of main starts the chain again. After {pc.LIM['stuck_lifts_max']} such restarts it waits for a person."))
    ctx.why = f"{ctx.repeats} with new findings in the same area; design issue filed; a new push restarts it"
    return "done"


def ui_seed(ctx, args):
    st0 = ctx.st0
    if ctx.seed is None and st0.get("ui_seed"):
        if st0.get("head") == ctx.first_head and Path(st0["ui_seed"]).exists():
            ctx.seed = Path(st0["ui_seed"])  # a failed final screenshot round: its findings go to the fixer first
        ctx.pc.set_state(ctx.pr, ui_seed="")
    return "ok"


def round_setup(ctx, args):
    p = ctx.prev  # a run that parked for CI before its review: its round and last findings go on (replay #1244 11-17)
    if p.get("status") == "WAITING-CI" and p.get("ci_wait") == "review" and p.get("ci_wait_round"):
        ctx.counts["rounds"], ctx.prev_key = p["ci_wait_round"] - 1, p.get("ci_wait_key")
    hist = ctx.pc.finding_history(ctx.pr) if ctx.rested >= 2 else []
    if hist:  # whack-a-mole guard: every review in this run sees every earlier finding as one class
        ctx.class_note = (f"This PR has come back {ctx.rested} times; each fix closed one case and the next review found another. "
                          "Earlier findings:\n" + "\n".join(hist) + "\n"
                          "The issue text in `issues.md` decides. A finding that asks for something the issue text does not ask for, "
                          "or contradicts it, is void: name it in the verdict under `Earlier findings:` as `void: <line of issues.md>` "
                          "and do not fail for it. If a fixer receives such a finding, answer `DISPUTE` with that issue line instead "
                          "of changing code. For all other findings: Treat them as ONE class of defect. FAIL unless the design closes "
                          "the whole class; when you fix, close the class (prefer allowing only known-safe cases over blocking dangerous "
                          "ones one at a time).")
    return "ok"


# ---------------------------------------------------------------- one round: what replaces the review, then the review
def seed(ctx, args):
    ctx.fixed_in = ctx.red_bad = None
    if ctx.seed is None:
        return "none"
    ctx.verdict, ctx.vp, ctx.head = "FAIL", ctx.seed, _head(ctx)  # a person asked for changes: the fixer takes them first
    ctx.seed, ctx.src = None, ("human feedback" if re.search(r"(?m)^- P[0-9] human-feedback:0\b", ctx.vp.read_text())
                               else "review replaced by a person's comments")
    ctx.pc.log(f"#{ctx.pr} human feedback goes to the fixer first ({ctx.vp.name})")
    return "dry" if _verdict(ctx) else "seed"


def fold_main(ctx, args):
    pc, pr, rnd = ctx.pc, ctx.pr, _rnd(ctx)
    if args.get("force") or args.get("fresh"):
        folded = pc.fold_or_red(pr, force=bool(args.get("force")), fresh=bool(args.get("fresh")))
    else:
        folded = pc.fold_or_red(pr)
    if isinstance(folded, pc.FoldResource):
        ctx.why = ("merge checks stopped by host filesystem exhaustion; free space or quota and retry: "
                   + str(folded)[-250:])
        return "resource_hold"
    if isinstance(folded, pc.FoldRed):  # main merges in but tests fail: the fixer first, no reviewer
        ctx.head = _head(ctx)
        ctx.vp = pc.WORK / "prs" / str(pr) / f"r{rnd}-fold-red.md"
        base_ref = pc.base_remote_ref()
        fold_test_results = []
        for line in str(folded).splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if (isinstance(event, dict) and event.get("stage") == "fold-test-result"
                    and isinstance(event.get("test"), str)
                    and event.get("result") in ("timeout", "failed")):
                fold_test_results.append(event)
        if fold_test_results:
            findings = []
            for event in fold_test_results:
                test = event["test"]
                if event["result"] == "timeout" and event.get("first") == FOLD_BUDGET_NOT_RUN:
                    # The fold ran out of time before this test started: the fold has to fit its budget, the test is not at fault.
                    findings.append(f"- P1 fold-timeout:{test} - {test} did not run: the fold time budget ran out first; "
                                    f"the fold must fit its time budget; say BLOCKED if {pc.CFG.branch} alone needs more time")
                elif event["result"] == "timeout" and event.get("retry") == FOLD_BUDGET_NOT_RUN:
                    # The test ran and timed out or failed, but the fold time budget ran out before its rerun.
                    findings.append(f"- P1 fold-timeout:{test} - the rerun of {test} did not run: the fold time budget ran out "
                                    f"first; the fold must fit its time budget; say BLOCKED if {pc.CFG.branch} alone needs more time")
                elif event["result"] == "timeout" and FOLD_BUDGET_CUT in str(event.get("retry")):
                    findings.append(f"- P1 fold-timeout:{test} - the rerun of {test} was cut short when the fold time budget "
                                    f"ran out; the fold must fit its time budget; say BLOCKED if {pc.CFG.branch} alone needs more time")
                elif event["result"] == "timeout":
                    findings.append(f"- P1 fold-timeout:{test} - {test} did not finish in the fold after "
                                    f"{base_ref} was merged; rerun and fix it, or say BLOCKED when "
                                    f"{pc.CFG.branch} alone times out the same way")
                else:
                    findings.append(f"- P1 fold-test:{test} - {test} still failed on its isolated fold retry after "
                                    f"{base_ref} was merged; reproduce and fix it, or say BLOCKED when "
                                    f"{pc.CFG.branch} alone fails the same way")
            finding_text = "\n".join(findings) + "\n"
        else:
            finding_text = (f"- P1 fold:0 - tests fail once {base_ref} is merged into this branch - "
                            f"merge {base_ref}, reproduce, fix; say BLOCKED when "
                            f"{pc.CFG.branch} alone fails the same way\n")
        ctx.vp.write_text(f"FAIL\nhead {ctx.head}\nFindings:\n" + finding_text
                          + "\n".join("    " + ln for ln in str(folded).splitlines()[-40:]) + "\n")
        ctx.verdict, ctx.src = "FAIL", "review replaced by red tests in the fold"
        return "dry" if _verdict(ctx) else "tests_red"
    if folded is None:  # conflict: the fixer resolves it
        ctx.vp = pc.WORK / "prs" / str(pr) / f"r{rnd}-conflict.md"
        ctx.vp.parent.mkdir(parents=True, exist_ok=True)
        base_ref = pc.base_remote_ref()
        ctx.vp.write_text(f"FAIL\nhead (conflict)\nFindings:\n- P1 merge-conflict:0 - the branch conflicts with {pc.CFG.branch} - "
                          f"`git merge {base_ref}` stops with conflicts; resolve them, keep both sides' intent\n")
        ctx.verdict, ctx.head, ctx.src = "FAIL", _head(ctx), "review replaced by a merge conflict"
        return "dry" if _verdict(ctx) else "conflict"
    return "clean"


def _fold_red_ci_main(ctx):
    """Fold the latest base in before a red result reaches a fixer, then pin that check to the new head."""
    pc = ctx.pc
    for attempt in range(pc.DRIFT_TRIES):
        result = fold_main(ctx, {"force": True, "fresh": True})
        if result != "clean":
            return result
        info = pc.pr_info(ctx.pr, fresh=True)
        head, main = pc.branch_head(info), pc.fetch(info)
        if pc.contains_main(head, main):
            ctx.head, ctx.ci_main_sha = head, main
            return "clean"
        pc.log(f"#{ctx.pr} main moved during red-CI fold (try {attempt + 1} of {pc.DRIFT_TRIES})")
    ctx.why = f"main moved {pc.DRIFT_TRIES} times before the red CI check could reach a fixer"
    return "behind"


def ci_red(ctx, args):
    pc = ctx.pc
    ctx.foreign_ci = []
    red_head = _head(ctx)
    bad = pc.ci_red(ctx.pr, red_head)
    required_bad = [check for check in bad if (check.get("name") or check.get("context")) in pc.CHECKS]
    dod_hold = getattr(pc, "unfixable_dod_checks", None)
    if bad and callable(dod_hold) and (hold := dod_hold(bad, getattr(ctx, "info", {}), getattr(ctx, "dep", None))):
        ctx.head = _head(ctx)
        ctx.why = hold
        pc.ledger(pr=ctx.pr, stage="gates-hold", head=ctx.head, why=hold[:160])
        return "unfixable_gate"
    if required_bad and not pc.DRY:
        folded = _fold_red_ci_main(ctx)
        if folded in ("tests_red", "conflict"):
            return "red"
        if folded != "clean":
            return folded
        if ctx.head != red_head:
            bad = pc.ci_red(ctx.pr, ctx.head)
            required_bad = [check for check in bad if (check.get("name") or check.get("context")) in pc.CHECKS]
            if bad and callable(dod_hold) and (hold := dod_hold(bad, getattr(ctx, "info", {}), getattr(ctx, "dep", None))):
                ctx.why = hold
                pc.ledger(pr=ctx.pr, stage="gates-hold", head=ctx.head, why=hold[:160])
                return "unfixable_gate"
            if not required_bad:
                return "not_red"
    elif required_bad:
        ctx.head = red_head
    if required_bad and (foreign := pc.foreign_platform_ci_failures(required_bad)):
        lost_runner_checks = getattr(pc, "lost_runner_ci_failures", None)
        lost_runner = lost_runner_checks(required_bad) if callable(lost_runner_checks) else []
        if lost_runner:
            rerun_why = "required CI rerun: self-hosted runner lost communication with the server: " + ", ".join(lost_runner)
            pc.ci_rerun(ctx.pr, ctx.head, required_bad, why=rerun_why)
            bad = pc.ci_red(ctx.pr, ctx.head)
            required_bad = [check for check in bad if (check.get("name") or check.get("context")) in pc.CHECKS]
            if not required_bad:
                return "not_red"
            foreign = pc.foreign_platform_ci_failures(required_bad)
            if foreign and (lost_runner := lost_runner_checks(required_bad)):
                ctx.why = ("required CI is still red after the self-hosted runner lost communication with the server: "
                           + ", ".join(lost_runner))
                pc.ledger(pr=ctx.pr, stage="ci-platform-hold", head=ctx.head, jobs=foreign, why=ctx.why)
                return "platform_hold"
        if required_bad and foreign:
            if pc.foreign_ci_hold(ctx.pr, ctx.head, required_bad, foreign):
                ctx.why = "required CI failed only on a platform this chain host does not run: " + ", ".join(foreign)
                pc.ledger(pr=ctx.pr, stage="ci-platform-hold", head=ctx.head, jobs=foreign)
                return "platform_hold"
            ctx.verdict, ctx.vp, ctx.src = "FAIL", pc.ci_findings(
                ctx.pr, _rnd(ctx), ctx.head, required_bad, foreign, main=getattr(ctx, "ci_main_sha", None)
            ), "review replaced by red CI"
            ctx.red_bad, ctx.foreign_ci = required_bad, foreign
            return "dry" if _verdict(ctx) else "red"
    if required_bad and not pc.main_flake_rerun(ctx.pr, ctx.head, required_bad):  # a test main also fails is rerun once instead
        ctx.verdict, ctx.vp, ctx.src = "FAIL", pc.ci_findings(
            ctx.pr, _rnd(ctx), ctx.head, required_bad, main=getattr(ctx, "ci_main_sha", None)
        ), "review replaced by red CI"
        ctx.red_bad = required_bad
        return "dry" if _verdict(ctx) else "red"
    return "not_red"


def merge_gates(ctx, args):
    pc, pr = ctx.pc, ctx.pr
    gbad = pc.gate_findings(pr)  # the merge gate first: a PR that cannot merge gets no review yet
    if not gbad:
        return "ok"
    gate_hold = getattr(pc, "unfixable_gate_reason", None)
    if callable(gate_hold) and (hold := gate_hold(gbad, ctx.info, ctx.dep)):
        ctx.head = _head(ctx)
        ctx.why = hold
        pc.ledger(pr=pr, stage="gates-hold", round=_rnd(ctx), head=ctx.head, items=gbad)
        return "unfixable"
    ctx.head = _head(ctx)
    ctx.vp = pc.WORK / "prs" / str(pr) / f"r{_rnd(ctx)}-gates.md"
    ctx.vp.write_text(f"FAIL\nhead {ctx.head}\nFindings:\n" + "".join(
        f"- P1 gates:0 - {g} - the merge gate (scripts/pr_gates_dod.py, check dod/ready-for-review) reports it. Fix the PR: "
        "a feature needs a docs/specs file from docs/specs/TEMPLATE.md, a fix needs a Fix brief section (docs/specs/FIX_BRIEF.md), "
        "PR body problems go in new-pr-body.md. A false positive (an id that is not a finding): say so with evidence, end BLOCKED\n"
        for g in gbad))
    ctx.verdict, ctx.src = "FAIL", "review replaced by the merge gates"
    pc.ledger(pr=pr, stage="gates", round=_rnd(ctx), head=ctx.head, items=gbad)
    return "dry" if _verdict(ctx) else "fails"


def ci_pending_review(ctx, args):
    pc = ctx.pc
    if pc.DRY:
        return "settled"
    unreadable = False
    h = None
    try:
        h = _head(ctx)
        status, names = pc.ci_landing_status(ctx.pr, h)
        if status == "red":
            listed = ", ".join(f"`{name}`" for name in names)
            ctx.why = f"required CI is red at {h[:8]} before review: {listed}"
            return "red"
        if status == "missing":
            listed = ", ".join(f"`{name}`" for name in names)
            ctx.why = f"required checks did not finish successfully at {h[:8]}: {listed}; review did not start"
            return "missing"
        pending = status in ("pending", "unreadable")
        unreadable = status == "unreadable"
    except Exception:  # noqa: BLE001 - unreadable required status stays held for resume to retry
        pending, unreadable = True, True
    if not pending:
        return "settled"
    ctx.head = h = h or _head(ctx)  # Pin the checkpoint to the head reported to the CI check.
    pc.set_state(ctx.pr, ci_wait="review", ci_settled=False, ci_wait_long=False, head=h, ci_wait_at={h: (ctx.st0.get("ci_wait_at") or {}).get(h) or pc.time.time()},
                 ci_wait_round=_rnd(ctx), ci_wait_key=ctx.prev_key)  # the next run goes on from this round
    ctx.why = ("required CI status is unreadable; resume retries the read" if unreadable
               else "required checks still running; the review starts once none is pending")
    return "pending"


def carry_gate(ctx, args):
    pc = ctx.pc
    if ctx.carried or pc.DRY or ctx.extra:
        return "none"
    old = pc.carried_pass(ctx.pr, _head(ctx))  # an earlier run audited `old` as PASS and only main moved since
    if not old:
        return "none"
    if old == _head(ctx):  # this very head was audited as PASS in an earlier run: nothing to review again
        ctx.verdict, ctx.vp, ctx.head, ctx.src, ctx.carried, ctx.covered = "PASS", None, old, f"earlier audit of this head {old[:8]} stands", True, True
        _verdict(ctx)
        return "same_head"
    ctx.carry_old = old
    return "moved"


def agent_cover(ctx, args):
    pc = ctx.pc  # the merge-only addendum covers the moved head; cover_moved_head falls back to the full audit by itself
    g, gp, h, how = pc.cover_moved_head(ctx.pr, ctx.a, ctx.carry_old, f"{_rnd(ctx)}c", ctx.first_head)
    ctx.verdict, ctx.vp, ctx.head = ("BEHIND" if g == "CONFLICT" else g), gp, h
    ctx.src = f"earlier audit of {ctx.carry_old[:8]} carried by {how}"
    ctx.carried, ctx.covered = g not in ("BEHIND", "CONFLICT"), g == "PASS"
    _verdict(ctx)
    return _route(ctx)


def carry_review(ctx, args):
    pc = ctx.pc
    if ctx.carried or pc.DRY or ctx.extra:
        return "no"
    rold = pc.carried_pass(ctx.pr, _head(ctx), review=True)
    if not rold:
        return "no"
    # an earlier run's review passed `rold`, no gate ran on it, only main moved since: no second review, the gate audits it
    ctx.head = _head(ctx)
    ctx.verdict, ctx.vp, ctx.src, ctx.carried, ctx.covered = "PASS", None, f"earlier review PASS of {rold[:8]} stands", True, False
    _verdict(ctx)
    return "yes"


def _blocked_fix(ctx):
    """What a fixer could not solve when it pushed the rest as the current head (#824); "" for any other head."""
    path = ctx.pc.state_path(ctx.pr)
    saved = (json.loads(path.read_text()) if path.exists() else {}).get("fix_blocked") or {}
    if not saved or saved["head"] != _head(ctx):
        return ""
    return ("The fixer that pushed this head solved a part of the earlier findings and gave the evidence below for the rest. "
            "Weigh it with rule 5's Follow-up test; a finding that still fits FAIL stays FAIL:\n" + saved["evidence"])


def agent_review(ctx, args):
    pc, rnd = ctx.pc, _rnd(ctx)
    model = _model(ctx, args)
    ctx.verdict, ctx.vp, ctx.head = pc.review(ctx.pr, rnd, "review", model, not ctx.a.no_post,
                                              extra="\n\n".join(filter(None, (ctx.class_note, ctx.extra, _blocked_fix(ctx)))),
                                              fix_too=True)
    ctx.src = f"{model} review"
    ctx.fixed_in = pc.WORK / "prs" / str(ctx.pr) / f"r{rnd}-review"  # the reviewer fixed its own FAIL there (review-fix)
    ctx.covered = False  # a full review ran: its PASS gets the normal audit
    if _verdict(ctx):
        return "dry"
    return _route(ctx)


def after_pass(ctx, args):
    ctx.pc.file_followups(ctx.pr, ctx.vp)
    return "skip" if ctx.a.no_gate or ctx.covered else "audit"  # covered: the addendum (or its audit) already judged this head


def agent_audit(ctx, args):
    pc, pr, n = ctx.pc, ctx.pr, ctx.counts["audits"]
    g, gp, ghead = pc.audit_current(pr, ctx.a, f"{_rnd(ctx)}a{n}", ctx.first_head)
    pc.log(f"#{pr} audit {n} ({_model(ctx, args)}): {g}")
    pc.ledger(pr=pr, stage="audit", n=n, verdict=g, head=ghead, model=_model(ctx, args))
    if g == "FETCH-FAILED":
        return _fetch_failed(ctx, ghead, f"the remote fetch of {ghead[:8]} failed before the audit")
    if g == "PASS":
        ctx.head = ghead
        ctx.summary_vp = gp
        return "pass"
    if g == "FAIL":
        ctx.vp, ctx.verdict, ctx.head, ctx.fixed_in = gp, "FAIL", ghead, None  # the audit's findings go to the next fixer
        return "fail"
    if g == "CONFLICT":  # main moved and now conflicts: no audit ran; the next round's fold hands it to the fixer
        return "conflict"
    if g == "BEHIND":
        ctx.why = f"main moved {pc.DRIFT_TRIES} times before the audit could start; rerun the chain"
        return "behind"
    ctx.why = f"audit wrote no PASS/FAIL line; see {gp}"
    return "no_verdict"


# ---------------------------------------------------------------- UI PRs
def ui_needed(ctx, args):
    if not ctx.need_ui:
        return "no"
    ctx.audited, ctx.ui_tag = ctx.head, _rnd(ctx)
    return "yes"


def agent_ui_review(ctx, args):
    pc = ctx.pc  # a vision model runs ui-slop-review on screenshots and assumes the UI is wrong
    dispute = (getattr(ctx, "st0", None) or {}).get("ui_dispute")
    retry_disputed = isinstance(dispute, dict) and dispute.get("head") == ctx.head
    blocked = _blocked_fix(ctx)
    if retry_disputed:
        extra = str(dispute.get("evidence") or "")
        if blocked:
            extra = "\n\n".join(filter(None, (extra, blocked)))
        ctx.uv, ctx.uvp, ctx.uhead = pc.ui_review(
            ctx.pr, ctx.ui_tag, ctx.head, ctx.a, extra=extra)
        if ctx.uv in ("PASS", "FAIL"):
            retry_head = ctx.head if ctx.uv == "FAIL" else ""
            pc.set_state(ctx.pr, ui_dispute="", ui_dispute_retry_head=retry_head)
            ctx.st0 = dict(ctx.st0, ui_dispute="", ui_dispute_retry_head=retry_head)
            ctx.ui_dispute_retry_head = retry_head
    else:
        if dispute:
            pc.set_state(ctx.pr, ui_dispute="")
        if blocked:
            ctx.uv, ctx.uvp, ctx.uhead = pc.ui_review(ctx.pr, ctx.ui_tag, ctx.head, ctx.a, extra=blocked)
        else:
            ctx.uv, ctx.uvp, ctx.uhead = pc.ui_review(ctx.pr, ctx.ui_tag, ctx.head, ctx.a)
    pc.log(f"#{ctx.pr} UI review ({ctx.a.ui_model}): {ctx.uv} at {ctx.uhead[:8] if ctx.uhead else '?'}")
    pc.ledger(pr=ctx.pr, stage="ui-review", n=ctx.ui_tag, verdict=ctx.uv, head=ctx.uhead, model=ctx.a.ui_model)
    if ctx.uv in ("PASS", "FAIL"):
        return ctx.uv.lower()
    if ctx.uv == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.head, f"the remote fetch of {ctx.head[:8]} failed before the UI review")
    ctx.why = f"UI review gave {ctx.uv}; see {ctx.uvp}"
    return "stack_down" if ctx.uv == "STACK-DOWN" else "no_verdict"


def agent_ui_fix(ctx, args):
    pc, pr, n = ctx.pc, ctx.pr, ctx.counts["ui_fails"]
    tag = f"{_rnd(ctx)}u{n}"  # no same-files stop here: UI laps often name one file; max_ui caps them
    new_head, note = pc.fix(pr, tag, _model(ctx, args), ctx.uvp, ctx.uhead or ctx.head, None)
    pc.log(f"#{pr} UI fix {n}: {new_head or 'none'} ({note})")
    pc.ledger(pr=pr, stage="ui-fix", n=n, head=new_head, note=note[:160])
    if new_head is None and (note or "").startswith(FIXER_DID_NOT_RUN):
        ctx.why = note
        return "machine_failure"
    if new_head == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.uhead or ctx.head, note)
    if new_head == "DISPUTE":
        dispute_head = ctx.uhead or ctx.head
        dispute = {"head": dispute_head, "evidence": str(note or "")}
        retry_used = (getattr(ctx, "ui_dispute_retry_head", None) == dispute_head
                      or (getattr(ctx, "st0", None) or {}).get("ui_dispute_retry_head") == dispute_head)
        pc.set_state(pr, ui_dispute=dispute)
        ctx.st0 = dict(getattr(ctx, "st0", None) or {}, ui_dispute=dispute)
        ctx.why = ("UI fixer disputed the UI findings a second time; see " if retry_used
                   else "UI fixer disputed the UI findings; see ") + str(ctx.uvp)
        return "nothing" if retry_used else "disputed"
    if new_head is None:
        ctx.why = "UI fixer produced nothing usable: " + note
        return "nothing"
    ctx.head, ctx.ui_tag = new_head, tag
    pc.set_state(pr, head=new_head, last_verdict="UI-FIXED")
    return "fixed"


def ui_pass(ctx, args):
    ctx.pc.file_followups(ctx.pr, ctx.uvp)
    ctx.head, ctx.ui_vp = ctx.uhead or ctx.head, ctx.uvp
    if ctx.head == ctx.audited or ctx.a.no_gate:
        ctx.need_ui = False
        return "done"
    return "moved"  # the UI fixes moved the head past the audited one: one audit of the final head


def agent_audit_after_ui(ctx, args):
    pc, pr = ctx.pc, ctx.pr
    tag = f"{ctx.counts['audits']}u{ctx.counts['ui_fails']}"
    g, gp, ghead = pc.audit_current(pr, ctx.a, f"{_rnd(ctx)}a{tag}", ctx.first_head)
    pc.log(f"#{pr} audit after the UI fixes ({_model(ctx, args)}): {g}")
    pc.ledger(pr=pr, stage="audit", n=tag, verdict=g, head=ghead, model=_model(ctx, args), after="ui-fix")
    if g == "FETCH-FAILED":
        return _fetch_failed(ctx, ghead, f"the remote fetch of {ghead[:8]} failed before the audit after the UI fixes")
    if g == "PASS":
        ctx.need_ui = ghead != ctx.head  # main was folded in under the audit: the landing step reshoots that head
        ctx.head = ghead
        return "pass"
    if g != "FAIL":
        ctx.why = f"audit after the UI fixes gave {g}; see {gp}"
        return "behind" if g in ("BEHIND", "CONFLICT") else "no_verdict"
    ctx.vp, ctx.verdict, ctx.head, ctx.fixed_in = gp, "FAIL", ghead, None  # a UI fix broke code: findings go to the fixer, then a full lap
    return "fail"


# ---------------------------------------------------------------- the fixer
def same_findings(ctx, args):
    pc = ctx.pc
    if not ctx.src.startswith(("human feedback", "review replaced")):  # a review or an audit failed (#1034)
        fails = failed_in_a_row(pc, ctx.pr)
        if fails >= pc.LIM["redesign_after_fails"] and not pc.metadata_only_findings(ctx.vp.read_text()):
            return _redesign(ctx, f"failed review {fails} times in a row")
    key = pc.finding_key(ctx.vp.read_text())
    if key == ctx.prev_key:
        pushed, _ = ctx.pc.push_ready_review_fix(ctx.pr, _rnd(ctx), ctx.a.fix_model, ctx.vp, ctx.head, ctx.fixed_in)
        ctx.why = ("the same findings came back two rounds in a row; pushed ready review-fix " + pushed[:8]
                   if pushed else "the same findings came back two rounds in a row")
        return "same"
    ctx.prev_key = key
    return "new"


def agent_fix(ctx, args):
    pc, pr, rnd, model = ctx.pc, ctx.pr, _rnd(ctx), _model(ctx, args)
    history_note = getattr(ctx, "class_note", "")
    history_guidance = {"history_note": history_note} if history_note else {}
    if ctx.fixed_in:
        new_head, note = pc.fix(pr, rnd, model, ctx.vp, ctx.head, None, done_in=ctx.fixed_in, **history_guidance)
        if new_head is None and not (note or "").startswith(("fixer said BLOCKED", FIXER_DID_NOT_RUN)):
            pc.log(f"#{pr} round {rnd} review-fix gave nothing usable ({note}); the plain fixer takes it")
            new_head, note = pc.fix(pr, rnd, model, ctx.vp, ctx.head, None, **history_guidance)
    else:
        new_head, note = pc.fix(pr, rnd, model, ctx.vp, ctx.head, None, **history_guidance)
    pc.log(f"#{pr} round {rnd} fix: {new_head or 'none'} ({note})")
    ctx.last_fix = "the last fixer pushed nothing" if new_head in (None, "DISPUTE", "FETCH-FAILED", ctx.head) else FIX_PUSHED
    if new_head == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.head, note)
    if new_head is None and (note or "").startswith(FIXER_DID_NOT_RUN):
        ctx.why = note
        return "machine_failure"
    if new_head == "DISPUTE":
        if ctx.src == "human feedback":
            pc.dismiss_human_feedback(pr, ctx.vp)
            ctx.why = "fixer disputed the feedback; screenshots still await review"
            return "human_dispute"
        if ctx.src.startswith("review replaced"):
            if ctx.src == "review replaced by red CI" and pc.main_flake_rerun(pr, ctx.head, ctx.red_bad):
                ctx.prev_key = None
                ctx.counts["rounds"] -= 1
                return "flaky_rerun"
            decision, reason = pc.judge_dispute(pr, ctx.vp, note)
            if decision != "CONTINUE":
                ctx.why = f"a fixer disputed synthetic findings; escalation agent: {reason}; see {ctx.vp}"
                return "synthetic_dispute"
            pc.log(f"#{pr} round {rnd} the escalation agent upheld the fixer's dispute ({reason}); the next round checks again")
        ctx.extra = "A previous fixer disputed the earlier findings with this evidence; judge it on the merits:\n" + note
        return "disputed"
    ctx.extra = ""
    if new_head is None and ctx.src == "review replaced by red CI" and "BLOCKED" in (note or "") and pc.ci_rerun(pr, ctx.head, ctx.red_bad):
        ctx.prev_key = None  # a flaky red test: one rerun of the failed jobs per head, not a round
        return "flaky_rerun"
    if new_head is None and (note or "").startswith("fixer said BLOCKED POLICY"):
        ctx.why = note  # the only fix breaks a project rule, or the PR declares its own hold
        return "blocked_policy"
    meta_only = getattr(pc, "metadata_only_findings", None)
    if (new_head is None and (note or "").startswith("fixer said BLOCKED")
            and ctx.vp and ctx.vp.exists() and callable(meta_only) and meta_only(ctx.vp.read_text())):
        ctx.why = f"PR-metadata-only findings cannot be fixed by a credential-less fixer: {note}"
        return "blocked_metadata"
    if new_head is None and (note or "").startswith("fixer said BLOCKED") and not ctx.src.startswith("review replaced"):
        # The fixer says a model's finding cannot be fixed here (#1012). The next reviewer weighs that evidence under the Follow-up rule in review.md.
        rep = (ctx.fixed_in or pc.WORK / "prs" / str(pr) / f"r{rnd}-fix") / "fix-report.md"
        ctx.extra = ("A previous fixer could not fix the earlier findings at this same head and gave the evidence below. "
                     "Weigh it with the brief's Follow-up rule; a finding that still fits FAIL stays FAIL:\n"
                     + (rep.read_text()[-3000:] if rep.exists() else note))
        return "evidence"
    if new_head is None:
        ctx.why = f"fixer produced nothing usable: {note}"
        return "nothing"
    if ctx.src == "review replaced by red CI" and getattr(ctx, "foreign_ci", None) and new_head != ctx.head:
        pc.set_state(pr, foreign_ci_fix={"head": new_head, "jobs": ctx.foreign_ci})
    ctx.head = new_head  # the round cap can end the run right here, and the claim is parked at this head (#763)
    return "fixed"


# ---------------------------------------------------------------- landing: fold, cover a moved head, UI final, CI, merge
def _land_ci_result(ctx, state, names, head):
    pc = ctx.pc
    ctx.head = head
    listed = ", ".join(f"`{name}`" for name in names) or "required checks"
    if state == "green":
        return None
    if state in ("pending", "unreadable"):
        old = (getattr(ctx, "st0", {}) or {}).get("ci_wait_at") or {}
        pc.set_state(ctx.pr, ci_wait="land-audit", ci_settled=False, ci_wait_long=False, head=head,
                     ci_wait_at={head: old.get(head) or time.time()})
        ctx.why = (f"required checks are unreadable at {head[:8]}; landing audit waits until their status can be read"
                   if state == "unreadable" else
                   f"required checks still running at {head[:8]} ({listed}); landing audit waits for CI")
        return "pending"
    if state == "red":
        ctx.why = f"required CI is red at {head[:8]} before the landing audit: {listed}"
        return "red"
    ctx.why = f"required checks did not finish successfully at {head[:8]}: {listed}; the landing audit did not start"
    return "missing"


def _land_ci(ctx, head):
    if ctx.pc.DRY:
        return None
    state, names = ctx.pc.ci_landing_status(ctx.pr, head)
    return _land_ci_result(ctx, state, names, head)


def agent_land_audit(ctx, args):
    pc, pr = ctx.pc, ctx.pr
    previous = getattr(ctx, "prev", {}) or {}
    wait_resume = previous.get("status") == "WAITING-CI" and previous.get("ci_wait") == "land-audit"
    if not ((ctx.from_gate or wait_resume) and not ctx.a.no_gate and not ctx.approved):
        return "skip"
    if pc.fold(pr, pc.pr_info(pr)) is None:
        status, ctx.why = pc.landing_conflict(pr, ctx.a, "land-audit", None)
        if status:
            return "fetch_failed" if status == "FETCH-FAILED" else "fold_conflict"
    head = pc.branch_head(pc.pr_info(pr))
    if (outcome := _land_ci(ctx, head)) is not None:
        return outcome
    g, gp, ctx.head = pc.audit_current(pr, ctx.a, "land", ctx.first_head)
    if g.startswith("CI-"):
        return _land_ci_result(ctx, g[3:].lower(), gp or [], ctx.head)
    pc.ledger(pr=pr, stage="audit", n="land", verdict=g, head=ctx.head, model=_model(ctx, args))
    if g == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.head, f"the remote fetch of {ctx.head[:8]} failed before the landing audit")
    if g == "PASS":
        return "pass"
    ctx.why = f"audit verdict {g}; see {gp}"
    return "fail" if g == "FAIL" else "behind" if g in ("BEHIND", "CONFLICT") else "no_verdict"


def land_try(ctx, args):
    pc, pr = ctx.pc, ctx.pr
    if ctx.reviewer is None:
        ctx.reviewer = f"{ctx.a.review_model} review, {ctx.a.gate_model} audit" + (f", {ctx.a.ui_model} UI review" if ctx.ui_vp else "")
    if pc.STOPFILE.exists():
        ctx.why = "STOP file"
        return "stop"
    if pc.DRY:
        return "same"
    if pc.fold(pr, pc.pr_info(pr)) is None:
        status, ctx.why = pc.landing_conflict(pr, ctx.a, f"land{ctx.counts['land_laps']}", ctx.approved)
        if status:
            return "fetch_failed" if status == "FETCH-FAILED" else "conflict"
    ctx.cur = pc.branch_head(pc.pr_info(pr))
    return "moved" if ctx.cur != ctx.head else "same"  # moved: main folded in, or a push; the audit does not cover it


def agent_land_cover(ctx, args):
    pc, pr, tries = ctx.pc, ctx.pr, ctx.counts["land_laps"]
    if (outcome := _land_ci(ctx, ctx.cur)) is not None:
        return outcome
    g, gp, covered, how = pc.cover_moved_head(pr, ctx.a, ctx.head, f"land{tries}", ctx.first_head)
    if g == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.cur, f"the remote fetch of {ctx.cur[:8]} failed before the addendum")
    ctx.cur = covered or ctx.cur  # the audit folds main in when it moved again, so it can judge a newer head than land_try saw (#652)
    if g.startswith("CI-"):
        return _land_ci_result(ctx, g[3:].lower(), gp or [], ctx.cur)
    ctx.how, ctx.gp = how, gp
    if g in ("BEHIND", "CONFLICT") and tries < pc.DRIFT_TRIES:
        return "retry"  # main moved again before the reviewer could start: fold again; head stays the audited one
    if g == "PASS":
        ctx.shot_head, ctx.head = ctx.head, covered
        return "pass"
    if g == "FAIL" and ctx.approved:
        return "fail_approved"  # the approved path has no review loop: a landing fixer takes the findings (#1214)
    if not pc.DRY:  # rest and retry counters key on the head the PR has now (#1055)
        pc.set_state(pr, head=ctx.cur)
    ctx.why = f"{how} of the moved head: {g}; see {gp}"
    return "fail" if g == "FAIL" else "behind" if g in ("BEHIND", "CONFLICT") else "no_verdict"


def agent_land_fix(ctx, args):
    pc, pr, cur, tries = ctx.pc, ctx.pr, ctx.cur, ctx.counts["land_laps"]
    st = json.loads(pc.state_path(pr).read_text())
    nfix = (st.get("land_fixes") or {}).get(cur, 0)
    if nfix >= pc.LAND_FIX_CAP:  # a whack-a-mole audit at one head rests instead of burning fixers
        pc.set_state(pr, head=cur)
        ctx.why = f"{ctx.how} of the moved head failed after {nfix} landing fixes at {cur[:8]}; see {ctx.gp}"
        return "cap"
    new_head, note = pc.fix(pr, f"land{tries}", _model(ctx, args), ctx.gp, cur, None)
    pc.log(f"#{pr} landing fix {nfix + 1} of {pc.LAND_FIX_CAP}: {new_head or 'none'} ({note})")
    pc.ledger(pr=pr, stage="land-fix", n=nfix + 1, head=new_head, note=(note or "")[:160])
    if new_head is None and (note or "").startswith(FIXER_DID_NOT_RUN):
        ctx.why = note
        return "machine_failure"
    if new_head == "FETCH-FAILED":
        return _fetch_failed(ctx, cur, note)
    pc.set_state(pr, land_fixes={cur: nfix + 1}, head=cur)
    if new_head is None or new_head == "DISPUTE":
        ctx.why = (f"{ctx.how} of the moved head: FAIL; the landing fixer "
                   + (f"disputed the findings; see {ctx.gp}" if new_head else f"produced nothing usable: {note}"))
        return "nothing"
    if new_head != cur and not pc.main_only_move(cur, new_head):  # code pushed: the approval stands for no head but its own
        if not pc.DRY:  # the push is a fresh attempt on a PR that had converged: earlier rests must not start the redesign
            pc.set_state(pr, rest_total=0, rests={})
        ctx.why = (f"the landing fixer pushed code ({cur[:8]} -> {new_head[:8]}): the approval does not stand for the new head; "
                   "the next run reviews it from the top")
        ctx.head = new_head  # the run ends here: the claim is parked at this head (#763)
        return "pushed_code"
    if new_head != cur:  # #1101: the head was behind main when the fixer started, so its push was only a merge of main
        pc.log(f"#{pr} the landing fixer's push only merged main ({cur[:8]} -> {new_head[:8]}): the approval stands")
    pc.retire_head_verdicts(pr, cur)  # a text-only fix: the FAIL just fixed must not be replayed at this head
    return "again"


def ui_carry(ctx, args):
    pc = ctx.pc
    if ctx.how == "addendum" and "addendum" not in ctx.reviewer:
        ctx.reviewer += f", {ctx.a.addendum_model} merge-only addendum"
    if ctx.ui and ctx.ui_vp and not ctx.approved and not ctx.a.vision_ok:
        # The screenshots belong to an older head. They still hold when the head moved only by merging main and main brought in
        # no UI file (#1057). Anything else, or a diff git cannot compute: shoot the new head.
        dm = pc.sh("git", "-C", str(pc.CHECKOUT), "diff", "--name-only", ctx.shot_head, ctx.head)
        ctx.need_ui = ctx.how != "addendum" or dm.returncode != 0 or any(pc.UI_RE.search(f) for f in dm.stdout.split())
        if not ctx.need_ui:
            pc.log(f"#{ctx.pr} UI verdict of {ctx.shot_head[:8]} carries to {ctx.head[:8]}: main brought in no UI file")
            pc.ledger(pr=ctx.pr, stage="ui-carried", old=ctx.shot_head, head=ctx.head)
    return "ok"


def ui_final_needed(ctx, args):
    return "yes" if ctx.need_ui else "no"


def agent_ui_final(ctx, args):
    pc, pr = ctx.pc, ctx.pr
    uv, uvp, uhead = pc.ui_review(pr, "final", ctx.head, ctx.a)
    pc.ledger(pr=pr, stage="ui-review", n="final", verdict=uv, head=uhead, model=ctx.a.ui_model)
    if uv == "FETCH-FAILED":
        return _fetch_failed(ctx, ctx.head, f"the remote fetch of {ctx.head[:8]} failed before the final UI review")
    if uv != "PASS":
        if uv == "FAIL":  # the next run's fixer takes these UI findings before any review (#1012)
            pc.set_state(pr, ui_seed=str(uvp), head=uhead or ctx.head)
        ctx.why = f"UI review {uv}; see {uvp}"
        return "fail" if uv == "FAIL" else "no_verdict"
    pc.file_followups(pr, uvp)
    ctx.head, ctx.ui_vp, ctx.need_ui = uhead or ctx.head, uvp, False
    return "pass"


def _drop_old_gate(ctx):
    """Forget a saved question to a person when this head has nothing left to ask: it would take the PR out of the batch (#1033).
    Only on a fresh file list of exactly this head; anything unsure keeps the question."""
    pc = ctx.pc
    path = pc.state_path(ctx.pr)
    if ctx.approved or not path.exists() or not json.loads(path.read_text()).get("gate_at"):
        return
    try:
        info = pc.pr_info(ctx.pr, fresh=True)
        asks = (info["headRefOid"] != ctx.head or not info["files"] or any(pc.UI_RE.search(f["path"]) for f in info["files"])
                or pc.classify_dependency_pr(info).needs_human)
    except Exception as exc:  # noqa: BLE001 -- an unreadable file list is no proof that nobody has to look
        pc.log(f"#{ctx.pr} keeps its saved question to a person, its files could not be read: {str(exc)[:140]}")
        return
    if not asks:  # empty, not removed: the shared checkpoint must carry it over an older save
        pc.set_state(ctx.pr, gate_at="", gate_kind="", gate_comment="")


def mark_ready(ctx, args):
    pc, a = ctx.pc, ctx.a
    needs_human = bool(ctx.dep and ctx.dep.needs_human)
    waived = a.no_human and not (needs_human and getattr(getattr(ctx, "shared", None), "enabled", False))  # never for a dependency there
    if ((ctx.ui and not a.vision_ok) or needs_human) and not ctx.approved and not waived:
        pc.set_state(ctx.pr, head=ctx.head, why="")  # not READY yet: a run that stops before it has asked must ask again (#920)
        return "human_gate"
    _drop_old_gate(ctx)
    pc.set_state(ctx.pr, status="READY", head=ctx.head, why="")
    if not a.land:
        ctx.why = f"review PASS + audit PASS at {ctx.head[:8]}; rerun with --land to approve and merge"
        return "no_land"
    return "land"


def human_gate(ctx, args):
    if ctx.dep and ctx.dep.needs_human:
        ctx.ended = ctx.pc.dependency_human_gate(ctx.pr, ctx.head, ctx.dep, ctx.summary_vp or ctx.vp, ctx.a)
    elif ctx.ui and not ctx.a.vision_ok:
        ctx.ended = ctx.pc.human_gate(ctx.pr, ctx.head, ctx.ui_vp, ctx.a)  # screenshots on the PR; it parks the PR itself
    else:
        ctx.ended = ctx.pc.dependency_human_gate(ctx.pr, ctx.head, ctx.dep, ctx.summary_vp or ctx.vp, ctx.a)
    return "ended"


def ci_pending_land(ctx, args):
    pc = ctx.pc
    if not pc.DRY:
        status, missing = pc.ci_landing_status(ctx.pr, ctx.head)
        if status == "missing":
            return _land_ci_result(ctx, status, missing, ctx.head)
        if status in ("pending", "unreadable"):
            pc.set_state(ctx.pr, gate_head=ctx.head, reviewer=ctx.reviewer)
            ctx.why = (f"required CI status is unreadable at {ctx.head[:8]}; the slot is free, resume retries the status read"
                       if status == "unreadable" else
                       f"required checks still running at {ctx.head[:8]}; the slot is free, resume lands it after CI")
            return "pending"
    return "settled"


def wait_ci(ctx, args):
    pc, pr, tries = ctx.pc, ctx.pr, ctx.counts["land_laps"]
    ci = pc.wait_ci(pr, ctx.head)
    pc.log(f"#{pr} CI: {ci}")
    if ci.startswith("RED") and (bad := pc.ci_red(pr, ctx.head)) and pc.main_flake_rerun(pr, ctx.head, bad):
        ci = pc.wait_ci(pr, ctx.head)  # a test main also fails, rerun once and green now
        pc.log(f"#{pr} CI after the rerun: {ci}")
    if ci == "HEAD-MOVED" and tries < pc.DRIFT_TRIES:
        pc.ledger(pr=pr, stage="drift", where="ci", head=ctx.head)
        return "head_moved_retry"
    if ci != "GREEN":
        ctx.why = f"required checks: {ci}"
        return {"TIMEOUT": "timeout", "HEAD-MOVED": "head_moved"}.get(ci.split()[0], "red")
    return "green"


def land(ctx, args):
    pc, pr, tries = ctx.pc, ctx.pr, ctx.counts["land_laps"]
    batch = pc.CFG.land_mode == "batch"
    r = pc.land(pr, ctx.head, ctx.reviewer, approve_only=True) if batch else pc.land(pr, ctx.head, ctx.reviewer)
    if r == "APPROVED":
        pc.set_state(pr, gate_head=ctx.head, reviewer=ctx.reviewer)
        ctx.why = f"approved at {ctx.head[:8]}; waits for a merge-flow batch"
        return "batch_ready"
    if r.startswith("LAND-FAILED") and LAND_DRIFT.search(r) and tries < pc.DRIFT_TRIES:
        pc.log(f"#{pr} main moved while CI ran (try {tries} of {pc.DRIFT_TRIES}): folding main in again")
        pc.ledger(pr=pr, stage="drift", where="land", head=ctx.head)
        return "retry"
    if r.startswith("LAND-FAILED") and "not green" in r and "FAILURE" in r:  # a red check: the fixer's job, not a person's
        ctx.why = r[:200]
        return "check_red"
    ctx.why = r
    return "merged" if r == "MERGED" else "refused"


STEPS = {name: fn for name, fn in globals().items() if callable(fn) and not name.startswith("_") and name not in ("init", "json", "re", "Path")}
STEPS["pass"] = noop
