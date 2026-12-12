"""First-party MCP OAuth resource-server configuration and token verification."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from mcp.server.auth.provider import AccessToken, TokenVerifier

from studybot.db.auth import authenticate_api_token, authenticate_oauth_token

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OAuthConfig:
    issuer_url: str
    resource_url: str
    consent_url: str
    required_scope: str

    @classmethod
    def from_environment(cls) -> OAuthConfig | None:
        issuer_url = os.environ.get("MCP_OAUTH_ISSUER_URL", "").strip().rstrip("/")
        resource_url = os.environ.get("MCP_OAUTH_RESOURCE_URL", "").strip()
        consent_url = os.environ.get("STUDYBOT_WEB_URL", "").strip().rstrip("/")
        values = {"MCP_OAUTH_ISSUER_URL": issuer_url,
                  "MCP_OAUTH_RESOURCE_URL": resource_url,
                  "STUDYBOT_WEB_URL": consent_url}
        if not any(values.values()):
            return None
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise RuntimeError("Incomplete MCP OAuth configuration; missing: " + ", ".join(missing))
        for name, value in values.items():
            parsed = urlsplit(value)
            if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
                raise RuntimeError(f"{name} must be an absolute HTTPS URL without query or fragment")
            if name in {"MCP_OAUTH_ISSUER_URL", "STUDYBOT_WEB_URL"} and parsed.path not in ("", "/"):
                raise RuntimeError(f"{name} must be an origin URL without a path")
        scope = (os.environ.get("MCP_OAUTH_REQUIRED_SCOPE") or "mcp:access").strip()
        if not scope or any(ord(char) < 0x21 or ord(char) > 0x7E or char in {'"', "\\"} for char in scope):
            raise RuntimeError("MCP_OAUTH_REQUIRED_SCOPE must be one OAuth scope token")
        return cls(issuer_url, resource_url, consent_url, scope)


class DatabaseTokenVerifier(TokenVerifier):
    """Resolve opaque access tokens against hash-only local storage."""

    def __init__(self, config: OAuthConfig) -> None:
        self.config = config

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            row = await asyncio.to_thread(authenticate_oauth_token, token)
            if row is None:
                user_id = await asyncio.to_thread(authenticate_api_token, token)
                if user_id is not None:
                    return AccessToken(
                        token=token,
                        client_id="personal-api-token",
                        scopes=[self.config.required_scope],
                        resource=self.config.resource_url,
                        subject=str(user_id),
                    )
        except Exception as exc:
            logger.warning("MCP OAuth token lookup failed (%s)", type(exc).__name__)
            return None
        if row is None or row["resource"] != self.config.resource_url:
            return None
        scopes = row["scope"].split()
        if self.config.required_scope not in scopes:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=scopes,
            expires_at=int((row["expires_at"] if isinstance(row["expires_at"], datetime) else datetime.fromisoformat(row["expires_at"])).timestamp()),
            resource=row["resource"],
            subject=str(row["user_id"]),
        )


def oauth_tool_meta(scope: str) -> dict[str, Any]:
    return {"securitySchemes": [{"type": "oauth2", "scopes": [scope]}]}
