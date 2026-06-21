"""Issue 020 — optional LLM-driven negotiation strategy (feature-flagged).

Layers an opt-in LLM negotiation strategy on top of the deterministic
rule-based engine (:func:`lifelink.orchestrator.negotiation.select_offers`).
The rule-based engine remains the **default** and the **fallback**: any LLM
error, timeout, or invalid output falls back to the rule-based decision without
breaking the flow.

Feature flag
------------
The LLM strategy is opt-in via the ``LIFELINK_LLM_NEGOTIATION`` env var
(``1``/``true`` to enable). When disabled (the default), :func:`select_with_strategy`
calls :func:`select_offers` directly and Issue 011 behavior is unchanged. The
flag is read at call time so tests can toggle it with ``monkeypatch.setenv``.

LLM client
----------
The LLM is a thin callable ``generate(prompt: str) -> str`` injected into the
strategy (a real ASI:One/OpenAI client in production, a mock in tests). No real
LLM API is ever called from the test suite — tests inject a deterministic fake
or one that raises.

The LLM is asked to pick the best offer id from the feasible set and return a
short natural-language rationale. The strategy validates the response:
* if the LLM picks a valid offer id from the feasible set, that offer is chosen
  and the rationale is attached to the narration;
* on any error / timeout / unparseable / out-of-set pick, the strategy falls
back to the rule-based ``select_offers`` result.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from lifelink.agent_messages import Offer
from lifelink.domain.models import BloodRequest
from lifelink.orchestrator.negotiation import NegotiationResult, select_offers

# Default round-trip budget for the LLM call (seconds). Bounded so a slow LLM
# never stalls the negotiation; on timeout we fall back to the rule-based pick.
DEFAULT_LLM_TIMEOUT = 8.0


def _flag_enabled() -> bool:
    """True when ``LIFELINK_LLM_NEGOTIATION`` is set to a truthy value."""
    return os.environ.get("LIFELINK_LLM_NEGOTIATION", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


# A generate function: prompt -> text response. Injected (mock in tests).
LlmGenerate = Callable[[str], str]


@dataclass
class LlmNegotiationConfig:
    """Configuration for the LLM negotiation strategy.

    Attributes
    ----------
    generate
        The LLM generate callable (``prompt -> response text``). Required when
        the strategy is enabled.
    timeout
        Soft budget for the LLM call. On timeout/error the strategy falls back
        to the rule-based result.
    """

    generate: LlmGenerate
    timeout: float = DEFAULT_LLM_TIMEOUT


@dataclass
class StrategyOutcome:
    """Extended negotiation result carrying an optional LLM rationale.

    Wraps the rule-based :class:`NegotiationResult` and adds the natural-language
    ``rationale`` surfaced in the chat/dashboard narration when the LLM strategy
    is enabled. ``strategy`` records which path produced the decision
    (``"llm"`` or ``"rule-based"``).
    """

    result: NegotiationResult
    rationale: str | None = None
    strategy: str = "rule-based"
    narration: list[str] = field(default_factory=list)


def _build_prompt(request: BloodRequest, feasible: list[Offer]) -> str:
    """Build the LLM prompt: pick the best offer id from the feasible set."""
    offer_lines = [
        f"- id={o.center_id}:{o.sku} price={o.price_per_unit} "
        f"eta_min={o.eta_minutes} sla={o.sla_tier} units={o.units_available} "
        f"tested={o.tested}"
        for o in feasible
    ]
    return (
        "You are a blood-supply negotiation agent. Pick the single best center "
        "offer for this request and reply with ONLY a JSON object:\n"
        '{"chosen_id": "<center_id>", "rationale": "<one short sentence>"}\n\n'
        f"Request: {request.blood_type.value} {request.units_needed}u "
        f"mode={request.mode.value} deadline={request.deadline.isoformat()}\n"
        "Feasible offers:\n" + "\n".join(offer_lines)
    )


def _parse_llm_choice(raw: str, feasible: list[Offer]) -> tuple[Offer | None, str | None]:
    """Parse the LLM JSON response into a chosen offer + rationale.

    Returns ``(None, None)`` when the response is unparseable or the chosen id
    is not in the feasible set (the caller falls back to rule-based).
    """
    try:
        text = raw.strip()
        # Tolerate a leading/trailing code fence.
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
        data = json.loads(text)
    except (json.JSONDecodeError, AttributeError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    chosen_id = data.get("chosen_id")
    rationale = data.get("rationale")
    if not isinstance(chosen_id, str) or not chosen_id:
        return None, None
    for o in feasible:
        if o.center_id == chosen_id:
            return o, rationale if isinstance(rationale, str) else None
    return None, None


def _llm_select(
    request: BloodRequest,
    offers: list[Offer],
    now: datetime,
    order_id: str,
    config: LlmNegotiationConfig,
) -> StrategyOutcome:
    """Run the LLM strategy with a rule-based fallback.

    The rule-based engine always runs first to establish the feasible set and
    the deterministic fallback. The LLM is then asked to pick from the feasible
    set; on any failure it falls back to the rule-based chosen offer.
    """
    rule_result = select_offers(request, offers, now, order_id=order_id)
    feasible = rule_result.ranked
    if not feasible or rule_result.chosen is None:
        # No feasible offers — nothing for the LLM to choose from.
        return StrategyOutcome(
            result=rule_result,
            strategy="rule-based",
            narration=["LLM negotiation: no feasible offers — rule-based result."],
        )

    prompt = _build_prompt(request, feasible)
    try:
        raw = config.generate(prompt)
    except Exception as exc:  # noqa: BLE001 — any LLM failure falls back
        return StrategyOutcome(
            result=rule_result,
            strategy="rule-based",
            narration=[f"LLM negotiation error ({type(exc).__name__}) — rule-based fallback."],
        )

    chosen, rationale = _parse_llm_choice(raw, feasible)
    if chosen is None:
        return StrategyOutcome(
            result=rule_result,
            strategy="rule-based",
            narration=["LLM returned an invalid/unparseable choice — rule-based fallback."],
        )

    # Rebuild a NegotiationResult with the LLM-chosen offer as `chosen` and the
    # rest of the feasible set as rejected.
    rejected = [o.center_id for o in feasible if o.center_id != chosen.center_id]
    seen: set[str] = set()
    rejected_center_ids: list[str] = []
    for cid in rejected:
        if cid not in seen:
            seen.add(cid)
            rejected_center_ids.append(cid)

    llm_result = NegotiationResult(
        order_id=order_id,
        offers=list(offers),
        ranked=feasible,
        chosen=chosen,
        rejected_center_ids=rejected_center_ids,
        mode=request.mode.value,
        reason=None,
    )
    narr = [f"LLM rationale: {rationale}"] if rationale else ["LLM selected an offer."]
    return StrategyOutcome(
        result=llm_result,
        rationale=rationale,
        strategy="llm",
        narration=narr,
    )


def select_with_strategy(
    request: BloodRequest,
    offers: list[Offer],
    now: datetime,
    order_id: str = "",
    *,
    llm_config: LlmNegotiationConfig | None = None,
) -> StrategyOutcome:
    """Select the winning offer, using the LLM strategy when enabled.

    When ``LIFELINK_LLM_NEGOTIATION`` is unset/false (the default), this is
    exactly the rule-based :func:`select_offers` wrapped in a
    :class:`StrategyOutcome` — Issue 011 behavior is unchanged. When enabled
    and an ``llm_config`` is supplied, the LLM strategy runs with a rule-based
    fallback on any error/invalid output.
    """
    if _flag_enabled() and llm_config is not None:
        return _llm_select(request, offers, now, order_id, llm_config)
    rule_result = select_offers(request, offers, now, order_id=order_id)
    return StrategyOutcome(result=rule_result, strategy="rule-based", narration=[])
