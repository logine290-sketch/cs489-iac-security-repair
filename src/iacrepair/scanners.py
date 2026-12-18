"""Run Checkov and Trivy over a Terraform directory and return uniform findings."""
from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from .hcl import HclError, address_at_line, normalise_address


@dataclass(frozen=True)
class Finding:
    scanner: str
    rule_id: str
    title: str
    severity: str
    file: str       # path relative to the scanned directory, with forward slashes
    resource: str   # for example aws_s3_bucket.data
    start_line: int
    end_line: int
    guideline: str

    @property
    def key(self) -> tuple[str, str, str, str]:
        return self.scanner, self.rule_id, self.file, self.resource

    def to_dict(self) -> dict:
        return asdict(self)


def _relative(path: str) -> str:
    return path.replace("\\", "/").lstrip("/")


def scan_checkov(root: Path) -> list[Finding]:
    # Checkov runs inside this process: starting its CLI for every check costs seconds.
    os.environ.setdefault("LOG_LEVEL", "ERROR")
    root = root.resolve()
    from checkov.runner_filter import RunnerFilter
    from checkov.terraform.runner import Runner

    logging.getLogger("checkov").setLevel(logging.ERROR)
    result = Runner().run(
        root_folder=str(root),
        runner_filter=RunnerFilter(framework=["terraform"], download_external_modules=False),
    )
    reports = result if isinstance(result, list) else [result]
    return [
        Finding(
            scanner="checkov",
            rule_id=record.check_id,
            title=record.check_name,
            severity=getattr(record.severity, "name", None) or "NOT PROVIDED",
            # record.file_path drops the folder for some rules, so use the absolute path.
            file=Path(record.file_abs_path).resolve().relative_to(root).as_posix(),
            resource=normalise_address(record.resource),
            start_line=record.file_line_range[0],
            end_line=record.file_line_range[1],
            guideline=record.guideline or "",
        )
        for report in reports
        for record in report.failed_checks
    ]


def _trivy_resource(root: Path, file: str, cause: dict) -> str:
    """Inside modules Trivy names only the module, so find the resource by its line number."""
    address = normalise_address(cause.get("Resource", ""))
    if address and not address.startswith("module."):
        return address
    try:
        found = address_at_line((root / file).read_text(encoding="utf-8"), cause.get("StartLine", 0))
    except (OSError, HclError):
        found = None
    return found or address


def scan_trivy(root: Path) -> list[Finding]:
    command = ["trivy", "config", "--quiet", "--format", "json", "--skip-check-update",
               "--misconfig-scanners", "terraform", str(root)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=180)
    if done.returncode != 0:
        raise RuntimeError(f"trivy failed: {done.stderr.strip()[-400:]}")
    findings = []
    for result in json.loads(done.stdout or "{}").get("Results") or []:
        for item in result.get("Misconfigurations") or []:
            if item.get("Status", "FAIL") != "FAIL":
                continue
            cause = item.get("CauseMetadata") or {}
            findings.append(Finding(
                scanner="trivy",
                rule_id=item["ID"],
                title=item["Title"],
                severity=item.get("Severity", "UNKNOWN"),
                file=_relative(result["Target"]),
                resource=_trivy_resource(root, _relative(result["Target"]), cause),
                start_line=cause.get("StartLine", 0),
                end_line=cause.get("EndLine", 0),
                guideline=item.get("Resolution", ""),
            ))
    return findings


SCANNERS = {"checkov": scan_checkov, "trivy": scan_trivy}


def scan(scanner: str, root: Path) -> list[Finding]:
    return SCANNERS[scanner](Path(root))
