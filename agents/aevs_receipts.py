"""AEVS signed receipts for the blood-compatibility tool call (Lane 2).

Emits a Fetch.ai **AEVS** (https://aevs.fetch.ai) signed, tamper-evident receipt
for the deterministic ABO+Rh blood-compatibility lookup so the chat layer can show
a *public* "verify this check" link backed by a cryptographic proof-of-execution.

Design rules (per the lane brief):

* Best-effort only. Every public entry point is wrapped in ``try/except`` and
  returns ``None`` on any failure, so the chat/agent flow never breaks when AEVS,
  its credentials, or the network are unavailable.
* Prefer the official AEVS SDK (``pip install aevs``). The SDK intercepts tool
  calls at the framework level, builds an ECDSA-P256 signed + hash-chained receipt,
  and POSTs it to the AEVS backend. We drive it through a tiny LangChain tool so the
  one compatibility call we care about gets a real receipt + ``reference_id``.
* If the SDK is not importable, fall back to a raw POST against the AEVS REST API.
  (The backend requires SDK-side request signing, so this is genuinely best-effort
  and simply yields ``None`` if the unsigned request is rejected.)

Public surface used by the chat layer (``agents/networked_chat.py``):

* :func:`sign_tool_call` -> ``{"reference_id", "verify_url", "explorer_url"}`` | ``None``
* :func:`latest_verify_url` -> the most recent verify URL (or ``None``)
* :func:`checked_compatible_donor_types` -> ``(result, receipt)`` convenience wrapper

Credentials come from the environment (``.env`` via ``python-dotenv``):

* ``AEVS_API_KEY``  — ``aevs_sk_<key_id>_<hex_secret>`` from the AEVS dashboard.
* ``AEVS_AGENT_ID`` — the agent UUID from the AEVS dashboard (required by the SDK).

Verify URL pattern : https://api.aevs.fetch.ai/v1/receipts/verify/<reference_id>
Explorer           : https://explorer.aevs.fetch.ai/
"""

from __future__ import annotations

import os
from typing import Any

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

# Public, no-auth verification endpoint (share a reference_id, get the proof back).
_AEVS_VERIFY_BASE = "https://api.aevs.fetch.ai/v1/receipts/verify"
# Human-facing explorer (only shows receipts whose agent visibility is enabled).
_AEVS_EXPLORER_URL = "https://explorer.aevs.fetch.ai/"
# REST base for the SDK-less fallback POST.
_AEVS_API_BASE = "https://api.aevs.fetch.ai/v1"

# The tool name recorded on the receipt for the compatibility lookup.
_COMPAT_TOOL_NAME = "check_blood_compatibility"

# Remembered for the chat layer so it can re-surface the last verify link.
_latest_verify_url: str | None = None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _load_env() -> None:
    """Best-effort ``.env`` load so ``AEVS_*`` keys work outside the shell."""
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:  # noqa: BLE001 - dotenv optional; env may already be set
        pass


def _verify_url(reference_id: str) -> str:
    return f"{_AEVS_VERIFY_BASE}/{reference_id}"


def _receipt_dict(reference_id: str) -> dict[str, str]:
    """Shape the chat layer consumes; also caches the latest verify URL."""
    global _latest_verify_url
    verify_url = _verify_url(reference_id)
    _latest_verify_url = verify_url
    return {
        "reference_id": reference_id,
        "verify_url": verify_url,
        "explorer_url": _AEVS_EXPLORER_URL,
    }


# --------------------------------------------------------------------------- #
# Backend 1: official AEVS SDK (preferred)
# --------------------------------------------------------------------------- #


