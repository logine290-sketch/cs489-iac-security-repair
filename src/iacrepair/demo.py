"""Background job behind the web page: repair one finding and store the outcome in S3.

    python -m iacrepair.demo --prepare                         once, when a web server starts
    python -m iacrepair.demo <job id> <baseline|proposed> <finding id>
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import experiment, s3io
from .verify import prepare_validation


def job_key(job: str) -> str:
    return f"results/demo/{job}.json"


def prepare() -> None:
    experiment.start_process()
    findings = s3io.get_json("processed/test_findings.json")
    for project, module in sorted({(f["project"], Path(f["file"]).parent.as_posix()) for f in findings}):
        prepare_validation(experiment.roots[project], module)


def run(job: str, method: str, finding_id: str) -> None:
    experiment.start_process()
    finding = next(f for f in s3io.get_json("processed/test_findings.json") if f["id"] == finding_id)
    record = experiment.run_one(method, finding)
    s3io.put_json(job_key(job), {"state": "done", "method": method, "before": finding["code"], **record})


if __name__ == "__main__":
    prepare() if sys.argv[1] == "--prepare" else run(*sys.argv[1:4])
