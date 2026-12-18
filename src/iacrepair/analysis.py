"""Looks behind the fix rate: why repairs fail, their side effects and invented values.

Called by report.py; the result is the "details" part of results/summary/comparison.json.
"""
from __future__ import annotations

import re
from collections import Counter
from difflib import ndiff

# Values that a model makes up when it does not know the real one: sample names, account numbers and IDs.
INVENTED = re.compile(r'"[^"]*(dummy|example|placeholder|changeme|your[-_]|12345|arn:aws:[^"]*:\d{12}:)[^"]*"', re.I)


def invented_value(original: str, repaired: str) -> str | None:
    """The first added line with a made-up value that the original code did not contain."""
    for line in ndiff(original.splitlines(), repaired.splitlines()):
        found = INVENTED.search(line) if line.startswith("+ ") else None
        if found and found.group(1).lower() not in original.lower():
            return line[2:].strip()
    return None


def _run_details(records: list[dict], original: dict[str, str]) -> dict:
    verified = [r for r in records if r["verdict"]["verified"]]
    lines = {r["id"]: invented_value(original[r["id"]], r["code"]) for r in verified}
    errors = Counter(e.split(":")[0].split(" \"")[0] for r in records for e in r["verdict"].get("new_validate_errors") or [])
    side_effects = Counter(f.split()[0] for r in records for f in r["verdict"].get("new_findings") or [])
    return {
        "findings_with_side_effects": sum(bool(r["verdict"].get("new_findings")) for r in records),
        "verified_without_side_effects": sum(not r["verdict"]["new_findings"] for r in verified),
        "verified_with_invented_value": {key: line for key, line in lines.items() if line},
        "validate_errors": dict(errors.most_common(8)),
        "new_findings_by_rule": dict(side_effects.most_common(8)),
        "escalated_rules": dict(Counter(r["rule_id"] for r in records if r["status"] == "escalated").most_common()),
        "steps": dict(sorted(Counter(r["steps"] for r in records).items())),
    }


def details(runs: dict[str, list[list[dict]]], findings: list[dict]) -> dict:
    original = {f["id"]: f["code"] for f in findings}
    solved = {m: Counter(r["id"] for records in items for r in records if r["verdict"]["verified"]) for m, items in runs.items()}
    count = len(runs["baseline"])
    ids = [r["id"] for r in runs["baseline"][0]]
    majority = {m: {i for i in ids if 2 * solved[m][i] > count} for m in runs}
    by_rule = lambda keys: dict(Counter(":".join(i.split(":")[1:3]) for i in keys).most_common(12))
    base, agent = majority["baseline"], majority["proposed"]
    return {
        "per_run": {m: [_run_details(records, original) for records in items] for m, items in runs.items()},
        "same_result_in_every_run": {m: sum(solved[m][i] in (0, count) for i in ids) for m in runs},
        "solved_in_most_runs": {"both": len(base & agent), "only_agent": len(agent - base), "only_baseline": len(base - agent),
                                "neither": len(set(ids) - base - agent)},
        "rules_only_agent": by_rule(agent - base), "rules_only_baseline": by_rule(base - agent),
        "rules_neither": by_rule(set(ids) - base - agent),
    }