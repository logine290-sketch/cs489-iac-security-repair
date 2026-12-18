"""Build the dataset and store it in S3. Runs as a container on ECS Fargate.

    python -m iacrepair.dataset

raw/        the two benchmark archives (pinned commits) and the raw scanner output
processed/  cleaned findings, the dev/test split and dataset statistics
"""
from __future__ import annotations

import hashlib
import io
import json
import random
import tempfile
import urllib.request
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from . import config, s3io
from .hcl import HclError, find_block
from .scanners import SCANNERS, Finding, scan


def download_sources() -> dict:
    """Fetch each pinned benchmark from GitHub and store the archive in raw/."""
    manifest = {}
    for name, source in config.SOURCES.items():
        url = f"https://codeload.github.com/{source['repo']}/zip/{source['commit']}"
        with urllib.request.urlopen(url, timeout=120) as response:
            archive = response.read()
        s3io.put_bytes(f"raw/sources/{name}.zip", archive, "application/zip")
        manifest[name] = {**source, "bytes": len(archive), "sha256": hashlib.sha256(archive).hexdigest()}
    s3io.put_json("raw/sources/manifest.json", manifest)
    return manifest


def load_sources(directory: Path) -> dict[str, Path]:
    """Unpack the archives from S3 and return the Terraform root of each benchmark."""
    roots = {}
    for name, source in config.SOURCES.items():
        target = directory / name
        if not target.exists():
            with zipfile.ZipFile(io.BytesIO(s3io.get_bytes(f"raw/sources/{name}.zip"))) as archive:
                archive.extractall(target)
        top = next(p for p in target.iterdir() if p.is_dir())
        roots[name] = (top / source["root"]).resolve()
    return roots


def clean(project: str, root: Path, findings: list[Finding], dropped: Counter) -> list[dict]:
    """One record per problem: attach the code block, drop duplicates and blockless findings."""
    records, seen = [], set()
    for finding in sorted(findings, key=lambda f: (f.file, f.start_line, f.rule_id)):
        if finding.key in seen:
            dropped["duplicate"] += 1
            continue
        seen.add(finding.key)
        try:
            block = find_block((root / finding.file).read_text(encoding="utf-8"), finding.resource)
        except (OSError, HclError):
            block = None
        if block is None or block.kind != "resource":
            dropped["no resource block"] += 1
            continue
        identity = f"{project}:{finding.scanner}:{finding.rule_id}:{finding.file}:{finding.resource}"
        records.append({"id": identity, "project": project, **finding.to_dict(), "code": block.text})
    return records


def split(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Dev/test split by resource, so no resource is used for both tuning and testing."""
    groups = defaultdict(list)
    for record in records:
        groups[(record["project"], record["file"], record["resource"])].append(record)
    keys = sorted(groups)
    random.Random(config.SEED).shuffle(keys)
    dev, test = [], []
    for key in keys:
        (dev if len(dev) < config.DEV_SHARE * len(records) else test).extend(groups[key])
    return sorted(dev, key=lambda r: r["id"]), sorted(test, key=lambda r: r["id"])


def build(roots: dict[str, Path], scanners=tuple(SCANNERS)) -> tuple[list[dict], dict, dict]:
    records, raw, dropped = [], {}, Counter()
    for project, root in roots.items():
        for scanner in scanners:
            findings = scan(scanner, root)
            raw[f"{scanner}_{project}"] = [f.to_dict() for f in findings]
            records += clean(project, root, findings, dropped)
    stats = {
        "raw_findings": sum(len(v) for v in raw.values()),
        "dropped": dict(dropped),
        "clean_findings": len(records),
        "by_project_and_scanner": dict(Counter(f"{r['project']}/{r['scanner']}" for r in records)),
        "distinct_rules": len({(r["scanner"], r["rule_id"]) for r in records}),
        "distinct_resources": len({(r["project"], r["file"], r["resource"]) for r in records}),
        "resource_types": len({r["resource"].split(".")[0] for r in records}),
        "seed": config.SEED,
    }
    return records, raw, stats


def main() -> None:
    manifest = download_sources()
    with tempfile.TemporaryDirectory() as tmp:
        records, raw, stats = build(load_sources(Path(tmp)))
    dev, test = split(records)
    stats.update(dev_findings=len(dev), test_findings=len(test), sources=manifest)
    for name, findings in raw.items():
        s3io.put_json(f"raw/scans/{name}.json", findings)
    s3io.put_json("processed/findings.json", records)
    s3io.put_json("processed/dev_findings.json", dev)
    s3io.put_json("processed/test_findings.json", test)
    s3io.put_json("processed/stats.json", stats)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
