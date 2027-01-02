"""Declarative release migration planning, staged config compatibility probing, and comment-preserving TOML editing."""
from __future__ import annotations

import difflib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

VER_RE = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
KEY_PART_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def parse_version(tag: str) -> tuple[int, int, int] | None:
    match = VER_RE.fullmatch(str(tag or "").strip())
    return tuple(map(int, match.groups())) if match else None


def load_manifest(release_dir: Path) -> dict:
    """Load chain/migrations.json from a staged release; missing file means non-breaking with no entries."""
    path = Path(release_dir) / "chain" / "migrations.json"
    if not path.is_file():
        return {"schema_version": 1, "releases": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(f"could not read release migration manifest {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("releases", []), list):
        raise TypeError(f"release migration manifest {path} has an invalid structure")
    return {"schema_version": int(data.get("schema_version", 1)), "releases": list(data.get("releases", []))}


def _get_dotted(data: dict, dotted_key: str) -> tuple[bool, object]:
    cur: object = data
    for part in dotted_key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _read_toml_dict(config_path: Path | None) -> tuple[str, dict]:
    if config_path is None or not Path(config_path).is_file():
        return "", {}
    text = Path(config_path).read_text(encoding="utf-8")
    if Path(config_path).suffix.lower() == ".json":
        from .cli import shared_config_module
        sections, _, _, _ = shared_config_module().load_manifest(config_path)
        return text, sections["settings"]
    return text, tomllib.loads(text)


def probe_config(release_dir: Path, config_path: Path | None) -> str | None:
    """Run an isolated read-only load of config_path against the staged release's chain/config.py."""
    if config_path is None or not Path(config_path).is_file():
        return None
    chain_dir = Path(release_dir) / "chain"
    if not (chain_dir / "config.py").is_file():
        return None
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "chain_dir = Path(sys.argv[1])\n"
        "sys.path.insert(0, str(chain_dir))\n"
        "import config\n"
        "if hasattr(config, 'configure_standalone'):\n"
        "    config.configure_standalone()\n"
        "    if (chain_dir / 'flow.json').is_file() and hasattr(config, 'load_flow'):\n"
        "        config.load_flow()\n"
    )
    env = {
        k: v for k, v in os.environ.items()
        if k == "PR_CHAIN_MODELS_FILE" or not k.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_"))
    }
    env["PR_CHAIN_CONFIG"] = str(Path(config_path).resolve())
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script, str(chain_dir)],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"config compatibility check failed: {exc}"
    if proc.returncode == 0:
        return None
    detail = (proc.stderr or proc.stdout or f"exit status {proc.returncode}").strip()
    return detail.splitlines()[-1][:400] if detail else f"config validation exited with code {proc.returncode}"


def _valid_for_type(value: object, kind: str, options: list) -> bool:
    if kind == "boolean":
        return type(value) is bool
    if kind == "number":
        return type(value) in (int, float) and math.isfinite(value)
    if kind == "select":
        return isinstance(value, str) and value in options
    if kind == "list":
        return isinstance(value, list) and all(isinstance(x, (str, int, float, bool)) for x in value)
    return isinstance(value, str)


def _coerce_answer(raw: object, kind: str, options: list, required: bool) -> tuple[bool, object, str | None]:
    if raw is None or (isinstance(raw, str) and raw.strip() == "" and kind != "list"):
        if required:
            return False, None, "a value is required"
        return True, None, None
    if kind == "boolean":
        if type(raw) is bool:
            return True, raw, None
        if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
            return True, raw.strip().lower() == "true", None
        return False, None, "expected true or false"
    if kind == "number":
        if type(raw) is bool:
            return False, None, "expected a finite number"
        try:
            num = float(raw) if isinstance(raw, str) else raw
        except ValueError:
            return False, None, "expected a finite number"
        if type(num) not in (int, float) or not math.isfinite(num):
            return False, None, "expected a finite number"
        if isinstance(raw, str) and re.fullmatch(r"[+-]?\d+", raw.strip()):
            return True, int(raw.strip()), None
        return True, int(num) if isinstance(num, float) and num.is_integer() and not isinstance(raw, float) else num, None
    if kind == "select":
        val = str(raw).strip()
        if val not in options:
            return False, None, f"choose one of: {', '.join(options)}"
        return True, val, None
    if kind == "list":
        if isinstance(raw, list):
            items = [str(x).strip() for x in raw if str(x).strip()]
        elif isinstance(raw, str):
            items = [x.strip() for x in raw.split(",") if x.strip()]
        else:
            return False, None, "expected a list of values"
        if required and not items:
            return False, None, "at least one entry is required"
        return True, items, None
    val = str(raw)
    if required and not val.strip():
        return False, None, "a non-empty value is required"
    return True, val, None


