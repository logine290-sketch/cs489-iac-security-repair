"""Turn the records of one run into numbers. Standard library only, because the
summary Lambda uses the same code as the report."""
from __future__ import annotations

from statistics import mean


def percent(part: int, whole: int) -> float:
    return round(100 * part / whole, 2) if whole else 0.0


def summarise(records: list[dict]) -> dict:
    total = len(records)
    verdicts = [r["verdict"] for r in records]
    verified = sum(v["verified"] for v in verdicts)
    removed = sum(v["finding_fixed"] for v in verdicts)
    scanner_only = sum(bool(v.get("target_removed")) for v in verdicts)
    return {
        "findings": total,
        "verified_fixes": verified,
        "verified_fix_rate": percent(verified, total),
        "finding_removed_rate": percent(removed, total),
        "scanner_only_rate": percent(scanner_only, total),
        "invalid_code": sum(not v.get("parses") for v in verdicts),
        "resource_deleted": sum(bool(v.get("parses")) and not v.get("resource_kept") for v in verdicts),
        "suppression_added": sum(bool(v.get("parses")) and not v.get("no_suppression") for v in verdicts),
        "repairs_with_validate_errors": sum(bool(v.get("new_validate_errors")) for v in verdicts),
        "new_findings": sum(len(v.get("new_findings") or []) for v in verdicts),
        "escalated": sum(r["status"] == "escalated" for r in records),
        "errors": sum(r["status"] == "error" for r in records),
        "mean_steps": round(mean(r["steps"] for r in records), 2) if records else 0,
        "mean_seconds": round(mean(r["repair_seconds"] for r in records), 2) if records else 0,
        "input_tokens": sum(r["usage"]["input_tokens"] for r in records),
        "output_tokens": sum(r["usage"]["output_tokens"] for r in records),
    }
