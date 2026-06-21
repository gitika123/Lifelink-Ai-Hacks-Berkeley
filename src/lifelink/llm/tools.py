"""Issue 028 — Agent Tool Registry (wrap existing deterministic logic).

Exposes the existing deterministic functions as **typed, LLM-callable tools** so
the conversational agents (Issue 026) act through them instead of reimplementing
domain logic. Every tool wraps an existing function in
:mod:`lifelink.orchestrator`, :mod:`lifelink.domain`, or :mod:`lifelink.adapters`
and returns a **JSON-serializable dict** so the result can flow back into an LLM
conversation, an event stream, or a chat renderer.

Hard constraints (see Issue 028):

* The :class:`Tool` dataclass satisfies the :class:`lifelink.llm.client.Tool`
  Protocol structurally (``name``, ``description``, ``params_schema``,
  ``handler``) so the JSON-mode fallback in :mod:`lifelink.llm.client` can inject
  the schemas into the system prompt and the agent loop can dispatch calls.
* Safety-critical tools (:func:`allocate_units`, :func:`create_payment_link`,
  :func:`transfer_fet`) **validate inputs and reject illegal values** — the LLM
  proposes, the tool enforces. A rejection is a normal JSON result with
  ``{"ok": False, "error": ...}``; the tool never raises into the agent loop.
* ``phi_agent`` and ``aevs_client`` are **optional**. When ``None`` the PHI and
  AEVS tools degrade to labeled-simulated results so Stage-0 runs fully offline.
* Every tool is deterministic and unit-testable independent of any LLM. The
  adapters degrade with the same dry-run fallbacks they already use.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from lifelink.adapters.aevs_client import AevsClient
from lifelink.adapters.custody_service import CustodyService
from lifelink.adapters.fet_ledger import DryRunFetLedger, FetLedger
from lifelink.adapters.geo_maps_client import GeoClient, SeededGeoClient
from lifelink.adapters.notifications_client import (
    NotificationsClient,
    SeededNotificationsClient,
)
from lifelink.adapters.payment_gateway import DryRunPaymentGateway, PaymentGateway
from lifelink.agent_messages import Offer
from lifelink.domain.compatibility import is_compatible
from lifelink.domain.enums import BloodType, Component, OrderMode
from lifelink.domain.models import BloodRequest, Event
from lifelink.orchestrator.center_offers import build_candidates
from lifelink.orchestrator.flow import run_emergency_order, run_normal_order
from lifelink.orchestrator.inventory_claim import claim_inventory_atomic
from lifelink.orchestrator.negotiation import select_offers
from lifelink.persistence.repositories import LifeLinkRepositories

# --------------------------------------------------------------------------- #
# JSON-serialization helper
# --------------------------------------------------------------------------- #


def _to_jsonable(value: Any) -> Any:
    """Recursively convert a value to a JSON-serializable form.

    Handles dataclasses (via ``asdict``), enums (``.value``), datetimes
    (``.isoformat()``), and recurses into lists/tuples/dicts. Everything else is
    returned unchanged so plain str/int/float/bool/None pass through.
    """
    if value is None:
        return None
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return {k: _to_jsonable(v) for k, v in asdict(value).items()}
    if isinstance(value, list):
        return [_to_jsonable(v) for v in value]
    if isinstance(value, tuple):
        return [_to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    return value


def _json_result(payload: dict[str, Any]) -> dict[str, Any]:
    """Ensure every value in ``payload`` is JSON-serializable."""
    return {str(k): _to_jsonable(v) for k, v in payload.items()}


def _reject(error: str, **extra: Any) -> dict[str, Any]:
    """Build a standard safety-critical rejection result."""
    return _json_result({"ok": False, "error": error, **extra})


def _ok(**payload: Any) -> dict[str, Any]:
    """Build a standard success result (``ok=True`` plus the payload)."""
    out: dict[str, Any] = {"ok": True}
    out.update(payload)
    return _json_result(out)


# --------------------------------------------------------------------------- #
# Optional integration-handle Protocols (structural, duck-typed at runtime)
# --------------------------------------------------------------------------- #


@runtime_checkable
class PhiVaultAgentLike(Protocol):
    """Structural shape of the PHI Vault Agent (Issue 037, injected optionally).

    ``store_phi`` returns an opaque ``patient_ref`` token; ``get_phi`` returns the
    stored payload or a denial marker. When absent, the PHI tools emit
    labeled-simulated results so Stage-0 runs offline without touching any vault.
    """

    def store_phi(self, order_id: str, payload: dict[str, Any]) -> str: ...

    def get_phi(
        self,
        patient_ref: str,
        requester_role: str,
        purpose: str,
    ) -> dict[str, Any]: ...


# --------------------------------------------------------------------------- #
# Tool + ToolRegistry
# --------------------------------------------------------------------------- #


@dataclass
class Tool:
    """A single LLM-callable tool wrapping an existing deterministic function.

    Attributes
    ----------
    name
        Stable tool name used in tool-call envelopes and the registry.
    description
        Human/LLM-readable description of what the tool does.
    params_schema
        A JSON-schema dict describing the accepted ``**kwargs``. Injected into
        the LLM system prompt by :mod:`lifelink.llm.client` so the model knows
        how to call the tool.
    handler
        A callable ``(**kwargs) -> dict`` that wraps existing code and returns a
        JSON-serializable result dict. Safety-critical tools return
        ``{"ok": False, "error": ...}`` on illegal inputs instead of raising.
    """

    name: str
    description: str
    params_schema: dict[str, Any]
    handler: Callable[..., dict[str, Any]]

    def call(self, **kwargs: Any) -> dict[str, Any]:
        """Invoke the handler and guarantee a JSON-serializable dict result."""
        result = self.handler(**kwargs)
        if not isinstance(result, dict):
            result = {"ok": True, "result": _to_jsonable(result)}
        return _json_result(result)


@dataclass
class PydanticAiToolAdapter:
    """Lazy adapter that exposes a :class:`Tool` to Pydantic-AI-style consumers.

    Pydantic-AI is an optional, lazily-imported dependency. This adapter exposes
    the JSON-schema shape the JSON-mode fallback in :mod:`lifelink.llm.client`
    needs (``name`` / ``description`` / ``params_schema``) plus a ``handler`` and
    a ``call`` convenience, so the agent loop (Issue 031) can dispatch tool calls
    without pydantic-ai being installed. It satisfies the
    :class:`lifelink.llm.client.Tool` Protocol structurally.
    """

    name: str
    description: str
    params_schema: dict[str, Any]
    handler: Callable[..., dict[str, Any]]

    @classmethod
    def from_tool(cls, tool: Tool) -> PydanticAiToolAdapter:
        return cls(
            name=tool.name,
            description=tool.description,
            params_schema=tool.params_schema,
            handler=tool.handler,
        )

    def call(self, **kwargs: Any) -> dict[str, Any]:
        result = self.handler(**kwargs)
        if not isinstance(result, dict):
            result = {"ok": True, "result": _to_jsonable(result)}
        return _json_result(result)


class ToolRegistry:
    """Registry of named tools with lookup, listing, and a Pydantic-AI adapter.

    Tools are registered by unique ``name``; duplicate registration raises
    ``ValueError`` so wiring bugs surface early. ``as_pydantic_ai_tools`` returns
    a list of :class:`PydanticAiToolAdapter` objects (one per registered tool) so
    the agent loop can hand them to the LLM client without importing pydantic-ai.
    """

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> Tool:
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool
        return tool

    def lookup(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def list(self) -> list[Tool]:
        return list(self._tools.values())

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def as_pydantic_ai_tools(self) -> list[PydanticAiToolAdapter]:
        """Adapt the registered tools for Pydantic-AI-style consumption.

        Returns one :class:`PydanticAiToolAdapter` per registered tool, in
        registration order. The adapter is lazy and never imports pydantic-ai.
        """
        return [PydanticAiToolAdapter.from_tool(t) for t in self.list()]

    def call(self, name: str, **kwargs: Any) -> dict[str, Any]:
        """Invoke a registered tool by name (raises ``KeyError`` if unknown)."""
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"unknown tool: {name}")
        return tool.call(**kwargs)


# --------------------------------------------------------------------------- #
# AEVS + PHI helpers (degrade to labeled-simulated when the handle is absent)
# --------------------------------------------------------------------------- #


def _aevs_record(
    aevs_client: AevsClient | None,
    tool_name: str,
    inputs: dict[str, Any],
    output: dict[str, Any],
    status: str = "success",
) -> dict[str, Any] | None:
    """Record an AEVS receipt for a tool call, or emit a labeled-simulated one.

    When ``aevs_client`` is ``None`` a clearly-labeled simulated receipt is
    returned (``simulated=True``, no fabricated signature/reference id) so the
    result shape matches the real path without inventing verification evidence.
    """
    if aevs_client is None:
        return {
            "reference_id": None,
            "signature": None,
            "chain_ok": True,
            "explorer_url": None,
            "simulated": True,
            "memo": "AEVS not configured (labeled-simulated; no signed receipt)",
        }
    receipt = aevs_client.record(
        tool_name=tool_name, inputs=inputs, output=output, status=status
    )
    return _to_jsonable(receipt)


def _store_phi_via_agent(
    phi_agent: PhiVaultAgentLike | None,
    order_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Route a PHI store through ``phi_agent`` or emit a labeled-simulated token.

    This module NEVER touches the ``phi_vault`` DB directly (Issue 037). When no
    ``phi_agent`` is wired in, a deterministic opaque ``patient_ref`` is returned
    and the result is marked ``source="simulated"`` so Stage-0 runs offline.
    """
    if phi_agent is None:
        patient_ref = f"pr_sim_{uuid.uuid4().hex[:16]}"
        return {
            "patient_ref": patient_ref,
            "source": "simulated",
            "memo": "PhiVaultAgent not configured (labeled-simulated token)",
        }
    patient_ref = phi_agent.store_phi(order_id=order_id, payload=payload)
    return {"patient_ref": patient_ref, "source": "phi_agent"}


