"""Plan-first per-issue spend budgets."""
import re

DEFAULTS = {
    "sizes": {
        "small": {"usd": 2.0, "tokens": 100_000},
        "medium": {"usd": 10.0, "tokens": 500_000},
        "large": {"usd": 25.0, "tokens": 1_250_000},
        "extra_large": {"usd": 50.0, "tokens": 2_500_000},
        "extra_extra_large": {"usd": 100.0, "tokens": 5_000_000},
    },
    "tags": {"ui": {"steps": 1}, "tests:shallow": {"steps": -1}, "tests:normal": {"steps": 0},
             "tests:deep": {"steps": 2}, "tests:extra_deep": {"steps": 3}, "tests:extra_extra_large": {"steps": 4}},
    "overrides": {},
}

SIZE_ORDER = ("small", "medium", "large", "extra_large", "extra_extra_large")
ACCEPTANCE = re.compile(r"^\s*[-*+]\s+\S", re.MULTILINE)
FILE = re.compile(r"(?<![\w.-])(?:[\w.-]+/)*[\w.-]+\.[A-Za-z0-9_-]+(?=$|[\s,;:`])", re.MULTILINE)
TAG_LINE = re.compile(r"(?im)^\s*(?:effort|tags?)\s*:\s*([^\n]+)")


def acceptance_count(body):
    lines = (body or "").splitlines()
    sections, current = [], None
    for line in lines:
        heading = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            current = bool(re.search(r"acceptance|done when", heading.group(1), re.IGNORECASE))
            if current:
                sections.append([])
        elif current and ACCEPTANCE.match(line):
            sections[-1].append(line)
    if sections:
        return sum(map(len, sections))
    return len(ACCEPTANCE.findall(body or ""))


def effort_tags(body, settings):
    known = set(DEFAULTS["tags"]) | set(settings.get("tags", {}))
    return sorted({tag for line in TAG_LINE.findall(body or "") for tag in known
                   if re.search(rf"(?<![\w:-]){re.escape(tag)}(?![\w:-])", line)})


def estimate(body, settings=None):
    settings = settings or DEFAULTS
    tags_setting = {**DEFAULTS["tags"], **settings.get("tags", {})}
    sizes_setting = {**DEFAULTS["sizes"], **settings.get("sizes", {})}
    bullets = acceptance_count(body)
    files = sorted(set(FILE.findall(body or "")))
    tags = effort_tags(body, settings)
    score = bullets + len(files) + sum(tags_setting.get(tag, {}).get("steps", 0) for tag in tags)
    index = min(len(SIZE_ORDER) - 1, max(0, (score - 1) // 2))
    size = SIZE_ORDER[index]
    amount = {**DEFAULTS["sizes"][size], **sizes_setting.get(size, {})}
    return {"size": size, "kind": "estimate", "usd": amount["usd"], "tokens": amount["tokens"],
            "basis": {"acceptance_items": bullets, "files": len(files), "tags": tags}}


def resolve(estimate_size, override, settings=None):
    settings = settings or DEFAULTS
    size = override or estimate_size
    if not size:
        return None
    if size not in SIZE_ORDER:
        raise ValueError(f"unknown issue size: {size}")
    amount = {**DEFAULTS["sizes"][size], **settings.get("sizes", {}).get(size, {})}
    return {"size": size, "kind": "override" if override else "estimate", "usd": amount["usd"], "tokens": amount["tokens"]}


def at_boundary(spent, budget, remaining):
    if spent is None or budget is None or spent <= budget:
        return None
    return {"stop": True, "spent": spent, "budget": budget, "remaining": remaining}


def actual_cost(values):
    values = list(values)
    if any(value is None for value in values):
        return None
    return round(sum(values), 4)
