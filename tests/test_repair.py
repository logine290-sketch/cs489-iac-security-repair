"""Judging rules, agent loop, split and summary. Uses real Checkov and a scripted model."""
import pytest

from iacrepair import agent, baseline, dataset, schema
from iacrepair.analysis import details, invented_value
from iacrepair.llm import Usage, extract_code
from iacrepair.report import outcome
from iacrepair.scanners import scan
from iacrepair.summary import summarise
from iacrepair.verify import _modernise_variables, check_repair

OPEN = '''resource "aws_security_group_rule" "ssh" {
  type              = "ingress"
  from_port         = 22
  to_port           = 22
  protocol          = "tcp"
  cidr_blocks       = ["0.0.0.0/0"]
  security_group_id = aws_security_group.web.id
}'''
FIXED = OPEN.replace("0.0.0.0/0", "10.0.0.0/16")
GROUP = 'resource "aws_security_group" "web" {\n  name        = "web"\n  description = "web"\n}\n'
RULE = {"attributes": {name: ["string", "optional"] for name in
                       ("type", "from_port", "to_port", "protocol", "cidr_blocks", "security_group_id", "description")},
        "blocks": {}}


@pytest.fixture
def case(tmp_path, monkeypatch):
    root = tmp_path / "src"
    root.mkdir()
    (root / "main.tf").write_text(GROUP + "\n" + OPEN + "\n", encoding="utf-8")
    monkeypatch.setattr(schema, "load", lambda: {"aws_security_group_rule": RULE})
    finding = {"id": "x", "project": "p", "scanner": "checkov", "rule_id": "CKV_AWS_24", "title": "No SSH from anywhere",
               "guideline": "", "file": "main.tf", "resource": "aws_security_group_rule.ssh", "code": OPEN}
    return root, finding


def test_real_fix_is_accepted(case):
    verdict = check_repair(*case, FIXED, validate=False)
    assert verdict.finding_fixed and verdict.new_findings == []


@pytest.mark.parametrize("code, reason", [
    (OPEN, "target_removed"),
    ("# removed", "resource_kept"),
    (FIXED.replace('"ssh"', '"other"'), "resource_kept"),
    (OPEN.replace("{", "{\n  # checkov:skip=CKV_AWS_24: accepted", 1), "no_suppression"),
    ("Sorry, I cannot help with that.", "parses"),
])
def test_false_fixes_are_rejected(case, code, reason):
    verdict = check_repair(*case, code, validate=False)
    assert not verdict.finding_fixed and not getattr(verdict, reason)


def test_old_variable_types_are_converted_only_in_variables():
    old = 'variable "a" {\n  type = "string"\n}\nresource "x" "y" {\n  type = "string"\n}'
    assert _modernise_variables(old) == old.replace('"string"', 'string', 1)


def test_findings_in_modules_keep_their_folder(tmp_path):
    (tmp_path / "modules" / "web").mkdir(parents=True)
    (tmp_path / "main.tf").write_text('module "web" {\n  source = "./modules/web"\n}\n', encoding="utf-8")
    (tmp_path / "modules" / "web" / "main.tf").write_text('resource "aws_s3_bucket" "b" {\n  bucket = "b"\n}\n', encoding="utf-8")
    found = scan("checkov", tmp_path)
    assert found and {f.file for f in found} == {"modules/web/main.tf"}


def scripted(monkeypatch, *turns):
    """Let the agent talk to a list of prepared tool calls instead of a model."""
    sent, queue = [], list(turns)

    def converse(system, messages, usage, tools=None):
        sent.append(messages[-1])
        name, arguments = queue.pop(0)
        return {"role": "assistant", "content": [{"toolUse": {"toolUseId": str(len(sent)), "name": name, "input": arguments}}]}

    monkeypatch.setattr(agent, "converse", converse)
    return sent


def test_agent_corrects_its_fix_after_feedback(case, monkeypatch):
    root, finding = case
    sent = scripted(monkeypatch, ("get_related_resources", {}),
                    ("submit_fix", {"code": FIXED.replace("  type ", "  colour = 1\n  type ")}),
                    ("submit_fix", {"code": FIXED}))
    result = agent.repair(finding, root, Usage())
    assert (result.status, result.steps, result.code) == ("passed_checks", 3, FIXED)
    feedback = [m["content"][0]["toolResult"]["content"][0]["text"] for m in sent[1:]]
    assert 'aws_security_group" "web"' in feedback[0] and "colour" in feedback[1]


def test_agent_is_not_blamed_for_arguments_in_the_original(case):
    root, finding = case
    old = OPEN.replace("  type ", "  legacy = 1\n  type ")
    (root / "main.tf").write_text(GROUP + "\n" + old + "\n", encoding="utf-8")
    assert agent.review({**finding, "code": old}, root, old.replace("0.0.0.0/0", "10.0.0.0/16"))[0]


