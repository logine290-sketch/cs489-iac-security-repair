"""Provider schema lookup, so the agent does not invent Terraform arguments.

`python -m iacrepair.schema` exports the schema of the pinned AWS provider with
Terraform, reduces it to names and types, and stores it in S3 under processed/schema/.
"""
from __future__ import annotations

import gzip
import json
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import hcl2

from . import config, s3io

KEY = f"processed/schema/aws-{config.AWS_PROVIDER_VERSION}.json.gz"
_META = {"count", "for_each", "provider", "depends_on", "lifecycle", "provisioner", "connection", "dynamic", "timeouts"}


def _reduce(block: dict) -> dict:
    attributes = {}
    for name, spec in block.get("attributes", {}).items():
        kind = spec.get("type", "object")
        mode = "required" if spec.get("required") else "optional" if spec.get("optional") else "read-only"
        attributes[name] = [kind if isinstance(kind, str) else json.dumps(kind)[:60], mode]
    nested = {name: {**_reduce(spec["block"]), "required": spec.get("min_items", 0) > 0}
              for name, spec in block.get("block_types", {}).items()}
    return {"attributes": attributes, "blocks": nested}


def export() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "main.tf").write_text(
            'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n'
            f'      version = "{config.AWS_PROVIDER_VERSION}"\n    }}\n  }}\n}}\n', encoding="utf-8")
        subprocess.run(["terraform", "init", "-input=false", "-no-color"], cwd=tmp, check=True, capture_output=True)
        done = subprocess.run(["terraform", "providers", "schema", "-json"], cwd=tmp, check=True, capture_output=True)
    provider = next(iter(json.loads(done.stdout)["provider_schemas"].values()))
    reduced = {name: _reduce(spec["block"]) for name, spec in provider["resource_schemas"].items()}
    s3io.put_bytes(KEY, gzip.compress(json.dumps(reduced).encode("utf-8")), "application/gzip")
    return len(reduced)


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(gzip.decompress(s3io.get_bytes(KEY)))


def _lines(block: dict, indent: str = "", depth: int = 0) -> list[str]:
    out = [f"{indent}{name}: {kind} ({mode})" for name, (kind, mode) in sorted(block["attributes"].items())
           if mode != "read-only"]
    for name, nested in sorted(block["blocks"].items()):
        out.append(f"{indent}{name} {{ }} block ({'required' if nested['required'] else 'optional'})")
        if depth < 3:
            out += _lines(nested, indent + "  ", depth + 1)
    return out


def describe(resource_type: str) -> str:
    resource = load().get(resource_type)
    if resource is None:
        words = set(resource_type.split("_")) - {"aws"}
        close = [name for name in load() if words & set(name.split("_"))][:15]
        return f"{resource_type} does not exist in this provider version. Similar types: {', '.join(close) or 'none'}"
    return f"{resource_type} (hashicorp/aws {config.AWS_PROVIDER_VERSION})\n" + "\n".join(_lines(resource))[:6000]


def _check(body: dict, block: dict, where: str, problems: list[str]) -> None:
    for name, value in body.items():
        if name.startswith("__") or name in _META:
            continue
        if name in block["blocks"]:
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict):
                    _check(item, block["blocks"][name], f"{where}.{name}", problems)
        elif name not in block["attributes"]:
            problems.append(f"{where} has no argument or block named '{name}' in provider {config.AWS_PROVIDER_VERSION}.")
        elif block["attributes"][name][1] == "read-only":
            problems.append(f"{where}.{name} is read-only and cannot be set.")


def unknown_arguments(code: str) -> list[str]:
    """Arguments in the candidate that the provider would reject."""
    problems: list[str] = []
    for entry in hcl2.loads(code).get("resource", []):
        for resource_type, named in entry.items():
            for name, body in named.items():
                if not resource_type.startswith("aws_"):
                    continue
                if resource_type not in load():
                    problems.append(f"Resource type {resource_type} does not exist in this provider version.")
                else:
                    _check(body, load()[resource_type], f"{resource_type}.{name}", problems)
    return problems


if __name__ == "__main__":
    print(f"exported {export()} resource schemas to s3://{config.BUCKET}/{KEY}")
