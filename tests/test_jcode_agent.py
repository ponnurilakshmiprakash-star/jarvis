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
import tools  # noqa: E402,F401  (tools_extra imports tools: import it first, or the cycle fails)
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


    def test_dva_models_are_not_sent_to_openrouter(self):
        with mock.patch.dict(os.environ, {"JARVIS_MODEL": ""}):
            self.assertEqual(jcode_agent._openrouter_model("dva/claude-sonnet-5-max"),
                             "anthropic/claude-sonnet-5.5")
        with mock.patch.dict(os.environ, {"JARVIS_MODEL": "anthropic/claude-sonnet-5.5"}):
            self.assertEqual(jcode_agent._openrouter_model("dva/whatever"), "anthropic/claude-sonnet-5.5")
        self.assertEqual(jcode_agent._openrouter_model("anthropic/claude-opus-5.5"),
                         "anthropic/claude-opus-5.5")

    def test_omniroute_failure_falls_back_to_openrouter(self):
        calls = []

        def fake(exe, values, provider, model, task, folder, url=""):
            calls.append((provider, model))
            return provider == "openrouter", "hello"

        with mock.patch.object(jcode_agent, "binary", return_value=Path("jcode.exe")), \
                mock.patch.object(jcode_agent, "_env", return_value={"OPENROUTER_API_KEY": "k",
                                                                     "OMNIROUTE_API_KEY": "o"}), \
                mock.patch.object(jcode_agent, "_omniroute_has", return_value=True), \
                mock.patch.object(jcode_agent, "_run_once", side_effect=fake):
            out = jcode_agent._run("Say hello", "dva/claude-sonnet-5-max")

        self.assertEqual(out, "hello")
        self.assertEqual([c[0] for c in calls], ["omniroute", "openrouter"])
        self.assertEqual(calls[1][1], "anthropic/claude-sonnet-5.5")

    def test_a_bad_timeout_setting_is_ignored(self):
        with mock.patch.dict(os.environ, {"JCODE_TIMEOUT_SECONDS": "soon"}):
            self.assertEqual(jcode_agent._timeout(), 300)

    def test_no_credit_message(self):
        with mock.patch.object(jcode_agent, "binary", return_value=Path("jcode.exe")), \
                mock.patch.object(jcode_agent, "_env", return_value={"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(jcode_agent, "_run_once",
                                  return_value=(False, "status: 402 Payment Required")):
            self.assertIn("no credit", jcode_agent._run("x", "anthropic/claude-sonnet-5.5"))


if __name__ == "__main__":
    unittest.main()