def _get_phi_via_agent(
    phi_agent: PhiVaultAgentLike | None,
    patient_ref: str,
    requester_role: str,
    purpose: str,
) -> dict[str, Any]:
    """Route a PHI read through ``phi_agent`` or emit a labeled-simulated denial.

    When no ``phi_agent`` is wired in, the read is reported as a simulated denial
    (``denied=True``, ``source="simulated"``) so the offline Stage-0 path never
    pretends to release PHI without the vault guardian present.
    """
    if phi_agent is None:
        return {
            "patient_ref": patient_ref,
            "payload": None,
            "denied": True,
            "source": "simulated",
            "memo": "PhiVaultAgent not configured (labeled-simulated denial)",
        }
    payload = phi_agent.get_phi(
        patient_ref=patient_ref,
        requester_role=requester_role,
        purpose=purpose,
    )
    denied = isinstance(payload, dict) and payload.get("denied") is True
    return {
        "patient_ref": patient_ref,
        "payload": _to_jsonable(payload),
        "denied": bool(denied),
        "source": "phi_agent",
    }


# --------------------------------------------------------------------------- #
# Input-coercion helpers
# --------------------------------------------------------------------------- #

_VALID_BLOOD_TYPES = {bt.value for bt in BloodType}
_VALID_MODES = {m.value for m in OrderMode}


