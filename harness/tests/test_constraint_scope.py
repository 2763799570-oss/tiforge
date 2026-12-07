from copy import deepcopy
import unittest

from harness.core.constraint_scope import GATE, detect
from harness.core.evaluate import DESIGN, REQUIREMENTS


class CandidateConstraintScopeTest(unittest.TestCase):
    def setUp(self):
        self.query = "原样审查 C01 为 Ti 63.5、Nb 36.5 和 C02 为 Ti 72、Nb 28。"
        self.constraints = [
            {"element": "Nb", "target_value": value, "source_text": f"{cid} 为 Nb {value}",
             "constraint_type": "target", "strength": "hard"}
            for cid, value in (("C01", "36.5"), ("C02", "28"))
        ]
        self.nodes = [
            {"node_name": REQUIREMENTS, "outputs": {"clarification_needed": False,
                                                     "element_constraints": self.constraints}},
            {"node_name": DESIGN, "outputs": {"candidate_list": [
                {"candidate_id": "C01", "composition_wt_pct": "Ti:63.5,Nb:36.5"},
                {"candidate_id": "C02", "composition_wt_pct": "Ti:72, Nb:28"},
            ]}},
            {"node_name": GATE, "inputs": {"element_constraints": deepcopy(self.constraints)},
             "outputs": {
                 "candidate_decisions": [
                     {"candidate_id": cid, "status": "reject"} for cid in ("C01", "C02")
                 ],
                 "physical_checks": [
                     {"candidate_id": cid, "rule_id": "COMPOSITION", "status": "reject"}
                     for cid in ("C01", "C02")
                 ],
             }},
        ]

    def test_candidate_targets_match_actual_rejected_formulas(self):
        self.assertEqual(detect(self.nodes, self.query), {
            "candidate_targets_in_global_constraints": {"Nb": {"C01": "36.5", "C02": "28"}},
        })

    def test_genuine_global_targets_do_not_trigger_candidate_repair(self):
        for row in self.constraints:
            row["source_text"] = f"所有候选 Nb 必须为 {row['target_value']}"
        self.nodes[2]["inputs"]["element_constraints"] = deepcopy(self.constraints)
        self.assertIsNone(detect(self.nodes, self.query))

    def test_mismatched_handoff_or_composition_does_not_trigger_repair(self):
        self.nodes[2]["inputs"]["element_constraints"] = []
        self.assertIsNone(detect(self.nodes, self.query))
        self.nodes[2]["inputs"]["element_constraints"] = deepcopy(self.constraints)
        self.nodes[1]["outputs"]["candidate_list"][1]["composition_wt_pct"] = "Ti:70,Nb:30"
        self.assertIsNone(detect(self.nodes, self.query))
