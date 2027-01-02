"""Load the files named by a shared workflow manifest as one configuration."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import re
import threading
from pathlib import Path

from atomic import write_json_atomic

SECTIONS = {"settings", "workflow", "models", "prompts", "github", "approval", "environments", "security"}
ROLES = {"build", "fix", "gate", "review", "scout", "ui", "redesign", "escalate", "addendum"}
KIT_PROMPTS = Path(__file__).with_name("prompts")
# Every text released before a configuration recorded what it copied (#1041). Closed: a new text is never added here.
RELEASED_PROMPTS = Path(__file__).with_name("prompts-released.json")
AGENT_RETRY_NODES = ("fix", "ui_fix", "land_fix", "redesign")  # an agent that cannot start here is retried (#612)


def is_finite_number(value):
    """Return whether value is a supported finite JSON number."""
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def read_object(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (ValueError, OSError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"{path}: expected a JSON object")
    return data


def relative_file(root, value):
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise ValueError(f"expected a relative file path in {root}: {value!r}")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"missing file or path outside {root}: {value}")
    return path


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prompt_in_use(name, copy, copied, prompts_dir):
    """The installed release's text, unless a person edited the copy beside the configuration.
    Every configuration gets a copy of each text when it is created, so an unedited one is only old: with it, the
    corrections of later releases never reached an agent (#1041). The board keeps a history file for each edit."""
    kit = KIT_PROMPTS / name
    history_dirs = {copy.parent / ".history", prompts_dir / ".history"}
    for directory in history_dirs:
        try:
            saved = any(path.name.startswith(name + ".") for path in directory.iterdir())
        except FileNotFoundError:
            continue
        except OSError:
            return copy
        if saved:
            return copy
    if not kit.is_file():
        return copy
    return kit if _digest(copy) in {copied.get(name), *read_object(RELEASED_PROMPTS).get(name, ())} else copy


def validate_environments(environments):
    """Validate the discovery policy without contacting its Git-backed registry."""
    if not isinstance(environments, dict):
        raise TypeError("environments must be an object")
    discovery = environments.get("discovery")
    if not isinstance(discovery, dict):
        raise TypeError("environments.discovery must be an object")
    enabled = discovery.get("enabled")
    if type(enabled) is not bool:
        raise ValueError("environments.discovery.enabled must be a boolean")

    if "registry" not in discovery:
        if enabled:
            raise ValueError("environments.discovery.registry is required when discovery is enabled")
        return
    registry = discovery["registry"]
    if not isinstance(registry, dict):
        raise TypeError("environments.discovery.registry must be an object")

    if "ref" not in registry:
        if enabled:
            raise ValueError("environments.discovery.registry.ref is required when discovery is enabled")
    else:
        ref = registry["ref"]
        if not isinstance(ref, str) or not ref:
            raise ValueError("environments.discovery.registry.ref must be a non-empty string")
        if ref != "refs/heads/pr-chain-state/environments" and not ref.startswith(
            "refs/heads/pr-chain-discovery/"
        ):
            raise ValueError("environment registry requires a dedicated discovery ref")

    if "file" not in registry:
        if enabled:
            raise ValueError("environments.discovery.registry.file is required when discovery is enabled")
    else:
        from shared_authority import _validate_json_filename

        try:
            _validate_json_filename(registry["file"])
        except ValueError as exc:
            raise ValueError(
                "environments.discovery.registry.file must be a safe repository-relative path"
            ) from exc


def _upgrade_shared_issue_pick_routes(flow):
    """Add safe issue-contention routes to older external workflows in memory."""
    if not isinstance(flow, dict):
        return
    nodes = flow.get("nodes")
    node = nodes.get("shared_pick_issue") if isinstance(nodes, dict) else None
    next_ = node.get("next") if isinstance(node, dict) else None
    if not isinstance(next_, dict):
        return
    ends = flow.get("end_states")
    ends = ends if isinstance(ends, dict) else {}
    for outcome, target in (("unavailable", "CLAIMED"), ("unresolved", "RECOVERY-RETRY")):
        if outcome in next_:
            continue
        if target not in ends:
            raise ValueError(
                f"workflow.nodes.shared_pick_issue.{outcome} needs existing end state {target}"
            )
        next_[outcome] = target


def validate_models(models):
    commands = models.get("commands")
    profiles = models.get("profiles")
    if not isinstance(commands, dict) or not isinstance(profiles, dict):
        raise TypeError("models: expected commands and profiles objects")
    for key, value in commands.items():
        if not key or not isinstance(value, str) or not value.strip() or "<brief.md>" not in value:
            raise ValueError(f"models.commands.{key}: expected a command with a <brief.md> slot")
    for name, values in [("role_models", models.get("role_models")), *profiles.items()]:
        if not isinstance(values, dict) or set(values) != ROLES:
            raise ValueError(f"models.{name}: expected all nine roles: {', '.join(sorted(ROLES))}")
        for role, model in values.items():
            if not isinstance(model, str) or not model.strip():
                raise ValueError(f"models.{name}.{role}: expected model name")
            if model.startswith("cmd:") and model[4:] not in commands:
                raise ValueError(f"models.{name}.{role}: undefined command {model}")


def load_manifest(path):
    path = Path(path).resolve()
    manifest = read_object(path)
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise ValueError(f"{path}: unsupported shared configuration schema_version (expected 1)")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != SECTIONS:
        raise ValueError(f"{path}: files must name exactly {', '.join(sorted(SECTIONS))}")
    paths = {name: relative_file(path.parent, rel) for name, rel in files.items()}
    if len(set(paths.values())) != len(paths) or path in paths.values():
        raise ValueError(f"{path}: each section must have its own file")
    sections = {name: read_object(file) for name, file in paths.items()}
    validate_environments(sections["environments"])
    validate_models(sections["models"])
    flow = sections["workflow"]
    _upgrade_shared_issue_pick_routes(flow)
    services = flow.get("parallel_services", {})
    for service, field in (("heartbeat", "interval_seconds"), ("heartbeat", "missed_before_stale"),
                           ("checkpoint", "interval_seconds")):
        value = services.get(service, {}).get(field)
        if type(value) is not int or value <= 0:
            raise ValueError(f"workflow.parallel_services.{service}.{field} must be a positive integer")
    checkpoint = services["checkpoint"]
    for key in ("allow_untracked", "exclusions"):
        entries = checkpoint.get(key, [])
        if not isinstance(entries, list) or any(not isinstance(entry, str) or not entry.strip() or
                entry.startswith("/") or "\\" in entry or "\0" in entry or
                any(part in ("", "..", ".") for part in entry.split("/")) for entry in entries):
            raise ValueError(f"workflow.parallel_services.checkpoint.{key} requires repository-relative paths")
    file_limit = checkpoint.get("max_file_bytes", 8388608)
    total_limit = checkpoint.get("max_total_bytes", 67108864)
    if type(file_limit) is not int or type(total_limit) is not int or not (0 < file_limit <= total_limit):
        raise ValueError("checkpoint byte limits must be positive integers and total must cover one file")
    delay = flow.get("ownership_verification", {}).get("wait_seconds")
    if not is_finite_number(delay) or delay < 0 or delay > threading.TIMEOUT_MAX:
        raise ValueError(
            "workflow.ownership_verification.wait_seconds must be finite, nonnegative, and supported by Python's sleep range"
        )
    limits = flow.get("limits")
    if not isinstance(limits, dict):
        raise TypeError("workflow.limits must be an object")
    required_limits = read_object(Path(__file__).with_name("flow.json"))["limits"]
    for name in required_limits.keys() - limits.keys():
        limits[name] = required_limits[name]
    for name, entry in limits.items():
        value = entry.get("value") if isinstance(entry, dict) else None
        if not is_finite_number(value) or (value < 0 and value != -1):
            raise ValueError(f"workflow.limits.{name} must be an object with a finite nonnegative value or -1")
    if set(flow.get("agent_calls", {})) != ROLES:
        raise ValueError("workflow.agent_calls must specify all nine role budgets")
    templates = sections["prompts"].get("templates")
    if not isinstance(templates, dict) or not templates:
        raise ValueError("prompts.templates must name the prompt files")
    if any(not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) for name in templates):
        raise ValueError("prompt names must contain only lowercase letters, digits and hyphens")
    if "issue-preflight" in templates and "shared_build" in flow.get("nodes", {}):
        build_routes = (flow.get("nodes", {}).get("shared_build", {}).get("next") or {})
        required = {"closed": "CLOSED", "wait_pr": "WAITING-PR", "build_error": "BUILD-ERROR"}
        if any(build_routes.get(outcome) != end or end not in flow.get("end_states", {})
               for outcome, end in required.items()):
            raise ValueError("issue-preflight requires the closed, wait_pr and build_error workflow routes")
    security = sections["security"]
    worker, publisher = security.get("worker", {}), security.get("publisher", {})
    if (security.get("publish_fencing") != "controlled_publisher"
            or worker.get("direct_github_mutations") is not False or worker.get("publisher_credentials_visible") is not False
            or not all(publisher.get(key) is True for key in ("require_current_generation",
                       "record_intent_before_non_ref_write", "reconcile_in_flight_before_transfer"))):
        raise ValueError("security requires fenced publishing and credential-isolated workers")
    github = sections["github"]
    app = github.get("publisher_app_slug")
    if app is not None and (not isinstance(app, str) or not app.strip() or any(c.isspace() for c in app)):
        raise ValueError("github.publisher_app_slug must be the GitHub App slug or null")
    labels = github.get("stage_labels")
    if not isinstance(labels, dict) or not labels or any(not isinstance(v, str) or not v.strip() for v in labels.values()):
        raise ValueError("github.stage_labels must name the managed labels")
    if len({label.casefold() for label in labels.values()}) != len(labels):
        raise ValueError("github.stage_labels must map different stages to distinct labels")
    aliases = github.get("stage_aliases", {})
    if not isinstance(aliases, dict) or any(not isinstance(v, str) or v not in labels for v in aliases.values()):
        raise ValueError("github.stage_aliases must refer to github.stage_labels entries")
    for name, node in flow.get("nodes", {}).items():
        settings = node.get("settings", {})
        if "state_label" in settings and (not isinstance(settings["state_label"], str)
                                          or settings["state_label"] not in labels):
            raise ValueError(f"workflow.nodes.{name}.settings.state_label must name a github.stage_labels entry")
        if "model_role" in settings:
            if not isinstance(settings["model_role"], str) or settings["model_role"] not in ROLES:
                raise ValueError(f"workflow.nodes.{name}.settings.model_role must name a configured model role")
            if (node.get("args") or {}).get("role") not in ROLES and node["do"] not in {"shared_scout", "shared_build"}:
                raise ValueError(f"workflow.nodes.{name} has no agent role to configure")
    field_ids = [v for k, v in github.items() if k.endswith("_field_id") and v is not None]
    if any(type(v) is not int or v < 1 for v in field_ids) or len(set(field_ids)) != len(field_ids):
        raise ValueError("GitHub field IDs must be distinct positive integers")
    field_types = github.get("issue_field_types", {})
    supported = {"claim", "worker", "heartbeat", "checkpoint", "pr", "branch", "run"}
    if not isinstance(field_types, dict) or field_types.keys() - supported:
        raise ValueError("github.issue_field_types contains an unknown field")
    for name in supported:
        kinds = ("number", "text") if name in {"claim", "heartbeat", "pr"} else ("text",)
        if (name in field_types or github.get(name + "_field_id") is not None) and field_types.get(name) not in kinds:
            raise ValueError(f"github.issue_field_types.{name} must be one of {kinds}")
    if any(k.endswith("_field_id") and k.removesuffix("_field_id") not in supported for k in github):
        raise ValueError("unknown GitHub issue field ID setting")
    progress = github.get("progress_update_interval_seconds", 900)
    if type(progress) is not int or progress < 1:
        raise ValueError("github.progress_update_interval_seconds must be a positive integer")
    for key, value in flow["agent_calls"].items():
        if type(value) is not int or value < -1:
            raise ValueError(f"workflow.agent_calls.{key} must be -1 or a nonnegative integer")
    copied = sections["prompts"].get("copied", {})
    if not isinstance(copied, dict):
        raise TypeError("prompts.copied must be an object")
    prompt_paths = {name + ".md": prompt_in_use(name + ".md", relative_file(path.parent, rel), copied,
                                                 path.parent / "prompts")
                    for name, rel in templates.items()}
    guide = relative_file(path.parent, sections["prompts"].get("project_field_guide"))
    approval = sections["approval"].get("agent_screenshot_approval", {})
    if not isinstance(approval, dict) or type(approval.get("enabled")) is not bool:
        raise ValueError("approval.agent_screenshot_approval.enabled must be a boolean")
    if approval["enabled"] and not (approval.get("model") and approval.get("bind_to_exact_head")
                                    and approval.get("require_head_bound_evidence") and approval.get("uncertain") == "human"):
        raise ValueError("delegated screenshot approval requires a model, head-bound evidence and human fallback")
    if approval["enabled"]:
        model = approval["model"]
        if not isinstance(model, str) or (model.startswith("cmd:") and model[4:] not in sections["models"]["commands"]):
            raise ValueError("screenshot approval requires a configured model command")
    return sections, paths, prompt_paths, guide


