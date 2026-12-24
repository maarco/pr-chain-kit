#!/usr/bin/env python3
"""Validate the coordination design statically; this does not prove runtime safety."""
import argparse
import json
import sys
from copy import deepcopy
from pathlib import Path

SPEC = Path(__file__).resolve().parent
ROOT = SPEC.parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_engine
import shared_config

REQUIRED_FILES = {
    "settings", "workflow", "models", "prompts", "github", "approval", "environments", "security"
}
REQUIRED_ROLES = {
    "addendum", "build", "escalate", "fix", "gate", "redesign", "review", "scout", "ui"
}

# These exact node/handler pairs are allowed to be design-only while the shared
# coordination runtime is being implemented. A similarly named typo is an
# ordinary unknown handler and remains a structural error.
PENDING_HANDLERS = {
    "shared_select": "shared_select",
    "shared_pick_issue": "shared_pick_issue",
    "shared_claim": "shared_claim",
    "shared_issue_verify": "shared_issue_verify",
    "shared_pr_verify": "shared_pr_verify",
    "shared_restore": "shared_restore",
    "shared_reconcile": "shared_reconcile",
    "shared_build": "shared_build",
    "shared_handoff": "shared_handoff",
    "shared_handoff_verify": "shared_pr_verify",
    "shared_handoff_restore": "shared_restore",
    "shared_pr_restore": "shared_restore",
    "shared_pr_reconcile": "shared_reconcile",
    "shared_release_issue": "shared_release_issue",
    "shared_recover": "shared_recover",
    "shared_scout": "shared_scout",
    "shared_screenshot_approval": "shared_screenshot_approval",
    "shared_candidate_reconcile": "shared_candidate_reconcile",
    "shared_resume_dispatch": "shared_resume_dispatch",
}

REQUIRED_SHARED_NODES = {
    "shared_intake_stop", *PENDING_HANDLERS
}


def _reachable(graph, start, blocked=()):
    """Return graph nodes reachable from start, optionally removing guard nodes."""
    nodes = graph.get("nodes", {})
    blocked = set(blocked)
    if start in blocked or start not in nodes:
        return set()
    reached = set()
    pending = [start]
    while pending:
        name = pending.pop()
        if name in reached or name in blocked or name not in nodes:
            continue
        reached.add(name)
        node = nodes[name]
        targets = list(node.get("next", {}).values())
        if node.get("on_limit"):
            targets.append(node["on_limit"])
        pending.extend(targets)
    return reached


def _edge(node, outcome, target):
    return isinstance(node, dict) and node.get("next", {}).get(outcome) == target


def _require_edge(errors, nodes, node_name, outcome, target, description=None):
    node = nodes.get(node_name, {}) if isinstance(nodes, dict) else {}
    if not _edge(node, outcome, target):
        label = description or f"{node_name}.{outcome} must route to {target}"
        errors.append(label)


def _require_setting(errors, node_name, settings, key, expected, label=None):
    actual = settings.get(key) if isinstance(settings, dict) else None
    if actual != expected:
        errors.append(label or f"{node_name}.settings.{key} must be {expected!r}")


def _require_policy_value(errors, policy_name, policy, key, expected):
    actual = policy.get(key) if isinstance(policy, dict) else None
    if actual != expected:
        errors.append(f"{policy_name}.{key} must be {expected!r}")


def _legacy_projection(node):
    """Compare existing engine behavior while allowing additive config settings."""
    return {key: value for key, value in node.items() if key != "settings"}


def _preserved_graph_errors(graph, original):
    if not isinstance(graph, dict):
        return []
    errors = []
    nodes = graph.get("nodes", {})
    if not isinstance(nodes, dict):
        nodes = {}
    original_nodes = original.get("nodes", {})
    intentional_removal = {"claim"}
    intentional_edges = {
        # The shared claim is acquired and verified before entering the old PR flow.
        ("stop_check", "go"): "start_run",
        # This route is intercepted before the terminal human gate so a configured
        # screenshot model can make only the opt-in, head-bound UI decision.
        ("mark_ready", "human_gate"): "shared_screenshot_approval",
        # A worker that cannot start an agent retries without spending an attempt.
        ("fix", "machine_failure"): "RECOVERY-RETRY",
        ("ui_fix", "machine_failure"): "RECOVERY-RETRY",
        ("land_fix", "machine_failure"): "RECOVERY-RETRY",
        ("redesign", "machine_failure"): "RECOVERY-RETRY",
    }
    intentional_end_state_updates = {
        # The shared issue builder now reaches this terminal from its failed edge.
        "BUILD-FAILED": {
            "unused": False,
            "means": "the issue builder or a build check failed",
            "then": "after correcting the failure, explicitly retry the open issue with pr-chain issue N",
        },
        # The shared claim gate also declines issue work, not just PR work.
        "CLAIMED": {"means": "another worker owns the selected issue or PR"},
    }

    if "claim" in nodes:
        errors.append("legacy graph: local claim node must be removed after shared ownership is verified")
    for name, old_node in original_nodes.items():
        if name in intentional_removal:
            continue
        current = nodes.get(name)
        if not isinstance(current, dict):
            errors.append(f"legacy graph: preserved node missing: {name}")
            continue
        expected = deepcopy(old_node)
        for (edited_node, outcome), target in intentional_edges.items():
            if edited_node == name:
                expected.setdefault("next", {})[outcome] = target
        if _legacy_projection(current) != _legacy_projection(expected):
            errors.append(f"legacy graph: existing node behavior or transitions differ from the preserved flow: {name}")
        # Existing settings, if any, remain stable; additive proposed settings are allowed.
        old_settings = old_node.get("settings", {})
        current_settings = current.get("settings", {})
        if not isinstance(current_settings, dict) or any(current_settings.get(k) != v for k, v in old_settings.items()):
            errors.append(f"legacy graph: existing settings changed on preserved node: {name}")

    for name, old_end in original.get("end_states", {}).items():
        expected_end = deepcopy(old_end)
        expected_end.update(intentional_end_state_updates.get(name, {}))
        if graph.get("end_states", {}).get(name) != expected_end:
            errors.append(f"legacy graph: existing end state changed or missing: {name}")

    # A removed local claim must not survive under another node name either.
    for name, node in nodes.items():
        if isinstance(node, dict) and node.get("do") == "claim":
            errors.append(f"legacy graph: local claim handler remains at {name}")
    return errors


