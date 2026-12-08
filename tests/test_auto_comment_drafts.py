import unittest
from unittest.mock import patch

from core.comments.auto_drafts import generate_safe_comment_reply_drafts


class Store:
    owner_key = "owner-hash"
    def __init__(self):
        self.created = []
    def list_comment_reply_drafts(self, limit=100):
        return []
    def create_comment_reply_draft(self, values):
        self.created.append(values)
        return {"id": f"draft-{len(self.created)}"}


class AutoCommentDraftTests(unittest.TestCase):
    def setUp(self):
        self.threads = [
            {
                "thread_id": "thread-positive", "top_level_comment_id": "comment-positive",
                "channel_id": "AI_SIMPLIFIED_CHANNEL", "video_id": None,
                "text": "Great explanation, thank you!", "author_display_name": "Viewer",
                "can_reply": True, "owner_unanswered": True, "replies": [],
            },
            {
                "thread_id": "thread-neutral", "top_level_comment_id": "comment-neutral",
                "channel_id": "AI_SIMPLIFIED_CHANNEL", "video_id": None,
                "text": "Can you explain the setup?", "author_display_name": "Viewer",
                "can_reply": True, "owner_unanswered": True, "replies": [],
            },
            {
                "thread_id": "thread-negative", "top_level_comment_id": "comment-negative",
                "channel_id": "AI_SIMPLIFIED_CHANNEL", "video_id": None,
                "text": "This is incorrect.", "author_display_name": "Viewer",
                "can_reply": True, "owner_unanswered": True, "replies": [],
            },
        ]

    @patch("core.comments.auto_drafts.CHANNEL_ID", "AI_SIMPLIFIED_CHANNEL")
    @patch("core.comments.auto_drafts.list_latest_unanswered_comment_threads")
    @patch("core.comments.auto_drafts.analyze_comment_thread")
    def test_only_high_confidence_positive_and_neutral_safe_drafts_are_staged(
        self, analyze, scan
    ):
        scan.return_value = {"items": self.threads, "scanned_count": 3, "max_age_days": 7}
        analyze.side_effect = [
            {"sentiment": "positive", "confidence": 0.92, "reply_recommendation": "reply",
             "needs_fact_check": False, "suggested_reply": "Thanks for watching!"},
            {"sentiment": "neutral", "confidence": 0.88, "reply_recommendation": "reply",
             "needs_fact_check": False, "suggested_reply": "Which step should I explain?"},
            {"sentiment": "negative", "confidence": 0.99, "reply_recommendation": "reply",
             "needs_fact_check": False, "suggested_reply": "Thanks for your feedback."},
        ]
        store = Store()
        result = generate_safe_comment_reply_drafts(object(), store, {}, limit=5)
        self.assertEqual(result["staged"], 2)
        self.assertEqual(result["skipped_unsafe"], 1)
        self.assertEqual([row["parent_comment_id"] for row in store.created],
                         ["comment-positive", "comment-neutral"])
        self.assertTrue(all(row["status"] == "pending_review" for row in store.created))
        self.assertTrue(all(row["approval_digest"] for row in store.created))

    @patch("core.comments.auto_drafts.CHANNEL_ID", "AI_SIMPLIFIED_CHANNEL")
    @patch("core.comments.auto_drafts.list_latest_unanswered_comment_threads")
    @patch("core.comments.auto_drafts.analyze_comment_thread")
    def test_fact_checked_low_confidence_or_fallback_drafts_are_not_staged(self, analyze, scan):
        scan.return_value = {"items": self.threads[:1], "scanned_count": 1, "max_age_days": 7}
        analyze.return_value = {
            "sentiment": "positive", "confidence": 0.55,
            "reply_recommendation": "reply", "needs_fact_check": False,
            "suggested_reply": "Thanks for watching!",
        }
        store = Store()
        result = generate_safe_comment_reply_drafts(object(), store, {})
        self.assertEqual(result["staged"], 0)
        self.assertEqual(result["skipped_unsafe"], 1)
        self.assertEqual(store.created, [])


if __name__ == "__main__":
    unittest.main()