def plan_migration(
    installed_version: str,
    target_version: str,
    release_dir: Path,
    config_path: Path | None = None,
) -> dict:
    """Evaluate all manifest releases in (installed, target] plus major-bump and live config probe checks."""
    manifest = load_manifest(release_dir)
    installed_tuple = parse_version(installed_version)
    target_tuple = parse_version(target_version)
    major_bump = bool(installed_tuple and target_tuple and target_tuple[0] > installed_tuple[0])

    try:
        _, cfg_data = _read_toml_dict(config_path)
        read_error = None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        cfg_data = {}
        read_error = f"could not parse existing config: {exc}"

    in_range = []
    for entry in manifest["releases"]:
        if not isinstance(entry, dict):
            continue
        ver = parse_version(str(entry.get("version") or ""))
        if ver is None or target_tuple is None:
            continue
        if (installed_tuple is None or ver > installed_tuple) and ver <= target_tuple:
            in_range.append((ver, entry))
    in_range.sort(key=lambda pair: pair[0])

    notes: list[str] = []
    summaries: list[str] = []
    changes: list[dict] = []
    features: list[dict] = []
    seen_changes: set[str] = set()
    seen_features: set[str] = set()
    manifest_breaking = False

    for _, rel in in_range:
        if rel.get("summary"):
            summaries.append(str(rel["summary"]).strip())
        for note in rel.get("notes") or []:
            text = str(note).strip()
            if text and text not in notes:
                notes.append(text)
        rel_changes = list(rel.get("changes") or [])
        if rel.get("breaking") is True:
            manifest_breaking = True
        for ch in rel_changes:
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("id") or ch.get("key") or ch.get("old_key") or "").strip()
            if not cid or cid in seen_changes:
                continue
            old_key = str(ch.get("old_key") or "").strip()
            key = str(ch.get("key") or "").strip()
            kind = str(ch.get("kind") or "required").strip()
            vtype = str(ch.get("type") or "string").strip()
            options = [str(o) for o in (ch.get("options") or [])]
            default = ch.get("default")
            required = bool(ch.get("required", kind != "remove"))
            when_present = bool(ch.get("when_present", False))
            old_present, old_val = _get_dotted(cfg_data, old_key) if old_key else (False, None)
            key_present, key_val = _get_dotted(cfg_data, key) if key else (False, None)

            if when_present:
                if old_key and not old_present:
                    continue
                if not old_key and key and not key_present:
                    continue
            elif (kind == "required" and key_present and _valid_for_type(key_val, vtype, options)) or (
                kind == "remove" and not (old_present or key_present)
            ):
                continue

            current_val = old_val if old_present else (key_val if key_present else None)
            if kind == "rename" and old_present and _valid_for_type(old_val, vtype, options):
                suggested = old_val
            elif key_present and _valid_for_type(key_val, vtype, options):
                suggested = key_val
            else:
                suggested = default
            is_breaking = bool(ch.get("breaking", True))
            if is_breaking:
                manifest_breaking = True
            seen_changes.add(cid)
            changes.append({
                "id": cid,
                "kind": kind,
                "breaking": is_breaking,
                "title": str(ch.get("title") or cid),
                "description": str(ch.get("description") or ""),
                "old_key": old_key or None,
                "key": key or None,
                "type": vtype,
                "options": options,
                "default": default,
                "required": required,
                "when_present": when_present,
                "current_value": current_val,
                "suggested_value": suggested,
            })

        for feat in rel.get("features") or []:
            if not isinstance(feat, dict):
                continue
            fid = str(feat.get("id") or feat.get("key") or "").strip()
            if not fid or fid in seen_features:
                continue
            fkey = str(feat.get("key") or "").strip()
            present, cur_val = _get_dotted(cfg_data, fkey) if fkey else (False, None)
            seen_features.add(fid)
            features.append({
                "id": fid,
                "title": str(feat.get("title") or fid),
                "description": str(feat.get("description") or ""),
                "key": fkey or None,
                "type": str(feat.get("type") or "boolean"),
                "options": [str(o) for o in (feat.get("options") or [])],
                "default": feat.get("default"),
                "current_value": cur_val if present else None,
                "configured": present,
            })

    config_error = read_error or probe_config(release_dir, config_path)
    breaking = bool(manifest_breaking or major_bump or config_error)
    return {
        "from_version": installed_version,
        "to_version": target_version,
        "breaking": breaking,
        "requires_action": breaking,
        "major_bump": major_bump,
        "summary": summaries[-1] if summaries else "",
        "notes": notes,
        "changes": changes,
        "features": features,
        "config_error": config_error,
        "config_path": str(config_path) if config_path else None,
    }