def _graph_contract_errors(graph, original):
    errors = []
    pending = []
    if not isinstance(graph, dict):
        return ["workflow must be a JSON object"], pending
    nodes = graph.get("nodes")
    ends = graph.get("end_states")
    if not isinstance(nodes, dict) or not isinstance(ends, dict):
        return ["workflow must contain object-valued nodes and end_states"], pending
    if not isinstance(graph.get("start"), str):
        errors.append("workflow.start must be a node name")
    for name, node in nodes.items():
        if not isinstance(node, dict):
            errors.append(f"workflow.nodes.{name} must be an object")
            continue
        if not isinstance(node.get("do"), str):
            errors.append(f"workflow.nodes.{name}.do must be a string")
        if not isinstance(node.get("next"), dict):
            errors.append(f"workflow.nodes.{name}.next must be an object")
        elif any(not isinstance(outcome, str) or not isinstance(target, str)
                 for outcome, target in node["next"].items()):
            errors.append(f"workflow.nodes.{name}.next must map string outcomes to string targets")
        if "on_limit" in node and not isinstance(node["on_limit"], str):
            errors.append(f"workflow.nodes.{name}.on_limit must be a string")
    if any(not isinstance(value, dict) for value in ends.values()):
        errors.append("workflow.end_states values must be objects")
    if errors:
        return errors, pending

    # Keep using the engine's checks for handler registrations, edge targets,
    # start validity, dead ends, and unbounded loops. Suppress only the exact,
    # explicitly inventoried pending handler pairs.
    engine_errors = chain_engine.check(graph)
    for issue in engine_errors:
        allowed_pending = False
        for node_name, handler in PENDING_HANDLERS.items():
            unknown = f"{node_name}: unknown step {handler!r}"
            node = nodes.get(node_name, {})
            if issue == unknown and node.get("do") == handler and handler not in chain_engine.chain_steps.STEPS:
                pending.append((handler, node_name))
                allowed_pending = True
                break
        if not allowed_pending:
            errors.append("chain_engine.check: " + issue)
    try:
        errors.extend("chain_engine.dead_ends: " + item for item in chain_engine.dead_ends(graph))
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        errors.append(f"chain_engine.dead_ends could not validate the workflow: {exc}")

    absent = REQUIRED_SHARED_NODES - set(nodes)
    if absent:
        errors.append("required coordination nodes missing: " + ", ".join(sorted(absent)))
    for node_name, handler in PENDING_HANDLERS.items():
        node = nodes.get(node_name)
        if isinstance(node, dict) and node.get("do") != handler:
            errors.append(f"{node_name}.do must be {handler!r}")

    # Each graph node must be reachable from the configured entry point. This
    # catches both disconnected shared steps and accidental dead legacy branches.
    reached = _reachable(graph, graph.get("start"))
    unreachable = sorted(set(nodes) - reached)
    if unreachable:
        errors.append("unreachable workflow nodes: " + ", ".join(unreachable))

    # New intake starts behind a stop-file guard, before any issue or PR scan.
    if graph.get("start") != "shared_intake_stop":
        errors.append("workflow.start must be shared_intake_stop so STOP is checked before scanning")
    intake_stop = nodes.get("shared_intake_stop", {})
    if intake_stop.get("do") != "stop_file":
        errors.append("shared_intake_stop must use the existing stop_file handler")
    _require_edge(errors, nodes, "shared_intake_stop", "stop", "STOPPED")
    _require_edge(errors, nodes, "shared_intake_stop", "go", "shared_select")
    for key in ("guard_before_any_issue_or_pr_scan", "guard_before_any_fresh_claim"):
        _require_setting(errors, "shared_intake_stop", intake_stop.get("settings", {}), key, True)
    if "shared_intake_stop" in reached and "shared_select" not in _reachable(graph, "shared_intake_stop", blocked=()):
        errors.append("shared_select must be reachable only after the intake STOP check")
    # Reject any route that reaches scanning while the intake stop guard is removed.
    if "shared_select" in _reachable(graph, graph.get("start"), blocked={"shared_intake_stop"}):
        errors.append("a path reaches shared_select without passing the intake STOP guard")

    # There is one fresh claim node for both resource types. The old local claim
    # and split issue/PR claim nodes are not valid ownership authorities.
    if "shared_issue_claim" in nodes or "shared_pr_claim" in nodes:
        errors.append("split issue/PR claim nodes must be replaced by the single shared_claim node")
    claims = [name for name, node in nodes.items() if isinstance(node, dict) and node.get("do") == "shared_claim"]
    if claims != ["shared_claim"]:
        errors.append("exactly one authoritative shared_claim handler node is required")
    _require_edge(errors, nodes, "shared_select", "pr", "shared_candidate_reconcile")
    _require_edge(errors, nodes, "shared_pick_issue", "picked", "shared_claim")
    _require_edge(errors, nodes, "shared_pick_issue", "pr_fallback", "shared_candidate_reconcile")
    _require_edge(errors, nodes, "shared_pick_issue", "build_disabled", "shared_candidate_reconcile")
    _require_edge(errors, nodes, "shared_pick_issue", "unavailable", "CLAIMED")
    _require_edge(errors, nodes, "shared_pick_issue", "unresolved", "RECOVERY-RETRY")
    _require_edge(errors, nodes, "shared_pick_issue", "error", "ERROR")
    _require_edge(errors, nodes, "shared_candidate_reconcile", "ready", "shared_claim")
    _require_edge(errors, nodes, "shared_candidate_reconcile", "stale", "shared_recover")
    _require_edge(errors, nodes, "shared_candidate_reconcile", "none", "IDLE")
    _require_edge(errors, nodes, "shared_candidate_reconcile", "unresolved", "RECOVERY-RETRY")
    _require_edge(errors, nodes, "shared_claim", "issue_acquired", "shared_issue_verify")
    _require_edge(errors, nodes, "shared_claim", "pr_acquired", "shared_pr_verify")
    _require_edge(errors, nodes, "shared_claim", "retry_selection", "RECOVERY-RETRY")
    _require_edge(errors, nodes, "shared_claim", "build_disabled", "IDLE")
    for verifier in ("shared_issue_verify", "shared_pr_verify", "shared_handoff_verify"):
        target = "RECOVERY-RETRY" if verifier == "shared_handoff_verify" else "IDLE"
        _require_edge(errors, nodes, verifier, "capacity_full", target)
    claim_settings = nodes.get("shared_claim", {}).get("settings", {})
    for key, value in {
        "fresh_selection_only": True,
        "first_successful_atomic_claim_wins": True,
        "never_overwrite_populated_claim": True,
        "generation": "unique_never_reused_internal_token",
        "verification_policy": "ownership_verification",
    }.items():
        _require_setting(errors, "shared_claim", claim_settings, key, value)

    # Typed verification is required before restoration, building, PR work, and
    # issue release. Recovery cannot route around a verified takeover.
    verification = graph.get("ownership_verification", {})
    if not isinstance(verification, dict):
        verification = {}
    for key, value in {
        "wait_seconds": 10,
        "read": "uncached_authoritative_claim_reference",
        "must_match": ["resource_type_and_id", "never_reused_generation", "run_id", "environment_id"],
        "before_any_work_or_mutation": True,
        "applies_to": ["fresh_issue_claim", "fresh_pr_claim", "automatic_issue_takeover",
                       "automatic_pr_takeover", "issue_to_pr_handoff"],
        "unknown_or_unavailable": "pause_and_retry_without_work",
    }.items():
        _require_policy_value(errors, "ownership_verification", verification, key, value)

    for node_name, resource in (("shared_issue_verify", "issue"), ("shared_pr_verify", "pr")):
        settings = nodes.get(node_name, {}).get("settings", {})
        for key, value in {
            "resource_type": resource,
            "verification_policy": "ownership_verification",
            "verify_generation_after_automatic_takeover": True,
            "verify_generation_before_work": True,
        }.items():
            _require_setting(errors, node_name, settings, key, value)
        target = "shared_restore" if resource == "issue" else "shared_pr_restore"
        _require_edge(errors, nodes, node_name, "verified", target)

    recover = nodes.get("shared_recover", {})
    _require_edge(errors, nodes, "shared_recover", "issue", "shared_issue_verify")
    _require_edge(errors, nodes, "shared_recover", "pr", "shared_pr_verify")
    _require_edge(errors, nodes, "shared_recover", "unsafe_or_unavailable", "RECOVERY-RETRY")
    recovery_settings = recover.get("settings", {})
    for key, value in {
        "automatic": True,
        "conditional_takeover": "replace_exact_observed_state_object_id",
        "generation_never_reused": True,
        "verify_new_generation_after_takeover": True,
        "restore_checkpoint_only_after_verification": True,
        "unknown_state_is_not_empty": True,
    }.items():
        _require_setting(errors, "shared_recover", recovery_settings, key, value)

    restore = nodes.get("shared_restore", {})
    _require_edge(errors, nodes, "shared_restore", "restored", "shared_reconcile")
    _require_edge(errors, nodes, "shared_restore", "none", "shared_reconcile")
    _require_edge(errors, nodes, "shared_restore", "invalid_or_unavailable", "RECOVERY-RETRY")
    restore_settings = restore.get("settings", {})
    for key, value in {
        "resource_type": "issue",
        "only_after_current_generation_verification": True,
        "restore_latest_confirmed_checkpoint_only": True,
        "validate_digest_repository_config_generation_and_ancestry": True,
    }.items():
        _require_setting(errors, "shared_restore", restore_settings, key, value)
    _require_edge(errors, nodes, "shared_pr_restore", "restored", "shared_pr_reconcile")
    _require_edge(errors, nodes, "shared_pr_restore", "none", "shared_pr_reconcile")
    _require_edge(errors, nodes, "shared_pr_restore", "invalid_or_unavailable", "RECOVERY-RETRY")
    pr_restore_settings = nodes.get("shared_pr_restore", {}).get("settings", {})
    for key, value in {
        "resource_type": "pr",
        "only_after_current_generation_verification": True,
        "restore_latest_confirmed_checkpoint_only": True,
        "validate_digest_repository_config_generation_and_ancestry": True,
    }.items():
        _require_setting(errors, "shared_pr_restore", pr_restore_settings, key, value)
    _require_edge(errors, nodes, "shared_reconcile", "issue_without_pr", "shared_build")
    _require_edge(errors, nodes, "shared_reconcile", "issue_with_pr", "shared_handoff")
    _require_edge(errors, nodes, "shared_reconcile", "closed_or_merged", "CLOSED")
    _require_edge(errors, nodes, "shared_reconcile", "unknown", "RECOVERY-RETRY")
    issue_reconcile_settings = nodes.get("shared_reconcile", {}).get("settings", {})
    _require_setting(errors, "shared_reconcile", issue_reconcile_settings, "resource_type", "issue")
    _require_setting(errors, "shared_reconcile", issue_reconcile_settings, "issue_context_required", True)
    _require_edge(errors, nodes, "shared_pr_reconcile", "pr_ready", "shared_resume_dispatch")
    _require_edge(errors, nodes, "shared_pr_reconcile", "closed_or_merged", "CLOSED")
    _require_edge(errors, nodes, "shared_pr_reconcile", "unknown", "RECOVERY-RETRY")
    pr_reconcile_settings = nodes.get("shared_pr_reconcile", {}).get("settings", {})
    _require_setting(errors, "shared_pr_reconcile", pr_reconcile_settings, "resource_type", "pr")
    _require_setting(errors, "shared_pr_reconcile", pr_reconcile_settings,
                     "resume_only_under_verified_current_pr_generation", True)
    _require_setting(errors, "shared_pr_reconcile", pr_reconcile_settings,
                     "reconcile_current_pr_and_pending_operations_before_resume", True)

    # The required guards must dominate their protected operations: removing the
    # verifier nodes must make those operations unreachable from the workflow entry.
    if "shared_restore" in _reachable(graph, graph.get("start"), blocked={"shared_issue_verify"}):
        errors.append("issue shared_restore is reachable without issue generation verification")
    if "shared_pr_restore" in _reachable(graph, graph.get("start"), blocked={"shared_pr_verify"}):
        errors.append("shared_pr_restore is reachable without PR generation verification")
    if "start_run" in _reachable(graph, graph.get("start"), blocked={"shared_pr_verify", "shared_handoff_verify"}):
        errors.append("start_run is reachable without a verified PR claim or verified issue-to-PR handoff")
    if "shared_release_issue" in _reachable(graph, graph.get("start"), blocked={"shared_handoff_verify"}):
        errors.append("the issue claim can be released without verifying PR ownership")
    if any(target in _reachable(graph, "shared_recover", blocked={"shared_issue_verify", "shared_pr_verify"})
           for target in ("shared_restore", "shared_build", "start_run", "shared_release_issue")):
        errors.append("recovery can restore or start work without a verified takeover generation")

    # The graph engine does not carry resource-type predicates between nodes.
    # Check typed branch contracts and inbound edges directly instead of treating
    # mutually exclusive issue and PR outcomes as one untyped path.
    predecessors = {name: set() for name in nodes}
    for source, node in nodes.items():
        if isinstance(node, dict) and isinstance(node.get("next"), dict):
            for target in node["next"].values():
                if target in predecessors:
                    predecessors[target].add(source)
    if predecessors.get("shared_restore") != {"shared_issue_verify"}:
        errors.append("issue shared_restore must be reached only from verified issue generations")
    if predecessors.get("shared_pr_restore") != {"shared_pr_verify"}:
        errors.append("shared_pr_restore must be reached only from verified PR generations")
    if predecessors.get("shared_reconcile") != {"shared_restore"}:
        errors.append("issue shared_reconcile must follow verified issue restoration and have no bypass entry")
    if predecessors.get("shared_pr_reconcile") != {"shared_pr_restore"}:
        errors.append("shared_pr_reconcile must follow verified PR restoration and have no bypass entry")
    if predecessors.get("shared_build") != {"shared_reconcile"}:
        errors.append("shared_build must only follow the issue_without_pr reconciliation outcome")
    if predecessors.get("shared_resume_dispatch") != {"shared_pr_reconcile"}:
        errors.append("shared_resume_dispatch must only follow completed PR reconciliation")
    if predecessors.get("shared_handoff_restore") != {"shared_handoff_verify"}:
        errors.append("shared_handoff_restore must only follow verified PR ownership")
    if predecessors.get("shared_release_issue") != {"shared_handoff_restore"}:
        errors.append("shared_release_issue must only follow the verified handoff restore")
    if predecessors.get("start_run") != {"stop_check"}:
        errors.append("start_run must only be entered through the preserved stop_check")

    # Issue-to-PR ownership is retained until PR ownership and its checkpoint are
    # verified. The existing PR stop check then proceeds directly to start_run.
    _require_edge(errors, nodes, "shared_build", "pr_opened", "shared_handoff")
    _require_edge(errors, nodes, "shared_handoff", "pr_claim_established", "shared_handoff_verify")
    handoff_settings = nodes.get("shared_handoff", {}).get("settings", {})
    for key, value in {
        "establish_pr_ownership_before_releasing_issue": True,
        "retain_issue_claim_until_pr_verification_and_restore_complete": True,
        "require_current_issue_generation": True,
        "record_issue_pr_branch_association_before_release": True,
    }.items():
        _require_setting(errors, "shared_handoff", handoff_settings, key, value)
    _require_edge(errors, nodes, "shared_handoff_verify", "verified", "shared_handoff_restore")
    handoff_verify = nodes.get("shared_handoff_verify", {})
    _require_setting(errors, "shared_handoff_verify", handoff_verify.get("settings", {}),
                     "verification_policy", "ownership_verification")
    _require_setting(errors, "shared_handoff_verify", handoff_verify.get("settings", {}),
                     "verify_pr_generation_before_pr_work", True)
    _require_edge(errors, nodes, "shared_handoff_restore", "restored", "shared_release_issue")
    _require_edge(errors, nodes, "shared_handoff_restore", "none", "shared_release_issue")
    _require_edge(errors, nodes, "shared_release_issue", "released", "stop_check")
    _require_setting(errors, "shared_release_issue", nodes.get("shared_release_issue", {}).get("settings", {}),
                     "release_issue_only_after_pr_ownership_established_and_verified", True)
    _require_edge(errors, nodes, "stop_check", "go", "start_run")

    candidate_settings = nodes.get("shared_candidate_reconcile", {}).get("settings", {})
    for key, value in {
        "reconcile_pending_draft_pr_creation_intents_before_claim": True,
        "resolve_ambiguous_creation_outcome_before_retry": True,
        "never_claim_as_new_if_a_matching_pr_creation_intent_may_have_succeeded": True,
        "require_uncached_authoritative_pr_and_claim_reads": True,
    }.items():
        _require_setting(errors, "shared_candidate_reconcile", candidate_settings, key, value)

    # Preserve issue selection, scout behavior, and builder safeguards.
    _require_edge(errors, nodes, "shared_select", "issue", "shared_pick_issue")
    _require_edge(errors, nodes, "shared_select", "pr", "shared_candidate_reconcile")
    _require_edge(errors, nodes, "shared_select", "stale", "shared_recover")
    _require_edge(errors, nodes, "shared_select", "none", "shared_scout")
    select_settings = nodes.get("shared_select", {}).get("settings", {})
    for key, value in {
        "stop_if_stopped": True,
        "uncached_claim_scan": True,
        "respect_no_build_before_issue_selection": True,
        "retain_eligible_pr_candidate_while_checking_issue_priority": True,
        "explicit_resume_or_pr_run_still_requires_claim": True,
        "reconcile_pending_draft_pr_creation_intents_before_pr_claim": True,
    }.items():
        _require_setting(errors, "shared_select", select_settings, key, value)
    _require_edge(errors, nodes, "shared_pick_issue", "none_free", "shared_scout")
    picker_settings = nodes.get("shared_pick_issue", {}).get("settings", {})
    picker_values = {
        "eligible_labels": ["bug", "status/ready-for-agent", "status/accepted"],
        "blocked_labels": ["wontfix", "duplicate", "invalid", "question", "status/blocked",
                           "status/needs-info", "status/needs-repro", "status/needs-approval",
                           "status/needs-triage", "status/unsupported", "status/ready-for-human"],
        "exclude_assigned": True,
        "exclude_existing_pr": True,
        "respect_excluded_issues": True,
        "skip_previously_blocked_or_failed": True,
        "respect_build_error_cooldown": True,
        "priority_order": ["priority/p0", "priority/p1", "priority/p2", "priority/p3"],
        "tie_breakers": ["ready_for_agent", "bug", "oldest_issue_number"],
        "existing_branch_policy": "reconcile_existing_branch_and_claim",
        "respect_stop_and_no_build": True,
        "fallback_to_retained_pr_when_no_urgent_issue_or_no_build_flips": True,
        "retain_selected_pr_for_fallback": True,
        "never_scout_or_idle_if_retained_eligible_pr_exists": True,
    }
    for key, value in picker_values.items():
        _require_setting(errors, "shared_pick_issue", picker_settings, key, value)

    scout_settings = nodes.get("shared_scout", {}).get("settings", {})
    for key, value in {
        "max_issues_per_run": 5,
        "minimum_interval_seconds": 21600,
        "new_issue_labels": ["bug", "status/ready-for-agent"],
        "deduplicate_issue_titles": True,
        "require_issue_title_and_body": True,
        "respect_stop_and_build_disabled": True,
        "can_create_issues_only_when_issue_building_enabled": True,
    }.items():
        _require_setting(errors, "shared_scout", scout_settings, key, value)
    _require_edge(errors, nodes, "shared_scout", "finished", "IDLE")
    _require_edge(errors, nodes, "shared_scout", "skipped", "IDLE")

    build_settings = nodes.get("shared_build", {}).get("settings", {})
    for key, value in {
        "respect_stop_and_build_disabled": True,
        "recheck_stop_and_no_build_before_build_and_publish": True,
        "issue_claim_must_be_current_for_all_build_side_effects": True,
        "respect_max_open_prs": True,
        "require_open_issue": True,
        "require_commits": True,
        "require_changed_test_file": True,
        "check_red_first": True,
        "check_disk_space_before_build_and_worktree_creation": True,
        "minimum_free_disk_gb": 5,
        "open_draft_pr": True,
    }.items():
        _require_setting(errors, "shared_build", build_settings, key, value)

    # Existing end-state resume destinations are continuation hints only.
    # Every external entry must reacquire verified ownership before dispatch.
    lifecycle = graph.get("external_entry_and_lifecycle", {})
    if not isinstance(lifecycle, dict):
        lifecycle = {}
    entry = lifecycle.get("entry", {})
    for key, value in {
        "all_auto_run_resume_land_board_resume_and_explicit_pr_invocations":
            "shared_intake_stop_then_shared_select_then_shared_claim_then_typed_verify_then_typed_restore_then_typed_reconcile_then_shared_resume_dispatch",
        "existing_end_state_resume_targets": "continuation_hints_only_after_verified_entry",
        "stop_guard_before_scan_and_claim": True,
    }.items():
        _require_policy_value(errors, "external_entry_and_lifecycle.entry", entry, key, value)
    resume_dispatch = nodes.get("shared_resume_dispatch", {})
    resume_settings = resume_dispatch.get("settings", {})
    for key, value in {
        "end_state_resume_targets_are_continuation_hints_only": True,
        "external_entry_must_not_jump_directly_to_resume_target": True,
        "requires_verified_current_pr_generation_and_completed_reconciliation": True,
    }.items():
        _require_setting(errors, "shared_resume_dispatch", resume_settings, key, value)
    dispatch_edges = {
        "new_pr": "stop_check",
        "resume_stop_check": "stop_check",
        "resume_land_audit": "land_audit",
        "resume_land_try": "land_try",
        "resume_seed_check": "seed_check",
    }
    for outcome, target in dispatch_edges.items():
        _require_edge(errors, nodes, "shared_resume_dispatch", outcome, target)
    old_resume_targets = set()
    for end in original.get("end_states", {}).values():
        resume = end.get("resume", {}) if isinstance(end, dict) else {}
        if isinstance(resume, dict):
            old_resume_targets.update(target for target in resume.values() if isinstance(target, str))
    if not old_resume_targets <= set(dispatch_edges.values()):
        errors.append("shared_resume_dispatch does not cover all preserved end-state resume targets: "
                      + ", ".join(sorted(old_resume_targets - set(dispatch_edges.values()))))

    batch = lifecycle.get("batch_step", {})
    for key, value in {
        "acquire_resources_in_deterministic_order": True,
        "any_unverified_member_blocks_batch_publication": True,
        "every_member_pr_requires_current_verified_generation_before_branch_or_merge_side_effects": True,
        "serialize_member_side_effects_and_reconcile_ambiguous_operations": True,
    }.items():
        _require_policy_value(errors, "external_entry_and_lifecycle.batch_step", batch, key, value)
    park_release = lifecycle.get("park_and_release", {})
    for key, value in {
        "never_release_issue_before_verified_pr_handoff": True,
        "on_end_state_record_stage_checkpoint_and_gate_evidence_under_current_generation": True,
        "preserve_head_retry_counts_findings_and_approval_evidence_across_release": True,
        "release_or_park_only_after_durable_state_and_ambiguous_side_effect_reconciliation": True,
        "waiting_or_parked_pr_is_reacquired_through_shared_claim_before_resume": True,
    }.items():
        _require_policy_value(errors, "external_entry_and_lifecycle.park_and_release", park_release, key, value)

    return errors, pending


