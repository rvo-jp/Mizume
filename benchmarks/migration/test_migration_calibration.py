import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.migration.migration_calibration import observation


def events(*items):
    return [{"type":"item.completed", "item":item} for item in items]


class CalibrationTests(unittest.TestCase):
    def test_tool_count_and_read_evidence(self):
        answer = {"type":"agent_message","text":"OK"}
        overview = {"type":"mcp_tool_call","server":"mizume","tool":"overview","status":"completed",
                    "arguments":{"names":["fee"]},"result":{"content":[{"type":"text",
                    "text":json.dumps({"roots":[{"name":"fee"}]})}]}}
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            pwd = {"type":"command_execution","command":"/bin/zsh -lc pwd","exit_code":0,"aggregated_output":str(workspace)}
            for profile, item in (("mizume",overview), ("standard",pwd)):
                self.assertTrue(observation(profile, 1, events(item, answer), workspace)["matched_read_instruction"])
                self.assertFalse(observation(profile, 0, events(item, answer), workspace)["matched_read_instruction"])
                self.assertTrue(observation(profile, 0, events(answer), workspace)["matched_read_instruction"])
            for wrong in ({**pwd, "exit_code":1}, {**pwd, "command":"pwd; pwd"}, {**pwd, "aggregated_output":"/"}):
                self.assertFalse(observation("standard", 1, events(wrong, answer), workspace)["matched_read_instruction"])
            for wrong in ({**overview, "arguments":{}}, {**overview, "result":None}):
                self.assertFalse(observation("mizume", 1, events(wrong, answer), workspace)["matched_read_instruction"])
