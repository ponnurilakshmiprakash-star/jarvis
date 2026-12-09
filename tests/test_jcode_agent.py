import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import jcode_agent  # noqa: E402
import tools_extra  # noqa: E402


class JcodeAgentTests(unittest.TestCase):
    def test_tool_is_registered(self):
        tool = next(t for t in tools_extra.TOOLS if t["name"] == "jcode")
        self.assertIn("Sonnet 5.5", tool["description"])
        self.assertIn("Opus 5.5", tool["description"])
        self.assertIs(tools_extra.jcode, tools_extra.FUNCTIONS["jcode"])

    def test_status_reports_missing_binary(self):
        with mock.patch.object(jcode_agent, "binary", return_value=None):
            self.assertIn("not built", jcode_agent.jcode(action="status"))

    def test_run_selects_sonnet_and_review_selects_opus(self):
        calls = []

        def fake_run(task, model, workdir):
            calls.append((task, model, workdir))
            return "ok"

        with mock.patch.object(jcode_agent, "_run", side_effect=fake_run):
            jcode_agent.jcode(action="run", task="Implement feature", workdir="D:\\jarvis")
            jcode_agent.jcode(action="review", task="Review feature", workdir="D:\\jarvis")

        self.assertEqual(calls[0][1], "dva/claude-sonnet-5-max")
        self.assertEqual(calls[1][1], "dva/claude-opus-5-max")

    def test_run_requires_a_task(self):
        self.assertIn("coding task", jcode_agent.jcode(action="run"))


if __name__ == "__main__":
    unittest.main()
