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
from mcp_server import build_metadata_proposal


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

    def test_unsupported_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            build_metadata_proposal(self.before, {"status": {"privacyStatus": "private"}})

    def test_no_op_draft_is_rejected(self):
        with self.assertRaises(ValueError):
            build_metadata_proposal(self.before, {"title": "Original title"})

    def test_invalid_title_is_rejected(self):
        with self.assertRaises(Exception):
            build_metadata_proposal(self.before, {"title": ""})


if __name__ == "__main__":
    unittest.main()
