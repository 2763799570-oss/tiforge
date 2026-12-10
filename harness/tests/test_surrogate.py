import json
import unittest

from harness.core import phase, surrogate


def response(candidate, status="review_required", recommendation="needs_process_info"):
    return {
        "candidate_id": candidate, "task_id": candidate, "decision_status": status,
        "recommendation": recommendation, "predictions": {}, "prediction_available": False,
        "can_use_as_screening_reference": False, "can_auto_enter_screening": False,
        "requires_human_review": status == "review_required",
        "needs_request_correction": status == "invalid_request",
        "screening_only": True, "auto_final_accept": False,
        "quality_flags": [], "ood_flags": [], "uncertainty_flags": [],
        "api_version": "workflow-api@1.0", "model_version": "surrogate@v4.2-optimized-workflow",
        "data_manifest_hash": "test-hash",
    }


class SurrogateTest(unittest.TestCase):
    def test_no_context_handoff_and_separate_calphad_count(self):
        candidate = "C01"
        row = response(candidate)
        encoded = json.dumps(row)
        formula = {"candidate_id": candidate, "composition_wt_pct": "Ti:63.5,Nb:36.5"}
        calls = [
            {"node_name": surrogate.NODE, "invoke_id": "proxy-1", "loop_index": 1,
             "inputs": formula | {"contexts_json": "{}"},
             "outputs": {k: row[k] for k in ("candidate_id", "decision_status", "recommendation")}
                        | {"proxy_result": encoded}},
            {"node_name": phase.CALCULATION, "invoke_id": "phase-1", "loop_index": 1}
        ]
        loop = {"node_name": phase.LOOP, "outputs": {"proxy_results": [encoded]}}
        review = {"node_name": phase.REVIEW, "inputs": {"proxy_results": [encoded]}}
        nodes = calls + [loop, review]
        self.assertEqual(len(phase.read_calls(None, nodes)[0]), 1)
        evidence, findings = {}, []
        def note(code, *_):
            findings.append(code)
        surrogate.check(None, nodes, {candidate: formula}, evidence, note)
        self.assertEqual(findings, [])
        self.assertEqual(evidence["proxy_call_count"], 1)
        self.assertEqual(evidence["proxy_states"], {candidate: "review_required"})

        review["inputs"]["proxy_results"] = []
        surrogate.check(None, nodes, {candidate: formula}, {}, note)
        self.assertEqual(findings, ["proxy_handoff"])

    def test_screening_boundary_and_interval(self):
        row = response("C01", "ok", "ok") | {
            "predictions": {"E_GPa": {"median": 112.21, "pi90": [88.05, 142.99], "unit": "GPa"}},
            "prediction_available": True, "can_use_as_screening_reference": True,
            "can_auto_enter_screening": True,
        }
        self.assertEqual(surrogate.result(row), row)
        with self.assertRaises(ValueError):
            surrogate.result(row | {"auto_final_accept": True})
        row["predictions"]["E_GPa"]["pi90"] = [130.0, 140.0]
        with self.assertRaises(ValueError):
            surrogate.result(row)
