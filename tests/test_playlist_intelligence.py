import unittest
from unittest.mock import patch

from core.playlist_intelligence import (
    CHANNEL_ID,
    apply_playlist_action,
    _fetch_creator_content_types,
    _format_label,
    estimate_action_quota,
    validate_recommendation_plan,
)


VIDEO_A = "AAAAAAAAAAA"
VIDEO_B = "BBBBBBBBBBB"
VIDEO_C = "CCCCCCCCCCC"
VIDEO_X = "XXXXXXXXXXX"
PLAYLIST_SOURCE = "PL_SOURCE"
PLAYLIST_TARGET = "PL_TARGET"


def snapshot():
    return {
        "channel_id": CHANNEL_ID,
        "videos": [
            {"video_id": VIDEO_A, "title": "A", "playlist_ids": [PLAYLIST_SOURCE]},
            {"video_id": VIDEO_B, "title": "B", "playlist_ids": [PLAYLIST_SOURCE]},
            {"video_id": VIDEO_C, "title": "C", "playlist_ids": []},
        ],
        "playlists": [
            {"playlist_id": PLAYLIST_SOURCE, "title": "Source", "description": "S", "channel_id": CHANNEL_ID},
            {"playlist_id": PLAYLIST_TARGET, "title": "Target", "description": "T", "channel_id": CHANNEL_ID},
        ],
        "playlist_items": {
            PLAYLIST_SOURCE: [
                {"playlist_item_id": "item-a", "playlist_id": PLAYLIST_SOURCE, "video_id": VIDEO_A, "position": 0},
                {"playlist_item_id": "item-b", "playlist_id": PLAYLIST_SOURCE, "video_id": VIDEO_B, "position": 1},
            ],
            PLAYLIST_TARGET: [],
        },
    }


class FakeRequest:
    def __init__(self, callback):
        self.callback = callback

    def execute(self):
        return self.callback()


class FakeVideos:
    def list(self, *, part, id, maxResults=None):
        ids = id.split(",")
        return FakeRequest(lambda: {
            "items": [
                {"id": video_id, "snippet": {"channelId": CHANNEL_ID}}
                for video_id in ids
                if video_id in {VIDEO_A, VIDEO_B, VIDEO_C}
            ]
        })


class FakePlaylists:
    def __init__(self, parent):
        self.parent = parent

    def list(self, *, part, id=None, mine=None, maxResults=None, **kwargs):
        def response():
            if id:
                items = [self.parent.playlists_by_id[id]] if id in self.parent.playlists_by_id else []
            else:
                items = list(self.parent.playlists_by_id.values()) if mine else []
            return {"items": items}
        return FakeRequest(response)


class FakePlaylistItems:
    def __init__(self, parent):
        self.parent = parent

    def list(self, *, part, playlistId=None, videoId=None, id=None, maxResults=None, pageToken=None, **kwargs):
        def response():
            if videoId:
                lookup_key = (playlistId, videoId)
                attempts = self.parent.video_lookup_counts.get(lookup_key, 0) + 1
                self.parent.video_lookup_counts[lookup_key] = attempts
                if attempts <= self.parent.visibility_delay_reads:
                    return {"items": []}
            if id:
                items = [
                    item
                    for playlist_rows in self.parent.items.values()
                    for item in playlist_rows
                    if item.get("id") == id
                ]
            else:
                items = sorted(
                    self.parent.items.get(playlistId, []),
                    key=lambda item: item.get("snippet", {}).get("position", 0),
                )
                if videoId:
                    items = [
                        item for item in items
                        if (item.get("contentDetails") or {}).get("videoId")
                        == videoId
                        or ((item.get("snippet") or {}).get("resourceId") or {}).get("videoId")
                        == videoId
                    ]
            return {"items": items}
        return FakeRequest(response)

    def insert(self, *, part, body):
        def response():
            playlist_id = body["snippet"]["playlistId"]
            video_id = body["snippet"]["resourceId"]["videoId"]
            item_id = f"item-{playlist_id}-{video_id}"
            self.parent.events.append(("insert", playlist_id, video_id))
            self.parent.items.setdefault(playlist_id, []).append({
                "id": item_id,
                "snippet": {
                    "playlistId": playlist_id,
                    "position": len(self.parent.items.get(playlist_id, [])),
                    "resourceId": {"videoId": video_id},
                },
                "contentDetails": {"videoId": video_id},
            })
            return {"id": item_id}
        return FakeRequest(response)

    def delete(self, *, id):
        def response():
            self.parent.events.append(("delete", id))
            for items in self.parent.items.values():
                items[:] = [item for item in items if item.get("id") != id]
            return {}
        return FakeRequest(response)

    def update(self, *, part, body):
        def response():
            self.parent.events.append(("update", body["id"], body["snippet"]["position"]))
            for items in self.parent.items.values():
                for item in items:
                    if item.get("id") == body["id"]:
                        item["snippet"]["position"] = body["snippet"]["position"]
                        return item
            raise AssertionError("playlist item not found")
        return FakeRequest(response)