def _format_toml_value(value: object) -> str:
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) in (int, float):
        if not math.isfinite(value):
            raise ValueError(f"cannot serialize non-finite number {value!r} to TOML")
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_format_toml_value(v) for v in value) + "]"
    raise ValueError(f"unsupported TOML value type: {type(value).__name__}")


def _toml_equal(a: object, b: object) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(_toml_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_toml_equal(x, y) for x, y in zip(a, b))
    return a == b


def _split_key(dotted_key: str) -> tuple[str, str]:
    parts = [p.strip() for p in dotted_key.split(".")]
    if len(parts) < 2 or any(not KEY_PART_RE.fullmatch(p) for p in parts):
        raise ValueError(f"unsupported dotted config key: {dotted_key!r}")
    return ".".join(parts[:-1]), parts[-1]


def _toml_key_pattern(key: str) -> str:
    # _split_key validates each part. Quotes around a whole dotted path
    # would name one literal key rather than a sequence of tables.
    return r"[ \t]*\.[ \t]*".join(rf"(?:{part}|\"{part}\"|'{part}')" for part in key.split("."))


def _statement_match(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    # A table or assignment can also appear verbatim in a multiline value.
    # At a real statement boundary all preceding values are complete.
    for match in pattern.finditer(text):
        try:
            tomllib.loads(text[:match.start()])
        except tomllib.TOMLDecodeError:
            continue
        return match
    return None


def _find_table_span(text: str, section: str) -> tuple[int, int] | None:
    start = 0
    if section:
        pat = re.compile(rf"(?m)^[ \t]*\[[ \t]*{_toml_key_pattern(section)}[ \t]*\][ \t\r]*(?:#.*)?$")
        match = _statement_match(pat, text)
        if not match:
            return None
        start = match.end()
    next_tbl = _statement_match(re.compile(r"(?m)^[ \t]*\[\[?[^\]\n]+\]\]?[ \t\r]*(?:#.*)?$"), text[start:])
    end = start + next_tbl.start() if next_tbl else len(text)
    return start, end


def _setting_location(text: str, section: str, key: str) -> tuple[tuple[int, int] | None, str]:
    """Find the table and relative assignment name, including dotted-key tables."""
    span = _find_table_span(text, section)
    if span is not None:
        return span, key

    # An assignment like repo.slug defines repo in its enclosing table.
    # Add repo.checkout there too: a later [repo] would redefine the table.
    parts = section.split(".")
    for split in reversed(range(len(parts))):
        span = _find_table_span(text, ".".join(parts[:split]))
        if span is None:
            continue
        start, end = span
        prefix = ".".join(parts[split:])
        # Resolve the local path structurally: text in a multiline string
        # can look exactly like a dotted assignment.
        try:
            local = tomllib.loads(text[start:end])
        except tomllib.TOMLDecodeError:
            continue
        _, table = _get_dotted(local, prefix)
        if isinstance(table, dict):
            return span, f"{prefix}.{key}"
    return None, key


def _set_nested(mapping: dict, dotted_key: str, value: object) -> None:
    parts = dotted_key.split(".")
    cur = mapping
    for part in parts[:-1]:
        nxt = cur.get(part)
        if nxt is None:
            nxt = {}
            cur[part] = nxt
        elif not isinstance(nxt, dict):
            raise ValueError(f"cannot set {dotted_key}: {part!r} is not a TOML table")
        cur = nxt
    cur[parts[-1]] = value


def _del_nested(mapping: dict, dotted_key: str) -> None:
    parts = dotted_key.split(".")
    cur: object = mapping
    for part in parts[:-1]:
        if not isinstance(cur, dict) or part not in cur:
            return
        cur = cur[part]
    if isinstance(cur, dict):
        cur.pop(parts[-1], None)


def edit_toml_text(
    original: str,
    *,
    set_values: dict[str, object] | None = None,
    remove_keys: list[str] | tuple[str, ...] = (),
) -> str:
    """Update or remove dotted section.key settings while preserving comments and formatting; fail closed on any surprise."""
    set_values = dict(set_values or {})
    remove_list = list(remove_keys or ())
    try:
        before = tomllib.loads(original) if original.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"cannot parse existing TOML: {exc}") from exc

    expected = json.loads(json.dumps(before))
    for rkey in remove_list:
        _split_key(rkey)
        _del_nested(expected, rkey)
    for dkey, val in set_values.items():
        _split_key(dkey)
        _set_nested(expected, dkey, val)

    updated = original
    # Renames remove the old key before setting the new one. Both operations
    # must resolve dotted tables and skip whole multiline values the same way.
    edits = [(key, None, True) for key in remove_list]
    edits.extend((key, value, False) for key, value in set_values.items())
    for dkey, val, removing in edits:
        section, key = _split_key(dkey)
        span, key = _setting_location(updated, section, key)
        formatted = "" if removing else f"{key} = {_format_toml_value(val)}"
        if span is not None:
            start, end = span
            block = updated[start:end]
            key_re = re.compile(rf"(?m)^([ \t]*){_toml_key_pattern(key)}[ \t]*=([^\r\n]*)")
            match = _statement_match(key_re, block)
            if match:
                value_start = match.start(2)
                i = value_start
                quote = None
                brackets = 0
                comment_start = None
                while i < len(block):
                    if quote:
                        if quote.startswith('"') and block[i] == "\\":
                            i += 2
                            continue
                        if block.startswith(quote, i):
                            i += len(quote)
                            if len(quote) == 3:
                                while i < len(block) and block[i] == quote[0]:
                                    i += 1
                            quote = None
                            continue
                    elif block[i] in "\"'":
                        quote = block[i] * (3 if block.startswith(block[i] * 3, i) else 1)
                        i += len(quote)
                        continue
                    elif block[i] in "[{":
                        brackets += 1
                    elif block[i] in "]}" and brackets:
                        brackets -= 1
                    elif block[i] == "#":
                        if not brackets:
                            comment_start = i
                            while comment_start > match.start(2) and block[comment_start - 1] in " \t":
                                comment_start -= 1
                            break
                        while i < len(block) and block[i] not in "\r\n":
                            i += 1
                        continue
                    elif block[i] in "\r\n" and not brackets:
                        break
                    i += 1

                if removing:
                    newline = block.find("\n", i)
                    block = block[:match.start()] + (block[newline + 1:] if newline >= 0 else "")
                elif comment_start is not None:
                    block = (
                        block[:match.start()]
                        + f"{match.group(1)}{formatted}{block[comment_start:i]}"
                        + block[i:]
                    )
                else:
                    block = block[:match.start()] + f"{match.group(1)}{formatted}" + block[i:]
            elif not removing:
                suffix = "" if block.endswith("\n") or not block else "\n"
                if block.strip():
                    content = block.rstrip("\r\n")
                    trailing = block[len(content):]
                    newline = "\r\n" if "\r\n" in block else "\n"
                    block = content + newline + formatted + (trailing or newline)
                else:
                    block = "\n" + formatted + suffix + ("\n" if not suffix else "")
            updated = updated[:start] + block + updated[end:]
        elif not removing:
            prefix = updated.rstrip() + "\n\n" if updated.strip() else ""
            updated = prefix + f"[{section}]\n{formatted}\n"

    try:
        after = tomllib.loads(updated) if updated.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"cannot safely edit TOML without syntax errors: {exc}") from exc
    if not _toml_equal(after, expected):
        raise ValueError("cannot safely update TOML without altering unrelated settings; edit pr-chain.toml manually")
    return updated


