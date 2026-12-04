import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from harness.core import holdout, holdout_agent
from harness.core.common import read_object
from harness.engine import v03, v04
from harness.tests.test_holdout_loop import archive, case, write_cases


class TwoStepReplayTest(unittest.TestCase):
    def test_run_builds_candidate_and_verify_selects_latest_round(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            development = [case("REQ-01", scenario_id="lightweight_structure"), case("REQ-GUARD", True)]
            independent = [case("HOLD-1"), case("HOLD-2"), case("HOLD-3", True), case("HOLD-4", True)]
            dev_file, holdout_file = root / "development.jsonl", root / "holdout.local.jsonl"
            write_cases(dev_file, development)
            write_cases(holdout_file, independent)
            old, new, healthy = root / "old", root / "new", root / "healthy"
            candidate = "v14-test-explicit"
            archive(old, development, "v13", "old", false_clarification="REQ-01")
            archive(new, development, candidate, "new")
            archive(healthy, development, "v13", "healthy")
            for index in (1, 2):
                repeat = f"repeat-{index:02}"
                archive(old / repeat, independent, "v13", f"old-{index}")
                archive(new / repeat, independent, candidate, f"new-{index}")

            parser = argparse.ArgumentParser()
            v04.configure(parser)

            def execute(*argv):
                args = parser.parse_args(list(map(str, argv)))
                return args.action(args)

            with (patch.object(v03, "ARCHIVE", root / "out"), patch.object(v04, "CASES", dev_file),
                  patch.object(v04, "HOLDOUT", holdout_file)):
                prepared = execute("run", "--workflow-version", "v13", "--candidate-version", candidate,
                                   "--replay", old, "--holdout-replay", old)
                self.assertEqual(prepared["status"], "pending_import", prepared)
                self.assertEqual(prepared["harness_version"], "v04")
                self.assertEqual(prepared["target_case"], "REQ-01")
                self.assertEqual(Path(prepared["dsl"]).name, f"workflow-{candidate}.jsonl")
                self.assertEqual(read_object(Path(prepared["baseline_report"]))["workflow_version"], "v13")
                batch = Path(prepared["archive_directory"])
                self.assertTrue((batch / "v04-round.json").is_file())
                self.assertEqual(read_object(batch / holdout_agent.SOURCE)["source"], "replay_file")
                verify = ("verify", "--replay", new, "--holdout-replay", new)
                passed = execute(*verify)
                self.assertEqual(passed["decision"], "ready_for_promotion", passed)
                self.assertEqual(Path(passed["verification_report"]).name, "v04-verification.json")
                self.assertEqual(passed["baseline_archive"], str(batch))
                self.assertEqual(passed["stages"]["holdout"]["metrics"]["current"]["passed"], 8)
                output = Path(passed["archive_directory"])
                self.assertEqual((output / holdout.SUITE).read_bytes(), (batch / holdout.SUITE).read_bytes())
                self.assertEqual(read_object(output / holdout_agent.SOURCE), read_object(batch / holdout_agent.SOURCE))

                no_changes = execute("run", "--workflow-version", "v13", "--replay", healthy,
                                     "--holdout-replay", old)
                self.assertEqual(no_changes["status"], "no_changes", no_changes)
                with self.assertRaisesRegex(ValueError, "暂无待验收候选"):
                    execute(*verify)
                self.assertEqual(execute(*verify, "--batch", batch)["decision"], "ready_for_promotion")

    def test_online_default_generates_before_baseline_and_archives_provenance(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            batch = root / "batch"
            batch.mkdir()
            dev_file = root / "development.jsonl"
            write_cases(dev_file, [case("REQ-01")])
            args = argparse.Namespace(
                cases=dev_file, run_case="REQ-01", holdout=None, replay=None, holdout_replay=None,
                holdout_repeats=None, workflow_version="v13", candidate_version=None,
                deployment_note="checked in test",
            )
            calls = []

            def generate(path, development):
                calls.append("generate")
                self.assertIn("REQ-01", development)
                path.write_text("generated source", encoding="utf-8")
                return {"source": "model_agent"}

            def start(config):
                calls.append("start")
                (batch / holdout.SUITE).write_bytes(config.holdout.read_bytes())
                return {"archive_directory": str(batch), "status": "fail"}

            def propose(config):
                calls.append("propose")
                self.assertEqual(config.batch, batch)
                return {"status": "pending_import"}

            with (patch.object(v04.holdout_agent, "generate", side_effect=generate),
                  patch.object(v03, "start", side_effect=start),
                  patch.object(v03, "propose", side_effect=propose)):
                report = v04.prepare(args)
            self.assertEqual(calls, ["generate", "start", "propose"])
            self.assertEqual(read_object(Path(report["holdout_source"]))["source"], "model_agent")
            self.assertEqual(Path(report["holdout_cases"]).read_text(encoding="utf-8"), "generated source")

    def test_deployment_confirmation_and_noninteractive_override(self):
        with patch("builtins.input", return_value="y"), patch("sys.stderr"):
            self.assertIn("v13", v04.deployment_note(None, "v13", None))
        with patch("builtins.input", side_effect=EOFError), patch("sys.stderr"):
            with self.assertRaisesRegex(ValueError, "部署尚未确认"):
                v04.deployment_note(None, "v13", None)
        with patch("builtins.input", side_effect=AssertionError):
            self.assertEqual(v04.deployment_note("人工核对", "v13", None), "人工核对")
            self.assertIsNone(v04.deployment_note(None, "v13", Path("replay")))