def _sign_with_sdk(
    tool_name: str,
    inputs: dict[str, Any],
    output: Any,
    api_key: str,
    agent_id: str,
) -> dict[str, str] | None:
    """Record a real AEVS receipt for ``tool_name`` via the official SDK.

    Drives the SDK's LangChain adapter: we expose the *already-computed* result as a
    one-shot LangChain tool, invoke it once (so AEVS intercepts the call, signs it,
    and chains it), flush the buffer to the backend, then read back the captured
    ``reference_id``. Returns ``None`` if the SDK runs in no-op mode (missing/invalid
    creds) or nothing was captured.
    """
    import logging

    import aevs
    from langchain_core.tools import StructuredTool
    from pydantic import create_model

    # Keep the chat process quiet: the SDK's background drainer logs a WARNING on
    # every failed flush (e.g. a bad key retries every ~10s). We only want hard
    # ERRORs, so a misconfigured/absent key degrades silently instead of spamming.
    logging.getLogger("aevs").setLevel(logging.ERROR)

    # ``receipt_visibility="public"`` so the proof (and inputs/outputs) are publicly
    # inspectable via the verify link + explorer — this is a demo audit trail.
    aevs.configure(
        api_key=api_key,
        agent_id=agent_id,
        receipt_visibility="public",
    )
    aevs.enable(frameworks=["langchain"])
    try:
        aevs.clear_reference_ids()

        # Build an args schema matching the inputs so the receipt records them
        # verbatim (every field typed loosely as Any => no coercion surprises).
        fields: dict[str, Any] = {key: (Any, ...) for key in inputs}
        args_model = create_model(f"{tool_name}_Args", **fields)  # type: ignore[call-overload]

        def _run(**_kwargs: Any) -> Any:
            # The lookup already happened deterministically upstream; this tool body
            # just surfaces that result so AEVS captures the true output.
            return output

        compat_tool = StructuredTool.from_function(
            func=_run,
            name=tool_name,
            description="LifeLink deterministic ABO+Rh blood-compatibility lookup.",
            args_schema=args_model,
        )
        compat_tool.invoke(dict(inputs))

        # Push the buffered receipt to the AEVS backend so the verify link resolves.
        aevs.flush()

        refs = aevs.get_reference_ids(clear=True) or []
        # Prefer the entry for our tool; otherwise take the most recent capture.
        chosen = next(
            (r for r in reversed(refs) if r.get("tool_name") == tool_name),
            refs[-1] if refs else None,
        )
        if not chosen:
            return None
        reference_id = chosen.get("reference_id")
        if not reference_id:
            return None
        return _receipt_dict(str(reference_id))
    finally:
        # Restore the original (un-patched) tool dispatch; never leak into the host.
        try:
            aevs.disable()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# Backend 2: raw REST POST (SDK-less fallback)
# --------------------------------------------------------------------------- #


def _sign_with_rest(
    tool_name: str,
    inputs: dict[str, Any],
    output: Any,
    api_key: str,
    agent_id: str,
) -> dict[str, str] | None:
    """Best-effort fallback: POST a receipt to the AEVS REST API directly.

    The AEVS backend expects SDK-side request signing (HMAC over the body), so an
    unsigned POST may be rejected — in which case we return ``None`` and the caller
    degrades gracefully. Kept for environments where the SDK cannot be imported.
    """
    import json
    import time

    import requests

    payload = {
        "tool_name": tool_name,
        "agent_id": agent_id,
        "inputs": inputs,
        "output": output,
        "status": "success",
        "timestamp": int(time.time()),
    }
    body = json.dumps(payload).encode("utf-8")
    response = requests.post(
        f"{_AEVS_API_BASE}/receipts",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        timeout=10.0,
    )
    response.raise_for_status()
    data = response.json()
    reference_id = data.get("reference_id") or data.get("receipt_id")
    if not reference_id:
        return None
    return _receipt_dict(str(reference_id))


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def sign_tool_call(
    tool_name: str,
    inputs: dict[str, Any],
    output: Any,
) -> dict[str, str] | None:
    """Sign a tool call with AEVS and return its verify/explorer links.

    Returns ``{"reference_id", "verify_url", "explorer_url"}`` on success, or
    ``None`` on ANY failure (no credentials, SDK/network error, no receipt) so the
    calling flow is never blocked.
    """
    try:
        _load_env()
        api_key = os.environ.get("AEVS_API_KEY", "").strip()
        agent_id = os.environ.get("AEVS_AGENT_ID", "").strip()
        if not api_key:
            return None

        safe_inputs = dict(inputs or {})

        # Prefer the official SDK; fall back to a raw REST POST only if it's absent.
        try:
            import aevs  # noqa: F401

            return _sign_with_sdk(tool_name, safe_inputs, output, api_key, agent_id)
        except ImportError:
            pass

        try:
            import requests  # noqa: F401

            return _sign_with_rest(tool_name, safe_inputs, output, api_key, agent_id)
        except Exception:  # noqa: BLE001 - REST fallback is genuinely best-effort
            return None
    except Exception:  # noqa: BLE001 - never let receipt signing break the flow
        return None


