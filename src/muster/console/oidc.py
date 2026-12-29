"""OpenID Connect sign-in for the console: authorization code flow with PKCE.

Works with any standards-compliant provider (Okta, Entra ID, Google Workspace, Auth0,
Keycloak). The ID token is received directly from the provider's token endpoint over
TLS, which OpenID Connect Core 3.1.3.7 allows in place of verifying its signature; the
issuer, audience, expiry and nonce are still checked. Who may sign in is decided by the
Muster directory, not by the provider: an authenticated email with no actor in the
workspace is refused.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from muster.config import Settings
from muster.errors import ConfigError, Unauthenticated

STATE_COOKIE = "muster_oidc"
STATE_TTL_SECONDS = 600
_discovery: dict[str, tuple[float, dict[str, Any]]] = {}


@dataclass(slots=True)
class Pending:
    workspace_id: str
    state: str
    nonce: str
    verifier: str
    expires: int


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def pack(pending: Pending, *, secret: str) -> str:
    body = _b64(json.dumps(asdict(pending)).encode())
    mac = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def unpack(value: str, *, secret: str, now: float | None = None) -> Pending:
    body, _, mac = value.rpartition(".")
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not body or not hmac.compare_digest(expected, mac):
        raise Unauthenticated("the sign-in attempt was tampered with; start again")
    data = json.loads(_unb64(body))
    pending = Pending(**data)
    if pending.expires < (now if now is not None else time.time()):
        raise Unauthenticated("the sign-in attempt expired; start again")
    return pending


def redirect_uri(settings: Settings) -> str:
    if settings.oidc_redirect_url:
        return settings.oidc_redirect_url
    if settings.public_url:
        return f"{settings.public_url}/console/oidc/callback"
    raise ConfigError("set MUSTER_PUBLIC_URL or MUSTER_OIDC_REDIRECT_URL for SSO")


async def discover(settings: Settings, client: httpx.AsyncClient) -> dict[str, Any]:
    issuer = (settings.oidc_issuer or "").rstrip("/")
    if not issuer:
        raise ConfigError("SSO is not configured: set MUSTER_OIDC_ISSUER")
    cached = _discovery.get(issuer)
    if cached and cached[0] > time.time():
        return cached[1]
    response = await client.get(f"{issuer}/.well-known/openid-configuration", timeout=10.0)
    if response.status_code != 200:
        raise ConfigError(
            f"could not read the identity provider's configuration ({response.status_code})"
        )
    config: dict[str, Any] = response.json()
    _discovery[issuer] = (time.time() + 3600, config)
    return config


def start(settings: Settings, config: dict[str, Any], *, workspace_id: str) -> tuple[str, Pending]:
    if not settings.oidc_client_id:
        raise ConfigError("SSO is not configured: set MUSTER_OIDC_CLIENT_ID")
    verifier = _b64(secrets.token_bytes(32))
    pending = Pending(
        workspace_id=workspace_id,
        state=_b64(secrets.token_bytes(16)),
        nonce=_b64(secrets.token_bytes(16)),
        verifier=verifier,
        expires=int(time.time()) + STATE_TTL_SECONDS,
    )
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    query = urlencode(
        {
            "response_type": "code",
            "client_id": settings.oidc_client_id,
            "redirect_uri": redirect_uri(settings),
            "scope": settings.oidc_scopes,
            "state": pending.state,
            "nonce": pending.nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{config['authorization_endpoint']}?{query}", pending


def claims_from_id_token(id_token: str) -> dict[str, Any]:
    parts = id_token.split(".")
    if len(parts) != 3:
        raise Unauthenticated("the identity provider returned a malformed ID token")
    data: dict[str, Any] = json.loads(_unb64(parts[1]))
    return data


def check_claims(
    claims: dict[str, Any], *, settings: Settings, nonce: str, now: float | None = None
) -> str:
    """Return the verified email, or refuse."""
    moment = now if now is not None else time.time()
    issuer = (settings.oidc_issuer or "").rstrip("/")
    if str(claims.get("iss", "")).rstrip("/") != issuer:
        raise Unauthenticated("the ID token was issued by someone else")
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if settings.oidc_client_id not in audiences:
        raise Unauthenticated("the ID token is for another application")
    if float(claims.get("exp", 0)) < moment - 60:
        raise Unauthenticated("the ID token has expired")
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise Unauthenticated("the ID token does not belong to this sign-in")
    email = str(claims.get("email") or "").lower()
    if not email:
        raise Unauthenticated("the identity provider did not share an email address")
    if claims.get("email_verified") is False:
        raise Unauthenticated("the email address is not verified with the identity provider")
    return email


async def finish(
    settings: Settings,
    config: dict[str, Any],
    client: httpx.AsyncClient,
    *,
    code: str,
    pending: Pending,
) -> str:
    secret = settings.oidc_client_secret.get_secret_value() if settings.oidc_client_secret else ""
    response = await client.post(
        config["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(settings),
            "client_id": settings.oidc_client_id or "",
            "client_secret": secret,
            "code_verifier": pending.verifier,
        },
        headers={"accept": "application/json"},
        timeout=10.0,
    )
    if response.status_code != 200:
        raise Unauthenticated("the identity provider refused the sign-in code")
    id_token = response.json().get("id_token")
    if not id_token:
        raise Unauthenticated("the identity provider returned no ID token")
    return check_claims(claims_from_id_token(id_token), settings=settings, nonce=pending.nonce)
