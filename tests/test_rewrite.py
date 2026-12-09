import unittest

import rewrite


class HumanizeRoutingTests(unittest.TestCase):
    def test_humanizing_requests_use_the_meaning_preserving_editor_prompt(self):
        for instruction in ("humanize this", "make this sound less AI-generated", "make this more natural"):
            with self.subTest(instruction=instruction):
                self.assertIs(rewrite._system_for(instruction, "replace"), rewrite.HUMANIZE_SYSTEM)

    def test_other_rewrites_and_replies_keep_their_existing_prompts(self):
        self.assertIs(rewrite._system_for("fix the grammar", "replace"), rewrite.SYSTEM)
        self.assertIs(rewrite._system_for("humanize this reply", "reply"), rewrite.REPLY_SYSTEM)

    def test_humanizing_selected_text_routes_to_the_rewrite_tool(self):
        import brain

        self.assertIsNotNone(brain.ACTION_CUES["rewrite_text"].search("humanize the selected text"))


if __name__ == "__main__":
    unittest.main()