def _check_models(models):
    errors = []
    if not isinstance(models, dict):
        return ["models configuration must be an object"]
    roles = models.get("role_models")
    commands = models.get("commands")
    profiles = models.get("profiles")
    if not isinstance(roles, dict) or not isinstance(commands, dict) or not isinstance(profiles, dict):
        return ["models must contain object-valued role_models, commands, and profiles"]
    missing_roles = REQUIRED_ROLES - set(roles)
    if missing_roles:
        errors.append("models.role_models: missing required roles: " + ", ".join(sorted(missing_roles)))
    for role, model in roles.items():
        if not isinstance(model, str):
            errors.append(f"models.role_models.{role}: must be a string")
        elif model.startswith("cmd:") and model[4:] not in commands:
            errors.append(f"models.role_models.{role}: command {model} is not configured")
    for name, values in profiles.items():
        if not isinstance(values, dict):
            errors.append(f"profiles.{name}: must be an object")
            continue
        missing = REQUIRED_ROLES - set(values)
        if missing:
            errors.append(f"profiles.{name}: missing roles: {', '.join(sorted(missing))}")
        for role, model in values.items():
            if isinstance(model, str) and model.startswith("cmd:") and model[4:] not in commands:
                errors.append(f"profiles.{name}.{role}: command {model} is not configured")
            if name == "all-luna" and (not isinstance(model, str) or "luna" not in model.lower()):
                errors.append(f"profiles.{name}: contains a non-Luna model")
            if name == "claude-stock" and (not isinstance(model, str) or "claude" not in model.lower()):
                errors.append(f"profiles.{name}: contains a non-Claude model")
    return errors


