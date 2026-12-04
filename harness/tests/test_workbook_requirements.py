from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from harness.core.evaluate import DESIGN, REQUIREMENTS, evaluate_archive
from harness.engine.v03 import environment_checks


class WorkbookRequirementsTest(unittest.TestCase):
    def evaluate(self, expected, parse, *, reply="", extra=(), workflow="succeeded"):
        nodes = [{"node_name": REQUIREMENTS, "status": "succeeded", "outputs": parse},
                 {"node_name": "结束", "outputs": {"responseContent": reply}}, *extra]
        with TemporaryDirectory() as folder:
            run = Path(folder)
            (run / "nodes.jsonl").write_text(
                "".join(json.dumps(node, ensure_ascii=False) + "\n" for node in nodes), encoding="utf-8"
            )
            return evaluate_archive(run, {"workflow_status": workflow}, {"route": "requirements", **expected})

    def test_parser_case_remains_evaluable_on_completed_downstream_failure(self):
        wanted = {"clarification_needed": False, "candidate_count": 2}
        result = self.evaluate({"fields": wanted}, wanted, workflow="failed")
        self.assertEqual(result["status"], "pass")
        result = self.evaluate({"fields": wanted}, dict(wanted, clarification_needed=True))
        self.assertEqual(result["findings"][0]["code"], "requirements_routing")

    def test_conflict_requires_final_clarification_and_design_isolation(self):
        question = "Nb 必须加入又被禁止，请确认。"
        wanted = {"clarification_needed": True}
        expected = {"fields": wanted, "reply_terms": ["Nb", "禁止"]}
        parse = dict(wanted, clarification_questions=[question])
        self.assertEqual(self.evaluate(expected, parse, reply=question)["status"], "pass")
        self.assertEqual(self.evaluate(expected, parse, reply="")["status"], "fail")
        self.assertEqual(self.evaluate(expected, parse, reply=question,
                                       extra=({"node_name": DESIGN},))["status"], "fail")

    def test_budget_drift_and_missing_budget_block_verification(self):
        cases = {"design": {"expected": {"route": "design"}}}
        env = {"gate_scenario": "normal", "gate_version": "1", "gate_profile_version": "1",
               "gate_profile_sha256": "digest", "literature": {"tool_version": "1", "dataset_version": "A"}}
        before = {"design": {"evidence": env | {"requested_budget": {"calphad_calls": 0}}}}
        for after_budget, reason in (({"calphad_calls": 1}, "budget_changed"), ({}, "missing_evidence")):
            after = {"design": {"evidence": env | {"requested_budget": after_budget}}}
            with self.subTest(reason=reason):
                _, blockers = environment_checks(cases, before, after, "人工已核对场景")
                self.assertEqual([(item["field"], item["reason"]) for item in blockers],
                                 [("budget.calphad_calls", reason)])
