import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from harness.core.common import read_object, write_json
from harness.core.evaluate import REQUIREMENTS
from harness.engine import v03


BUDGET = {"llm_calls": 3, "calphad_calls": 0}


def case(key, conflict=False, **fields):
    return {
        "case_id": key,
        "inputs": {"query": f"{key} 专项请求，LLM 预算 3，CALPHAD 预算 0。"},
        "expected": {"route": "requirements",
                     "fields": {"clarification_needed": conflict, **fields},
                     "reply_terms": ["冲突"] if conflict else [], "budget": BUDGET},
    }


def write_cases(path, rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def archive(destination, cases, version, label, *, false_clarification=None, missed=None, budget_drift=None):
    for row in cases:
        key = row["case_id"]
        run_id = f"tf-{label}-{key}"
        run = destination / run_id
        run.mkdir(parents=True)
        identity = {"case_id": key, "workflow_version": version}
        write_json(run / "request.json", identity | {"inputs": row["inputs"]})
        status = "failed" if key == missed else "succeeded"
        write_json(run / "manifest.json", identity | {"run_id": run_id, "workflow_status": status})
        fields = row["expected"]["fields"] | {"task_type": "unspecified", "budget": BUDGET}
        if key == false_clarification:
            fields["clarification_needed"] = True
        if key == missed:
            fields["clarification_needed"] = False
        if key == budget_drift:
            fields["budget"] = BUDGET | {"llm_calls": 4}
        fields["clarification_questions"] = ["请确认冲突。"]
        write_cases(run / "nodes.jsonl", [
            {"run_id": run_id, "node_id": "parse", "node_name": REQUIREMENTS, "status": "succeeded",
             "outputs": fields},
            {"run_id": run_id, "node_id": "end", "node_name": "结束",
             "outputs": {"responseContent": "请确认冲突。"}},
        ])


class HoldoutLoopTest(unittest.TestCase):
    def test_full_replay_rejects_missed_conflict_and_validates_rollback(self):
        with TemporaryDirectory() as folder, patch.object(v03, "ARCHIVE", Path(folder) / "out"):
            root = Path(folder)
            development = [case("REQ-01", scenario_id="lightweight_structure"), case("REQ-GUARD", True)]
            independent = [case("PRIVATE-1"), case("PRIVATE-2"), case("PRIVATE-3", True), case("PRIVATE-4", True)]
            dev_file, independent_file = root / "dev.jsonl", root / "independent.jsonl"
            write_cases(dev_file, development)
            write_cases(independent_file, independent)
            old, new, restored = root / "old", root / "new", root / "restored"
            archive(old, development, "v13", "old", false_clarification="REQ-01")
            archive(new, development, "v14", "new")
            archive(restored, development, "v13", "restored", false_clarification="REQ-01")
            for index in (1, 2):
                repeat = f"repeat-{index:02}"
                archive(old / repeat, independent, "v13", f"old-{index}", false_clarification="PRIVATE-1")
                archive(new / repeat, independent, "v14", f"new-{index}")
                archive(restored / repeat, independent, "v13", f"restored-{index}", false_clarification="PRIVATE-1")
            archive(root / "missed" / "repeat-01", independent, "v14", "missed-1", missed="PRIVATE-3")
            archive(root / "missed" / "repeat-02", independent, "v14", "missed-2")
            archive(root / "budget" / "repeat-01", independent, "v14", "budget-1", budget_drift="PRIVATE-2")
            archive(root / "budget" / "repeat-02", independent, "v14", "budget-2")
            parser = argparse.ArgumentParser()
            v03.configure(parser)

            def execute(*argv):
                args = parser.parse_args(list(map(str, argv)))
                return args.action(args)

            initial = execute("run", "--cases", dev_file, "--run-case", "REQ-01", "--workflow-version", "v13",
                              "--replay", old, "--holdout", independent_file, "--holdout-replay", old)
            batch = Path(initial["archive_directory"])
            self.assertNotIn("PRIVATE-", json.dumps(initial))
            frozen = batch / "holdout-cases.jsonl"
            original = frozen.read_bytes()
            frozen.unlink()
            proposal = execute("propose", "--batch", batch, "--candidate-version", "v14")
            self.assertEqual(proposal["status"], "pending_import", proposal)
            self.assertNotIn("PRIVATE-", Path(proposal["evidence"]).read_text(encoding="utf-8"))
            frozen.write_bytes(original + b"\n")
            verify = ("verify", "--batch", batch, "--replay", new, "--holdout-replay")
            changed = execute(*verify, new)
            self.assertEqual(changed["decision"], "needs_review")
            self.assertNotIn("holdout", changed["stages"])
            frozen.write_bytes(original)
            passed = execute(*verify, new)
            self.assertEqual(passed["decision"], "ready_for_promotion", passed)
            self.assertEqual(passed["stages"]["holdout"]["metrics"]["baseline"]["false_clarification"], 2)
            self.assertEqual(passed["stages"]["holdout"]["metrics"]["current"]["passed"], 8)
            incomparable = execute(*verify, root / "budget", "--approve", "--reason", "test")
            self.assertEqual(incomparable["decision"], "needs_review", incomparable)
            self.assertIn("holdout_budget_different", [item["reason"] for item in incomparable["blockers"]])
            refused = execute(*verify, root / "missed")
            self.assertEqual(refused["stages"]["target"]["status"], "pass")
            self.assertEqual(refused["decision"], "reject", refused)
            self.assertEqual(refused["stages"]["holdout"]["metrics"]["current"]["missed_conflict"], 1)
            recovered = execute("verify", "--batch", batch, "--replay", restored, "--holdout-replay", restored,
                                "--rollback", "--reason", "test")
            self.assertEqual(recovered["decision"], "rolled_back", recovered)
            self.assertEqual(read_object(batch / "v03-version-state.json")["accepted_version"], "v13")
