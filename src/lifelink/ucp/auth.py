"""Bearer-token auth for the UCP merchant API (Issue 025).

HS256 JSON Web Tokens implemented with the Python standard library only
(``hmac`` / ``hashlib`` / ``base64``) — no ``PyJWT`` dependency, matching the
project's ``dependencies = []`` philosophy. The UCP spec recommends OAuth 2.0
account linking for full identity; the required scope here is served by a
client-credentials-style bearer token (the issue marks full OAuth as optional
stretch). The discovery profile advertises the supported scope
``dev.ucp.shopping.checkout``.

Token shape::

    <base64url(header)>.<base64url(payload)>.<base64url(signature)>

* header  = ``{"alg":"HS256","typ":"JWT"}``
* payload = ``{"sub": ..., "scope": ..., "iat": ..., "exp": ...}``
* signature = HMAC-SHA256(header + "." + payload, secret)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

#: The UCP checkout scope, exactly as the spec names it.
SCOPE_CHECKOUT = "dev.ucp.shopping.checkout"

#: Default token lifetime (seconds). 1 hour — generous for a demo round-trip.
DEFAULT_TOKEN_TTL = 3600

_HEADER = {"alg": "HS256", "typ": "JWT"}


class AuthError(ValueError):
    """Raised when a token is missing, malformed, expired, or has a bad signature."""


@dataclass(frozen=True)
class TokenClaims:
    """Verified JWT claims."""

    sub: str
    scope: str
    iat: int
    exp: int

    def scopes(self) -> list[str]:
        return [s for s in self.scope.split() if s]


# --------------------------------------------------------------------------- #
# base64url helpers (no padding, per JWT spec)
# --------------------------------------------------------------------------- #


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


# --------------------------------------------------------------------------- #
# Encode / decode
# --------------------------------------------------------------------------- #


def encode_jwt(payload: dict, secret: str) -> str:
    """Produce an HS256 JWT for ``payload`` signed with ``secret``."""
    header_seg = _b64url_encode(json.dumps(_HEADER, separators=(",", ":")).encode())
    payload_seg = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    signature_seg = _b64url_encode(sig)
    return f"{header_seg}.{payload_seg}.{signature_seg}"


def decode_jwt(token: str, secret: str) -> dict:
    """Verify an HS256 JWT and return its payload dict.

    Raises :class:`AuthError` on any malformation, signature mismatch, or
    expiry. Constant-time signature comparison via ``hmac.compare_digest``.
    """
    try:
        header_seg, payload_seg, signature_seg = token.split(".")
    except ValueError as err:
        raise AuthError("malformed token: expected three segments") from err

    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    expected = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    actual = _b64url_decode(signature_seg)
    if not hmac.compare_digest(expected, actual):
        raise AuthError("invalid signature")

    try:
        header = json.loads(_b64url_decode(header_seg))
    except (ValueError, json.JSONDecodeError) as err:
        raise AuthError("malformed header") from err
    if header.get("alg") != "HS256":
        raise AuthError(f"unsupported alg: {header.get('alg')}")

    try:
        payload = json.loads(_b64url_decode(payload_seg))
    except (ValueError, json.JSONDecodeError) as err:
        raise AuthError("malformed payload") from err

    exp = payload.get("exp")
    if isinstance(exp, (int, float)) and time.time() > exp:
        raise AuthError("token expired")
    return payload


# --------------------------------------------------------------------------- #
# High-level issue / verify
# --------------------------------------------------------------------------- #


def issue_token(
    secret: str,
    subject: str,
    scope: str = SCOPE_CHECKOUT,
    ttl: int = DEFAULT_TOKEN_TTL,
    now: float | None = None,
) -> str:
    """Issue a bearer token for ``subject`` with ``scope`` valid for ``ttl`` seconds."""
    issued_at = int(now if now is not None else time.time())
    payload = {
        "sub": subject,
        "scope": scope,
        "iat": issued_at,
        "exp": issued_at + int(ttl),
    }
    return encode_jwt(payload, secret)


def verify_token(token: str, secret: str) -> TokenClaims:
    """Verify a bearer token and return its claims; raise :class:`AuthError`."""
    payload = decode_jwt(token, secret)
    try:
        return TokenClaims(
            sub=str(payload["sub"]),
            scope=str(payload.get("scope", "")),
            iat=int(payload.get("iat", 0)),
            exp=int(payload.get("exp", 0)),
        )
    except KeyError as err:
        raise AuthError(f"missing claim: {err}") from err


def has_scope(claims: TokenClaims, required: str) -> bool:
    """True when ``required`` is among the token's space-separated scopes."""
    return required in claims.scopes()


__all__ = [
    "AuthError",
    "DEFAULT_TOKEN_TTL",
    "SCOPE_CHECKOUT",
    "TokenClaims",
    "decode_jwt",
    "encode_jwt",
    "has_scope",
    "issue_token",
    "verify_token",
]
