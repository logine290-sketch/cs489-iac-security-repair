"""Run one approach over one split of the dataset. Runs on the EC2 worker.

    python -m iacrepair.experiment --method baseline --run 1
    python -m iacrepair.experiment --method proposed --run 1

Input is read from S3 and results are written to S3:
    results/<method>/run<N>/results.jsonl   one line per finding
    results/<method>/run<N>/meta.json       settings, versions and timing
An interrupted run continues from results/<method>/run<N>/partial.jsonl.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import subprocess
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from . import agent, baseline, config, dataset, s3io
from .llm import Usage
from .verify import check_repair, prepare_validation

METHODS = {"baseline": baseline.repair, "proposed": agent.repair}
WORK_DIR = Path(os.environ.get("IACREPAIR_WORK", "/var/lib/iacrepair"))
log = logging.getLogger("iacrepair")
roots: dict[str, Path] = {}


def start_process() -> None:
    roots.update(dataset.load_sources(WORK_DIR / "src"))


def start_worker() -> None:
    s3io.new_connection()
    start_process()


def run_one(method: str, finding: dict) -> dict:
    root, usage, started = roots[finding["project"]], Usage(), time.monotonic()
    record = {"id": finding["id"], "project": finding["project"], "scanner": finding["scanner"],
              "rule_id": finding["rule_id"], "resource": finding["resource"]}
    try:
        result = METHODS[method](finding, root, usage)
        record["repair_seconds"] = round(time.monotonic() - started, 3)
        verdict = check_repair(root, finding, result.code)
        record.update(status=result.status, steps=result.steps, note=result.note, code=result.code,
                      verdict=verdict.to_dict())
    except Exception as error:  # keep the run going; the failure counts against the method
        record.setdefault("repair_seconds", round(time.monotonic() - started, 3))
        record.update(status="error", steps=0, note=f"{type(error).__name__}: {error}"[:500], code="",
                      verdict={"verified": False, "finding_fixed": False})
    record["usage"] = asdict(usage)
    return record


def metadata(path: str) -> str:
    """EC2 instance metadata (IMDSv2); proves in meta.json which instance ran the experiment."""
    try:
        base = "http://169.254.169.254/latest/"
        request = urllib.request.Request(base + "api/token", method="PUT",
                                         headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        token = urllib.request.urlopen(request, timeout=1).read().decode()
        request = urllib.request.Request(base + "meta-data/" + path, headers={"X-aws-ec2-metadata-token": token})
        return urllib.request.urlopen(request, timeout=1).read().decode()
    except OSError:
        return "not on EC2"


def _version(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=60).stdout.strip().splitlines()[0]
    except (OSError, IndexError, subprocess.TimeoutExpired):
        return "not installed"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--method", choices=METHODS, required=True)
    parser.add_argument("--run", type=int, default=1)
    parser.add_argument("--split", choices=["dev", "test"], default="test")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--limit", type=int, default=0, help="use only the first N findings")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    log.setLevel(logging.INFO)  # only this program's own lines, not those of Checkov and boto3

    folder = args.method if args.split == "test" else f"dev/{config.MODEL_ID.replace(':', '-')}/{args.method}"
    prefix = f"results/{folder}/run{args.run}"
    findings = s3io.get_json(f"processed/{args.split}_findings.json")
    findings = findings[:args.limit] if args.limit else findings

    start_process()
    for project, file in sorted({(f["project"], f["file"]) for f in findings}):
        prepare_validation(roots[project], Path(file).parent.as_posix())

    done: dict[str, dict] = {}
    if s3io.exists(f"{prefix}/partial.jsonl"):
        lines = s3io.get_bytes(f"{prefix}/partial.jsonl").decode("utf-8").splitlines()
        done = {r["id"]: r for r in map(json.loads, lines) if r["status"] != "error"}
    todo = [f for f in findings if f["id"] not in done]
    log.info("start method=%s run=%d split=%s model=%s findings=%d already_done=%d workers=%d",
             args.method, args.run, args.split, config.MODEL_ID, len(findings), len(done), args.workers)

    def save(name: str) -> None:
        body = "\n".join(json.dumps(done[f["id"]]) for f in findings if f["id"] in done)
        s3io.put_bytes(f"{prefix}/{name}", body.encode("utf-8"), "application/x-ndjson")

    started, started_at = time.monotonic(), datetime.now(timezone.utc).isoformat(timespec="seconds")
    with ProcessPoolExecutor(args.workers, initializer=start_worker) as pool:
        futures = [pool.submit(run_one, args.method, finding) for finding in todo]
        for number, future in enumerate(as_completed(futures), 1):
            record = future.result()
            done[record["id"]] = record
            log.info("%d/%d method=%s run=%d verified=%s status=%s steps=%d seconds=%.1f %s %s", number, len(todo),
                     args.method, args.run, record["verdict"]["verified"], record["status"], record["steps"],
                     record["repair_seconds"], record["rule_id"], record["resource"])
            if record["status"] == "error":
                log.error("failed %s: %s", record["id"], record["note"])
            if number % 20 == 0:
                save("partial.jsonl")

    wall = time.monotonic() - started
    save("partial.jsonl")
    s3io.put_json(f"{prefix}/meta.json", {
        "method": args.method, "run": args.run, "split": args.split, "model": config.MODEL_ID,
        "temperature": config.TEMPERATURE, "max_tokens": config.MAX_TOKENS, "max_agent_steps": config.MAX_AGENT_STEPS,
        "findings": len(findings), "resumed_findings": len(findings) - len(todo), "workers": args.workers,
        "wall_seconds": round(wall, 1), "started_at": started_at, "region": config.REGION,
        "instance_id": metadata("instance-id"), "instance_type": metadata("instance-type"),
        "ami_id": metadata("ami-id"), "availability_zone": metadata("placement/availability-zone"),
        "python": platform.python_version(), "checkov": _version("checkov", "--version"),
        "trivy": _version("trivy", "--version"), "terraform": _version("terraform", "-version"),
        "aws_provider": config.AWS_PROVIDER_VERSION,
    })
    save("results.jsonl")  # written last: this object triggers the summary Lambda
    verified = sum(r["verdict"]["verified"] for r in done.values())
    log.info("finished method=%s run=%d verified=%d/%d wall_seconds=%.0f", args.method, args.run,
             verified, len(findings), wall)


if __name__ == "__main__":
    main()