class FakeYoutube:
    def __init__(self):
        self.events = []
        self.visibility_delay_reads = 0
        self.video_lookup_counts = {}
        self.playlists_by_id = {
            playlist_id: {
                "id": playlist_id,
                "snippet": {"channelId": CHANNEL_ID, "title": title, "description": description},
                "status": {"privacyStatus": "private"},
                "contentDetails": {"itemCount": 0},
            }
            for playlist_id, title, description in (
                (PLAYLIST_SOURCE, "Source", "S"),
                (PLAYLIST_TARGET, "Target", "T"),
            )
        }
        self.items = {
            PLAYLIST_SOURCE: [
                {
                    "id": "item-a",
                    "snippet": {"position": 0, "resourceId": {"videoId": VIDEO_A}},
                    "contentDetails": {"videoId": VIDEO_A},
                },
                {
                    "id": "item-b",
                    "snippet": {"position": 1, "resourceId": {"videoId": VIDEO_B}},
                    "contentDetails": {"videoId": VIDEO_B},
                },
            ],
            PLAYLIST_TARGET: [],
        }

    def videos(self):
        return FakeVideos()

    def playlists(self):
        return FakePlaylists(self)

    def playlistItems(self):
        return FakePlaylistItems(self)


class PlaylistPlanTests(unittest.TestCase):

    def test_shorts_classification_uses_analytics_type_not_duration(self):
        self.assertEqual(_format_label(95, "SHORTS"), "YouTube Short (Analytics-confirmed)")
        self.assertEqual(
            _format_label(95, "VIDEO_ON_DEMAND"),
            "Standard video under 3 minutes (Analytics-confirmed)",
        )
        self.assertIn("unconfirmed", _format_label(95).lower())

    @patch("youtube_analytics_connector._query_analytics")
    def test_creator_content_type_is_read_as_raw_analytics_dimension(self, query):
        query.return_value = [
            {"video": VIDEO_A, "creatorContentType": "SHORTS", "views": 100},
            {"video": VIDEO_B, "creatorContentType": "VIDEO_ON_DEMAND", "views": 50},
        ]
        values, status = _fetch_creator_content_types(object(), [VIDEO_A, VIDEO_B])
        self.assertEqual(values[VIDEO_A], "SHORTS")
        self.assertEqual(values[VIDEO_B], "VIDEO_ON_DEMAND")
        self.assertIn("2 of 2", status)
        self.assertEqual(query.call_args.kwargs["dimensions"], "video,creatorContentType")
        self.assertEqual(query.call_args.kwargs["video_ids"], [VIDEO_A, VIDEO_B])

    @patch("core.playlist_intelligence.time.sleep")
    def test_add_retries_only_membership_read_after_delayed_visibility(self, sleep):
        youtube = FakeYoutube()
        youtube.visibility_delay_reads = 1

        result = apply_playlist_action(youtube, {
            "action": "add_to_playlist",
            "playlist_id": PLAYLIST_TARGET,
            "video_ids": [VIDEO_C],
        }, snapshot())

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["added_video_ids"], [VIDEO_C])
        self.assertEqual(
            [event for event in youtube.events if event[0] == "insert"],
            [("insert", PLAYLIST_TARGET, VIDEO_C)],
        )
        self.assertEqual(youtube.video_lookup_counts[(PLAYLIST_TARGET, VIDEO_C)], 2)
        sleep.assert_called_once()

    @patch("core.playlist_intelligence.time.sleep")
    def test_unverified_add_is_inserted_only_once_and_warns_to_check_studio(self, sleep):
        youtube = FakeYoutube()
        youtube.visibility_delay_reads = 10

        with self.assertRaisesRegex(RuntimeError, "did not appear in three verification checks"):
            apply_playlist_action(youtube, {
                "action": "add_to_playlist",
                "playlist_id": PLAYLIST_TARGET,
                "video_ids": [VIDEO_C],
            }, snapshot())

        self.assertEqual(
            [event for event in youtube.events if event[0] == "insert"],
            [("insert", PLAYLIST_TARGET, VIDEO_C)],
        )
        # The fake has the inserted item; only the filtered read-back is delayed.
        self.assertTrue(any(
            (item.get("contentDetails") or {}).get("videoId") == VIDEO_C
            for item in youtube.items[PLAYLIST_TARGET]
        ))
        self.assertEqual(youtube.video_lookup_counts[(PLAYLIST_TARGET, VIDEO_C)], 3)
        self.assertEqual(sleep.call_count, 2)

    def test_add_plan_omits_items_already_in_destination(self):
        current = snapshot()
        # A is already in the destination; B is not. Keep A in the source too
        # to verify that multiple playlist memberships are supported. The plan
        # must retain only the missing membership instead of dropping the action.
        current["videos"][0]["playlist_ids"] = [PLAYLIST_SOURCE, PLAYLIST_TARGET]
        current["playlist_items"][PLAYLIST_TARGET] = [{
            "playlist_item_id": "item-target-a",
            "playlist_id": PLAYLIST_TARGET,
            "video_id": VIDEO_A,
            "position": 0,
        }]
        self.assertNotIn(PLAYLIST_TARGET, current["videos"][1]["playlist_ids"])
        plan = validate_recommendation_plan({
            "summary": "Add B",
            "actions": [{
                "action": "add_to_playlist",
                "playlist_id": PLAYLIST_TARGET,
                "video_ids": [VIDEO_A, VIDEO_B],
                "reason": "Keep the series together",
            }],
        }, current)
        self.assertEqual(len(plan["actions"]), 1)
        self.assertEqual(plan["actions"][0]["video_ids"], [VIDEO_B])

    def test_remove_plan_skips_entries_already_absent_from_selected_playlist(self):
        plan = validate_recommendation_plan({
            "summary": "Remove an obsolete entry",
            "actions": [{
                "action": "remove_from_playlist",
                "playlist_id": PLAYLIST_TARGET,
                "video_ids": [VIDEO_C],
                "reason": "The selected entry is already absent.",
            }],
        }, snapshot())
        self.assertEqual(plan["actions"], [])

    def test_partial_remove_keeps_present_entries_and_reports_absent_ones(self):
        current = snapshot()
        current["playlist_items"][PLAYLIST_TARGET] = [{
            "playlist_item_id": "item-target-a",
            "playlist_id": PLAYLIST_TARGET,
            "video_id": VIDEO_A,
            "position": 0,
        }]
        plan = validate_recommendation_plan({
            "summary": "Remove selected entries",
            "actions": [{
                "action": "remove_from_playlist",
                "playlist_id": PLAYLIST_TARGET,
                "video_ids": [VIDEO_A, VIDEO_B],
            }],
        }, current)
        self.assertEqual(len(plan["actions"]), 1)
        self.assertEqual(plan["actions"][0]["video_ids"], [VIDEO_A])
        self.assertEqual(plan["actions"][0]["already_absent_video_ids"], [VIDEO_B])

    def test_remove_executor_does_not_claim_or_send_delete_for_absent_video(self):
        youtube = FakeYoutube()
        result = apply_playlist_action(youtube, {
            "action": "remove_from_playlist",
            "playlist_id": PLAYLIST_TARGET,
            "video_ids": [VIDEO_C],
        }, snapshot())
        self.assertEqual(result["removed_video_ids"], [])
        self.assertEqual(result["already_absent_video_ids"], [VIDEO_C])
        self.assertFalse(any(event[0] == "delete" for event in youtube.events))

    def test_remove_executor_deletes_and_verifies_only_present_playlist_entry(self):
        youtube = FakeYoutube()
        result = apply_playlist_action(youtube, {
            "action": "remove_from_playlist",
            "playlist_id": PLAYLIST_SOURCE,
            "video_ids": [VIDEO_A, VIDEO_C],
        }, snapshot())
        self.assertEqual(result["removed_video_ids"], [VIDEO_A])
        self.assertEqual(result["already_absent_video_ids"], [VIDEO_C])
        self.assertEqual(
            [event for event in youtube.events if event[0] == "delete"],
            [("delete", "item-a")],
        )

    def test_new_playlist_requires_at_least_three_videos(self):
        with self.assertRaisesRegex(ValueError, "at least three"):
            validate_recommendation_plan({
                "actions": [{
                    "action": "create_playlist",
                    "title": "A new series",
                    "description": "A useful description",
                    "video_ids": [VIDEO_A, VIDEO_B],
                }],
            }, snapshot())

    def test_plan_rejects_video_outside_owner_upload_catalogue(self):
        with self.assertRaisesRegex(ValueError, "outside the owner catalogue"):
            validate_recommendation_plan({
                "actions": [{
                    "action": "add_to_playlist",
                    "playlist_id": PLAYLIST_TARGET,
                    "video_ids": [VIDEO_X],
                }],
            }, snapshot())

    def test_move_requires_video_in_source_playlist(self):
        with self.assertRaisesRegex(ValueError, "not in the source"):
            validate_recommendation_plan({
                "actions": [{
                    "action": "move_between_playlists",
                    "source_playlist_id": PLAYLIST_SOURCE,
                    "playlist_id": PLAYLIST_TARGET,
                    "video_ids": [VIDEO_C],
                }],
            }, snapshot())


    def test_ai_created_playlist_cannot_be_public(self):
        with self.assertRaisesRegex(ValueError, "must be private"):
            validate_recommendation_plan({
                "actions": [{
                    "action": "create_playlist",
                    "title": "Public learning path",
                    "privacy_status": "public",
                    "video_ids": [VIDEO_A, VIDEO_B, VIDEO_C],
                }],
            }, snapshot())

    def test_rename_rejects_existing_playlist_title(self):
        with self.assertRaisesRegex(ValueError, "already uses this title"):
            validate_recommendation_plan({
                "actions": [{
                    "action": "rename_playlist",
                    "playlist_id": PLAYLIST_SOURCE,
                    "new_title": "Target",
                }],
            }, snapshot())

    def test_new_playlist_is_private_by_default_and_uses_three_uploads(self):
        plan = validate_recommendation_plan({
            "actions": [{
                "action": "create_playlist",
                "title": "New learning path",
                "description": "Videos in sequence",
                "video_ids": [VIDEO_A, VIDEO_B, VIDEO_C],
            }],
        }, snapshot())
        self.assertEqual(plan["actions"][0]["privacy_status"], "private")


    def test_reorder_requires_every_owner_video_in_the_playlist(self):
        with self.assertRaisesRegex(ValueError, "every owner video"):
            validate_recommendation_plan({
                "actions": [{
                    "action": "reorder_playlist",
                    "playlist_id": PLAYLIST_SOURCE,
                    "video_ids": [VIDEO_B],
                }],
            }, snapshot())

    def test_reorder_updates_positions_and_verifies_order(self):
        youtube = FakeYoutube()
        result = apply_playlist_action(youtube, {
            "action": "reorder_playlist",
            "playlist_id": PLAYLIST_SOURCE,
            "video_ids": [VIDEO_B, VIDEO_A],
        }, snapshot())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["ordered_video_ids"], [VIDEO_B, VIDEO_A])
        updates = [event for event in youtube.events if event[0] == "update"]
        self.assertEqual([event[2] for event in updates], [0, 1])

    def test_move_quota_is_two_writes_per_video(self):
        action = {
            "action": "move_between_playlists",
            "video_ids": [VIDEO_A, VIDEO_B],
        }
        self.assertEqual(estimate_action_quota(action), 200)

    def test_move_adds_and_verifies_destination_before_source_delete(self):
        youtube = FakeYoutube()
        result = apply_playlist_action(youtube, {
            "action": "move_between_playlists",
            "source_playlist_id": PLAYLIST_SOURCE,
            "playlist_id": PLAYLIST_TARGET,
            "video_ids": [VIDEO_A],
        }, snapshot())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["moved_video_ids"], [VIDEO_A])
        operations = [event[0] for event in youtube.events]
        self.assertEqual(operations[0], "insert")
        self.assertIn("delete", operations)
        self.assertLess(operations.index("insert"), operations.index("delete"))
        self.assertFalse(any(
            item.get("contentDetails", {}).get("videoId") == VIDEO_A
            for item in youtube.items[PLAYLIST_SOURCE]
        ))
        self.assertTrue(any(
            item.get("contentDetails", {}).get("videoId") == VIDEO_A
            for item in youtube.items[PLAYLIST_TARGET]
        ))


if __name__ == "__main__":
    unittest.main()
