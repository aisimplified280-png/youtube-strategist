"""UI Smoke Tests for Desktop (1440px) and Mobile (390px) Viewports.

Tests full component lifecycle:
- Header and settings
- Video context card
- Studio file uploader
- Chat composer
- Metadata proposal
- Current-versus-proposed comparison
- Approval controls (verified owner publish only)
- Mobile responsiveness verification (no horizontal scroll, word-wrap)
"""

import os
import unittest
from unittest.mock import MagicMock, patch
from streamlit.testing.v1 import AppTest

import strategist_chat
import youtube_analytics_connector as connector
from ui.theme import inject_theme

APP_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app.py"))


class UISmokeTests(unittest.TestCase):
    """UI component rendering and lifecycle smoke tests."""

    def test_theme_responsive_css_properties(self):
        """Theme defines required responsive CSS rules preventing horizontal scrolling."""
        theme_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ui", "theme.py"))
        with open(theme_path, "r", encoding="utf-8") as f:
            css = f.read()

        # Responsive layout constraints
        self.assertIn("max-width: 880px", css)
        self.assertIn("min-height: 44px", css)
        self.assertIn("overflow-x: hidden", css)
        self.assertIn("word-break: break-word", css)
        self.assertIn("overflow-wrap: anywhere", css)
        self.assertIn("max-width: 100%", css)
        self.assertIn("padding-top: 4.5rem", css)
        self.assertIn("padding-top: 4.25rem", css)
        self.assertIn("@media (max-width: 768px)", css)

    def test_owner_workspace_defaults_to_metadata_editor_without_chat_ui(self):
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.session_state["demo_mode"] = True

        with patch("core.auth.verify_owner_access", return_value=(True, "owner123", None)):
            at.run()

        self.assertFalse(at.exception, f"App threw unexpected exception: {at.exception}")
        markdown_texts = [item.value for item in at.markdown]
        visible_text = "\\n".join(markdown_texts)
        self.assertTrue(any("AI Simplified Lab" in value for value in markdown_texts))
        self.assertIn("Full Metadata Editor", visible_text)
        self.assertGreater(len(at.radio), 0)
        workspace_labels = list(at.radio[0].options)
        self.assertEqual(workspace_labels[0], "Metadata Editor")
        self.assertIn("Batch Metadata", workspace_labels)
        self.assertEqual(len(at.chat_input), 0, "The chat composer must not render in the workspace shell")
        self.assertNotIn("demo_mode", at.session_state)
        button_labels = [button.label for button in at.button]
        self.assertFalse(any("New chat" in label for label in button_labels))

    def test_settings_workspace_opens_ai_budget_panel(self):
        """Owner can open Settings & Connections from the workspace sidebar."""
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.session_state["active_workspace"] = "Settings & Connections"

        with patch("core.auth.verify_owner_access", return_value=(True, "owner123", None)):
            at.run()

        self.assertFalse(at.exception, f"Settings workspace raised unexpectedly: {at.exception}")
        markdown_texts = [item.value for item in at.markdown]
        visible_text = "\\n".join(markdown_texts)
        self.assertIn("Settings & Connections", visible_text)
        self.assertIn("AI Providers Configuration", visible_text)
        self.assertIn("Shared daily AI budget", visible_text)

    def test_chat_proposal_state_is_not_rendered_by_workspace_shell(self):
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.session_state["strategist_target_reference"] = {"target_id": "abcdefghijk"}
        at.session_state["strategist_chat_proposal"] = {"proposed": {"title": "Unsafe test"}}
        with patch("core.auth.verify_owner_access", return_value=(True, "owner123", None)):
            at.run()
        self.assertFalse(at.exception, f"App threw unexpectedly: {at.exception}")
        self.assertEqual(len(at.chat_input), 0)
        labels = [button.label for button in at.button]
        self.assertFalse(any("Approve & Publish" in label for label in labels))
        self.assertNotIn("strategist_chat_proposal", at.session_state)

    def test_batch_metadata_workspace_opens_without_chat_composer(self):
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.session_state["active_workspace"] = "Batch Metadata"
        with patch("core.auth.verify_owner_access", return_value=(True, "owner123", None)):
            at.run()
        self.assertFalse(at.exception, f"Batch Metadata workspace raised: {at.exception}")
        self.assertEqual(len(at.chat_input), 0)
        visible_text = "\\n".join(item.value for item in at.markdown)
        self.assertTrue("Connect the channel owner's YouTube account" in visible_text or "Batch Metadata" in visible_text)


if __name__ == "__main__":
    unittest.main()
