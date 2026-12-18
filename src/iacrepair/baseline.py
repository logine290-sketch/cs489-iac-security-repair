"""Baseline: one model call per finding, with no tools and no feedback."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import config
from .llm import Usage, converse, extract_code, text_of

# Shared by the baseline and the agent, so both start from the same instructions.
SYSTEM = f"""You are a cloud security engineer who repairs Terraform code for AWS.
You receive one finding from a security scanner and the resource block it points to.

Rules:
- Fix the cause of the finding, so that the resource itself becomes secure.
- Keep the resource type, the resource name and every setting unrelated to the finding.
- Give the complete replacement for the block. You may add more resource blocks after it if the fix needs them.
- Use only arguments that exist in version {config.AWS_PROVIDER_VERSION} of the hashicorp/aws provider.
- Never add comments that suppress a scanner."""


@dataclass
class Repair:
    code: str
    status: str = "proposed"   # proposed, passed_checks, failed_checks or escalated
    steps: int = 1
    note: str = ""


def describe(finding: dict) -> str:
    return (
        f"Scanner: {finding['scanner']}\n"
        f"Rule: {finding['rule_id']} - {finding['title']}\n"
        f"Guidance: {finding['guideline'] or 'none'}\n"
        f"File: {finding['file']}\n"
        f"Resource: {finding['resource']}\n\n"
        f"Current code:\n```hcl\n{finding['code']}\n```"
    )


def repair(finding: dict, root: Path, usage: Usage) -> Repair:
    prompt = describe(finding) + "\n\nAnswer with only the repaired Terraform code in one code block."
    answer = converse(SYSTEM, [{"role": "user", "content": [{"text": prompt}]}], usage)
    return Repair(code=extract_code(text_of(answer)))
