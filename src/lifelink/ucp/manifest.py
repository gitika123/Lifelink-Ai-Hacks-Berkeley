"""The ``/.well-known/ucp`` discovery profile (Issue 025).

Builds the UCP **business profile document** a generic UCP client fetches at
``/.well-known/ucp`` (RFC 8615 well-known URI) to discover a Blood Center
merchant's capabilities, REST service endpoint, payment handlers, and auth
config. The shape follows ``profile.json#/$defs/business_schema`` /
``ucp.json#/$defs/business_schema``:

* ``ucp.version`` — protocol version (YYYY-MM-DD).
* ``ucp.services["dev.ucp.shopping"]`` — the REST transport binding, with its
  ``endpoint`` (the base URL clients resolve checkout/order paths against, per
  the OpenAPI ``Endpoint Resolution`` note).
* ``ucp.capabilities["dev.ucp.shopping.checkout"]`` — the checkout capability.
* ``ucp.payment_handlers["dev.lifelink.fet"]`` — the FET payment handler with
  its available instrument (``type: "fet"``).
* ``signing_keys`` — omitted (we use HS256 bearer auth, not HTTP Message
  Signatures; full HTTP-MS + EC keys are optional stretch).
* ``oauth`` — the ``/.well-known/oauth-authorization-server`` metadata block
  advertising the supported scope, kept under ``additionalProperties`` (the
  profile schema permits extra fields).

The profile is pure: :func:`build_profile` returns a JSON-friendly dict. The
HTTP layer (:mod:`lifelink.ucp.api`) serves it verbatim.
"""

from __future__ import annotations

from typing import Any

from .models import (
    CAPABILITY_CHECKOUT,
    PAYMENT_HANDLER_FET,
    SERVICE_SHOPPING,
    UCP_ENTITY_VERSION,
    UCP_PROTOCOL_VERSION,
    UcpMetadata,
)

#: Spec URLs advertised in the profile (human-readable spec + JSON schema).
SPEC_URL = "https://ucp.dev"
CHECKOUT_SCHEMA_URL = "https://ucp.dev/schemas/shopping/checkout.json"
ORDER_SCHEMA_URL = "https://ucp.dev/schemas/shopping/order.json"
PROFILE_SCHEMA_URL = "https://ucp.dev/schemas/profile.json"
CAPABILITY_SCHEMA_URL = "https://ucp.dev/schemas/capability.json"
SERVICE_SCHEMA_URL = "https://ucp.dev/schemas/service.json"
PAYMENT_HANDLER_SCHEMA_URL = "https://ucp.dev/schemas/payment_handler.json"

#: Default policy links every UCP merchant MUST surface (``links`` on responses
#: are mandatory for legal compliance; we also advertise them in the profile).
DEFAULT_PRIVACY_POLICY_URL = "https://lifelink.example/privacy"
DEFAULT_TOS_URL = "https://lifelink.example/terms"


def build_profile(
    base_url: str,
    merchant_id: str,
    *,
    center_name: str = "LifeLink Blood Center",
    checkout_path: str = "/checkout-sessions",
    orders_path: str = "/orders",
    token_path: str = "/auth/token",
    privacy_policy_url: str = DEFAULT_PRIVACY_POLICY_URL,
    tos_url: str = DEFAULT_TOS_URL,
) -> dict[str, Any]:
    """Build the ``/.well-known/ucp`` business profile document.

    Parameters
    ----------
    base_url
        The merchant's root URL (scheme + host [: port]), e.g.
        ``http://127.0.0.1:8090``. The REST service ``endpoint`` is derived from
        it so a client resolves checkout/order paths exactly as the OpenAPI
        ``Endpoint Resolution`` note requires.
    merchant_id
        The UCP merchant id (the center's ``merchant_config.merchant_id``).
    """
    root = base_url.rstrip("/")
    rest_endpoint = f"{root}/ucp"

    services = {
        SERVICE_SHOPPING: [
            {
                "version": UCP_ENTITY_VERSION,
                "id": SERVICE_SHOPPING,
                "transport": "rest",
                "endpoint": rest_endpoint,
                "spec": SPEC_URL,
                "schema": "https://ucp.dev/schemas/shopping/rest.openapi.json",
                "config": {
                    "checkout_path": checkout_path,
                    "orders_path": orders_path,
                },
            }
        ]
    }
    capabilities = {
        CAPABILITY_CHECKOUT: [
            {
                "version": UCP_ENTITY_VERSION,
                "id": CAPABILITY_CHECKOUT,
                "spec": SPEC_URL,
                "schema": CHECKOUT_SCHEMA_URL,
                "config": {
                    "merchant_id": merchant_id,
                    "center_name": center_name,
                    "orders_endpoint": f"{root}/ucp{orders_path}",
                },
            }
        ]
    }
    payment_handlers = {
        PAYMENT_HANDLER_FET: [
            {
                "version": UCP_ENTITY_VERSION,
                "id": PAYMENT_HANDLER_FET,
                "spec": SPEC_URL,
                "schema": PAYMENT_HANDLER_SCHEMA_URL,
                "available_instruments": [{"type": "fet"}],
                "config": {
                    "currency": "FET",
                    "network": "fetch.ai dorado-1 testnet",
                    # The receiving wallet for FET settlement. Overridable via
                    # FET_MERCHANT_ADDRESS env; falls back to a placeholder.
                    "settlement_address": "merchant-fet-address",
                },
            }
        ]
    }

    ucp = UcpMetadata(
        version=UCP_PROTOCOL_VERSION,
        status="success",
        services=services,
        capabilities=capabilities,
        payment_handlers=payment_handlers,
    ).to_dict()

    return {
        "ucp": ucp,
        # OAuth 2.0 authorization-server metadata (RFC 8414). Full OAuth is
        # optional stretch; the required scope is served via bearer tokens at
        # ``token_path``. Advertised here so UCP clients that look for it can
        # discover the token endpoint + supported scope.
        "oauth": {
            "issuer": root,
            "token_endpoint": f"{root}{token_path}",
            "scopes_supported": [CAPABILITY_CHECKOUT],
            "grant_types_supported": ["client_credentials"],
            "token_endpoint_auth_methods_supported": ["client_secret_post"],
            "service_documentation": SPEC_URL,
        },
        "merchant": {
            "id": merchant_id,
            "name": center_name,
            "links": [
                {"type": "privacy_policy", "url": privacy_policy_url},
                {"type": "terms_of_service", "url": tos_url},
            ],
        },
    }


__all__ = [
    "CAPABILITY_SCHEMA_URL",
    "CHECKOUT_SCHEMA_URL",
    "DEFAULT_PRIVACY_POLICY_URL",
    "DEFAULT_TOS_URL",
    "ORDER_SCHEMA_URL",
    "PAYMENT_HANDLER_SCHEMA_URL",
    "PROFILE_SCHEMA_URL",
    "SERVICE_SCHEMA_URL",
    "SPEC_URL",
    "build_profile",
]
