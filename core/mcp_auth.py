"""Supabase-backed OAuth 2.1 provider for the Gemini YouTube Strategist MCP server."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

from cryptography.fernet import Fernet, InvalidToken
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken


ACCESS_TOKEN_TTL_SECONDS = 8 * 60 * 60
AUTHORIZATION_CODE_TTL_SECONDS = 5 * 60
PENDING_LOGIN_TTL_SECONDS = 10 * 60
REFRESH_TOKEN_TTL_SECONDS = 90 * 24 * 60 * 60
ALLOWED_SCOPES = frozenset({"channel.read", "metadata.draft", "content.plan"})
GOOGLE_REDIRECT_HOSTS = frozenset({
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
})
LOOPBACK_REDIRECT_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class GoogleOwnerOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """MCP OAuth server that delegates sign-in to Google and gates by verified email.

    Client registrations, pending Google sign-ins and one-time authorization codes
    are stored in Supabase. This keeps the OAuth handshake valid across Cloud Run
    scale-to-zero, instance replacement and deploys.
    """

    def __init__(
        self,
        *,
        base_url: str,
        resource_url: str,
        google_client_id: str,
        google_client_secret: str,
        owner_email: str,
        token_signing_secret: str,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.resource_url = resource_url.rstrip("/")
        self.google_client_id = google_client_id.strip()
        self.google_client_secret = google_client_secret.strip()
        self.owner_email = owner_email.strip().casefold()
        self.token_signing_secret = token_signing_secret.encode("utf-8")
        self._last_prune = 0.0

    @property
    def google_redirect_uri(self) -> str:
        return f"{self.base_url}/oauth/google/callback"

    def _db(self):
        from core.persistent_store import SupabasePersistentStore

        return SupabasePersistentStore.worker_client(
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SERVICE_ROLE_KEY"],
        )

    @staticmethod
    def _hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _prune_expired(self) -> None:
        now = int(time.time())
        if now - self._last_prune < 300:
            return
        db = self._db()
        for table in ("mcp_oauth_pending_logins", "mcp_oauth_authorization_codes", "mcp_oauth_refresh_tokens"):
            db._request(
                "DELETE",
                table,
                params={"expires_at": f"lt.{now}"},
                prefer="return=minimal",
            )
        self._last_prune = now

    @staticmethod
    def _validate_client_redirect_uris(client_info: OAuthClientInformationFull) -> None:
        """Allow Gemini's official redirect hosts and local loopback OAuth clients only."""
        redirect_uris = list(client_info.redirect_uris or [])
        if not redirect_uris:
            raise ValueError("The MCP client must register at least one redirect URI.")
        for redirect_uri in redirect_uris:
            parsed = urlsplit(str(redirect_uri))
            host = (parsed.hostname or "").casefold()
            google_redirect = (
                parsed.scheme == "https"
                and host in GOOGLE_REDIRECT_HOSTS
                and (parsed.path.startswith("/r/") or parsed.path.startswith("/a/"))
                and not parsed.username
                and not parsed.password
                and not parsed.fragment
            )
            local_redirect = (
                parsed.scheme == "http"
                and host in LOOPBACK_REDIRECT_HOSTS
                and not parsed.username
                and not parsed.password
                and not parsed.fragment
            )
            if not (google_redirect or local_redirect):
                raise ValueError(
                    "Only official Gemini OAuth redirect URIs and localhost loopback redirects are allowed."
                )

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        rows = self._db()._request(
            "GET",
            "mcp_oauth_clients",
            params={"client_id": f"eq.{client_id}", "select": "client_info", "limit": "1"},
        )
        if not rows:
            return None
        return OAuthClientInformationFull.model_validate(rows[0]["client_info"])

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            raise ValueError("Dynamic client registration did not return a client ID.")
        self._validate_client_redirect_uris(client_info)
        serialized = client_info.model_dump(mode="json", by_alias=True, exclude_none=True)
        self._db()._request(
            "POST",
            "mcp_oauth_clients",
            params={"on_conflict": "client_id"},
            payload={"client_id": str(client_info.client_id), "client_info": serialized},
            prefer="resolution=merge-duplicates,return=minimal",
        )

    async def authorize(
        self,
        client: OAuthClientInformationFull,
        params: AuthorizationParams,
    ) -> str:
        if not self.google_client_id or not self.google_client_secret:
            raise RuntimeError("Google OAuth client credentials are not configured.")
        if not self.owner_email:
            raise RuntimeError("The authorized YouTube channel owner email is not configured.")
        if not client.client_id:
            raise ValueError("The MCP OAuth client ID is missing.")
        if not params.code_challenge:
            raise ValueError("OAuth authorization code flow requires PKCE.")

        requested_scopes = list(params.scopes or ["channel.read", "metadata.draft", "content.plan"])
        if not requested_scopes or "channel.read" not in requested_scopes:
            raise ValueError("The channel.read scope is required.")
        if set(requested_scopes) - ALLOWED_SCOPES:
            raise ValueError("The MCP client requested an unsupported scope.")
        registered_scopes = set(str(client.scope or "").split())
        if registered_scopes and not set(requested_scopes).issubset(registered_scopes):
            raise ValueError("The requested permissions exceed the registered MCP client scopes.")

        self._prune_expired()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        payload = {
            "client_id": str(client.client_id),
            "scopes": requested_scopes,
            "code_challenge": params.code_challenge,
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "resource": params.resource or self.resource_url,
            "client_state": params.state,
            "nonce": nonce,
        }
        self._db()._request(
            "POST",
            "mcp_oauth_pending_logins",
            payload={
                "state_hash": self._hash(state),
                "payload": payload,
                "expires_at": int(time.time()) + PENDING_LOGIN_TTL_SECONDS,
            },
            prefer="return=minimal",
        )
        query = urlencode(
            {
                "client_id": self.google_client_id,
                "redirect_uri": self.google_redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "prompt": "select_account",
            }
        )
        return f"https://accounts.google.com/o/oauth2/v2/auth?{query}"

    def pending_login(self, state: str) -> dict[str, Any] | None:
        if not state:
            return None
        rows = self._db()._request(
            "GET",
            "mcp_oauth_pending_logins",
            params={
                "state_hash": f"eq.{self._hash(state)}",
                "expires_at": f"gt.{int(time.time())}",
                "select": "payload",
                "limit": "1",
            },
        )
        return rows[0].get("payload") if rows else None

    def discard_pending_login(self, state: str) -> None:
        if not state:
            return
        self._db()._request(
            "DELETE",
            "mcp_oauth_pending_logins",
            params={"state_hash": f"eq.{self._hash(state)}"},
            prefer="return=minimal",
        )

    def _take_pending_login(self, state: str) -> dict[str, Any] | None:
        rows = self._db()._request(
            "DELETE",
            "mcp_oauth_pending_logins",
            params={
                "state_hash": f"eq.{self._hash(state)}",
                "expires_at": f"gt.{int(time.time())}",
                "select": "payload",
            },
            prefer="return=representation",
        )
        return rows[0].get("payload") if rows else None

    async def finish_google_login(self, state: str, claims: dict[str, Any]) -> str:
        pending = self._take_pending_login(state)
        if pending is None:
            raise ValueError("Google authorization state is missing, expired, or already used.")

        email = str(claims.get("email") or "").strip().casefold()
        subject = str(claims.get("sub") or "").strip()
        if (
            claims.get("email_verified") is not True
            or email != self.owner_email
            or not subject
            or claims.get("nonce") != pending.get("nonce")
        ):
            raise PermissionError("This verified Google account is not authorized for the configured YouTube channel.")

        client_id = str(pending.get("client_id") or "")
        client = await self.get_client(client_id)
        if client is None:
            raise ValueError("The MCP client registration no longer exists.")

        code_value = f"code_{secrets.token_urlsafe(32)}"
        expires_at = int(time.time()) + AUTHORIZATION_CODE_TTL_SECONDS
        code_payload = {
            "client_id": client_id,
            "scopes": list(pending.get("scopes") or ["channel.read"]),
            "expires_at": expires_at,
            "code_challenge": pending["code_challenge"],
            "redirect_uri": pending["redirect_uri"],
            "redirect_uri_provided_explicitly": bool(pending.get("redirect_uri_provided_explicitly")),
            "resource": pending.get("resource") or self.resource_url,
            "subject": subject,
            "email": email,
        }
        self._db()._request(
            "POST",
            "mcp_oauth_authorization_codes",
            payload={
                "code_hash": self._hash(code_value),
                "client_id": client_id,
                "payload": code_payload,
                "expires_at": expires_at,
            },
            prefer="return=minimal",
        )
        return construct_redirect_uri(
            str(pending["redirect_uri"]),
            code=code_value,
            state=pending.get("client_state"),
        )

    async def load_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: str,
    ) -> AuthorizationCode | None:
        rows = self._db()._request(
            "GET",
            "mcp_oauth_authorization_codes",
            params={
                "code_hash": f"eq.{self._hash(authorization_code)}",
                "client_id": f"eq.{client.client_id}",
                "expires_at": f"gt.{int(time.time())}",
                "select": "payload",
                "limit": "1",
            },
        )
        if not rows:
            return None
        data = rows[0]["payload"]
        return AuthorizationCode(
            code=authorization_code,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=data["expires_at"],
            code_challenge=data["code_challenge"],
            redirect_uri=data["redirect_uri"],
            redirect_uri_provided_explicitly=data["redirect_uri_provided_explicitly"],
            resource=data["resource"],
        )

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        rows = self._db()._request(
            "DELETE",
            "mcp_oauth_authorization_codes",
            params={
                "code_hash": f"eq.{self._hash(authorization_code.code)}",
                "client_id": f"eq.{client.client_id}",
                "expires_at": f"gt.{int(time.time())}",
                "select": "payload",
            },
            prefer="return=representation",
        )
        if not rows:
            raise ValueError("The authorization code is invalid, expired, or already used.")
        data = rows[0]["payload"]
        if data.get("resource") != self.resource_url:
            raise ValueError("The authorization code was issued for a different MCP resource.")
        token = self._mint_access_token(
            client_id=str(client.client_id),
            scopes=list(data["scopes"]),
            subject=str(data["subject"]),
            email=str(data["email"]),
        )
        refresh_token = f"refresh_{secrets.token_urlsafe(48)}"
        refresh_expires_at = int(time.time()) + REFRESH_TOKEN_TTL_SECONDS
        self._db()._request(
            "POST",
            "mcp_oauth_refresh_tokens",
            payload={
                "token_hash": self._hash(refresh_token),
                "client_id": str(client.client_id),
                "payload": {
                    "scopes": list(data["scopes"]),
                    "resource": data["resource"],
                    "subject": data["subject"],
                    "email": data["email"],
                },
                "expires_at": refresh_expires_at,
            },
            prefer="return=minimal",
        )
        return OAuthToken(
            access_token=token,
            refresh_token=refresh_token,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(data["scopes"]),
        )

    def _mint_access_token(
        self,
        *,
        client_id: str,
        scopes: list[str],
        subject: str,
        email: str,
    ) -> str:
        if len(self.token_signing_secret) < 32:
            raise RuntimeError("MCP_TOKEN_SIGNING_SECRET must contain at least 32 characters.")
        now = int(time.time())
        payload = {
            "sub": subject,
            "email": email,
            "client_id": client_id,
            "scope": scopes,
            "aud": self.resource_url,
            "iat": now,
            "exp": now + ACCESS_TOKEN_TTL_SECONDS,
        }
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        encoded = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        signature = hmac.new(self.token_signing_secret, encoded.encode("ascii"), hashlib.sha256).digest()
        sig = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
        return f"{encoded}.{sig}"

    def _decode_access_token(self, token: str) -> dict[str, Any] | None:
        if len(self.token_signing_secret) < 32 or not token or len(token) > 4096:
            return None
        try:
            encoded, signature = token.split(".", 1)
            expected = hmac.new(
                self.token_signing_secret, encoded.encode("ascii"), hashlib.sha256
            ).digest()
            supplied = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
            if not hmac.compare_digest(expected, supplied):
                return None
            raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        scopes = payload.get("scope")
        if (
            not isinstance(payload.get("sub"), str)
            or not payload.get("sub")
            or payload.get("email") != self.owner_email
            or payload.get("aud") != self.resource_url
            or not isinstance(payload.get("client_id"), str)
            or not isinstance(scopes, list)
            or set(scopes) - ALLOWED_SCOPES
            or "channel.read" not in scopes
            or not isinstance(payload.get("exp"), int)
            or payload["exp"] <= int(time.time())
        ):
            return None
        return payload

    async def load_access_token(self, token: str) -> AccessToken | None:
        payload = self._decode_access_token(token)
        if payload is None or await self.get_client(payload["client_id"]) is None:
            return None
        return AccessToken(
            token=token,
            client_id=payload["client_id"],
            scopes=payload["scope"],
            expires_at=payload["exp"],
            resource=payload["aud"],
            subject=payload["sub"],
            claims={"email": payload["email"], "iss": "https://accounts.google.com"},
        )

    async def load_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: str,
    ) -> RefreshToken | None:
        rows = self._db()._request(
            "GET",
            "mcp_oauth_refresh_tokens",
            params={
                "token_hash": f"eq.{self._hash(refresh_token)}",
                "client_id": f"eq.{client.client_id}",
                "expires_at": f"gt.{int(time.time())}",
                "select": "payload,expires_at",
                "limit": "1",
            },
        )
        if not rows:
            return None
        payload = rows[0]["payload"]
        return RefreshToken(
            token=refresh_token,
            client_id=str(client.client_id),
            scopes=list(payload["scopes"]),
            expires_at=int(rows[0]["expires_at"]),
            resource=payload["resource"],
            subject=payload["subject"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        rows = self._db()._request(
            "GET",
            "mcp_oauth_refresh_tokens",
            params={
                "token_hash": f"eq.{self._hash(refresh_token.token)}",
                "client_id": f"eq.{client.client_id}",
                "expires_at": f"gt.{int(time.time())}",
                "select": "payload",
                "limit": "1",
            },
        )
        if not rows:
            raise ValueError("The refresh token is invalid, expired, or revoked.")
        payload = rows[0]["payload"]
        granted_scopes = list(payload["scopes"])
        requested_scopes = list(scopes or granted_scopes)
        if not set(requested_scopes).issubset(granted_scopes):
            raise ValueError("The refresh request cannot increase the originally granted scopes.")
        if payload.get("resource") != self.resource_url or payload.get("email") != self.owner_email:
            raise ValueError("The refresh token is not valid for this MCP owner and resource.")
        access_token = self._mint_access_token(
            client_id=str(client.client_id),
            scopes=requested_scopes,
            subject=str(payload["subject"]),
            email=str(payload["email"]),
        )
        # Persistent linking: retain the same refresh token and extend its
        # inactivity expiry instead of rotating it on every refresh.
        self._db()._request(
            "PATCH",
            "mcp_oauth_refresh_tokens",
            params={"token_hash": f"eq.{self._hash(refresh_token.token)}"},
            payload={"expires_at": int(time.time()) + REFRESH_TOKEN_TTL_SECONDS},
            prefer="return=minimal",
        )
        return OAuthToken(
            access_token=access_token,
            refresh_token=refresh_token.token,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(requested_scopes),
        )


    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        client_id = getattr(token, "client_id", None)
        if client_id:
            db = self._db()
            db._request(
                "DELETE",
                "mcp_oauth_refresh_tokens",
                params={"client_id": f"eq.{client_id}"},
                prefer="return=minimal",
            )
            # The signed access token verifier also checks registration presence;
            # removing the client invalidates all issued access tokens immediately.
            db._request(
                "DELETE",
                "mcp_oauth_clients",
                params={"client_id": f"eq.{client_id}"},
                prefer="return=minimal",
            )
def load_youtube_credentials(store, owner_key: str, state_secret: str) -> Credentials:
    """Decrypt and refresh the app's existing owner YouTube OAuth grant.

    This deliberately avoids importing the full Batch Metadata worker into the
    lightweight MCP service. The encryption derivation and database record shape
    match worker._cipher and worker._get_owner_credentials.
    """
    if len(state_secret) < 32:
        raise RuntimeError("YOUTUBE_STRATEGIST_STATE_SECRET must contain at least 32 characters.")
    digest = hashlib.sha256(
        ("ai-simplified-lab-oauth-token-store:" + state_secret).encode("utf-8")
    ).digest()
    cipher = Fernet(base64.urlsafe_b64encode(digest))
    rows = store._request(
        "GET",
        "owner_oauth_credentials",
        params={
            "owner_key": f"eq.{owner_key}",
            "purpose": "eq.youtube",
            "select": "encrypted_payload,revoked",
            "limit": "1",
        },
    )
    if not rows or rows[0].get("revoked"):
        raise RuntimeError("The owner's stored YouTube OAuth grant is missing or revoked.")
    try:
        raw = cipher.decrypt(rows[0]["encrypted_payload"].encode("ascii")).decode("utf-8")
        credentials = Credentials.from_authorized_user_info(json.loads(raw))
    except (InvalidToken, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("The stored YouTube OAuth grant could not be decrypted.") from exc

    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        encrypted = cipher.encrypt(credentials.to_json().encode("utf-8")).decode("ascii")
        store._request(
            "PATCH",
            "owner_oauth_credentials",
            params={
                "owner_key": f"eq.{owner_key}",
                "purpose": "eq.youtube",
            },
            payload={
                "encrypted_payload": encrypted,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            prefer="return=minimal",
        )
    if not credentials.valid:
        raise RuntimeError("YouTube OAuth credentials are expired. Reconnect YouTube in the Strategist app.")
    return credentials