_ISSUE_FIELD_TYPES = {
    "NUMBER": "number",
    "TEXT": "text",
    "MULTI_SELECT": "multi-select",
    "SINGLE_SELECT": "single-select",
    "DATE": "date",
}


def parse_github_issue_field_pages(output):
    """Parse every page returned by `gh api graphql --paginate --slurp` for issueFields."""
    try:
        pages = json.loads(output)
    except (TypeError, ValueError) as exc:
        raise ValueError("GitHub issueFields response is not valid JSON") from exc
    if not isinstance(pages, list) or not pages:
        raise ValueError("GitHub issueFields response must contain a nonempty paginated result")

    fields = []
    for index, page in enumerate(pages):
        if not isinstance(page, dict):
            raise TypeError("GitHub issueFields response contains a malformed page")
        if page.get("errors"):
            raise ValueError("GitHub GraphQL issueFields query failed (schema or repository access error)")
        data = page.get("data")
        repository = data.get("repository") if isinstance(data, dict) else None
        if repository is None:
            raise ValueError("configured repository is unavailable to the current GitHub login")
        if not isinstance(repository, dict):
            raise TypeError("GitHub issueFields response has a malformed repository")
        connection = repository.get("issueFields")
        if not isinstance(connection, dict):
            raise TypeError("GitHub issueFields response is missing the repository issueFields connection")
        page_info = connection.get("pageInfo")
        if (not isinstance(page_info, dict) or type(page_info.get("hasNextPage")) is not bool
                or "endCursor" not in page_info):
            raise ValueError("GitHub issueFields response has malformed pagination metadata")
        has_next = page_info["hasNextPage"]
        cursor = page_info["endCursor"]
        if has_next and (not isinstance(cursor, str) or not cursor):
            raise ValueError("GitHub issueFields response has no cursor for its next page")
        if index < len(pages) - 1 and not has_next:
            raise ValueError("GitHub issueFields pagination returned pages after the final cursor")
        if index == len(pages) - 1 and has_next:
            raise ValueError("GitHub issueFields pagination ended before all pages were read")
        nodes = connection.get("nodes")
        if not isinstance(nodes, list):
            raise TypeError("GitHub issueFields response has malformed field nodes")

        for node in nodes:
            if not isinstance(node, dict):
                raise TypeError("GitHub issueFields response contains a malformed field")
            name = node.get("name")
            data_type = node.get("dataType")
            if not isinstance(name, str) or not name.strip() or not isinstance(data_type, str):
                raise ValueError("GitHub issueFields response is missing a field name or dataType")
            field_type = _ISSUE_FIELD_TYPES.get(data_type)
            if field_type is None:
                raise ValueError(f"GitHub issueFields response has unsupported dataType {data_type!r}")
            if "fullDatabaseId" not in node:
                raise ValueError("GitHub issueFields response is missing fullDatabaseId")
            raw_id = node["fullDatabaseId"]
            if raw_id is None:
                database_id = None
            elif type(raw_id) is int:
                database_id = raw_id
            elif isinstance(raw_id, str) and re.fullmatch(r"[0-9]+", raw_id):
                database_id = int(raw_id)
            else:
                raise ValueError("GitHub issueFields response has a nonnumeric fullDatabaseId")
            if database_id is not None and database_id < 1:
                raise ValueError("GitHub issueFields response has an invalid fullDatabaseId")
            fields.append({"name": name, "type": field_type, "database_id": database_id})

    ids = [field["database_id"] for field in fields if field["database_id"] is not None]
    if len(ids) != len(set(ids)):
        raise ValueError("GitHub issueFields response contains duplicate fullDatabaseId values")
    return fields


