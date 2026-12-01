"""Tests for the owner-only Discord slash-command registry."""
import unittest
from unittest.mock import Mock, patch

from scripts.register_discord_commands import main


class DiscordCommandRegistryTests(unittest.TestCase):
    @patch.dict("os.environ", {
        "DISCORD_APPLICATION_ID": "123456789012345678",
        "DISCORD_BOT_TOKEN": "secret-token",
    }, clear=True)
    @patch("scripts.register_discord_commands.requests.put")
    def test_registers_approvals_status_and_attention(self, put):
        response = Mock()
        response.ok = True
        response.json.return_value = [
            {"name": "approvals"},
            {"name": "status"},
            {"name": "attention"},
        ]
        put.return_value = response

        main()

        body = put.call_args.kwargs["json"]
        self.assertEqual([command["name"] for command in body], [
            "approvals", "status", "attention"
        ])
        self.assertEqual(put.call_args.kwargs["headers"]["Authorization"], "Bot secret-token")

    @patch.dict("os.environ", {}, clear=True)
    def test_missing_credentials_still_fails_closed(self):
        with self.assertRaises(SystemExit):
            main()


if __name__ == "__main__":
    unittest.main()