def _coerce_blood_type(value: Any) -> BloodType | None:
    if isinstance(value, BloodType):
        return value
    if isinstance(value, str) and value in _VALID_BLOOD_TYPES:
        return BloodType(value)
    return None


def _coerce_mode(value: Any) -> OrderMode | None:
    if isinstance(value, OrderMode):
        return value
    if isinstance(value, str) and value in _VALID_MODES:
        return OrderMode(value)
    return None


def _coerce_datetime(value: Any, default_now: datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value)
    return default_now


# --------------------------------------------------------------------------- #
# build_default_registry — wire tools onto existing code
# --------------------------------------------------------------------------- #


def build_default_registry(
    repos: LifeLinkRepositories,
    gateway: PaymentGateway | None = None,
    fet_ledger: FetLedger | None = None,
    phi_agent: PhiVaultAgentLike | None = None,
    aevs_client: AevsClient | None = None,
    now: datetime | None = None,
) -> ToolRegistry:
    """Build a :class:`ToolRegistry` wrapping the existing deterministic logic.

    Parameters
    ----------
    repos
        Repository bundle (dry-run or MongoDB-backed). The Orchestrator stays the
        write authority; tools only read/write through ``repos``.
    gateway
        Optional :class:`PaymentGateway`. Defaults to a :class:`DryRunPaymentGateway`
        so the registry is offline-safe when no gateway is injected.
    fet_ledger
        Optional :class:`FetLedger`. Defaults to a :class:`DryRunFetLedger`.
    phi_agent
        Optional PHI Vault Agent (Issue 037). When ``None``, the PHI tools emit
        labeled-simulated results so Stage-0 runs offline.
    aevs_client
        Optional AEVS client (Issue 038). When ``None``, the AEVS-wrapped tools
        emit labeled-simulated receipts.
    now
        Optional reference timestamp used as the default for tools that need a
        clock (allocation, events, custody). Defaults to ``datetime.now(utc)``.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    if gateway is None:
        gateway = DryRunPaymentGateway()
    if fet_ledger is None:
        fet_ledger = DryRunFetLedger()

    custody = CustodyService(repos)
    geo_client: GeoClient = SeededGeoClient()
    notifications: NotificationsClient = SeededNotificationsClient()
    registry = ToolRegistry()

    # -- Inventory / discovery ---------------------------------------------- #

    def _check_inventory(
        hospital_id: str,
        blood_type: str,
        **_: Any,
    ) -> dict[str, Any]:
        bt = _coerce_blood_type(blood_type)
        if bt is None:
            return _reject("invalid blood_type", blood_type=blood_type)
        hospital = repos.hospitals.get(hospital_id)
        on_hand = hospital.stock.get(bt.value, 0) if hospital else 0
        available_tested = sum(
            u.units
            for u in repos.inventory.list({"owner_id": hospital_id})
            if u.blood_type is bt and u.state.value == "AVAILABLE" and u.tested
        )
        return _ok(
            hospital_id=hospital_id,
            blood_type=bt.value,
            on_hand=on_hand,
            available_tested=available_tested,
        )

    registry.register(
        Tool(
            name="check_inventory",
            description=(
                "Check on-hand and available tested stock for a hospital and "
                "blood type. Returns on_hand (par-level stock) and "
                "available_tested (inventory units)."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "hospital_id": {"type": "string"},
                    "blood_type": {"type": "string", "enum": sorted(_VALID_BLOOD_TYPES)},
                },
                "required": ["hospital_id", "blood_type"],
            },
            handler=_check_inventory,
        ),
    )

    def _find_centers(
        blood_type: str | None = None,
        mode: str = "normal",
        **_: Any,
    ) -> dict[str, Any]:
        bt = _coerce_blood_type(blood_type) if blood_type else None
        centers = repos.centers.list()
        items = [
            {
                "id": c.id,
                "name": c.name,
                "location": c.location,
                "lat": c.lat,
                "lng": c.lng,
            }
            for c in centers
        ]
        if bt is not None:
            items = [
                item
                for item in items
                if any(
                    u.blood_type is bt and u.state.value == "AVAILABLE" and u.tested
                    for u in repos.inventory.list({"owner_id": item["id"]})
                )
            ]
        return _ok(
            centers=items,
            count=len(items),
            blood_type=bt.value if bt else None,
            mode=mode,
            discovery_fee_note=(
                "Discovery charges a flat testFET fee (use transfer_fet to pay)."
            ),
        )

    registry.register(
        Tool(
            name="find_centers",
            description=(
                "Discover candidate blood centers (optionally filtered to those "
                "with available tested stock for a blood type). Discovery charges "
                "a flat testFET fee on-chain (Issue 040) — use transfer_fet to pay."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "blood_type": {
                        "type": "string",
                        "enum": sorted(_VALID_BLOOD_TYPES),
                    },
                    "mode": {"type": "string", "enum": sorted(_VALID_MODES)},
                },
            },
            handler=_find_centers,
        ),
    )

    def _build_offers(
        order_id: str,
        hospital_id: str,
        blood_type: str,
        units_needed: int,
        mode: str = "normal",
        deadline_hours: float = 72.0,
        **_: Any,
    ) -> dict[str, Any]:
        bt = _coerce_blood_type(blood_type)
        md = _coerce_mode(mode)
        if bt is None:
            return _reject("invalid blood_type", blood_type=blood_type)
        if md is None:
            return _reject("invalid mode", mode=mode)
        try:
            units = int(units_needed)
        except (TypeError, ValueError):
            return _reject("invalid units_needed", units_needed=units_needed)
        if units <= 0:
            return _reject("units_needed must be > 0", units_needed=units)
        request = BloodRequest(
            hospital_id=hospital_id,
            blood_type=bt,
            component=Component.WHOLE,
            units_needed=units,
            deadline=now + timedelta(hours=float(deadline_hours)),
            mode=md,
        )
        candidates = build_candidates(repos, request, now)
        return _ok(
            order_id=order_id,
            candidates=candidates,
        )

    registry.register(
        Tool(
            name="build_offers",
            description=(
                "Build CenterCandidate offers for a request by reading centers, "
                "inventory, and donors from the repository (wraps "
                "orchestrator.center_offers.build_candidates)."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "hospital_id": {"type": "string"},
                    "blood_type": {"type": "string", "enum": sorted(_VALID_BLOOD_TYPES)},
                    "units_needed": {"type": "integer", "minimum": 1},
                    "mode": {"type": "string", "enum": sorted(_VALID_MODES)},
                    "deadline_hours": {"type": "number", "minimum": 0},
                },
                "required": ["order_id", "hospital_id", "blood_type", "units_needed"],
            },
            handler=_build_offers,
        ),
    )

    # -- select_best_offer — rule-based negotiation (Issue 042) ------------- #

    def _select_best_offer(
        offers: list[dict[str, Any]] | None = None,
        request: dict[str, Any] | None = None,
        now_iso: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if not offers:
            return _ok(
                chosen=None,
                ranked=[],
                rationale="No offers provided.",
                rejected_center_ids=[],
            )
        # Convert dict offers into Offer dataclasses.
        try:
            offer_fields = set(Offer.__dataclass_fields__)
            offer_objs = [
                Offer(**{k: v for k, v in o.items() if k in offer_fields})
                for o in offers
            ]
        except TypeError as exc:
            return _reject("invalid offer shape", error_detail=str(exc))
        # Build a BloodRequest from the request dict.
        req_dict = request or {}
        bt = _coerce_blood_type(req_dict.get("blood_type"))
        md = _coerce_mode(req_dict.get("mode", "normal"))
        if bt is None or md is None:
            return _reject("invalid request blood_type or mode", request=request)
        try:
            units = int(req_dict.get("units_needed", 0))
        except (TypeError, ValueError):
            return _reject("invalid units_needed", request=request)
        deadline = _coerce_datetime(req_dict.get("deadline"), now)
        if "deadline_hours" in req_dict:
            deadline = now + timedelta(hours=float(req_dict["deadline_hours"]))
        blood_request = BloodRequest(
            hospital_id=str(req_dict.get("hospital_id", "")),
            blood_type=bt,
            component=Component.WHOLE,
            units_needed=units,
            deadline=deadline,
            mode=md,
        )
        ref_now = _coerce_datetime(now_iso, now)
        result = select_offers(blood_request, offer_objs, ref_now)
        chosen = result.chosen
        if chosen is None:
            reason = result.reason or "no feasible offers within constraints"
            rationale = f"No viable offer: {reason}."
        else:
            freshness = "freshest stock" if not chosen.tested else "tested stock"
            rationale = (
                f"Center {chosen.center_id} — ${chosen.price_per_unit}/unit, "
                f"{chosen.sla_tier} SLA, {chosen.eta_minutes} min ETA, {freshness}."
            )
        return _ok(
            chosen=chosen,
            ranked=result.ranked,
            rationale=rationale,
            rejected_center_ids=result.rejected_center_ids,
            mode=result.mode,
            reason=result.reason,
        )

    registry.register(
        Tool(
            name="select_best_offer",
            description=(
                "Rule-based selection over UCP offers (Issue 042). Filters by SLA "
                "window + quantity + blood-type compatibility, ranks survivors by "
                "(unit_price, eta, freshness), and returns the chosen offer plus a "
                "human-readable rationale. Deterministic; no LLM in the decision."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "offers": {
                        "type": "array",
                        "items": {"type": "object"},
                    },
                    "request": {"type": "object"},
                    "now_iso": {"type": "string"},
                },
                "required": ["offers", "request"],
            },
            handler=_select_best_offer,
        ),
    )

    # -- allocate_units — SAFETY-CRITICAL (Orchestrator authority) --------- #

    def _allocate_units(
        order_id: str,
        hospital_id: str,
        blood_type: str,
        units_needed: int,
        deadline_hours: float = 72.0,
        mode: str = "normal",
        idempotency_key: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        bt = _coerce_blood_type(blood_type)
        md = _coerce_mode(mode)
        if bt is None:
            return _reject("invalid blood_type", blood_type=blood_type)
        if md is None:
            return _reject("invalid mode", mode=mode)
        if not hospital_id:
            return _reject("hospital_id is required")
        try:
            units = int(units_needed)
        except (TypeError, ValueError):
            return _reject("invalid units_needed", units_needed=units_needed)
        if units <= 0:
            return _reject("units_needed must be > 0", units_needed=units)
        try:
            dh = float(deadline_hours)
        except (TypeError, ValueError):
            return _reject("invalid deadline_hours", deadline_hours=deadline_hours)
        if dh < 0:
            return _reject("deadline_hours must be >= 0", deadline_hours=dh)
        raw_request = {
            "hospital_id": hospital_id,
            "blood_type": bt.value,
            "component": "whole",
            "units_needed": units,
            "deadline_hours": dh,
            "mode": md.value,
        }
        try:
            if md is OrderMode.EMERGENCY:
                result = run_emergency_order(
                    repos,
                    raw_request,
                    now,
                    hospital_id=hospital_id,
                    order_id=order_id,
                    gateway=gateway,
                    idempotency_key=idempotency_key,
                )
            else:
                result = run_normal_order(
                    repos,
                    raw_request,
                    now,
                    hospital_id=hospital_id,
                    order_id=order_id,
                    gateway=gateway,
                    idempotency_key=idempotency_key,
                )
        except Exception as exc:  # noqa: BLE001 - safety-critical: never raise into the loop
            return _reject("allocation failed", error_detail=str(exc))
        return _ok(result=result)

    registry.register(
        Tool(
            name="allocate_units",
            description=(
                "SAFETY-CRITICAL. Allocate blood units via the Orchestrator "
                "(wraps orchestrator.flow.run_normal_order / run_emergency_order). "
                "Validates inputs and rejects illegal values (non-positive units, "
                "bad blood type/mode, negative deadline). The LLM proposes; this "
                "tool enforces."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "hospital_id": {"type": "string"},
                    "blood_type": {"type": "string", "enum": sorted(_VALID_BLOOD_TYPES)},
                    "units_needed": {"type": "integer", "minimum": 1},
                    "deadline_hours": {"type": "number", "minimum": 0},
                    "mode": {"type": "string", "enum": sorted(_VALID_MODES)},
                    "idempotency_key": {"type": "string"},
                },
                "required": ["order_id", "hospital_id", "blood_type", "units_needed"],
            },
            handler=_allocate_units,
        ),
    )

    # -- claim_inventory ---------------------------------------------------- #

    def _claim_inventory(
        center_id: str,
        blood_type: str,
        needed: int,
        order_id: str,
        reserve: bool = False,
        **_: Any,
    ) -> dict[str, Any]:
        bt = _coerce_blood_type(blood_type)
        if bt is None:
            return _reject("invalid blood_type", blood_type=blood_type)
        try:
            needed_int = int(needed)
        except (TypeError, ValueError):
            return _reject("invalid needed", needed=needed)
        if needed_int <= 0:
            return _reject("needed must be > 0", needed=needed_int)
        if not center_id or not order_id:
            return _reject("center_id and order_id are required")
        claimed = claim_inventory_atomic(
            repos,
            center_id=center_id,
            blood_type=bt,
            needed=needed_int,
            order_id=order_id,
            reserve=bool(reserve),
        )
        return _ok(
            claimed=claimed,
            center_id=center_id,
            blood_type=bt.value,
            order_id=order_id,
            reserve=bool(reserve),
        )

    registry.register(
        Tool(
            name="claim_inventory",
            description=(
                "Atomically claim up to `needed` AVAILABLE tested units for an "
                "order (wraps orchestrator.inventory_claim.claim_inventory_atomic). "
                "reserve=True holds a fresh-donation hedge (RESERVED); "
                "reserve=False commits stock (COMMITTED)."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "center_id": {"type": "string"},
                    "blood_type": {"type": "string", "enum": sorted(_VALID_BLOOD_TYPES)},
                    "needed": {"type": "integer", "minimum": 1},
                    "order_id": {"type": "string"},
                    "reserve": {"type": "boolean"},
                },
                "required": ["center_id", "blood_type", "needed", "order_id"],
            },
            handler=_claim_inventory,
        ),
    )

    # -- check_compatibility — AEVS-wrapped (Issue 038) -------------------- #

    def _check_compatibility(
        donor_type: str,
        recipient_type: str,
        component: str = "whole",
        **_: Any,
    ) -> dict[str, Any]:
        donor_bt = _coerce_blood_type(donor_type)
        recipient_bt = _coerce_blood_type(recipient_type)
        if donor_bt is None:
            return _reject("invalid donor_type", donor_type=donor_type)
        if recipient_bt is None:
            return _reject("invalid recipient_type", recipient_type=recipient_type)
        try:
            compatible = is_compatible(donor_bt, recipient_bt, component)
        except ValueError as exc:
            return _reject("unsupported component", error_detail=str(exc))
        result = {
            "compatible": compatible,
            "donor_type": donor_bt.value,
            "recipient_type": recipient_bt.value,
            "component": component,
        }
        aevs = _aevs_record(
            aevs_client,
            tool_name="check_compatibility",
            inputs={
                "donor_type": donor_bt.value,
                "recipient_type": recipient_bt.value,
                "component": component,
            },
            output=result,
        )
        result["aevs"] = aevs
        return _ok(**result)

    registry.register(
        Tool(
            name="check_compatibility",
            description=(
                "Deterministic ABO+Rh whole-blood compatibility check (wraps "
                "domain.compatibility.is_compatible). AEVS-wrapped when an AEVS "
                "client is configured (Issue 038) — the result carries an `aevs` "
                "receipt block with reference_id + explorer_url."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "donor_type": {"type": "string", "enum": sorted(_VALID_BLOOD_TYPES)},
                    "recipient_type": {"type": "string", "enum": sorted(_VALID_BLOOD_TYPES)},
                    "component": {"type": "string", "enum": ["whole"]},
                },
                "required": ["donor_type", "recipient_type"],
            },
            handler=_check_compatibility,
        ),
    )

    # -- create_payment_link — SAFETY-CRITICAL (Issue 039, no escrow) ------ #

    def _create_payment_link(
        amount: float,
        order_id: str = "",
        currency: str = "usd",
        description: str = "",
        **_: Any,
    ) -> dict[str, Any]:
        try:
            amt = float(amount)
        except (TypeError, ValueError):
            return _reject("invalid amount", amount=amount)
        if amt < 0:
            return _reject("amount must be >= 0", amount=amt)
        if not currency or not isinstance(currency, str):
            return _reject("invalid currency", currency=currency)
        try:
            link = gateway.create_payment_link(
                amt,
                order_id=order_id,
                currency=currency,
                description=description,
            )
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("payment link creation failed", error_detail=str(exc))
        return _ok(
            payment_link=link,
            amount=amt,
            order_id=order_id,
            currency=currency,
            backend=gateway.backend,
        )

    registry.register(
        Tool(
            name="create_payment_link",
            description=(
                "SAFETY-CRITICAL. Create a Stripe payment link for an order total "
                "(wraps adapters.payment_gateway.create_payment_link). NO escrow / "
                "no capture gating in the Normal flow (Issue 039) — the hospital "
                "posts the link in ASI:One and pays. Validates amount >= 0."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "amount": {"type": "number", "minimum": 0},
                    "order_id": {"type": "string"},
                    "currency": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["amount"],
            },
            handler=_create_payment_link,
        ),
    )

    # -- transfer_fet — SAFETY-CRITICAL (Issue 040, Discovery flat fee) ----- #

    def _transfer_fet(
        from_address: str,
        to_address: str,
        amount_fet: float,
        memo: str = "",
        **_: Any,
    ) -> dict[str, Any]:
        if not from_address or not isinstance(from_address, str):
            return _reject("from_address is required")
        if not to_address or not isinstance(to_address, str):
            return _reject("to_address is required")
        try:
            amt = float(amount_fet)
        except (TypeError, ValueError):
            return _reject("invalid amount_fet", amount_fet=amount_fet)
        if amt < 0:
            return _reject("amount_fet must be >= 0", amount_fet=amt)
        try:
            result = fet_ledger.transfer(
                from_address=from_address,
                to_address=to_address,
                amount_fet=amt,
                memo=memo,
            )
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("FET transfer failed", error_detail=str(exc))
        return _ok(transfer=result, backend=fet_ledger.backend)

    registry.register(
        Tool(
            name="transfer_fet",
            description=(
                "SAFETY-CRITICAL. Transfer testnet FET (wraps "
                "adapters.fet_ledger.transfer). Used for the Discovery flat fee "
                "(Issue 040). Real-or-labeled-simulated, never a fake tx hash. "
                "Validates amount >= 0 and non-empty addresses."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "from_address": {"type": "string"},
                    "to_address": {"type": "string"},
                    "amount_fet": {"type": "number", "minimum": 0},
                    "memo": {"type": "string"},
                },
                "required": ["from_address", "to_address", "amount_fet"],
            },
            handler=_transfer_fet,
        ),
    )

    # -- Custody: record_dispatch (AEVS-wrapped), record_receive, verify ---- #

    def _record_dispatch(
        unit_id: str,
        order_id: str,
        signer_id: str,
        timestamp: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if not unit_id or not order_id or not signer_id:
            return _reject("unit_id, order_id, and signer_id are required")
        ts = timestamp or now.isoformat()
        try:
            receipt = custody.dispatch(unit_id, order_id, signer_id, ts)
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("dispatch failed", error_detail=str(exc))
        result = {"receipt": receipt}
        aevs = _aevs_record(
            aevs_client,
            tool_name="record_dispatch",
            inputs={
                "unit_id": unit_id,
                "order_id": order_id,
                "signer_id": signer_id,
                "timestamp": ts,
            },
            output=_to_jsonable(receipt),
        )
        result["aevs"] = aevs
        return _ok(**result)

    registry.register(
        Tool(
            name="record_dispatch",
            description=(
                "Record a custody DISPATCH receipt (center signs order-sent). "
                "Wraps adapters.custody_service.CustodyService.dispatch. "
                "AEVS-wrapped when an AEVS client is configured (Issue 038) — the "
                "result carries an `aevs` receipt block."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string"},
                    "order_id": {"type": "string"},
                    "signer_id": {"type": "string"},
                    "timestamp": {"type": "string"},
                },
                "required": ["unit_id", "order_id", "signer_id"],
            },
            handler=_record_dispatch,
        ),
    )

    def _record_receive(
        unit_id: str,
        order_id: str,
        signer_id: str,
        timestamp: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if not unit_id or not order_id or not signer_id:
            return _reject("unit_id, order_id, and signer_id are required")
        ts = timestamp or now.isoformat()
        try:
            receipt = custody.receive(unit_id, order_id, signer_id, ts)
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("receive failed", error_detail=str(exc))
        return _ok(receipt=receipt)

    registry.register(
        Tool(
            name="record_receive",
            description=(
                "Record a custody RECEIVE receipt (hospital signs order-received, "
                "chained to the dispatch receipt). Wraps "
                "adapters.custody_service.CustodyService.receive."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string"},
                    "order_id": {"type": "string"},
                    "signer_id": {"type": "string"},
                    "timestamp": {"type": "string"},
                },
                "required": ["unit_id", "order_id", "signer_id"],
            },
            handler=_record_receive,
        ),
    )

    def _verify_chain(
        unit_id: str,
        **_: Any,
    ) -> dict[str, Any]:
        if not unit_id:
            return _reject("unit_id is required")
        try:
            result = custody.verify(unit_id)
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("verify failed", error_detail=str(exc))
        return _ok(unit_id=unit_id, verified=result.ok, reason=result.reason)

    registry.register(
        Tool(
            name="verify_chain",
            description=(
                "Verify the dispatch -> receive custody hash-chain for a unit "
                "(wraps adapters.custody_service.CustodyService.verify). Returns "
                "ok=True/False and a reason code on failure."
            ),
            params_schema={
                "type": "object",
                "properties": {"unit_id": {"type": "string"}},
                "required": ["unit_id"],
            },
            handler=_verify_chain,
        ),
    )

    # -- Geo / notify ------------------------------------------------------- #

    def _estimate_eta(
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
        **_: Any,
    ) -> dict[str, Any]:
        try:
            o_lat, o_lng, d_lat, d_lng = (
                float(origin_lat),
                float(origin_lng),
                float(dest_lat),
                float(dest_lng),
            )
        except (TypeError, ValueError):
            return _reject("invalid coordinates")
        try:
            result = geo_client.eta(o_lat, o_lng, d_lat, d_lng)
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("eta failed", error_detail=str(exc))
        return _ok(eta=result)

    registry.register(
        Tool(
            name="estimate_eta",
            description=(
                "Estimate travel + cold-chain handover ETA between two lat/lng "
                "points (wraps adapters.geo_maps_client). Returns distance_km, "
                "eta_minutes, and a source label (seeded offline fallback)."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "origin_lat": {"type": "number"},
                    "origin_lng": {"type": "number"},
                    "dest_lat": {"type": "number"},
                    "dest_lng": {"type": "number"},
                },
                "required": ["origin_lat", "origin_lng", "dest_lat", "dest_lng"],
            },
            handler=_estimate_eta,
        ),
    )

    def _notify(
        channel: str = "",
        text: str = "",
        kind: str = "slack",
        donor_id: str = "",
        center_id: str = "",
        start_iso: str = "",
        summary: str = "",
        description: str = "",
        **_: Any,
    ) -> dict[str, Any]:
        try:
            if kind == "calendar":
                if not donor_id or not center_id or not start_iso:
                    return _reject(
                        "calendar event requires donor_id, center_id, start_iso",
                    )
                result = notifications.create_calendar_event(
                    donor_id=donor_id,
                    center_id=center_id,
                    start_iso=start_iso,
                    summary=summary or text or "LifeLink donation appointment",
                    description=description,
                )
            else:
                if not channel or not text:
                    return _reject("slack message requires channel and text")
                result = notifications.send_slack_message(channel=channel, text=text)
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("notify failed", error_detail=str(exc))
        return _ok(notification=result)

    registry.register(
        Tool(
            name="notify",
            description=(
                "Send a notification (wraps adapters.notifications_client). "
                "kind='slack' sends a Slack message (channel, text); "
                "kind='calendar' creates a calendar event (donor_id, center_id, "
                "start_iso, summary). Seeded/offline fallback is labeled-simulated."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["slack", "calendar"]},
                    "channel": {"type": "string"},
                    "text": {"type": "string"},
                    "donor_id": {"type": "string"},
                    "center_id": {"type": "string"},
                    "start_iso": {"type": "string"},
                    "summary": {"type": "string"},
                    "description": {"type": "string"},
                },
            },
            handler=_notify,
        ),
    )

    # -- State: read_state / write_event ------------------------------------ #

    _READ_COLLECTIONS = {
        "hospitals",
        "centers",
        "donors",
        "inventory",
        "orders",
        "allocations",
        "payments",
        "receipts",
        "events",
        "notifications",
        "fet_fees",
        "units_lifecycle",
        "ucp_checkouts",
    }

    def _read_state(
        collection: str,
        entity_id: str | None = None,
        query: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if collection not in _READ_COLLECTIONS:
            return _reject(
                "unknown read collection",
                collection=collection,
                allowed=sorted(_READ_COLLECTIONS),
            )
        repo = getattr(repos, collection)
        if entity_id:
            entity = repo.get(entity_id)
            return _ok(collection=collection, entity=entity)
        entities = repo.list(query or {})
        return _ok(collection=collection, entities=entities, count=len(entities))

    registry.register(
        Tool(
            name="read_state",
            description=(
                "Read entities from a repository collection (read-only). Pass "
                "entity_id for a single get, or query for a filtered list. The "
                "Orchestrator stays the write authority; this tool never mutates."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "collection": {"type": "string"},
                    "entity_id": {"type": "string"},
                    "query": {"type": "object"},
                },
                "required": ["collection"],
            },
            handler=_read_state,
        ),
    )

    def _write_event(
        order_id: str,
        event_type: str,
        actor_id: str,
        payload: dict[str, Any] | None = None,
        timestamp: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if not order_id or not event_type or not actor_id:
            return _reject("order_id, event_type, and actor_id are required")
        ts = timestamp or now.isoformat()
        event = Event(
            id=f"evt-{uuid.uuid4().hex[:12]}",
            order_id=order_id,
            event_type=event_type,
            actor_id=actor_id,
            payload=payload or {},
            timestamp=ts,
        )
        try:
            repos.events.insert(event)
        except Exception as exc:  # noqa: BLE001 - never raise into the loop
            return _reject("write_event failed", error_detail=str(exc))
        return _ok(
            event_id=event.id,
            order_id=order_id,
            event_type=event_type,
            actor_id=actor_id,
            timestamp=ts,
        )

    registry.register(
        Tool(
            name="write_event",
            description=(
                "Append an event to the append-only events collection via repos "
                "(the Orchestrator stays the write authority). Returns the new "
                "event_id."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "event_type": {"type": "string"},
                    "actor_id": {"type": "string"},
                    "payload": {"type": "object"},
                    "timestamp": {"type": "string"},
                },
                "required": ["order_id", "event_type", "actor_id"],
            },
            handler=_write_event,
        ),
    )

    # -- PHI access: get_phi / store_phi (route only through phi_agent) ---- #

    def _store_phi(
        order_id: str,
        payload: dict[str, Any] | None = None,
        requester_role: str = "hospital",
        purpose: str = "transfusion_order",
        **_: Any,
    ) -> dict[str, Any]:
        if not order_id:
            return _reject("order_id is required")
        if payload is None:
            payload = {}
        result = _store_phi_via_agent(phi_agent, order_id=order_id, payload=payload)
        result["order_id"] = order_id
        result["requester_role"] = requester_role
        result["purpose"] = purpose
        return _ok(**result)

    registry.register(
        Tool(
            name="store_phi",
            description=(
                "Store PHI in the isolated vault via PhiVaultAgent (Issue 037). "
                "This tool NEVER touches the phi_vault DB directly — it routes "
                "only through the vault agent and returns an opaque patient_ref. "
                "When no phi_agent is configured, returns a labeled-simulated token."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "payload": {"type": "object"},
                    "requester_role": {"type": "string"},
                    "purpose": {"type": "string"},
                },
                "required": ["order_id"],
            },
            handler=_store_phi,
        ),
    )

    def _get_phi(
        patient_ref: str,
        requester_role: str = "hospital",
        purpose: str = "transfusion_order",
        **_: Any,
    ) -> dict[str, Any]:
        if not patient_ref:
            return _reject("patient_ref is required")
        result = _get_phi_via_agent(
            phi_agent,
            patient_ref=patient_ref,
            requester_role=requester_role,
            purpose=purpose,
        )
        result["requester_role"] = requester_role
        result["purpose"] = purpose
        return _ok(**result)

    registry.register(
        Tool(
            name="get_phi",
            description=(
                "Read PHI from the isolated vault via PhiVaultAgent (Issue 037). "
                "Routes only through the vault agent; unauthorized access is denied "
                "and logged. When no phi_agent is configured, returns a "
                "labeled-simulated denial so Stage-0 never releases PHI offline."
            ),
            params_schema={
                "type": "object",
                "properties": {
                    "patient_ref": {"type": "string"},
                    "requester_role": {"type": "string"},
                    "purpose": {"type": "string"},
                },
                "required": ["patient_ref"],
            },
            handler=_get_phi,
        ),
    )

    return registry


__all__ = [
    "PhiVaultAgentLike",
    "PydanticAiToolAdapter",
    "Tool",
    "ToolRegistry",
    "build_default_registry",
]
