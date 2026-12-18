"""Judge a candidate repair. The same checks are applied to both approaches.

A repair counts as verified only when every layer passes:
  1. the edited file is valid HCL
  2. the original resource still exists (deleting it is not a fix)
  3. no scanner-suppression comment was added (hiding a warning is not a fix)
  4. the reported finding is gone when the same scanner runs again
  5. `terraform validate` reports no error that the original code did not have
New findings are counted separately because they show side effects of a repair.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

import hcl2

from . import config
from .hcl import HclError, blocks, find_block, replace_block
from .scanners import scan

_SUPPRESSION = re.compile(r"(checkov|bridgecrew|cortex):\s*skip|(trivy|tfsec):\s*ignore", re.I)
_OVERRIDE = "iacrepair_override.tf"


@dataclass
class Verdict:
    parses: bool = False
    resource_kept: bool = False
    no_suppression: bool = False
    target_removed: bool = False
    new_findings: list[str] = field(default_factory=list)
    new_validate_errors: list[str] | None = None  # None: terraform validate was not run
    problem: str = ""

    @property
    def finding_fixed(self) -> bool:
        return self.parses and self.resource_kept and self.no_suppression and self.target_removed

    @property
    def verified(self) -> bool:
        return self.finding_fixed and not self.new_validate_errors

    def to_dict(self) -> dict:
        return {**asdict(self), "finding_fixed": self.finding_fixed, "verified": self.verified}


@contextmanager
def edited_copy(root: Path, file: str, text: str):
    """A temporary copy of the benchmark directory with one file replaced."""
    with tempfile.TemporaryDirectory(prefix="iacrepair-") as tmp:
        target = Path(tmp) / "src"
        shutil.copytree(root, target, ignore=shutil.ignore_patterns(".terraform*", ".git"))
        (target / file).write_text(text, encoding="utf-8")
        yield target


@lru_cache(maxsize=16)
def original_findings(root: Path, scanner: str) -> Counter:
    return Counter(f.key for f in scan(scanner, root))


def check_repair(root: Path, finding: dict, code: str, validate: bool = True) -> Verdict:
    verdict = Verdict()
    path = root / finding["file"]
    original = path.read_text(encoding="utf-8")
    block = find_block(original, finding["resource"])
    try:
        edited = replace_block(original, finding["resource"], code)
        kept = find_block(edited, finding["resource"])
        hcl2.loads(edited)
    except HclError as error:
        verdict.problem = f"invalid HCL: {error}"
        return verdict
    except Exception as error:  # python-hcl2 raises several parser error types
        verdict.problem = f"invalid HCL: {str(error).splitlines()[0][:200]}"
        return verdict
    verdict.parses = True
    verdict.resource_kept = kept is not None
    verdict.no_suppression = len(_SUPPRESSION.findall(code)) <= len(_SUPPRESSION.findall(block.text))

    with edited_copy(root, finding["file"], edited) as copy:
        before = original_findings(root, finding["scanner"])
        after = Counter(f.key for f in scan(finding["scanner"], copy))
        target = (finding["scanner"], finding["rule_id"], finding["file"], finding["resource"])
        verdict.target_removed = after[target] == 0
        verdict.new_findings = sorted(f"{k[1]} {k[3]}" for k in (after - before).elements())
        if validate and verdict.finding_fixed:
            verdict.new_validate_errors = new_validate_errors(root, copy, finding["file"])
    return verdict


# --- terraform validate -------------------------------------------------------

def _data_dir(root: Path, module: str) -> Path:
    name = re.sub(r"\W+", "_", f"{root.parent.parent.name}_{module}")
    return Path(os.environ.get("IACREPAIR_TF_CACHE", tempfile.gettempdir())) / "tf" / name


def _terraform(args: list[str], cwd: Path, data_dir: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "TF_DATA_DIR": str(data_dir), "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    return subprocess.run(["terraform", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=600)


_OLD_TYPE = re.compile(r'(\n\s*type\s*=\s*)"(string|list|map)"')
_NEW_TYPE = {"string": "string", "list": "list(string)", "map": "map(string)"}


def _modernise_variables(text: str) -> str:
    """Terraform 0.11 wrote `type = "string"`. Current versions reject the quotes, so remove them."""
    for block in reversed(blocks(text)):
        if block.kind == "variable":
            code = _OLD_TYPE.sub(lambda m: m.group(1) + _NEW_TYPE[m.group(2)], block.text)
            text = text[:block.start] + code + text[block.end:]
    return text


def _prepare_module(directory: Path) -> None:
    """Make a temporary copy loadable: current variable syntax and fixed provider versions.

    The random provider is included because repairs often use it for unique names."""
    for path in directory.glob("*.tf"):
        path.write_text(_modernise_variables(path.read_text(encoding="utf-8")), encoding="utf-8")
    (directory / _OVERRIDE).write_text(
        'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n'
        f'      version = "{config.AWS_PROVIDER_VERSION}"\n    }}\n'
        '    random = {\n      source  = "hashicorp/random"\n      version = "3.6.3"\n    }\n  }\n}\n', encoding="utf-8")


def prepare_validation(root: Path, module: str) -> Path:
    """Run `terraform init` once for a directory; later validations reuse the result."""
    data_dir = _data_dir(root, module)
    lock = data_dir / "lock.hcl"
    if not lock.exists():
        with tempfile.TemporaryDirectory(prefix="iacrepair-init-") as tmp:
            target = Path(tmp) / "src"
            shutil.copytree(root, target, ignore=shutil.ignore_patterns(".terraform*", ".git"))
            cwd = target / module
            _prepare_module(cwd)
            done = _terraform(["init", "-backend=false", "-input=false", "-no-color"], cwd, data_dir)
            if done.returncode != 0:
                raise RuntimeError(f"terraform init failed in {module}: {done.stderr[-600:]}")
            shutil.copy(cwd / ".terraform.lock.hcl", lock)
    return data_dir


def _validate_errors(root: Path, copy: Path, module: str) -> Counter:
    data_dir = prepare_validation(root, module)
    cwd = copy / module
    _prepare_module(cwd)
    shutil.copy(data_dir / "lock.hcl", cwd / ".terraform.lock.hcl")
    done = _terraform(["validate", "-json", "-no-color"], cwd, data_dir)
    report = json.loads(done.stdout)
    return Counter(
        f"{d['summary']}: {' '.join(d.get('detail', '').split())[:220]}"
        for d in report.get("diagnostics", []) if d["severity"] == "error"
    )


@lru_cache(maxsize=32)
def _original_validate_errors(root: Path, module: str) -> Counter:
    with tempfile.TemporaryDirectory(prefix="iacrepair-base-") as tmp:
        copy = Path(tmp) / "src"
        shutil.copytree(root, copy, ignore=shutil.ignore_patterns(".terraform*", ".git"))
        return _validate_errors(root, copy, module)


def new_validate_errors(root: Path, copy: Path, file: str) -> list[str]:
    module = Path(file).parent.as_posix()
    return sorted((_validate_errors(root, copy, module) - _original_validate_errors(root, module)).elements())