def test_agent_stops_on_escalation_and_at_the_step_limit(case, monkeypatch):
    root, finding = case
    scripted(monkeypatch, ("escalate", {"missing_information": "office address range"}))
    assert agent.repair(finding, root, Usage()).status == "escalated"
    scripted(monkeypatch, *[("submit_fix", {"code": OPEN})] * 10)
    result = agent.repair(finding, root, Usage())
    assert (result.status, result.steps) == ("failed_checks", 10)


def test_baseline_takes_code_out_of_the_answer(case, monkeypatch):
    root, finding = case
    answer = {"content": [{"text": f"Here it is:\n```hcl\n{FIXED}\n```\nDone."}]}
    monkeypatch.setattr(baseline, "converse", lambda *a, **k: answer)
    assert baseline.repair(finding, root, Usage()).code == FIXED
    assert extract_code(FIXED) == FIXED


def test_split_never_shares_a_resource():
    records = [{"id": f"{i}-{j}", "project": "p", "file": "f", "resource": f"r{i}"} for i in range(40) for j in range(3)]
    dev, test = dataset.split(records)
    assert len(dev) + len(test) == 120 and 24 <= len(dev) <= 26
    assert not {r["resource"] for r in dev} & {r["resource"] for r in test}


def test_summary_counts_only_verified_repairs():
    good = {"parses": True, "resource_kept": True, "no_suppression": True, "target_removed": True, "finding_fixed": True}
    base = {"status": "proposed", "steps": 1, "repair_seconds": 2.0, "usage": {"input_tokens": 10, "output_tokens": 5}}
    result = summarise([
        {**base, "verdict": {**good, "verified": True, "new_findings": ["a"], "new_validate_errors": []}},
        {**base, "verdict": {**good, "verified": False, "new_findings": [], "new_validate_errors": ["bad argument"]}},
        {**base, "status": "error", "verdict": {"verified": False, "finding_fixed": False}},
    ])
    assert (result["verified_fix_rate"], result["finding_removed_rate"]) == (33.33, 66.67)
    assert (result["repairs_with_validate_errors"], result["new_findings"], result["errors"]) == (1, 1, 1)


def test_outcome_names_the_first_failed_check():
    ok = {"parses": True, "resource_kept": True, "no_suppression": True, "target_removed": True, "verified": True}
    record = lambda status="proposed", **changes: {"status": status, "verdict": {**ok, **changes}}
    assert outcome(record()) == "verified"
    assert outcome(record(verified=False)) == "new validate error"
    assert outcome(record(verified=False, target_removed=False)) == "finding still reported"
    assert outcome(record("escalated", verified=False, target_removed=False)) == "escalated"
    assert outcome({"status": "error", "verdict": {"verified": False}}) == "error"


def test_details_compare_findings_and_count_invented_values():
    arn = '  kms_key_id = "arn:aws:kms:us-east-1:123456789012:key/1"'
    assert invented_value("a {\n}", f"a {{\n{arn}\n}}") == arn.strip()
    assert invented_value(f"a {{\n{arn}\n}}", f"a {{\n{arn}\n  b = 1\n}}") is None
    assert invented_value("a {\n}", "a {\n  kms_key_id = aws_kms_key.main.arn\n}") is None

    def record(key, verified, code="a {\n}"):
        verdict = {"verified": verified, "new_findings": [], "new_validate_errors": [] if verified else ["Unsupported argument: x"]}
        return {"id": key, "rule_id": "R", "status": "proposed", "steps": 1, "code": code, "verdict": verdict}

    result = details({"baseline": [[record("p:s:R:1", True, f"a {{\n{arn}\n}}"), record("p:s:R:2", False)]],
                      "proposed": [[record("p:s:R:1", True), record("p:s:R:2", True)]]},
                     [{"id": "p:s:R:1", "code": "a {\n}"}, {"id": "p:s:R:2", "code": "a {\n}"}])
    assert result["solved_in_most_runs"] == {"both": 1, "only_agent": 1, "only_baseline": 0, "neither": 0}
    assert result["per_run"]["baseline"][0]["validate_errors"] == {"Unsupported argument": 1}
    assert list(result["per_run"]["baseline"][0]["verified_with_invented_value"]) == ["p:s:R:1"]


def test_worker_process_opens_its_own_s3_connection(monkeypatch):
    from iacrepair import experiment, s3io
    parent = s3io._client()
    monkeypatch.setattr(experiment, "start_process", lambda: None)
    experiment.start_worker()
    assert s3io._client() is not parent