def _resolve_pointer(value, pointer):
    if pointer == "":
        return value
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ValueError("JSON pointer must be empty or start with '/'")
    for segment in pointer[1:].split("/"):
        segment = segment.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            value = value[int(segment)]
        else:
            value = value[segment]
    return value


def _check_source_mapping(config_dir, manifest, files, data):
    errors = []
    audit_path = config_dir / "source-mapping.audit.json"
    try:
        audit = json.loads(audit_path.read_text())
    except (OSError, ValueError) as exc:
        return [f"source mapping audit: unable to load: {exc}"]
    original_map = audit.get("attribute_to_unified_json", {})
    source_snapshot = audit.get("pre_cleanup_config_snapshot", {})
    if not isinstance(original_map, dict) or not isinstance(source_snapshot, dict):
        errors.append("source mapping audit: attribute_to_unified_json and pre_cleanup_config_snapshot must be objects")
        original_map = original_map if isinstance(original_map, dict) else {}
        source_snapshot = source_snapshot if isinstance(source_snapshot, dict) else {}
    for name, item in original_map.items():
        pointer = item.get("json_pointer", "") if isinstance(item, dict) else ""
        try:
            _resolve_pointer(source_snapshot, pointer)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            errors.append(f"source mapping {name}: unresolved source pointer {pointer}: {exc}")

    # Every audited current-runtime attribute must map to a resolvable value in
    # the manifest's unified JSON sections, with no missing or extra inventory rows.
    end_state_map = audit.get("end_state_config_attributes", {})
    if not isinstance(end_state_map, dict):
        errors.append("source mapping audit: end_state_config_attributes must be an object")
        return errors
    if set(end_state_map) != set(original_map):
        missing = sorted(set(original_map) - set(end_state_map))
        extra = sorted(set(end_state_map) - set(original_map))
        if missing:
            errors.append("source mapping audit: current end-state mappings missing: " + ", ".join(missing))
        if extra:
            errors.append("source mapping audit: unexpected end-state mappings: " + ", ".join(extra))

    current_docs = {Path(relative).name: data[name] for name, relative in files.items()}
    current_docs[Path(config_dir.joinpath("config.example.json")).name] = manifest
    for name, item in end_state_map.items():
        if not isinstance(item, dict):
            errors.append(f"source mapping {name}: end-state mapping must be an object")
            continue
        refs = [item[key] for key in ("target", "derived_from") if key in item]
        if len(refs) != 1 or not isinstance(refs[0], str) or "#" not in refs[0]:
            errors.append(f"source mapping {name}: expected one filename.json#/pointer target")
            continue
        filename, pointer = refs[0].split("#", 1)
        doc = current_docs.get(filename)
        if doc is None:
            errors.append(f"source mapping {name}: file is not in the manifest: {filename}")
            continue
        try:
            _resolve_pointer(doc, pointer)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            errors.append(f"source mapping {name}: unresolved unified pointer {refs[0]}: {exc}")
    return errors


