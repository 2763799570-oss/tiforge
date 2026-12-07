from datetime import datetime, timezone
import unittest

from scripts.normalize_runtime_events import build_nodes
from scripts.generate_scientific_outcomes import extract_phase_result


class LoopTraceTest(unittest.TestCase):
    def test_same_node_and_execution_keep_independent_loop_results(self):
        events = []
        for index in (1, 2):
            start = 1796626349905 + index * 100
            end = start + 35
            candidate = f"C0{index}"
            outputs = {"candidate_id": candidate, "status": "calculated", "database_version": "v1-TiNb"}
            lifecycle = {"node_id": "phase", "execution_id": "same-run", "node_name": "计算评估",
                         "node_type": "Mcp", "start_time": start}
            debug = {"componentId": "phase", "executionId": "same-run", "componentName": "计算评估",
                     "componentType": "jiuwen.mcp", "invokeId": f"call-{index}", "loopNodeId": "loop",
                     "loopIndex": index, "startTime": datetime.fromtimestamp(start / 1000, timezone.utc).isoformat()}
            inputs = {"userFields": {"candidate_id": candidate}}
            events.extend([
                {"event": "node_started", "data": lifecycle | {"inputs": inputs}},
                {"event": "workflow_node_message", "data": debug | {"inputs": inputs}},
                {"event": "node_finished", "data": lifecycle | {"outputs": outputs, "end_time": end}},
                {"event": "workflow_node_message", "data": debug | {"outputs": {"userFields": outputs}}},
            ])

        rows = build_nodes(events, "test-run")
        self.assertEqual([(row["loop_index"], row["duration_ms"], row["event_count"]) for row in rows],
                         [(1, 35, 4), (2, 35, 4)])
        outcomes = [extract_phase_result("test-run", node, "archive/test-run") for node in rows]
        self.assertEqual([(r["candidate_id"], r["outcome_type"], r["invoke_id"]) for r in outcomes],
                         [("C01", "phase_calculated", "call-1"), ("C02", "phase_calculated", "call-2")])