def github_issue_field_mappings(github):
    """Return configured non-null field ID mappings by logical field name."""
    return {key.removesuffix("_field_id"): value for key, value in github.items()
            if key.endswith("_field_id") and value is not None}


def check_github_issue_field_mappings(github, fields):
    """Return errors for invalid mappings and mappings that drifted from GitHub fields."""
    by_id = {field["database_id"]: field for field in fields if field["database_id"] is not None}
    field_types = github.get("issue_field_types", {})
    errors = []
    for name, database_id in sorted(github_issue_field_mappings(github).items()):
        if type(database_id) is not int or database_id < 1:
            errors.append(f"github.{name}_field_id must be a positive integer")
            continue
        field = by_id.get(database_id)
        if field is None:
            errors.append(f"github.{name}_field_id={database_id} is unavailable in the visible issue fields")
            continue
        expected = field_types.get(name)
        if field["type"] != expected:
            errors.append(f"github.{name}_field_id={database_id} maps to {json.dumps(field['name'], ensure_ascii=False)} "
                          f"({field['type']}), expected {expected} from github.issue_field_types.{name}")
    return errors


def update_model_entries(path, section, changes):
    """Apply one board edit without losing edits made by another board process."""
    if section not in ("role_models", "commands", "profiles"):
        raise ValueError(f"unknown model section {section!r}")
    with Path(str(path) + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        models = read_object(path)
        for name, value in changes.items():
            if value is None:
                models[section].pop(name, None)
            else:
                models[section][name] = value
        validate_models(models)
        write_json_atomic(path, models, indent=2, newline=True)


def create_manifest(directory, kit, settings):
    """Create a complete standalone configuration in a new directory."""
    import errno
    import os
    import shutil
    import tempfile

    directory = Path(directory).expanduser().resolve()
    directory.parent.mkdir(parents=True, exist_ok=True)
    if directory.exists():
        raise FileExistsError(f"shared config destination already exists: {directory}")
    stock = kit / "chain"
    templates = kit / "docs/specs/github-coordination/proposed"
    with tempfile.TemporaryDirectory(dir=directory.parent, prefix=".shared-config-") as staging:
        root = Path(staging) / "config"
        root.mkdir()
        for section in ("approval", "github", "security", "workflow", "environments"):
            content = read_object(templates / (section + ".json"))
            if section == "environments":
                content["records"] = []
            if section == "workflow":
                base = read_object(stock / "flow.json")
                content["limits"].update(base["limits"])
                content["agent_calls"] = base["agent_calls"]
            write_json_atomic(root / (section + ".json"), content, indent=2, newline=True)
        model_data = {key: read_object(stock / (filename + ".json")) for key, filename in
                      (("role_models", "models"), ("commands", "commands"), ("profiles", "profiles"))}
        write_json_atomic(root / "models.json", model_data, indent=2, newline=True)
        write_json_atomic(root / "settings.json", settings, indent=2, newline=True)
        shutil.copytree(stock / "prompts", root / "prompts")
        names = {f.stem: "prompts/" + f.name for f in sorted((root / "prompts").glob("*.md"))}
        copied = {Path(file).name: _digest(root / file) for file in names.values()}  # an unedited copy follows later releases
        (root / "prompts/project-field-guide.md").write_text("")
        write_json_atomic(root / "prompts.json", {"templates": names, "project_field_guide": "prompts/project-field-guide.md",
                                                  "copied": copied}, indent=2, newline=True)
        manifest = {"schema_version": 1, "files": {section: section + ".json" for section in sorted(SECTIONS)}}
        write_json_atomic(root / "config.json", manifest, indent=2, newline=True)
        load_manifest(root / "config.json")
        try:
            os.rename(root, directory)
        except OSError as error:
            if error.errno in (errno.EEXIST, errno.ENOTEMPTY) and directory.exists():
                raise FileExistsError(f"shared config destination already exists: {directory}") from None
            raise
    return directory / "config.json"


def validate_workflow(flow):
    """Check engine routing, reachability and the ownership boundary before dispatch."""
    from chain_engine import check, dead_ends

    errors = check(flow) + dead_ends(flow)
    nodes = flow["nodes"]
    pick_node = nodes.get("shared_pick_issue")
    if isinstance(pick_node, dict) and pick_node.get("do") == "shared_pick_issue":
        pick_routes = pick_node.get("next", {})
        if not isinstance(pick_routes, dict):
            pick_routes = {}
        for outcome, target in (
            ("unavailable", "CLAIMED"),
            ("unresolved", "RECOVERY-RETRY"),
            ("error", "ERROR"),
        ):
            if pick_routes.get(outcome) != target:
                errors.append(f"shared_pick_issue.{outcome} must route to {target}")
    for name in AGENT_RETRY_NODES:
        node = nodes.get(name)
        if isinstance(node, dict):
            routes = node.get("next", {})
            # A workflow saved before #612 has no such route; chain_engine.load_flow adds it.
            if not isinstance(routes, dict) or routes.get("machine_failure", "RECOVERY-RETRY") != "RECOVERY-RETRY":
                errors.append(f"{name}.machine_failure must route to RECOVERY-RETRY")
    for name, node in nodes.items():
        settings = node.get("settings", {})
        if not isinstance(settings, dict):
            errors.append(f"{name}.settings must be an object")
            continue
        if "enabled" in settings and type(settings["enabled"]) is not bool:
            errors.append(f"{name}.settings.enabled must be true or false")
    # These three nodes form the shared scheduler's public policy surface. Reject
    # unknown keys and values that the handlers cannot honor; otherwise an edit
    # can look effective while the scheduler continues using its fixed policy.
    intake_settings = {
        "shared_select": {
            "enabled", "prefer", "urgent_issue_preempts_lower_priority_pr", "urgent_issue_priorities",
            "stop_if_stopped", "respect_focus_and_pr_limits", "build_disabled_pr_fallback",
            "respect_no_build_before_issue_selection", "uncached_claim_scan",
            "retain_eligible_pr_candidate_while_checking_issue_priority",
            "explicit_resume_or_pr_run_still_requires_claim",
            "reconcile_pending_draft_pr_creation_intents_before_pr_claim",
        },
        "shared_pick_issue": {
            "enabled", "eligible_labels", "blocked_labels", "exclude_assigned", "exclude_existing_pr",
            "dependency_managed_label", "dependency_blocked_label",
            "respect_excluded_issues", "skip_previously_blocked_or_failed", "respect_build_error_cooldown",
            "priority_order", "tie_breakers", "existing_branch_policy", "respect_stop_and_no_build",
            "one_issue_per_selection", "retain_selected_pr_for_fallback",
            "fallback_to_retained_pr_when_no_urgent_issue_or_no_build_flips",
            "never_scout_or_idle_if_retained_eligible_pr_exists",
        },
        "shared_scout": {
            "enabled", "model_role", "prompt", "max_issues_per_run", "minimum_interval_seconds",
            "new_issue_labels", "deduplicate_issue_titles", "require_issue_title_and_body",
            "respect_stop_and_build_disabled", "can_create_issues_only_when_issue_building_enabled",
        },
    }
    for node_name, allowed in intake_settings.items():
        node = nodes.get(node_name)
        if node is None:
            continue
        settings = node.get("settings", {})
        if not isinstance(settings, dict):
            errors.append(f"{node_name}.settings must be an object")
            continue
        unknown = settings.keys() - allowed
        if unknown:
            errors.append(f"{node_name}.settings has unsupported keys: {', '.join(sorted(unknown))}")

    select = nodes.get("shared_select", {}).get("settings", {})
    if isinstance(select, dict):
        if select.get("prefer", "eligible_pull_request") != "eligible_pull_request":
            errors.append("shared_select.prefer must be 'eligible_pull_request'")
        if type(select.get("urgent_issue_preempts_lower_priority_pr", True)) is not bool:
            errors.append("shared_select.urgent_issue_preempts_lower_priority_pr must be true or false")
        for key in (
            "stop_if_stopped", "respect_focus_and_pr_limits", "respect_no_build_before_issue_selection",
            "uncached_claim_scan", "retain_eligible_pr_candidate_while_checking_issue_priority",
            "explicit_resume_or_pr_run_still_requires_claim",
            "reconcile_pending_draft_pr_creation_intents_before_pr_claim",
        ):
            if select.get(key, True) is not True:
                errors.append(f"shared_select.{key} must be true for the shared scheduler")
        if select.get("build_disabled_pr_fallback", "continue_eligible_pr_work_then_skip_issue_building") != \
                "continue_eligible_pr_work_then_skip_issue_building":
            errors.append("shared_select.build_disabled_pr_fallback must be 'continue_eligible_pr_work_then_skip_issue_building'")

    def label_list(settings, node_name, key, default=None, *, nonempty=False):
        value = settings.get(key, default)
        if (not isinstance(value, list) or (nonempty and not value)
                or any(not isinstance(item, str) or not item.strip() for item in value)
                or len({item.casefold() for item in value}) != len(value)):
            errors.append(f"{node_name}.{key} must list distinct nonempty label names")
            return None
        return value

    pick = nodes.get("shared_pick_issue", {}).get("settings", {})
    order = None
    if isinstance(pick, dict):
        eligible = label_list(pick, "shared_pick_issue", "eligible_labels",
                              ["bug", "status/ready-for-agent", "status/accepted"], nonempty=True)
        blocked = label_list(pick, "shared_pick_issue", "blocked_labels", [])
        managed_label = pick.get("dependency_managed_label", "status/dependency-managed")
        dependency_blocked_label = pick.get("dependency_blocked_label", "status/blocked-by-dependency")
        for key, value in (("dependency_managed_label", managed_label),
                           ("dependency_blocked_label", dependency_blocked_label)):
            if not isinstance(value, str) or not value.strip():
                errors.append(f"shared_pick_issue.{key} must be a nonempty string")
        if isinstance(managed_label, str) and managed_label.strip() \
                and isinstance(dependency_blocked_label, str) and dependency_blocked_label.strip():
            managed_key, dependency_blocked_key = managed_label.casefold(), dependency_blocked_label.casefold()
            if managed_key == dependency_blocked_key:
                errors.append("shared_pick_issue dependency-managed labels must be distinct")
            if eligible is not None and managed_key in {value.casefold() for value in eligible}:
                errors.append("shared_pick_issue.dependency_managed_label cannot be an eligible label")
            if eligible is not None and dependency_blocked_key in {value.casefold() for value in eligible}:
                errors.append("shared_pick_issue.dependency_blocked_label cannot be an eligible label")
            if blocked is not None and managed_key in {value.casefold() for value in blocked}:
                errors.append("shared_pick_issue.dependency_managed_label cannot be a blocked label")
            if blocked is not None and dependency_blocked_key in {value.casefold() for value in blocked}:
                errors.append("shared_pick_issue.dependency_blocked_label cannot be a blocked label")
        order = label_list(pick, "shared_pick_issue", "priority_order",
                           [f"priority/p{i}" for i in range(4)])
        ties = pick.get("tie_breakers", ["ready_for_agent", "bug", "oldest_issue_number"])
        if (not isinstance(ties, list) or any(not isinstance(item, str) or not item.strip() for item in ties)
                or len(ties) != len(set(ties))):
            errors.append("shared_pick_issue.tie_breakers must list distinct tie breakers")
            ties = None
        if eligible is not None and blocked is not None and {v.casefold() for v in eligible} & {v.casefold() for v in blocked}:
            errors.append("shared_pick_issue.eligible_labels and blocked_labels must not overlap")
        if ties is not None and any(item not in ("ready_for_agent", "bug", "oldest_issue_number") for item in ties):
            errors.append("unknown issue selection tie breaker")
        if pick.get("existing_branch_policy", "reconcile_existing_branch_and_claim") != \
                "reconcile_existing_branch_and_claim":
            errors.append("shared_pick_issue.existing_branch_policy must be 'reconcile_existing_branch_and_claim'")
        for key in ("exclude_assigned", "respect_excluded_issues", "skip_previously_blocked_or_failed",
                    "respect_build_error_cooldown"):
            if type(pick.get(key, True)) is not bool:
                errors.append(f"shared_pick_issue.{key} must be true or false")
        for key in ("respect_stop_and_no_build", "one_issue_per_selection", "retain_selected_pr_for_fallback",
                    "fallback_to_retained_pr_when_no_urgent_issue_or_no_build_flips",
                    "never_scout_or_idle_if_retained_eligible_pr_exists"):
            if pick.get(key, True) is not True:
                errors.append(f"shared_pick_issue.{key} must be true for the shared scheduler")
        # The general check above preserves this ownership invariant. Check exact
        # bool type here too so values like 1 do not pass by comparing equal to True.
        if type(pick.get("exclude_existing_pr", True)) is not bool or pick.get("exclude_existing_pr", True) is not True:
            errors.append("shared_pick_issue.exclude_existing_pr must be true")

    if isinstance(select, dict):
        urgent = label_list(select, "shared_select", "urgent_issue_priorities", ["priority/p0", "priority/p1"])
        if urgent is not None and isinstance(order, list) and not {v.casefold() for v in urgent} <= {v.casefold() for v in order}:
            errors.append("shared_select.urgent_issue_priorities must be included in shared_pick_issue.priority_order")

    scout = nodes.get("shared_scout", {}).get("settings", {})
    build = nodes.get("shared_build", {}).get("settings", {})
    if isinstance(build, dict) and "reproduction" in build:
        reproduction = build["reproduction"]
        if (not isinstance(reproduction, dict)
                or set(reproduction) - {"test_runs", "close_if_not_reproduced"}
                or type(reproduction.get("test_runs", 20)) is not int
                or not 1 <= reproduction.get("test_runs", 20) <= 100
                or type(reproduction.get("close_if_not_reproduced", False)) is not bool):
            errors.append("shared_build.reproduction requires test_runs from 1 to 100 and a boolean close_if_not_reproduced")
    if isinstance(build, dict) and "preflight" in build:
        preflight = build["preflight"]
        if (not isinstance(preflight, dict) or set(preflight) != {"enabled", "model_role", "prompt"}
                or type(preflight.get("enabled")) is not bool
                or not isinstance(preflight.get("model_role"), str)
                or preflight.get("model_role") not in ROLES
                or preflight.get("prompt") != "issue-preflight"):
            errors.append("shared_build.preflight must configure enabled, a model role, and the issue-preflight prompt")
    if isinstance(scout, dict):
        prompt = scout.get("prompt", "scout")
        if prompt != "scout":
            errors.append("shared_scout.prompt must be 'scout'")
        max_issues = scout.get("max_issues_per_run", 5)
        if type(max_issues) is not int or max_issues < 0:
            errors.append("shared_scout.max_issues_per_run must be a nonnegative integer")
        interval = scout.get("minimum_interval_seconds", 6 * 3600)
        valid_interval = is_finite_number(interval) and interval >= 0
        if not valid_interval:
            errors.append("shared_scout.minimum_interval_seconds must be finite and nonnegative")
        labels = label_list(scout, "shared_scout", "new_issue_labels", ["bug", "status/ready-for-agent"], nonempty=True)
        if labels is not None and {v.casefold() for v in labels} != {"bug", "status/ready-for-agent"}:
            errors.append("shared_scout.new_issue_labels must contain 'bug' and 'status/ready-for-agent'")
        for key in ("deduplicate_issue_titles", "require_issue_title_and_body", "respect_stop_and_build_disabled",
                    "can_create_issues_only_when_issue_building_enabled"):
            if scout.get(key, True) is not True:
                errors.append(f"shared_scout.{key} must be true for safe issue creation")

    if sum(n["do"] == "shared_claim" for n in nodes.values()) != 1:
        errors.append("workflow needs one shared claim step")
    if nodes.get(flow["start"], {}).get("do") != "stop_file":
        errors.append("shared intake must begin with a stop check")
    # A verifier can confirm only a claim the route has acquired. Handoff
    # retains issue ownership until the verified PR has restored its checkpoint.
    allowed = {
        "shared_select": {None}, "shared_scout": {None}, "shared_pick_issue": {None},
        "shared_candidate_reconcile": {None}, "shared_recover": {None},
        "shared_claim": {"selected"}, "shared_issue_verify": {"issue claim"},
        "shared_pr_verify": {"PR claim", "handoff claim"},
        "shared_restore": {"verified issue", "verified PR", "verified handoff"},
        "shared_reconcile": {"restored issue", "restored PR"},
        "shared_release_issue": {"restored handoff"},
        "shared_build": {"ready issue"}, "shared_handoff": {"ready issue"},
        "shared_join_active_pr": {"ready issue"},
        "shared_resume_dispatch": {"ready PR"},
    }
    transitions = {
        ("shared_candidate_reconcile", "ready"): "selected",
        ("shared_pick_issue", "picked"): "selected",
        ("shared_claim", "issue_acquired"): "issue claim", ("shared_recover", "issue"): "issue claim",
        ("shared_claim", "pr_acquired"): "PR claim", ("shared_recover", "pr"): "PR claim",
        ("shared_handoff", "pr_claim_established"): "handoff claim",
        ("shared_handoff", "pr_joined_active"): "ready issue",
        ("shared_issue_verify", "verified"): "verified issue",
        ("shared_reconcile", "issue_without_pr"): "ready issue",
        ("shared_reconcile", "issue_with_pr"): "ready issue",
        ("shared_reconcile", "pr_ready"): "ready PR", ("shared_release_issue", "released"): "ready PR",
    }
    if nodes.get(flow["start"], {}).get("next", {}).get("go") not in {
            n for n, step in nodes.items() if step["do"] == "shared_select"}:
        errors.append("the start check must lead to shared selection")
    visited = set()
    todo = [(flow["start"], None)]
    while todo:
        name, phase = todo.pop()
        if (name, phase) in visited or name not in nodes:
            continue
        visited.add((name, phase))
        node = nodes[name]
        handler = node["do"]
        permitted = allowed.get(handler, {"ready PR"})
        if name == flow["start"]:
            permitted = {None}
        if phase not in permitted:
            if handler == "shared_build":
                errors.append(f"{name}: reachable without a verified issue, restored checkpoint and PR reconciliation")
            else:
                errors.append(f"{name}: reached with {phase or 'no ownership'}; requires {', '.join(map(str, sorted(permitted, key=str)))}")
            continue
        for outcome, target in node["next"].items():
            if handler == "shared_pr_verify" and outcome == "verified":
                following = "verified handoff" if phase == "handoff claim" else "verified PR"
            elif handler == "shared_restore" and outcome in ("none", "restored"):
                following = phase.replace("verified", "restored")
            elif handler == "shared_resume_dispatch":
                following = "ready PR" if outcome != "unknown" else None
            elif handler == "shared_reconcile" and (
                    (phase == "restored issue" and outcome == "pr_ready")
                    or (phase == "restored PR" and outcome.startswith("issue_"))):
                errors.append(f"{name}: {phase} cannot produce {outcome}")
                continue
            elif handler in allowed:
                following = transitions.get((handler, outcome))
                if handler == "shared_build" and outcome == "pr_opened":
                    following = "ready issue"
            else:
                following = phase
            todo.append((target, following))
        if node.get("on_limit"):
            todo.append((node["on_limit"], phase))
    reached = {name for name, _ in visited}
    if missing := nodes.keys() - reached:
        errors.append(f"unreachable nodes: {', '.join(sorted(missing))}")
    if errors:
        raise ValueError("; ".join(dict.fromkeys(errors)))