def preview_migration(
    installed_version: str,
    target_version: str,
    release_dir: Path,
    config_path: Path | None,
    answers: dict | None = None,
    *,
    raw_toml: str | None = None,
) -> dict:
    """Validate migration answers, generate TOML diff, and run staged config probe on a temp file."""
    plan = plan_migration(installed_version, target_version, release_dir, config_path)
    original = Path(config_path).read_text(encoding="utf-8") if config_path and Path(config_path).is_file() else ""
    if config_path and Path(config_path).suffix.lower() == ".json":
        reason = "This release migration edits TOML. Apply the listed settings to the shared JSON sections and validate the manifest."
        return {"valid": False, "errors": {"_config": reason}, "config_error": reason,
                "diff": "", "new_text": original, "plan": plan}
    answers = dict(answers or {})
    errors: dict[str, str] = {}

    if raw_toml is not None:
        try:
            tomllib.loads(raw_toml)
        except tomllib.TOMLDecodeError as exc:
            return {
                "valid": False,
                "errors": {"raw_toml": f"TOML syntax error: {exc}"},
                "config_error": str(exc),
                "diff": "",
                "new_text": raw_toml,
                "plan": plan,
            }
        new_text = raw_toml
    else:
        set_values: dict[str, object] = {}
        remove_keys: list[str] = []
        for ch in plan["changes"]:
            cid = ch["id"]
            key = ch.get("key")
            old_key = ch.get("old_key")
            if ch["kind"] == "remove":
                if old_key:
                    remove_keys.append(old_key)
                elif key:
                    remove_keys.append(key)
                continue
            raw = answers.get(cid, answers.get(key) if key else None)
            if raw is None and ch.get("suggested_value") is not None and cid not in answers and (not key or key not in answers):
                raw = ch["suggested_value"]
            ok, parsed, err = _coerce_answer(raw, ch["type"], ch.get("options") or [], ch.get("required", True))
            if not ok:
                errors[cid] = err or "invalid value"
                continue
            if old_key and old_key != key:
                remove_keys.append(old_key)
            if key and parsed is not None:
                set_values[key] = parsed

        for feat in plan["features"]:
            fid = feat["id"]
            fkey = feat.get("key")
            if fid not in answers and (not fkey or fkey not in answers):
                continue
            raw = answers.get(fid, answers.get(fkey) if fkey else None)
            ok, parsed, err = _coerce_answer(raw, feat["type"], feat.get("options") or [], False)
            if not ok:
                errors[fid] = err or "invalid value"
                continue
            if fkey and parsed is not None:
                set_values[fkey] = parsed

        if errors:
            return {"valid": False, "errors": errors, "config_error": plan.get("config_error"), "diff": "", "new_text": original, "plan": plan}

        try:
            new_text = edit_toml_text(original, set_values=set_values, remove_keys=remove_keys) if (set_values or remove_keys) else original
        except ValueError as exc:
            return {"valid": False, "errors": {"_config": str(exc)}, "config_error": str(exc), "diff": "", "new_text": original, "plan": plan}

    diff_lines = list(difflib.unified_diff(
        original.splitlines(keepends=True),
        new_text.splitlines(keepends=True),
        fromfile="pr-chain.toml (current)",
        tofile=f"pr-chain.toml ({target_version})",
    ))
    diff_text = "".join(diff_lines)

    config_error = None
    if config_path is not None:
        with tempfile.TemporaryDirectory(prefix="pr-chain-mig-probe-") as tmp:
            probe_file = Path(tmp) / "pr-chain.toml"
            probe_file.write_text(new_text, encoding="utf-8")
            config_error = probe_config(release_dir, probe_file)

    valid = not errors and config_error is None
    return {
        "valid": valid,
        "errors": errors,
        "config_error": config_error,
        "diff": diff_text,
        "new_text": new_text,
        "plan": plan,
    }