def latest_verify_url() -> str | None:
    """Return the most recent AEVS verify URL, or ``None`` if nothing signed yet."""
    return _latest_verify_url


def checked_compatible_donor_types(
    recipient_blood_type: str,
) -> tuple[Any, dict[str, str] | None]:
    """Compute compatible donor types AND emit a signed AEVS receipt for the call.

    Runs the deterministic ABO+Rh lookup
    (:func:`lifelink.domain.compatibility.compatible_donor_types`) and then records a
    signed receipt of that exact tool call. The receipt is best-effort: ``None`` when
    AEVS is unavailable.

    Returns ``(result, receipt)`` where ``result`` is the ``frozenset[BloodType]`` of
    compatible donor types and ``receipt`` is the ``sign_tool_call`` dict or ``None``.
    """
    from lifelink.domain import compatibility

    result = compatibility.compatible_donor_types(recipient_blood_type)

    # Stable, JSON-friendly serialization of the donor-type set for the receipt.
    try:
        donor_values = sorted(getattr(bt, "value", str(bt)) for bt in result)
    except Exception:  # noqa: BLE001 - serialization must never break the lookup
        donor_values = [str(bt) for bt in result]

    receipt = sign_tool_call(
        _COMPAT_TOOL_NAME,
        {"recipient_blood_type": str(getattr(recipient_blood_type, "value",
                                              recipient_blood_type))},
        {"compatible_donor_types": donor_values},
    )
    return result, receipt


# --------------------------------------------------------------------------- #
# Manual live check: sign a sample A- / O- compatibility lookup.
# --------------------------------------------------------------------------- #

if __name__ == "__main__":
    # Sample: recipient A- can safely receive from {O-, A-}. We sign that exact
    # compatibility tool call and print the AEVS reference_id + public verify URL.
    _load_env()
    print("AEVS sample: signing an A- recipient compatibility check ...")

    sample_inputs = {"recipient_blood_type": "A-", "candidate_donor_type": "O-"}
    sample_output = {"recipient": "A-", "compatible_donor_types": ["A-", "O-"]}

    receipt = sign_tool_call(_COMPAT_TOOL_NAME, sample_inputs, sample_output)
    if receipt:
        print(f"  reference_id : {receipt['reference_id']}")
        print(f"  verify_url   : {receipt['verify_url']}")
        print(f"  explorer_url : {receipt['explorer_url']}")
    else:
        print(
            "  No receipt produced (AEVS unavailable, no AEVS_API_KEY/AEVS_AGENT_ID, "
            "or the SDK ran in no-op mode). The flow degrades gracefully."
        )

    # Also exercise the integrated convenience wrapper end-to-end.
    print("\nAEVS sample: checked_compatible_donor_types('A-') ...")
    result, wrapped = checked_compatible_donor_types("A-")
    donor_list = sorted(getattr(bt, "value", str(bt)) for bt in result)
    print(f"  compatible donor types: {donor_list}")
    if wrapped:
        print(f"  reference_id : {wrapped['reference_id']}")
        print(f"  verify_url   : {wrapped['verify_url']}")
    print(f"\nlatest_verify_url(): {latest_verify_url()}")
