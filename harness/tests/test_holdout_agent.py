import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from harness.core import holdout, holdout_agent


MATERIAL = {
    "exploratory": {"application": "轨道车辆仪器托架", "candidate_count": 2},
    "feasible_range": {"application": "海上设备连接法兰", "candidate_count": 1, "element": "Nb", "bounds": [4, 9]},
    "excess_total": {"application": "化工容器支承件", "candidate_count": 2, "elements": ["Nb", "Ta"],
                     "minimums": [58, 49]},
    "conflicting_exact": {"application": "焊接工装压紧件", "candidate_count": 3, "element": "Mo",
                          "percentages": [4, 7]},
}


class HoldoutAuthorTest(unittest.TestCase):
    def test_author_retries_invalid_math_and_never_receives_development_inputs(self):
        invalid = MATERIAL | {"excess_total": MATERIAL["excess_total"] | {"minimums": [45, 40]}}
        responses = [{"choices": [{"message": {"role": "assistant", "content": json.dumps(item)}}]}
                     for item in (invalid, MATERIAL)]
        development = {"DEV-01": {"case_id": "DEV-01", "inputs": {"query": "private development input"}}}
        with TemporaryDirectory() as directory, patch.object(holdout_agent.model_agent, "read_api_key",
                                                             return_value="test-key"), patch.object(
            holdout_agent.requests, "Session"
        ) as session_factory:
            session = session_factory.return_value.__enter__.return_value
            response = session.post.return_value.__enter__.return_value
            response.status_code = 200
            response.json.side_effect = responses
            path = Path(directory) / holdout.SUITE
            metadata = holdout_agent.generate(path, development)
            self.assertEqual(metadata["attempt"], 2)
            self.assertEqual(metadata["source"], "model_agent")
            cases = holdout.validate(path, development)
            self.assertEqual([case["expected"]["fields"]["clarification_needed"] for case in cases.values()],
                             [False, False, True, True])
            self.assertEqual(cases["HOLD-AUTO-03"]["expected"]["reply_terms"], ["Nb", "Ta"])
            self.assertTrue(all(case["expected"]["budget"] == holdout_agent.BUDGET for case in cases.values()))
            for call in session.post.call_args_list:
                request = call.kwargs["json"]
                self.assertNotIn("tools", request)
                self.assertNotIn("private development input", json.dumps(request))
