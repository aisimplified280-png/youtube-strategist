"""Regression checks for persisted YouTube comment moderation outcomes."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (
    ROOT / "supabase" / "migrations"
    / "20261201190000_comment_reply_moderation_attention_statuses.sql"
).read_text(encoding="utf-8")


class CommentModerationMigrationTests(unittest.TestCase):
    def test_held_and_spam_outcomes_are_valid_persisted_states(self):
        self.assertIn("'held_for_review'", MIGRATION)
        self.assertIn("'likely_spam'", MIGRATION)
        self.assertIn("comment_reply_drafts_status_check", MIGRATION)

    def test_moderated_outcomes_block_duplicate_reply_drafts(self):
        index_definition = MIGRATION.split("create unique index", 1)[1]
        self.assertIn("'held_for_review'", index_definition)
        self.assertIn("'likely_spam'", index_definition)
        self.assertIn("'verification_unavailable'", index_definition)


if __name__ == "__main__":
    unittest.main()
