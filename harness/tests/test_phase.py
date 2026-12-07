import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from harness.core import phase
from harness.engine import v03


class PhaseEquilibriumTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run_dir = Path(directory.name)
        self.point = {"temperature_k": 298.15, "phase_mole_fractions": {"BCC_A2": 1.0000000000000002}}
        self.fields = {"candidate_id": "C01", "status": "calculated", "reason": "",
                       "equilibria": [str(self.point)]}
        self.formula = {"candidate_id": "C01", "composition_wt_pct": "Ti:63.5,Nb:36.5"}
        self.call = {
            "node_name": phase.CALCULATION, "invoke_id": "call-1", "loop_index": 1,
            "inputs": {**self.formula, "scenario_id": phase.SCENARIO},
            "outputs": {
                **self.fields, "scenario_id": phase.SCENARIO, "database_version": "v1-TiNb",
                "database_sha256": "database-1", "profile_sha256": "profile-1",
            },
        }

    def evaluate(self, status, budget, calls, results, *, formula=None, expected_status=None):
        encoded = [json.dumps(row) for row in results]
        nodes = [
            *calls,
            {"node_name": phase.LOOP, "outputs": {"equilibria_by_candidate": encoded}},
            {"node_name": phase.REVIEW, "inputs": {"phase_results": encoded}},
        ]
        evidence, findings = {}, []
        expected = {"phase_statuses": {"C01": expected_status}} if expected_status else {}
        phase.check(
            self.run_dir, nodes,
            {"requested_validation_level": "calphad", "budget": {"calphad_calls": budget}},
            {"C01": formula or self.formula}, {"C01": {"status": status}},
            {"C01": {"status": "pass"}}, expected, evidence,
            lambda code, node, detail, status="fail": findings.append((code, status)),
        )
        return findings, evidence

    def test_pending_gate_can_calculate_and_keep_tool_provenance(self):
        findings, evidence = self.evaluate("needs_review", 1, [self.call], [self.fields],
                                           expected_status="calculated")
        self.assertEqual(findings, [])
        self.assertEqual(evidence["phase_call_count"], 1)
        self.assertEqual(evidence["phase_environment"][0]["database_sha256"], "database-1")

    def test_zero_budget_and_rejected_candidates_use_actual_calls(self):
        findings, evidence = self.evaluate("reject", 0, [self.call], [self.fields])
        self.assertEqual(evidence["phase_call_count"], 1)
        self.assertEqual(findings, [("phase_budget", "fail"), ("phase_admission", "fail")])
        findings, evidence = self.evaluate("reject", 0, [], [], expected_status="skipped")
        self.assertEqual(findings, [])
        self.assertEqual(evidence["phase_call_count"], 0)

    def test_out_of_domain_and_handoff_errors(self):
        formula = {**self.formula, "composition_wt_pct": "Ti:63.5,Nb:30,Zr:6.5"}
        findings, _ = self.evaluate("pass", 1, [self.call], [], formula=formula)
        self.assertIn(("phase_admission", "fail"), findings)
        self.assertIn(("phase_alignment", "fail"), findings)
        self.assertIn(("phase_handoff", "fail"), findings)

    def test_legacy_archive_reads_each_raw_invocation_once(self):
        rows = []
        for index in (1, 2):
            inputs = {"candidate_id": f"C0{index}"}
            rows.extend([
                {"event": "node_started", "data": {"node_name": phase.CALCULATION}},
                {"event": "workflow_node_message", "data": {
                    "componentId": "phase", "componentName": phase.CALCULATION,
                    "invokeId": str(index), "loopIndex": index, "inputs": inputs,
                }},
                {"event": "workflow_node_message", "data": {
                    "componentId": "phase", "componentName": phase.CALCULATION,
                    "invokeId": str(index), "loopIndex": index, "outputs": inputs,
                }},
            ])
        rows.append({"event": "workflow_finished", "data": {}})
        (self.run_dir / "raw_events.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        for old_nodes in ([], [{"node_name": phase.CALCULATION}]):
            calls, complete = phase.read_calls(self.run_dir, old_nodes)
            self.assertTrue(complete)
            self.assertEqual([c["inputs"]["candidate_id"] for c in calls], ["C01", "C02"])

    def test_v04_blocks_changed_calculation_environment(self):
        evidence = {
            "gate_scenario": "general", "gate_version": "0.4.6", "gate_profile_version": "1",
            "gate_profile_sha256": "gate", "literature": {"tool_version": "1", "dataset_version": "1"},
        }
        cases = {"test": {"expected": {"route": "design"}}}
        before = {"test": {"evidence": evidence | {"phase_environment": [{"database_version": "v1"}]}}}
        after = {"test": {"evidence": evidence | {"phase_environment": [{"database_version": "v2"}]}}}
        changes, blockers = v03.environment_checks(cases, before, after, None)
        self.assertEqual([change["field"] for change in changes], ["phase_environment"])
        self.assertEqual([blocker["reason"] for blocker in blockers], ["environment_changed"])