def apply_migration(
    installed_version: str,
    target_version: str,
    release_dir: Path,
    config_path: Path,
    answers: dict | None = None,
    *,
    raw_toml: str | None = None,
) -> dict:
    """Validate, back up pr-chain.toml, and atomically write the migrated configuration."""
    config_path = Path(config_path).expanduser()
    preview = preview_migration(installed_version, target_version, release_dir, config_path, answers, raw_toml=raw_toml)
    if not preview["valid"]:
        detail = preview.get("config_error") or "; ".join(f"{k}: {v}" for k, v in preview["errors"].items())
        raise ValueError(f"config migration validation failed: {detail}")

    original = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    mode = stat.S_IMODE(config_path.stat().st_mode) if config_path.is_file() else 0o600
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = config_path.with_name(f"{config_path.name}.bak.{stamp}")
    suffix = 1
    while backup.exists():
        backup = config_path.with_name(f"{config_path.name}.bak.{stamp}-{suffix}")
        suffix += 1
    config_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(original)
    os.chmod(backup, mode)

    target_path = config_path.resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(f"{target_path.name}.{os.getpid()}.mig.tmp")
    fd_tmp = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd_tmp, "w", encoding="utf-8") as fh:
        fh.write(preview["new_text"])
    os.chmod(tmp, mode)
    os.replace(tmp, target_path)
    return {
        "backup": str(backup),
        "diff": preview["diff"],
        "config_path": str(config_path),
    }
