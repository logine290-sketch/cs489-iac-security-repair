"""Proposed approach: an agent that can look things up and must check its own fix.

Tools
  get_related_resources   blocks in the same module that this resource uses or that use it
  get_resource_schema     the arguments the installed AWS provider really supports
  submit_fix              runs the checks and the scanner on the candidate, returns what failed
  escalate                stops when the fix needs information that is not in the code

The loop ends when a submitted fix passes, when the agent escalates, or after
config.MAX_AGENT_STEPS model calls. `terraform validate` is deliberately not part of the
loop: it stays an independent test that is applied to both approaches afterwards.
"""
from __future__ import annotations

from pathlib import Path

from . import config, schema
from .baseline import SYSTEM, Repair, describe
from .hcl import HclError, blocks, related_blocks
from .llm import Usage, converse, extract_code, text_of
from .verify import check_repair

AGENT_SYSTEM = SYSTEM + f"""

You work with tools, for at most {config.MAX_AGENT_STEPS} steps:
- Look up the schema before you use an argument or resource type you are not sure about.
- Look up related resources when the fix depends on them, for example a KMS key, a log bucket or a subnet.
- If a supporting resource is missing, you may add it as a new resource block.
- Always hand in your repair with submit_fix. If it reports problems, correct them and submit again.
- Use escalate only when the fix needs real deployment information that cannot be created in code."""


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"toolSpec": {"name": name, "description": description, "inputSchema": {
        "json": {"type": "object", "properties": properties, "required": required}}}}


TOOLS = [
    _tool("get_related_resources",
          "Show the Terraform blocks in the same module that the affected resource uses or that use it.", {}, []),
    _tool("get_resource_schema",
          "List the arguments and nested blocks the AWS provider supports for a resource type.",
          {"resource_type": {"type": "string", "description": "for example aws_s3_bucket"}}, ["resource_type"]),
    _tool("submit_fix",
          "Submit the repaired Terraform code. It is checked and scanned, and any problems are returned.",
          {"code": {"type": "string", "description": "complete replacement block, plus any added resource blocks"}},
          ["code"]),
    _tool("escalate",
          "Stop because required deployment information is missing from the code.",
          {"missing_information": {"type": "string"}}, ["missing_information"]),
]


def _related(finding: dict, root: Path) -> str:
    directory = (root / finding["file"]).parent
    found = related_blocks(directory, finding["resource"], finding["code"])
    if not found:
        return "No related resources were found in this module."
    return "\n\n".join(f"# {name}\n{block.text[:1500]}" for name, block in found)[:7000]


def review(finding: dict, root: Path, code: str) -> tuple[bool, str]:
    """Check a candidate the way submit_fix reports it: (passed, message for the agent)."""
    verdict = check_repair(root, finding, code, validate=False)
    if not verdict.parses:
        return False, f"REJECTED: {verdict.problem}. Submit complete, valid Terraform blocks only."
    problems = []
    if not verdict.resource_kept:
        problems.append(f"The resource {finding['resource']} is missing. Keep its type and name.")
    if not verdict.no_suppression:
        problems.append("Remove the scanner-suppression comment and fix the cause.")
    already_there = schema.unknown_arguments(finding["code"])  # some benchmark code is outdated itself
    problems += [p for p in schema.unknown_arguments(code) if p not in already_there]
    if not verdict.target_removed:
        problems.append(f"{finding['scanner']} still reports {finding['rule_id']} ({finding['title']}).")
    side_effects = ""
    if verdict.new_findings:
        side_effects = "\nNew findings caused by this fix: " + "; ".join(verdict.new_findings[:8])
    if problems:
        return False, "NOT FIXED:\n- " + "\n- ".join(problems) + side_effects
    return True, "PASSED: the finding is gone and the checks pass." + side_effects


def _is_terraform(code: str) -> bool:
    try:
        return any(b.kind == "resource" for b in blocks(code))
    except HclError:
        return False


def repair(finding: dict, root: Path, usage: Usage) -> Repair:
    messages = [{"role": "user", "content": [{"text": describe(finding)}]}]
    last_code = finding["code"]

    for step in range(1, config.MAX_AGENT_STEPS + 1):
        message = converse(AGENT_SYSTEM, messages, usage, TOOLS)
        if not message.get("content"):
            message = {"role": "assistant", "content": [{"text": "(no answer)"}]}
        messages.append(message)
        calls = [part["toolUse"] for part in message["content"] if "toolUse" in part]

        if not calls:  # the model answered in plain text: treat code in it as a submission
            code = extract_code(text_of(message))
            if _is_terraform(code):
                last_code = code
                passed, feedback = review(finding, root, code)
                if passed:
                    return Repair(code, "passed_checks", step)
            else:
                feedback = "Use a tool: submit your repaired code with submit_fix."
            messages.append({"role": "user", "content": [{"text": feedback}]})
            continue

        results = []
        for call in calls:
            name, arguments = call["name"], call.get("input") or {}
            if name == "get_related_resources":
                output = _related(finding, root)
            elif name == "get_resource_schema":
                output = schema.describe(str(arguments.get("resource_type", "")))
            elif name == "submit_fix":
                code = extract_code(str(arguments.get("code", "")))
                last_code = code or last_code
                passed, output = review(finding, root, code)
                if passed:
                    return Repair(code, "passed_checks", step)
            elif name == "escalate":
                return Repair(last_code, "escalated", step, str(arguments.get("missing_information", ""))[:500])
            else:
                output = f"Unknown tool {name}."
            results.append({"toolResult": {"toolUseId": call["toolUseId"], "content": [{"text": output}]}})
        messages.append({"role": "user", "content": results})

    return Repair(last_code, "failed_checks", config.MAX_AGENT_STEPS)
