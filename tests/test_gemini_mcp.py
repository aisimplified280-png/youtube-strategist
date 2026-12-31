"""Security-boundary tests for the Gemini MCP integration."""
from __future__ import annotations

import asyncio
import importlib.util
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

if importlib.util.find_spec("mcp") is None:
    raise unittest.SkipTest("The MCP SDK is installed only in the isolated MCP service test environment.")

from core.mcp_auth import GoogleOwnerOAuthProvider
from mcp.server.auth.provider import AuthorizationCode
from mcp.shared.auth import OAuthClientInformationFull
from mcp_server import StrategistBackend, _youtube_duration_seconds, build_metadata_proposal


class OAuthTokenTests(unittest.TestCase):
    def setUp(self):
        self.provider = GoogleOwnerOAuthProvider(
            base_url="https://mcp.example.test",
            resource_url="https://mcp.example.test/mcp",
            google_client_id="google-client-id",
            google_client_secret="google-client-secret",
            owner_email="owner@example.com",
            token_signing_secret="s" * 48,
        )

    def test_signed_token_is_audience_and_owner_email_bound(self):
        token = self.provider._mint_access_token(
            client_id="registered-client",
            scopes=["channel.read", "metadata.draft"],
            subject="stable-google-subject",
            email="owner@example.com",
        )
        decoded = self.provider._decode_access_token(token)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded["sub"], "stable-google-subject")
        self.assertEqual(decoded["aud"], "https://mcp.example.test/mcp")

    def test_content_plan_scope_is_accepted_by_signed_owner_tokens(self):
        token = self.provider._mint_access_token(
            client_id="registered-client",
            scopes=["channel.read", "content.plan"],
            subject="stable-google-subject",
            email="owner@example.com",
        )
        decoded = self.provider._decode_access_token(token)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded["scope"], ["channel.read", "content.plan"])

    def test_tampered_token_is_rejected(self):
        token = self.provider._mint_access_token(
            client_id="registered-client",
            scopes=["channel.read"],
            subject="stable-google-subject",
            email="owner@example.com",
        )
        encoded, signature = token.split(".", 1)
        tampered_encoded = ("A" if encoded[0] != "A" else "B") + encoded[1:]
        tampered = tampered_encoded + "." + signature
        self.assertIsNone(self.provider._decode_access_token(tampered))

    def test_expired_token_is_rejected(self):
        token = self.provider._mint_access_token(
            client_id="registered-client",
            scopes=["channel.read"],
            subject="stable-google-subject",
            email="owner@example.com",
        )
        encoded, _ = token.split(".", 1)
        import base64
        import hashlib
        import hmac
        import json

        payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        payload["exp"] = int(time.time()) - 1
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        new_encoded = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        signature = hmac.new(
            self.provider.token_signing_secret,
            new_encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
        signed = new_encoded + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
        self.assertIsNone(self.provider._decode_access_token(signed))

    def test_wrong_email_token_is_rejected(self):
        token = self.provider._mint_access_token(
            client_id="registered-client",
            scopes=["channel.read"],
            subject="different-google-subject",
            email="not-the-owner@example.com",
        )
        self.assertIsNone(self.provider._decode_access_token(token))

    def test_authorization_code_exchange_uses_sdk_model_and_persisted_owner_identity(self):
        client = OAuthClientInformationFull(
            client_id="registered-client",
            redirect_uris=["https://oauth-redirect.googleusercontent.com/r/custom-mcp-123"],
            token_endpoint_auth_method="none",
        )
        payload = {
            "client_id": "registered-client",
            "scopes": ["channel.read", "metadata.draft"],
            "expires_at": int(time.time()) + 300,
            "code_challenge": "pkce-challenge",
            "redirect_uri": "https://oauth-redirect.googleusercontent.com/r/custom-mcp-123",
            "redirect_uri_provided_explicitly": True,
            "resource": "https://mcp.example.test/mcp",
            "subject": "stable-google-subject",
            "email": "owner@example.com",
        }
        store = MagicMock()
        store._request.side_effect = [
            [{"payload": payload}],
            [{"payload": payload}],
            [],
        ]
        with patch.object(self.provider, "_db", return_value=store):
            authorization_code = asyncio.run(
                self.provider.load_authorization_code(client, "one-time-code")
            )
            self.assertIsInstance(authorization_code, AuthorizationCode)
            result = asyncio.run(
                self.provider.exchange_authorization_code(client, authorization_code)
            )
        decoded = self.provider._decode_access_token(result.access_token)
        self.assertEqual(decoded["sub"], "stable-google-subject")
        self.assertEqual(decoded["email"], "owner@example.com")
        self.assertTrue(result.refresh_token)

    def test_gemini_official_redirect_variants_are_allowed(self):
        client = SimpleNamespace(redirect_uris=[
            "https://oauth-redirect.googleusercontent.com/r/custom-mcp-123",
            "https://oauth-redirect.googleusercontent.com/a/custom-mcp-123",
            "https://oauth-redirect-sandbox.googleusercontent.com/r/custom-mcp-123",
            "https://oauth-redirect-test.googleusercontent.com/a/custom-mcp-123",
        ])
        self.provider._validate_client_redirect_uris(client)

    def test_localhost_cli_redirect_is_allowed(self):
        client = SimpleNamespace(redirect_uris=[
            "http://localhost:43127/oauth/callback",
            "http://127.0.0.1:43291/oauth/callback",
        ])
        self.provider._validate_client_redirect_uris(client)

    def test_untrusted_redirect_host_is_rejected(self):
        client = SimpleNamespace(redirect_uris=[
            "https://attacker.example/callback",
        ])
        with self.assertRaises(ValueError):
            self.provider._validate_client_redirect_uris(client)


class MetadataDraftTests(unittest.TestCase):
    def setUp(self):
        self.before = {
            "snippet": {
                "title": "Original title",
                "description": "Original description",
                "tags": ["original"],
                "categoryId": "28",
                "defaultLanguage": "en",
            },
            "status": {"privacyStatus": "public"},
        }

    def test_title_patch_preserves_every_unmodified_field(self):
        proposed, changed = build_metadata_proposal(
            self.before,
            {"title": "A better title"},
        )
        self.assertEqual(changed, ["title"])
        self.assertEqual(proposed["snippet"]["title"], "A better title")
        self.assertEqual(proposed["snippet"]["description"], "Original description")
        self.assertEqual(proposed["snippet"]["tags"], ["original"])
        self.assertEqual(proposed["snippet"]["categoryId"], "28")
        self.assertEqual(proposed["status"], {"privacyStatus": "public"})

    def test_metadata_proposal_syncs_default_language_but_preserves_other_locales(self):
        before = {
            "snippet": {
                "title": "Original title",
                "description": "Original description",
                "tags": ["original"],
                "categoryId": "28",
                "defaultLanguage": "en",
            },
            "localizations": {
                "en": {
                    "title": "Original title",
                    "description": "Original description",
                },
                "te": {
                    "title": "స్థానిక శీర్షిక",
                    "description": "స్థానిక వివరణ",
                },
            },
        }
        proposed, changed = build_metadata_proposal(
            before,
            {"title": "Updated title", "description": "Updated description"},
        )

        self.assertEqual(proposed["snippet"]["title"], "Updated title")
        self.assertEqual(proposed["localizations"]["en"]["title"], "Updated title")
        self.assertEqual(proposed["localizations"]["en"]["description"], "Updated description")
        self.assertEqual(proposed["localizations"]["te"], before["localizations"]["te"])
        self.assertIn("localizations.en", changed)

    def test_unsupported_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            build_metadata_proposal(self.before, {"status": {"privacyStatus": "private"}})

    def test_no_op_draft_is_rejected(self):
        with self.assertRaises(ValueError):
            build_metadata_proposal(self.before, {"title": "Original title"})

    def test_invalid_title_is_rejected(self):
        with self.assertRaises(Exception):
            build_metadata_proposal(self.before, {"title": ""})


class ChannelCatalogTests(unittest.TestCase):
    def setUp(self):
        self.backend = StrategistBackend()
        self.youtube = MagicMock()
        self.youtube.channels.return_value.list.return_value.execute.return_value = {
            "items": [{
                "id": "UCS6Sb5rfaEnWTVPGyQlnHFQ",
                "contentDetails": {
                    "relatedPlaylists": {"uploads": "UU-SimplifiedLabUploads"}
                },
            }]
        }

    def _install_page(self, playlist_response, video_response):
        self.youtube.playlistItems.return_value.list.return_value.execute.return_value = playlist_response
        self.youtube.videos.return_value.list.return_value.execute.return_value = video_response

    def test_returns_owner_uploads_and_pagination_token(self):
        self._install_page(
            {
                "items": [
                    {"contentDetails": {"videoId": "3nuB0oZjFF4"}},
                    {"contentDetails": {"videoId": "yxO0onxIiww"}},
                ],
                "pageInfo": {"totalResults": 337, "resultsPerPage": 2},
                "nextPageToken": "opaque-next-page-token",
            },
            {
                "items": [
                    {
                        "id": "3nuB0oZjFF4",
                        "snippet": {
                            "channelId": "UCS6Sb5rfaEnWTVPGyQlnHFQ",
                            "title": "Machine Learning Basics",
                            "publishedAt": "2026-12-24T10:00:00Z",
                            "categoryId": "28",
                            "tags": ["machine learning", "AI"],
                            "description": "A foundations tutorial.",
                        },
                        "contentDetails": {"duration": "PT7M49S"},
                        "statistics": {"viewCount": "12", "likeCount": "2"},
                        "status": {"privacyStatus": "public"},
                    },
                    {
                        "id": "yxO0onxIiww",
                        "snippet": {
                            "channelId": "UCS6Sb5rfaEnWTVPGyQlnHFQ",
                            "title": "AI Agents Explained",
                            "publishedAt": "2026-11-29T10:00:00Z",
                            "description": "An agent explainer.",
                        },
                        "contentDetails": {"duration": "PT6M40S"},
                        "statistics": {"viewCount": "36"},
                        "status": {"privacyStatus": "public"},
                    },
                ]
            },
        )
        with patch.object(
            self.backend, "_youtube_clients", return_value=(MagicMock(), self.youtube, None)
        ):
            result = self.backend.list_channel_videos(page_size=2)

        self.assertEqual(result["total_results"], 337)
        self.assertEqual(result["videos_returned"], 2)
        self.assertEqual(result["next_page_token"], "opaque-next-page-token")
        self.assertFalse(result["is_last_page"])
        self.assertEqual(result["videos"][0]["video_id"], "3nuB0oZjFF4")
        self.assertEqual(result["videos"][0]["duration_seconds"], 469)
        self.assertEqual(result["videos"][0]["view_count"], 12)
        self.assertTrue(result["videos"][0]["tags_field_returned"])
        self.assertEqual(result["videos"][1]["tags"], [])
        self.assertFalse(result["videos"][1]["tags_field_returned"])
        self.youtube.playlistItems.return_value.list.assert_called_once_with(
            part="contentDetails,snippet",
            playlistId="UU-SimplifiedLabUploads",
            maxResults=2,
        )

    def test_passes_opaque_page_token_and_marks_final_page(self):
        self._install_page(
            {
                "items": [{"contentDetails": {"videoId": "3nuB0oZjFF4"}}],
                "pageInfo": {"totalResults": 1, "resultsPerPage": 1},
            },
            {
                "items": [{
                    "id": "3nuB0oZjFF4",
                    "snippet": {
                        "channelId": "UCS6Sb5rfaEnWTVPGyQlnHFQ",
                        "title": "Machine Learning Basics",
                    },
                    "contentDetails": {"duration": "PT7M49S"},
                    "statistics": {},
                    "status": {},
                }]
            },
        )
        with patch.object(
            self.backend, "_youtube_clients", return_value=(MagicMock(), self.youtube, None)
        ):
            result = self.backend.list_channel_videos(
                page_token="opaque-token-from-youtube",
                page_size=1,
            )

        self.assertTrue(result["is_last_page"])
        self.assertIsNone(result["next_page_token"])
        self.youtube.playlistItems.return_value.list.assert_called_once_with(
            part="contentDetails,snippet",
            playlistId="UU-SimplifiedLabUploads",
            maxResults=1,
            pageToken="opaque-token-from-youtube",
        )

    def test_excludes_any_video_not_owned_by_configured_channel(self):
        self._install_page(
            {
                "items": [
                    {"contentDetails": {"videoId": "3nuB0oZjFF4"}},
                    {"contentDetails": {"videoId": "yxO0onxIiww"}},
                ],
                "pageInfo": {"totalResults": 2, "resultsPerPage": 2},
            },
            {
                "items": [
                    {
                        "id": "3nuB0oZjFF4",
                        "snippet": {"channelId": "UCS6Sb5rfaEnWTVPGyQlnHFQ", "title": "Owned"},
                    },
                    {
                        "id": "yxO0onxIiww",
                        "snippet": {"channelId": "UCThirdPartyChannel123", "title": "Not owned"},
                    },
                ]
            },
        )
        with patch.object(
            self.backend, "_youtube_clients", return_value=(MagicMock(), self.youtube, None)
        ):
            result = self.backend.list_channel_videos()

        self.assertEqual([row["video_id"] for row in result["videos"]], ["3nuB0oZjFF4"])
        self.assertEqual(result["not_owned_video_ids"], ["yxO0onxIiww"])

    def test_rejects_page_sizes_outside_youtube_api_bounds(self):
        for invalid in (0, 51, -1, True, "not-a-number"):
            with self.subTest(page_size=invalid):
                with self.assertRaises(ValueError):
                    self.backend.list_channel_videos(page_size=invalid)

    def test_duration_parser_handles_common_youtube_durations(self):
        self.assertEqual(_youtube_duration_seconds("PT41S"), 41)
        self.assertEqual(_youtube_duration_seconds("PT7M49S"), 469)
        self.assertEqual(_youtube_duration_seconds("P1DT2H3M4S"), 93784)
        self.assertIsNone(_youtube_duration_seconds("not-a-duration"))


class ContentFactoryMCPTests(unittest.TestCase):
    def setUp(self):
        self.backend = StrategistBackend()
        self.store = MagicMock()
        self.store.owner_key = "verified-owner-hash"

    def test_content_plan_backend_writes_to_owner_scoped_existing_memory_table(self):
        self.store._request.side_effect = [[], []]
        with patch.object(self.backend, "_store", return_value=self.store):
            result = self.backend.save_content_plan(
                title="Build an AI job search assistant",
                target_format="long",
                script="Complete script draft.",
                storyboard=[{"scene": 1, "visual_prompt": "Animated dashboard"}],
                stage="ready_for_review",
            )
        self.assertTrue(result["saved"])
        self.assertEqual(result["stage"], "ready_for_review")
        get_call, save_call = self.store._request.call_args_list
        self.assertEqual(get_call.args[0], "GET")
        self.assertEqual(save_call.args[0], "POST")
        self.assertEqual(save_call.args[1], "creator_memory_records")
        self.assertEqual(save_call.kwargs["payload"]["owner_key"], "verified-owner-hash")
        self.assertEqual(save_call.kwargs["payload"]["record_type"], "production_pipeline")
        self.assertEqual(save_call.kwargs["payload"]["payload"]["owner_review_status"], "not_reviewed")

    def test_content_plan_list_is_read_only_and_owner_scoped(self):
        self.store._request.return_value = [{
            "record_key": "gemini-plan-1",
            "payload": {"title": "A plan", "stage": "idea"},
            "created_at": "2026-12-31T00:00:00Z",
            "updated_at": "2026-12-31T00:00:00Z",
        }]
        with patch.object(self.backend, "_store", return_value=self.store):
            result = self.backend.list_content_roadmap(limit=5)
        self.assertEqual(result["returned"], 1)
        self.assertEqual(result["plans"][0]["id"], "gemini-plan-1")
        self.assertEqual(self.store._request.call_args.args[0], "GET")
        self.assertEqual(
            self.store._request.call_args.kwargs["params"]["owner_key"],
            "eq.verified-owner-hash",
        )

    def test_content_plan_update_requires_existing_record_and_uses_patch(self):
        self.store._request.side_effect = [
            [{"record_key": "gemini-plan-1", "payload": {"title": "A plan", "stage": "scripting"}}],
            [],
        ]
        with patch.object(self.backend, "_store", return_value=self.store):
            result = self.backend.update_content_plan(
                "gemini-plan-1",
                {"script": "Revised script."},
            )
        self.assertTrue(result["updated"])
        self.assertEqual(self.store._request.call_args_list[1].args[0], "PATCH")
        self.assertEqual(
            self.store._request.call_args_list[1].kwargs["params"]["owner_key"],
            "eq.verified-owner-hash",
        )



if __name__ == "__main__":
    unittest.main()