def _check_screenshot_policy(workflow, approval):
    errors = []
    nodes = workflow.get("nodes", {}) if isinstance(workflow, dict) else {}
    if not isinstance(nodes, dict):
        nodes = {}
    if isinstance(workflow, dict) and "screenshot_approval" in workflow:
        errors.append("screenshot approval policy must have one source in approval.json")
    policies = approval.get("agent_screenshot_approval", {}) if isinstance(approval, dict) else {}
    enabled = policies.get("enabled") if isinstance(policies, dict) else None
    if not isinstance(enabled, bool):
        errors.append("approval.agent_screenshot_approval.enabled must be a boolean opt-in")
    elif enabled and (not isinstance(policies.get("model"), str) or not policies["model"].strip()):
        errors.append("approval.agent_screenshot_approval.model must be configured when screenshot delegation is enabled")
    _require_policy_value(errors, "approval.default", approval if isinstance(approval, dict) else {}, "default", "human")
    for key, value in {
        "bind_to_exact_head": True,
        "scope": "ui_screenshot_only",
        "dependency_human_requires_person": True,
        "require_head_bound_evidence": True,
        "uncertain": "human",
        "moved_head": "human",
        "failed": "human",
        "record_decision_as": "agent_screenshot_verdict",
    }.items():
        _require_policy_value(errors, "approval.agent_screenshot_approval", policies, key, value)
    selector = nodes.get("shared_screenshot_approval", {})
    settings = selector.get("settings", {}) if isinstance(selector, dict) else {}
    if settings.get("policy_ref") != "approval.json#/agent_screenshot_approval":
        errors.append("shared_screenshot_approval.settings.policy_ref must reference approval.json#/agent_screenshot_approval")
    for key, value in {
        "dependency_human_gate_always_uses_person": True,
        "requires_exact_current_pr_head_and_head_bound_screenshot_evidence": True,
        "record_verdict_separately_without_setting_human_or_github_approval": True,
    }.items():
        _require_setting(errors, "shared_screenshot_approval", settings, key, value)
    _require_edge(errors, nodes, "mark_ready", "human_gate", "shared_screenshot_approval")
    _require_edge(errors, nodes, "shared_screenshot_approval", "approved_land", "ci_pending_land")
    _require_edge(errors, nodes, "shared_screenshot_approval", "approved_no_land", "READY")
    for outcome in ("human_required", "dependency_human", "uncertain", "head_moved", "failed"):
        _require_edge(errors, nodes, "shared_screenshot_approval", outcome, "human_gate")
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("config", nargs="?", type=Path, default=SPEC / "proposed/config.example.json")
    args = parser.parse_args()
    structural_errors = []
    config_errors = []
    pending_handlers = []
    try:
        manifest = json.loads(args.config.read_text())
        if not isinstance(manifest, dict):
            raise TypeError("manifest must be a JSON object")
        files = manifest["files"]
        if not isinstance(files, dict) or set(files) != REQUIRED_FILES:
            raise ValueError(f"manifest files must contain exactly: {', '.join(sorted(REQUIRED_FILES))}")
        data = {}
        root = args.config.parent.resolve()
        for name, relative in files.items():
            if not isinstance(relative, str) or not relative:
                raise ValueError(f"manifest path for {name} must be a nonempty string")
            path = (root / relative).resolve()
            if not path.is_relative_to(root):
                raise ValueError(f"manifest path for {name} must stay in the config directory")
            data[name] = json.loads(path.read_text())
        original = json.loads((SPEC / "existing/flow.json").read_text())
        workflow = data["workflow"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"ERROR: unable to load required configuration: {exc}")
        print("RUNTIME EVIDENCE: NOT VERIFIED; no live chain was run by this validator")
        return 1

    # Keep validating the captured graph with the engine itself; proposed-only
    # differences are handled below as explicit design contracts.
    structural_errors.extend("existing graph: " + item for item in chain_engine.check(original))
    structural_errors.extend("existing graph: " + item for item in chain_engine.dead_ends(original))
    graph_errors, pending_handlers = _graph_contract_errors(workflow, original)
    structural_errors.extend("proposed graph: " + item for item in graph_errors)
    structural_errors.extend("proposed graph: " + item for item in _preserved_graph_errors(workflow, original))

    structural_errors.extend("proposed screenshot gate: " + item
                              for item in _check_screenshot_policy(workflow, data.get("approval", {})))
    config_errors.extend(_check_models(data.get("models")))
    try:
        shared_config.load_manifest(args.config)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        config_errors.append(f"runtime configuration loader: {exc}")

    for name, path in data.get("prompts", {}).get("templates", {}).items():
        if not isinstance(path, str) or not (args.config.parent / path).is_file():
            config_errors.append(f"prompt {name}: file missing or invalid: {path}")
    # The checked-in example should teach the same workflow a fresh installation generates.
    # Operators can customize their own prompt files after initialization.
    if args.config.resolve() == SPEC / "proposed/config.example.json":
        example_templates = data.get("prompts", {}).get("templates", {})
        for packaged in sorted((ROOT / "chain/prompts").glob("*.md")):
            relative = example_templates.get(packaged.stem)
            if not isinstance(relative, str):
                config_errors.append(f"example prompt missing from index: {packaged.name}")
                continue
            example = root / relative
            if example.is_file() and example.read_bytes() != packaged.read_bytes():
                config_errors.append(f"example prompt differs from packaged template: {packaged.name}")
    field_guide = data.get("prompts", {}).get("project_field_guide")
    if not isinstance(field_guide, str) or not (args.config.parent / field_guide).is_file():
        config_errors.append(f"project field guide: file missing or invalid: {field_guide}")

    budget = workflow.get("agent_calls", {}) if isinstance(workflow, dict) else {}
    if not isinstance(budget, dict) or REQUIRED_ROLES - set(budget):
        missing = REQUIRED_ROLES - set(budget) if isinstance(budget, dict) else REQUIRED_ROLES
        config_errors.append("agent call budgets: missing roles: " + ", ".join(sorted(missing)))

    config_errors.extend(_check_source_mapping(args.config.parent, manifest, files, data))

    services = workflow.get("parallel_services", {}) if isinstance(workflow, dict) else {}
    heartbeat = services.get("heartbeat", {}) if isinstance(services, dict) else {}
    if heartbeat.get("interval_seconds") != 900:
        config_errors.append("heartbeat: proposed interval must be 15 minutes")
    if heartbeat.get("missed_before_stale") != 3:
        config_errors.append("heartbeat: proposed stale threshold must be three missed heartbeats")
    checkpoint = services.get("checkpoint", {}) if isinstance(services, dict) else {}
    if not checkpoint.get("interval_seconds"):
        config_errors.append("checkpoint: proposed interval is missing")

    if structural_errors:
        for error in structural_errors:
            print("STRUCTURAL ERROR:", error)
    else:
        print("STRUCTURE: PASS (engine graph checks and coordination contracts validated)")
    if config_errors:
        for error in config_errors:
            print("CONFIGURATION ERROR:", error)
    else:
        print("CONFIGURATION: PASS (roles, prompts, source mapping, and services validated)")

    unique_pending = {}
    for handler, node in pending_handlers:
        unique_pending.setdefault(handler, []).append(node)
    if unique_pending:
        summary = "; ".join(f"{handler} ({', '.join(nodes)})" for handler, nodes in sorted(unique_pending.items()))
        print(f"PENDING HANDLERS: {len(unique_pending)} distinct design-only handler(s): {summary}")
    else:
        print("PENDING HANDLERS: none")
    print("RUNTIME EVIDENCE: NOT VERIFIED (static validation only; no live chain or multi-machine behavior was run)")

    if structural_errors or config_errors:
        print(f"FAIL: {len(structural_errors)} structural and {len(config_errors)} configuration issue(s)")
        return 1
    if pending_handlers:
        print("NOT READY: pending handlers must be implemented and runtime-tested before activation")
        return 1
    print("PASS: static configuration checks passed; runtime evidence is still required before activation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
