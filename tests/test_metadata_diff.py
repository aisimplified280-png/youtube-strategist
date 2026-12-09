import unittest

from core.metadata_diff import build_metadata_diff, metadata_changed_fields, tags_equal


class MetadataDiffTests(unittest.TestCase):
    def test_tags_are_order_insensitive_and_case_insensitive(self):
        self.assertTrue(tags_equal(["AI", "Gemini"], ["gemini", " ai "]))
        self.assertEqual(
            metadata_changed_fields(
                {"title": "Same", "description": "Same", "tags": ["AI", "Gemini"]},
                {"title": "Same", "description": "Same", "tags": ["gemini", " ai "]},
            ),
            [],
        )

    def test_real_tag_additions_and_removals_are_detected(self):
        diff = build_metadata_diff(
            {"title": "Same", "description": "Learn #AI", "tags": ["AI", "Python"]},
            {"title": "Same", "description": "Learn #AI #Gemini", "tags": ["AI", "Gemini"]},
        )
        self.assertEqual(diff["changed_fields"], ["description", "tags"])
        self.assertEqual(diff["tags"]["added"], ["Gemini"])
        self.assertEqual(diff["tags"]["removed"], ["Python"])
        self.assertEqual(diff["hashtags"]["added"], ["#Gemini"])
        self.assertEqual(diff["hashtags"]["removed"], [])

    def test_description_diff_preserves_full_before_and_after_text(self):
        before = {"title": "Old", "description": "Old first line\nOld second line", "tags": []}
        proposed = {"title": "New", "description": "New first line\nNew second line", "tags": []}
        diff = build_metadata_diff(before, proposed)
        self.assertEqual(diff["title"]["before"], "Old")
        self.assertEqual(diff["title"]["after"], "New")
        self.assertEqual(diff["description"]["before"], before["description"])
        self.assertEqual(diff["description"]["after"], proposed["description"])

    def test_tag_reorder_is_explicitly_marked_as_non_change(self):
        diff = build_metadata_diff(
            {"title": "Same", "description": "", "tags": ["AI", "Python"]},
            {"title": "Same", "description": "", "tags": ["Python", "AI"]},
        )
        self.assertTrue(diff["tags"]["reordered_only"])
        self.assertEqual(diff["changed_fields"], [])


if __name__ == "__main__":
    unittest.main()
