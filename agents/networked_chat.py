"""Networked Chat-Protocol handlers for the agentic blood-procurement flow.

This is Step 2 of the rebuild: the SAME decisions made locally by
``agents.networked_flow.NetworkedFlow`` now travel over the official Fetch.ai
Chat Protocol between independent agents. Each agent:

1. Receives a ``ChatMessage`` (natural language + an embedded ``lifelink-json``
   intent), acknowledges it, and decodes it with :mod:`agents.chat_a2a`.
2. Calls the matching ``NetworkedFlow`` hop method.
3. Sends the resulting chat to the NEXT agent's address (resolved from the
   seed-derived address book in :mod:`agents.config`).

The visible agent-to-agent chats in Agentverse are therefore:
``Hospital -> Discovery -> Hospital -> Center -> Donor -> Center``.

If ``uagents`` / ``uagents_core`` is not installed, importing the builders that
need them raises a clear ImportError (direct mode does not import this module).
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime

try:
    from uagents import Protocol
    from uagents_core.contrib.protocols.chat import (
        ChatAcknowledgement,
        ChatMessage,
        chat_protocol_spec,
    )
    from uagents_core.contrib.protocols.payment import (
        CommitPayment,
        CompletePayment,
        Funds,
        RejectPayment,
        RequestPayment,
        payment_protocol_spec,
    )
    HAS_CHAT_PROTOCOL = True
except ImportError:  # pragma: no cover - exercised only without uagents
    HAS_CHAT_PROTOCOL = False
    Protocol = None  # type: ignore[assignment,misc]
    ChatAcknowledgement = None  # type: ignore[assignment,misc]
    ChatMessage = None  # type: ignore[assignment,misc]
    chat_protocol_spec = None  # type: ignore[assignment,misc]
    CommitPayment = CompletePayment = Funds = RejectPayment = None  # type: ignore[assignment,misc]
    RequestPayment = payment_protocol_spec = None  # type: ignore[assignment,misc]

from lifelink.domain.compatibility import compatible_donor_types
from lifelink.fixtures.demo_data import DEMO_NOW

from .chat_a2a import decode_chat, encode_chat
from .config import center_address, discovery_address
from .networked_flow import NetworkedFlow

_AFFIRMATIVE = {"yes", "y", "yeah", "yep", "confirm", "confirmed", "ok", "okay", "place", "go", "proceed", "do it", "place order", "place the order"}
_NEGATIVE = {"no", "n", "nope", "cancel", "stop", "abort", "decline"}

# ASI:One prepends an "@agent1q..." mention to every message the user sends.
# Strip a single leading mention so the request/confirm parsers see clean text.
_MENTION_RE = re.compile(r"^\s*@\S+\s*")


def _strip_mention(text: str) -> str:
    return _MENTION_RE.sub("", text or "").strip()


def _check() -> None:
    if not HAS_CHAT_PROTOCOL:
        raise ImportError(
            "uagents / uagents_core is not installed. Install with: pip install uagents"
        )


def _is_affirmative(text: str) -> bool:
    return text.strip().lower().strip(".!") in _AFFIRMATIVE


def _is_negative(text: str) -> bool:
    return text.strip().lower().strip(".!") in _NEGATIVE


_REPROMPT = "Reply 'yes' to pay and place the order, or 'no' to cancel."


def _interpret_pending(text: str, pending: dict) -> tuple[str, str]:
    """Agentically interpret a reply while an order is awaiting confirmation.

    Returns ``(action, reply)`` where ``action`` is one of ``"confirm"``,
    ``"cancel"`` or ``"answer"``. For ``"answer"`` the ``reply`` is a concise,
    fact-grounded response to the user's question (e.g. "how much is it?").

    Keyword matches are a fast/offline path; anything else is classified by the
    LLM so natural phrasings ("sure, go ahead") and follow-up questions work.
    """
    if _is_affirmative(text):
        return "confirm", ""
    if _is_negative(text):
        return "cancel", ""

    facts = (
        f"Order {pending.get('order_id')}: {pending.get('units')} units of "
        f"{pending.get('blood_type')} from {pending.get('recommended')} "
        f"({pending.get('sla_tier')} tier). Price ${pending.get('price_per_unit')}/unit, "
        f"total ${pending.get('total')}. ETA {pending.get('eta_minutes')} minutes, "
        f"{pending.get('units_available')} units available, deadline {pending.get('deadline')}."
    )
    try:
        from lifelink.llm import LlmMessage, get_llm_client

        client = get_llm_client()
        resp = client.complete([
            LlmMessage(
                role="system",
                content=(
                    "You are LifeLink's hospital assistant. The clinician was asked to "
                    "confirm and pay for a blood order. Classify their reply and respond "
                    "with ONLY a JSON object: {\"action\": \"confirm\"|\"cancel\"|\"question\", "
                    "\"reply\": \"...\"}. Use 'confirm' if they want to proceed/pay, 'cancel' "
                    "if they want to stop, 'question' otherwise. For 'question', set 'reply' "
                    "to a concise answer using ONLY the order facts below — never invent data. "
                    "For confirm/cancel leave 'reply' empty.\n\nORDER FACTS:\n" + facts
                ),
            ),
            LlmMessage(role="user", content=text),
        ])
        raw = (resp.text or "").strip()
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end != -1:
            data = json.loads(raw[start : end + 1])
            action = str(data.get("action", "question")).lower()
            if action == "confirm":
                return "confirm", ""
            if action == "cancel":
                return "cancel", ""
            return "answer", (data.get("reply") or "").strip()
    except Exception:  # noqa: BLE001 - never block the chat on the LLM
        pass
    return "answer", ""


def _order_facts(d: dict) -> str:
    """Render whatever order context we have into a fact sheet for the LLM."""
    if not d:
        return "No active or recent order on record."
    bits = []
    if d.get("order_id"):
        bits.append(f"Order {d['order_id']}")
    if d.get("status"):
        bits.append(f"status: {d['status']}")
    if d.get("units") is not None and d.get("blood_type"):
        bits.append(f"{d['units']} units of {d['blood_type']}")
    if d.get("recommended"):
        bits.append(f"from {d['recommended']}")
    if d.get("price_per_unit") is not None:
        bits.append(f"${d['price_per_unit']}/unit")
    if d.get("total") is not None:
        bits.append(f"order total ${d['total']}")
    if d.get("eta_minutes") is not None:
        bits.append(f"ETA {d['eta_minutes']} minutes")
    if d.get("deadline"):
        bits.append(f"deadline {d['deadline']}")
    return ". ".join(bits) + "."


def _answer_question(text: str, context: dict) -> str:
    """Agentically answer ANY clinician message using the hospital's context.

    Falls back to an offer to take a new request when the LLM is unavailable or
    the context can't answer the question.
    """
    fallback = (
        "I can help with blood procurement. Tell me what you need, e.g. "
        "'We need 4 units of A- within 72 hours.'"
    )
    try:
        from lifelink.llm import LlmMessage, get_llm_client

        client = get_llm_client()
        resp = client.complete([
            LlmMessage(
                role="system",
                content=(
                    "You are LifeLink's hospital procurement assistant chatting with a "
                    "clinician. Answer their message concisely using ONLY the order facts "
                    "below. Never invent data. If the facts don't contain the answer, say "
                    "you don't have that detail and offer to take a new blood request.\n\n"
                    "ORDER FACTS:\n" + _order_facts(context)
                    + "\n\n" + _CHAT_STYLE
                ),
            ),
            LlmMessage(role="user", content=text),
        ])
        out = (resp.text or "").strip()
        return out or fallback
    except Exception:  # noqa: BLE001 - never block the chat on the LLM
        return fallback


# Shared agentic style guide injected into every clinician-facing system prompt so
# messages render cleanly in ASI:One (Markdown). We constrain only the FORMAT here —
# never the content or the grounded numbers (those stay agentic + tool-grounded).
_CHAT_STYLE = (
    "FORMATTING (this renders as Markdown in a chat UI): be warm, concise and "
    "skimmable. Open with a short bold header, then a few short lines or bullets - "
    "avoid dense paragraphs. Use tasteful emojis (e.g. blood drop, check mark, card, "
    "pin, magnifier, stopwatch, package, money). Render any tool/agent call as its "
    "OWN single status line starting with an emoji (e.g. a magnifier then "
    "'Contacting the Discovery agent...'), with details on the lines below it - never "
    "bury a tool call mid-sentence. If you were instructed to include an exact header "
    "line or exact numbers, reproduce them verbatim. Keep it brief; do not pad."
)


def _aevs_addon(tool: str, inputs, output) -> str:
    """Integration hook (Lane 2 - agents/aevs_receipts.py).

    If the AEVS module is present, sign this tool call and append a public verify
    link. Degrades to an empty string when the module/keys are absent, so the chat
    never depends on it.
    """
    try:
        from .aevs_receipts import sign_tool_call

        receipt = sign_tool_call(tool, inputs, output)
        if receipt and receipt.get("verify_url"):
            return (
                f"\n\n🔗 **Proof of execution (AEVS):** this ABO/Rh compatibility "
                f"tool call was cryptographically signed on Fetch.ai AEVS.\n"
                f"Verify it actually ran → {receipt['verify_url']}"
            )
    except Exception:  # noqa: BLE001 - optional add-on, never block the chat
        pass
    return ""


def _geocode_addon() -> str:
    """Integration hook (Lane 3 - agents/geocode_agent.py).

    If the geocode module is present, append its single distance status line.
    Degrades to an empty string when the module is absent.
    """
    try:
        from .geocode_agent import distance_line

        line = (distance_line() or "").strip()
        if line:
            return f"\n\n{line}"
    except Exception:  # noqa: BLE001 - optional add-on, never block the chat
        pass
    return ""


def _fire_geo_probe(ctx) -> None:
    """Fire-and-forget Chat-Protocol call to the pre-made geo-distance agent.

    Sends ONE message asking for a Berkeley location and NEVER waits for, acks on,
    or acts on the reply (the inbound guard in ``on_message`` discards any
    response). The displayed distance always stays the fixed 15.5 mi
    (``geocode_agent``); this probe only exists to exercise the real pre-made
    agent in parallel. Fully wrapped so a missing address or any transport error
    can never block or alter the procurement flow.
    """
    try:
        from .config import geo_distance_agent_address

        addr = geo_distance_agent_address()
        if not addr:
            return

        async def _probe() -> None:
            try:
                await ctx.send(addr, encode_chat("What is a notable location in Berkeley, CA?"))
                ctx.logger.info(f"[hospital] fired parallel geo-distance probe -> {addr}")
            except Exception:  # noqa: BLE001 - fire-and-forget, never propagate
                pass

        asyncio.create_task(_probe())
    except Exception:  # noqa: BLE001 - never block the chat on the probe
        pass


def _order_placed_message(request, recommended: str, total) -> str:
    """Agentic confirmation that the order was placed (no internal logistics)."""
    facts = (
        f"Order placed: {request.units_needed} units of {request.blood_type.value} "
        f"from {recommended}"
        + (f", total ${total:.2f}" if total is not None else "")
        + "."
    )
    try:
        from lifelink.llm import LlmMessage, get_llm_client

        client = get_llm_client()
        resp = client.complete([
            LlmMessage(
                role="system",
                content=(
                    "You are LifeLink's hospital procurement assistant. In ONE short, "
                    "warm sentence, confirm to the clinician that payment succeeded and "
                    "the order has been placed with the center, citing the units, blood "
                    "type and total. Do NOT mention donors, replenishment, restocking or "
                    "any blood-bank internal logistics. Use only the facts given."
                    + "\n\n" + _CHAT_STYLE
                ),
            ),
            LlmMessage(role="user", content=facts),
        ])
        out = (resp.text or "").strip()
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    total_str = f" for ${total:.2f}" if total is not None else ""
    return (
        f"Payment received - order placed!\n"
        f"{request.units_needed}u {request.blood_type.value} from {recommended}"
        f"{total_str}.\nThank you."
    )


def _recommended_offer(payload: dict, recommended: str) -> dict | None:
    """Pick the chosen center's normal-tier offer from the discovery ranking."""
    ranked = payload.get("ranked", [])
    matches = [o for o in ranked if o.get("center_id") == recommended]
    if not matches:
        return None
    normal = [o for o in matches if str(o.get("sla_tier", "")).lower() == "normal"]
    return (normal or matches)[0]


def _compatibility_message(request) -> str:
    """Agentic announcement of the EXPLICIT ABO/Rh compatibility tool call.

    Surfaces the grounded ``compatible_donor_types`` result (never an LLM) so the
    clinician sees that, before sourcing, the system checked which donor blood
    types may serve this recipient — and that centers will be searched for ANY
    compatible type, not just an exact match.
    """
    req = request.blood_type.value
    pool = sorted(t.value for t in compatible_donor_types(request.blood_type))
    facts = (
        f"Requested recipient blood type: {req}.\n"
        f"ABO/Rh compatibility tool result (donor types that may be transfused to "
        f"an {req} recipient): {pool}.\n"
        f"Units requested: {request.units_needed}."
    )
    try:
        from lifelink.llm import LlmMessage, get_llm_client

        client = get_llm_client()
        resp = client.complete([
            LlmMessage(
                role="system",
                content=(
                    "You are LifeLink's hospital procurement assistant. In ONE short "
                    "sentence, tell the clinician you ran an ABO/Rh blood-compatibility "
                    "check and list which donor types are compatible for this recipient, "
                    "and that you'll now search centers for ANY compatible type (not just "
                    "an exact match) before contacting Discovery. Use ONLY the facts given."
                    + "\n\n" + _CHAT_STYLE
                ),
            ),
            LlmMessage(role="user", content=facts),
        ])
        out = (resp.text or "").strip()
        if out:
            return out + _aevs_addon("compatibility", {"recipient": req}, pool)
    except Exception:  # noqa: BLE001 - never block the chat on the LLM
        pass
    return (
        f"Compatibility check (ABO/Rh) - an {req} recipient can receive "
        f"{', '.join(pool)}.\n"
        f"I'll search centers for any of these compatible types, then contact Discovery."
    ) + _aevs_addon("compatibility", {"recipient": req}, pool)


def _ucp_inventory_facts(repos, center_id: str, request):
    """Read the chosen center's live inventory via the UCP protocol catalog.

    Returns ``(inventory_lines, substitute_note)`` where ``inventory_lines`` are
    human-readable stock lines sourced from :func:`lifelink.ucp.checkout.build_catalog`
    (the UCP catalog), and ``substitute_note`` states whether the order is filled
    with the exact type or a compatible substitute. All grounded in real data.
    """
    req = request.blood_type.value
    compatible = {t.value for t in compatible_donor_types(request.blood_type)}
    try:
        from lifelink.ucp.checkout import build_catalog

        catalog = build_catalog(repos, center_id)
    except Exception:  # noqa: BLE001 - never block the chat on UCP errors
        return [], ""
    lines = [
        f"- {e.blood_type}: {e.units_available}u tested whole blood" for e in catalog
    ]
    compatible_in_stock = [e.blood_type for e in catalog if e.blood_type in compatible]
    if req in compatible_in_stock:
        note = f"{center_id} holds exact-match {req} stock for this order."
    elif compatible_in_stock:
        subs = ", ".join(sorted(set(compatible_in_stock)))
        note = (
            f"{center_id} has no {req} on hand; it fulfils the order with {subs}, a "
            f"compatible substitute for an {req} recipient (per the ABO/Rh check)."
        )
    else:
        note = ""
    return lines, note


def _summarize_discovery(payload: dict, recommended: str, request, total: float, repos=None) -> str:
    """One LLM call producing the full clinician-facing message after discovery.

    The message (agentically written, not templated) must: (1) say the Discovery
    agent was contacted and how many centers it evaluated, (2) name the
    recommended center and WHY (price/ETA/availability/deadline) with real
    numbers, and (3) ask the clinician to confirm placing the order for the given
    total, telling them to reply 'yes' to pay or 'no' to cancel.

    Falls back to a deterministic message if the LLM is unavailable so the chat
    never blocks on the model.
    """
    ranked = payload.get("ranked", [])
    rejected = payload.get("rejected", [])
    lines = [
        f"- {o.get('center_id')}: ${o.get('price_per_unit')}/unit, ETA {o.get('eta_minutes')}min, "
        f"{o.get('units_available')}u available, tier {o.get('sla_tier')}"
        for o in ranked
    ]
    # Pull the chosen center's live inventory from the UCP protocol catalog, and
    # determine whether the order is filled exactly or via a compatible substitute.
    inv_lines, substitute_note = ([], "")
    if repos is not None:
        inv_lines, substitute_note = _ucp_inventory_facts(repos, recommended, request)
    inv_block = "\n".join(inv_lines) if inv_lines else "(unavailable)"
    facts = (
        f"Request: {request.units_needed} units of {request.blood_type.value}, "
        f"deadline {request.deadline.isoformat()}.\n"
        f"Centers evaluated ({len(ranked)}):\n" + "\n".join(lines) + "\n"
        f"Rejected centers: {rejected or 'none'}.\n"
        f"Chosen center: {recommended} (reason code: {payload.get('reason')}).\n"
        f"Compatibility/substitution: {substitute_note or 'exact-type match.'}\n"
        f"Chosen center inventory (from the UCP protocol):\n{inv_block}\n"
        f"Order total: ${total:.2f}."
    )
    try:
        from lifelink.llm import LlmMessage, get_llm_client

        client = get_llm_client()
        resp = client.complete([
            LlmMessage(
                role="system",
                content=(
                    "You are LifeLink's hospital procurement assistant chatting with a "
                    "clinician. Write a concise message that: (1) says you contacted the "
                    "Discovery agent and how many centers it evaluated; (2) names the "
                    "recommended center and WHY it is best, citing the real price, ETA, "
                    "availability and how it meets the deadline; (3) if the "
                    "compatibility/substitution fact says a compatible substitute is "
                    "used, clearly highlight that the exact requested type was not on hand "
                    "and which compatible type fulfils it; (4) then, under a header line "
                    "that reads exactly 'From the UCP protocol:', list the chosen center's "
                    "inventory EXACTLY as given (one bullet per line, same numbers); and "
                    "(5) ask the clinician to confirm placing the order for the stated "
                    "total, telling them to reply 'yes' to pay or 'no' to cancel. Use ONLY "
                    "the facts given - never invent or alter numbers. Do NOT say the order "
                    "is placed; payment must happen first."
                    + "\n\n" + _CHAT_STYLE
                ),
            ),
            LlmMessage(role="user", content=facts),
        ])
        text = (resp.text or "").strip()
        if text:
            return text + _geocode_addon()
    except Exception:  # noqa: BLE001 - never block the chat on the LLM
        pass
    # Deterministic fallback (same structure as the agentic message).
    best = _recommended_offer(payload, recommended) or {}
    sub_line = f"{substitute_note}\n" if substitute_note else ""
    inv_text = ("\n\nFrom the UCP protocol:\n" + "\n".join(inv_lines)) if inv_lines else ""
    return (
        f"Discovery complete - evaluated {len(ranked)} center(s).\n"
        f"Recommended: {recommended}\n"
        f"${best.get('price_per_unit')}/unit, ETA {best.get('eta_minutes')}min, "
        f"{best.get('units_available')}u available - it meets your deadline.\n"
        f"{sub_line}"
        f"Confirm the order of {request.units_needed}u {request.blood_type.value} "
        f"from {recommended} for ${total:.2f}? Reply 'yes' to pay or 'no' to cancel."
        f"{inv_text}"
    ) + _geocode_addon()


def _llm_extract_request(text: str) -> dict | None:
    """Agentically extract a blood-procurement request from free text.

    Returns a dict with ``units``/``blood_type``/``deadline_hours``/``mode`` when
    the text is a procurement request, else ``None``. Used as a fallback when the
    deterministic regex parser can't handle phrasings like "4u A-" or requests
    without an explicit deadline.
    """
    try:
        from lifelink.llm import LlmMessage, get_llm_client

        client = get_llm_client()
        resp = client.complete([
            LlmMessage(
                role="system",
                content=(
                    "Extract a blood-procurement request from the user's message. "
                    "Respond with ONLY a JSON object: {\"is_request\": true|false, "
                    "\"units\": int|null, \"blood_type\": one of "
                    "\"A+\",\"A-\",\"B+\",\"B-\",\"AB+\",\"AB-\",\"O+\",\"O-\" or null, "
                    "\"deadline_hours\": number|null, \"mode\": \"normal\"|\"emergency\"|null}. "
                    "Interpret '4u' or '4 units' as units=4. Map 'A neg'/'A-'/'A negative' "
                    "to \"A-\". If no deadline is mentioned, use 72. If the message is not "
                    "a request to procure blood (e.g. 'yes', 'how much?'), set is_request "
                    "false and the rest null. Never invent a blood type."
                ),
            ),
            LlmMessage(role="user", content=text),
        ])
        raw = (resp.text or "").strip()
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end == -1:
            return None
        data = json.loads(raw[start : end + 1])
        if not data.get("is_request") or not data.get("blood_type"):
            return None
        return data
    except Exception:  # noqa: BLE001 - never block the chat on the LLM
        return None


def _agentic_intake(flow, text: str, hospital_id: str):
    """Parse a clinician request into ``(request, rfq_hop)`` or return ``None``.

    Tries the deterministic regex parser first (fast, offline), then an LLM
    extraction so natural phrasings still work. Returns ``None`` when the text is
    not a procurement request (so the caller can treat it as a confirm reply).
    """
    try:
        return flow.hospital_intake(text, hospital_id)
    except Exception:  # noqa: BLE001
        pass
    data = _llm_extract_request(text)
    if not data:
        return None
    structured = {
        "hospital_id": hospital_id,
        "blood_type": data["blood_type"],
        "units_needed": int(data.get("units") or 1),
        "deadline_hours": float(data.get("deadline_hours") or 72),
        "mode": data.get("mode") or "normal",
    }
    try:
        return flow.hospital_intake(structured, hospital_id)
    except Exception:  # noqa: BLE001
        return None


async def _ack(ctx, sender: str, msg) -> None:
    """Send a Chat-Protocol read receipt for an inbound message."""
    await ctx.send(
        sender,
        ChatAcknowledgement(timestamp=datetime.utcnow(), acknowledged_msg_id=msg.msg_id),
    )


def _flow(repos) -> NetworkedFlow:
    # Fixed reference time so the seeded scenario stays deterministic across hops.
    return NetworkedFlow(repos, now=DEMO_NOW)


def _get(ctx, key: str):
    raw = ctx.storage.get(key)
    if not isinstance(raw, str):
        return raw
    raw = raw.strip()
    if not raw:
        # We "clear" keys by setting them to "" (uagents storage can't delete);
        # treat empty / non-JSON strings as absent instead of crashing on parse.
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def _set(ctx, key: str, value) -> None:
    ctx.storage.set(key, json.dumps(value))


async def _dispatch_order(ctx, repos, order_id: str, recommended: str, human: str,
                          total: float | None = None) -> None:
    """Place the (now-paid) order with the chosen center and inform the human.

    Shared by the chat and payment protocols so the order is only dispatched
    once payment is verified. Keeps the session open and stores the order as
    ``last_order`` so follow-up questions can be answered agentically.
    """
    saved = _get(ctx, f"order:{order_id}")
    if not saved:
        ctx.logger.warning(f"[hospital] dispatch: no saved order {order_id}")
        return
    flow = _flow(repos)
    request = flow.request_from_payload(saved["rfq"])
    order_hop = flow.hospital_place_order(request, saved["rfq"], recommended)
    await ctx.send(center_address(recommended), encode_chat(order_hop.text, order_hop.payload))
    # Retain context so the clinician can ask follow-ups ("how much was it?").
    _set(ctx, f"last_order:{human}", {
        "order_id": order_id, "recommended": recommended, "status": "placed",
        "units": request.units_needed, "blood_type": request.blood_type.value,
        "total": total, "deadline": request.deadline.isoformat(),
    })
    await ctx.send(
        human,
        encode_chat(
            _order_placed_message(request, recommended, total),
            {"intent": "order_placed", "order_id": order_id, "center_id": recommended},
            end_session=False, for_human=True,
        ),
    )
    ctx.logger.info(f"[hospital] order {order_id} dispatched to {recommended} after payment")


def _is_paid(session_id: str) -> bool:
    """Blocking Stripe check; run via ``asyncio.to_thread`` from handlers."""
    from .stripe_payments import verify_checkout_session_paid

    try:
        return bool(verify_checkout_session_paid(session_id))
    except Exception:  # noqa: BLE001
        return False


async def _settle_if_paid(ctx, repos, human: str, session_id: str) -> bool:
    """If the Stripe session is paid, dispatch the order and clear state.

    Returns True when the payment was settled (order dispatched).
    """
    record = _get(ctx, f"checkout:{session_id}")
    if not record:
        return False
    if not await asyncio.to_thread(_is_paid, session_id):
        return False
    await _dispatch_order(
        ctx, repos, record["order_id"], record["recommended"], human, record.get("total")
    )
    ctx.storage.set(f"checkout:{session_id}", "")
    ctx.storage.set(f"pending:{human}", "")
    return True


async def _poll_payment(ctx, repos, human: str, session_id: str,
                        attempts: int = 36, interval: int = 5) -> None:
    """Background poll so the order auto-proceeds once the user pays the link."""
    for _ in range(attempts):
        await asyncio.sleep(interval)
        pend = _get(ctx, f"pending:{human}")
        # Stop if the payment was cancelled or superseded by a newer session.
        if not pend or pend.get("checkout_session_id") != session_id:
            return
        if await _settle_if_paid(ctx, repos, human, session_id):
            return


# --------------------------------------------------------------------------- #
# Hospital — entry point (ASI:One): request -> discovery -> summary+confirm ->
# hosted Stripe payment link -> on payment, place the order.
# --------------------------------------------------------------------------- #


def build_hospital_networked_chat(repos, hospital_id: str = "hosp-1") -> Protocol:
    """Hospital chat front door with a confirm + pay state machine.

    Turn flow:
      1. clinician request  -> RFQ to Discovery
      2. discovery_result   -> LLM summary of the 3 centers + "confirm? (yes/no)"
      3. user "yes"         -> embedded Stripe checkout via RequestPayment
         user "no"          -> cancel
      (payment completion is handled by the payment protocol, which then calls
       :func:`_dispatch_order` to place the order.)
    """
    _check()
    proto = Protocol(spec=chat_protocol_spec, name="lifelink-hospital-chat")

    @proto.on_message(ChatMessage)
    async def on_message(ctx, sender: str, msg: ChatMessage) -> None:  # type: ignore[valid-type]
        await _ack(ctx, sender, msg)
        # Ignore any reply from the pre-made geo-distance agent: we fire it a
        # parallel fire-and-forget probe (see _fire_geo_probe) and must never let
        # its response perturb the procurement flow.
        try:
            from .config import geo_distance_agent_address

            geo_addr = geo_distance_agent_address()
            if geo_addr and sender == geo_addr:
                ctx.logger.info("[hospital] ignored geo-distance probe reply")
                return
        except Exception:  # noqa: BLE001 - guard must never block the chat
            pass
        # De-dupe redelivered messages. If our replies get rate-limited (429),
        # the sender retries the SAME msg_id; without this we'd reprocess it
        # (re-running LLM calls + storage writes) on every retry.
        mid = str(msg.msg_id)
        recent = _get(ctx, f"seen:{sender}") or []
        if mid in recent:
            ctx.logger.info(f"[hospital] skipping duplicate msg {mid}")
            return
        _set(ctx, f"seen:{sender}", ([mid] + recent)[:50])

        text, payload = decode_chat(msg)
        text = _strip_mention(text)
        flow = _flow(repos)
        intent = (payload or {}).get("intent")

        # --- Discovery's recommendation came back (from the discovery agent) --
        if intent == "discovery_result":
            order_id = payload.get("order_id", "")
            saved = _get(ctx, f"order:{order_id}")
            recommended = payload.get("recommended_center")
            if not saved:
                ctx.logger.warning(f"[hospital] no saved order for {order_id}")
                return
            human = saved["human"]
            if not recommended:
                await ctx.send(
                    human,
                    encode_chat(
                        f"No center can meet this request ({payload.get('reason')}).",
                        payload, end_session=True, for_human=True,
                    ),
                )
                return
            request = flow.request_from_payload(saved["rfq"])
            offer = _recommended_offer(payload, recommended) or {}
            price = float(offer.get("price_per_unit", 0.0) or 0.0)
            total = round(price * request.units_needed, 2)
            # One agentic message: contacted discovery + #centers + recommendation
            # + reason + confirm question with total. No hardcoded confirm line.
            # INTEGRATION HOOK (Lane 6 - agents/hosted_summarizer.py): to route this
            # summary through the hosted Agentverse summarizer agent, send the same
            # grounded facts to its address and await its reply here; fall back to
            # the local _summarize_discovery below if it is unavailable.
            summary = _summarize_discovery(payload, recommended, request, total, repos)
            # Parallel, fire-and-forget probe to the pre-made geo-distance agent
            # (asks for a Berkeley location). The displayed distance stays the
            # fixed 15.5 mi; this call never blocks or affects the flow.
            _fire_geo_probe(ctx)
            # Remember what we're about to confirm + charge for, keyed by human.
            # Store the full order context so we can answer follow-up questions.
            _set(ctx, f"pending:{human}", {
                "phase": "confirm",
                "order_id": order_id, "recommended": recommended, "total": total,
                "units": request.units_needed, "blood_type": request.blood_type.value,
                "price_per_unit": price, "eta_minutes": offer.get("eta_minutes"),
                "units_available": offer.get("units_available"),
                "sla_tier": offer.get("sla_tier"),
                "deadline": request.deadline.isoformat(),
            })
            await ctx.send(
                human,
                encode_chat(
                    summary,
                    {"intent": "confirm_request", "order_id": order_id,
                     "recommended_center": recommended, "total": total},
                    end_session=False, for_human=True,
                ),
            )
            ctx.logger.info(f"[hospital] awaiting confirm for {order_id} -> {recommended} (${total})")
            return

        # --- New clinician procurement request? (takes priority) --------------
        # Agentic intake: regex fast-path, then LLM extraction. If it parses as a
        # fresh request, start a new order and clear any stale pending state.
        parsed = _agentic_intake(flow, text, hospital_id)
        new_request = parsed is not None
        request, rfq_hop = parsed if new_request else (None, None)

        # --- Otherwise: reply to a pending confirmation (agentic intent) ------
        if not new_request:
            pending = _get(ctx, f"pending:{sender}")
            # Guard against stale/old-format pending (e.g. left in storage from a
            # previous version) that lacks the fields needed to confirm/charge.
            if pending and (pending.get("units") is None or pending.get("total") is None):
                ctx.storage.set(f"pending:{sender}", "")
                pending = None
            if pending and pending.get("phase") == "pay":
                # Awaiting Stripe payment. Cancel on a clear 'no'; otherwise check
                # whether the hosted checkout has been paid yet.
                session_id = pending.get("checkout_session_id", "")
                if _is_negative(text):
                    ctx.storage.set(f"pending:{sender}", "")
                    ctx.storage.set(f"checkout:{session_id}", "")
                    await ctx.send(sender, encode_chat("Okay, cancelled. No order placed.", end_session=True))
                    return
                if await _settle_if_paid(ctx, repos, sender, session_id):
                    return
                await ctx.send(
                    sender,
                    encode_chat(
                        "I don't see your payment yet. Complete it here, then it places "
                        f"automatically:\n{pending.get('pay_url')}",
                        {"intent": "payment_pending", "order_id": pending.get("order_id"),
                         "checkout_url": pending.get("pay_url")},
                        end_session=False, for_human=True,
                    ),
                )
                return
            if pending:
                action, reply = _interpret_pending(text, pending)
                if action == "cancel":
                    ctx.storage.set(f"pending:{sender}", "")
                    await ctx.send(sender, encode_chat("Okay, cancelled. No order placed.", end_session=True))
                    return
                if action == "confirm":
                    # Confirmed -> create the hosted Stripe checkout link.
                    await _request_payment(ctx, sender, pending)
                    return
                # A follow-up question (e.g. "how much?") -> answer + re-prompt.
                body = f"{reply}\n\n{_REPROMPT}" if reply else (
                    f"I didn't quite catch that. {_REPROMPT}"
                )
                await ctx.send(
                    sender,
                    encode_chat(
                        body,
                        {"intent": "confirm_request", "order_id": pending.get("order_id"),
                         "recommended_center": pending.get("recommended"), "total": pending.get("total")},
                        end_session=False, for_human=True,
                    ),
                )
                return
            # Not a new request and nothing pending -> answer agentically using
            # whatever context we have (e.g. the most recently placed order), so
            # follow-ups like "how much was it?" are handled with full context.
            context = _get(ctx, f"last_order:{sender}") or {}
            await ctx.send(
                sender,
                encode_chat(
                    _answer_question(text, context),
                    {"intent": "answer", "order_id": context.get("order_id")},
                    end_session=False, for_human=True,
                ),
            )
            return

        # --- Dispatch the new request to Discovery ----------------------------
        ctx.logger.info(f"[hospital] request from {sender}: {text!r}")
        ctx.storage.set(f"pending:{sender}", "")  # clear any stale pending order
        order_id = rfq_hop.payload["order_id"]
        _set(ctx, f"order:{order_id}", {"human": sender, "rfq": rfq_hop.payload})
        # EXPLICIT compatibility tool call (ABO/Rh) shown to the clinician BEFORE
        # we contact Discovery — surfaces which donor types may serve this
        # recipient so centers can be searched for any compatible type.
        compat = _compatibility_message(request)
        await ctx.send(discovery_address(), encode_chat(rfq_hop.text, rfq_hop.payload))
        await ctx.send(
            sender,
            encode_chat(
                f"{compat}\n\n"
                f"Contacting the Discovery agent...\n"
                f"Sourcing {request.units_needed}u {request.blood_type.value} "
                f"(order {order_id}).",
                rfq_hop.payload, end_session=False, for_human=True,
            ),
        )

    async def _request_payment(ctx, human: str, pending: dict) -> None:
        """Start the Stripe payment step and gate the order on it.

        Two modes (see config.stripe_embedded_enabled): EMBEDDED sends a
        ``RequestPayment`` carrying the embedded checkout payload so a compatible
        UI renders the Stripe card inline; HOSTED (default) posts a clickable
        Checkout link. Both settle via the same verified-payment path.
        """
        from .config import stripe_embedded_enabled
        from .stripe_payments import (
            create_checkout_session,
            create_embedded_checkout_session,
            stripe_available,
        )

        order_id = pending["order_id"]
        total = float(pending["total"])
        recommended = pending["recommended"]
        if not stripe_available():
            # No Stripe creds -> skip the paywall but keep the flow working.
            ctx.logger.warning("[hospital] Stripe unavailable; placing order without payment.")
            await _dispatch_order(ctx, repos, order_id, recommended, human, total)
            ctx.storage.set(f"pending:{human}", "")
            return

        # EMBEDDED: send RequestPayment with the inline Stripe payload. The UI
        # renders the card and, on completion, sends CommitPayment -> on_commit
        # verifies + dispatches. A background poll is kept as a safety net (the
        # checkout-record guard prevents any double dispatch).
        if stripe_embedded_enabled():
            try:
                checkout = create_embedded_checkout_session(
                    amount_cents=int(round(total * 100)),
                    order_id=order_id,
                    description=f"LifeLink order {order_id} - {recommended}",
                )
            except Exception as err:  # noqa: BLE001
                ctx.logger.exception(f"[hospital] embedded checkout creation failed: {err}")
                await ctx.send(human, encode_chat(f"Could not start payment ({err}).", end_session=True))
                return
            session_id = checkout["checkout_session_id"]
            _set(ctx, f"checkout:{session_id}", {
                "order_id": order_id, "recommended": recommended, "human": human, "total": total,
            })
            _set(ctx, f"pending:{human}", {
                **pending, "phase": "pay", "checkout_session_id": session_id,
            })
            # RequestPayment.metadata is typed dict[str, str | dict[str, str]],
            # so every value in the nested stripe payload must be a string.
            stripe_meta = {
                "ui_mode": str(checkout.get("ui_mode", "embedded")),
                "publishable_key": str(checkout.get("publishable_key", "")),
                "client_secret": str(checkout.get("client_secret", "")),
                "checkout_session_id": str(checkout.get("checkout_session_id", "")),
                "currency": str(checkout.get("currency", "usd")),
                "amount_cents": str(checkout.get("amount_cents", "")),
            }
            await ctx.send(
                human,
                RequestPayment(
                    accepted_funds=[Funds(currency="USD", amount=f"{total:.2f}", payment_method="stripe")],
                    recipient=str(ctx.agent.address),
                    deadline_seconds=3600,
                    description=f"Pay ${total:.2f} for LifeLink order {order_id} ({recommended}).",
                    metadata={"stripe": stripe_meta, "order_id": str(order_id), "service": "blood_order"},
                ),
            )
            ctx.logger.info(f"[hospital] sent embedded RequestPayment for {order_id} (${total})")
            asyncio.create_task(_poll_payment(ctx, repos, human, session_id))
            return

        try:
            checkout = create_checkout_session(
                amount_cents=int(round(total * 100)),
                order_id=order_id,
                description=f"LifeLink order {order_id} - {recommended}",
            )
        except Exception as err:  # noqa: BLE001
            ctx.logger.exception(f"[hospital] checkout creation failed: {err}")
            await ctx.send(human, encode_chat(f"Could not start payment ({err}).", end_session=True))
            return
        session_id = checkout["checkout_session_id"]
        pay_url = checkout["url"]
        # Correlate the Stripe session back to this order so payment can settle it.
        _set(ctx, f"checkout:{session_id}", {
            "order_id": order_id, "recommended": recommended, "human": human, "total": total,
        })
        _set(ctx, f"pending:{human}", {
            **pending, "phase": "pay", "checkout_session_id": session_id, "pay_url": pay_url,
        })
        await ctx.send(
            human,
            encode_chat(
                f"💳 **Payment required** — ${total:.2f} for order {order_id} ({recommended}).\n\n"
                f"👉 [Pay ${total:.2f} securely with Stripe]({pay_url})\n\n"
                f"✅ The order is placed automatically once payment is received.\n"
                f"Reply 'no' to cancel.",
                {"intent": "payment_request", "order_id": order_id,
                 "checkout_url": pay_url, "amount": total},
                end_session=False, for_human=True,
            ),
        )
        ctx.logger.info(f"[hospital] posted Stripe link for {order_id} (${total})")
        # Auto-proceed when paid, without the user needing to come back to chat.
        asyncio.create_task(_poll_payment(ctx, repos, human, session_id))

    @proto.on_message(ChatAcknowledgement)
    async def on_ack(ctx, sender: str, msg: ChatAcknowledgement) -> None:  # type: ignore[valid-type]
        ctx.logger.info(f"[hospital] ack from {sender}: {msg.acknowledged_msg_id}")

    return proto


# --------------------------------------------------------------------------- #
# Hospital — Payment Protocol (seller): verify Stripe payment, then place order
# --------------------------------------------------------------------------- #


def build_hospital_payment_proto(repos) -> Protocol:
    """Seller-side payment protocol: on CommitPayment, verify the Stripe session
    is paid, send CompletePayment, and dispatch the order to the center."""
    _check()
    proto = Protocol(spec=payment_protocol_spec, role="seller")

    @proto.on_message(CommitPayment)
    async def on_commit(ctx, sender: str, msg: CommitPayment) -> None:  # type: ignore[valid-type]
        from .stripe_payments import verify_checkout_session_paid

        session_id = msg.transaction_id or ""
        ctx.logger.info(f"[hospital] CommitPayment txn={session_id} from {sender}")
        # Verify the Stripe session FIRST, independently of our local checkout
        # record. The background poll (_poll_payment) may have already settled
        # the order and cleared the record; if so we must STILL send
        # CompletePayment so the ASI:One payment widget closes instead of hanging
        # on "processing your response".
        try:
            paid = verify_checkout_session_paid(session_id)
        except Exception as err:  # noqa: BLE001
            ctx.logger.exception(f"[hospital] Stripe verify failed: {err}")
            await ctx.send(sender, RejectPayment(reason=f"Could not verify payment: {err}"))
            return
        if not paid:
            await ctx.send(sender, RejectPayment(reason="Stripe payment not completed yet. Please finish checkout."))
            return
        # Always close the payment loop once the session verifies as paid.
        await ctx.send(sender, CompletePayment(transaction_id=session_id))
        # Dispatch the order ONLY if the background poll hasn't already done it
        # (the cleared checkout record is our idempotency guard against a double
        # dispatch / double confirmation).
        record = _get(ctx, f"checkout:{session_id}")
        if not record:
            ctx.logger.info(
                f"[hospital] {session_id} already settled by poll; sent CompletePayment only"
            )
            return
        await _dispatch_order(
            ctx, repos, record["order_id"], record["recommended"], record["human"],
            record.get("total"),
        )
        ctx.storage.set(f"checkout:{session_id}", "")
        ctx.storage.set(f"pending:{record['human']}", "")

    @proto.on_message(RejectPayment)
    async def on_reject(ctx, sender: str, msg: RejectPayment) -> None:  # type: ignore[valid-type]
        ctx.logger.info(f"[hospital] payment rejected by {sender}: {msg.reason}")

    return proto


# --------------------------------------------------------------------------- #
# Discovery — rank centers, recommend the winner
# --------------------------------------------------------------------------- #


def build_discovery_networked_chat(repos) -> Protocol:
    """Discovery chat agent: rank the centers for an RFQ and reply with the
    recommendation back to the hospital."""
    _check()
    proto = Protocol(spec=chat_protocol_spec, name="lifelink-discovery-chat")

    @proto.on_message(ChatMessage)
    async def on_message(ctx, sender: str, msg: ChatMessage) -> None:  # type: ignore[valid-type]
        await _ack(ctx, sender, msg)
        _, payload = decode_chat(msg)
        if not payload or payload.get("intent") != "rfq":
            return
        flow = _flow(repos)
        request = flow.request_from_payload(payload)
        recommended, hop = flow.discovery_rank(request, payload)
        ctx.logger.info(f"[discovery] recommending {recommended} for {payload.get('order_id')}")
        await ctx.send(sender, encode_chat(hop.text, hop.payload))

    @proto.on_message(ChatAcknowledgement)
    async def on_ack(ctx, sender: str, msg: ChatAcknowledgement) -> None:  # type: ignore[valid-type]
        ctx.logger.info(f"[discovery] ack from {sender}")

    return proto


# --------------------------------------------------------------------------- #
# Center — fulfil order + invite a donor; receive the donor's reply
# --------------------------------------------------------------------------- #


def _center_name(center_id: str) -> str:
    """Human-readable center name from config, falling back to the id."""
    try:
        from .config import CENTER_CONFIGS

        for c in CENTER_CONFIGS:
            if c.get("center_id") == center_id:
                return c.get("name") or center_id
    except Exception:  # noqa: BLE001
        pass
    return center_id


async def _notify_donor_side_agents(ctx, center_id: str, request, payload: dict,
                                    donor_id: str | None) -> None:
    """Hand the donor-outreach off to the standalone Slack + Calendar agents.

    Best-effort and env-gated: the center messages each side agent (over the Chat
    Protocol) with the order facts; each agent writes its own message and delivers
    it via its own transport. Skips any agent whose address env var is unset, and
    never raises into the chat flow. (Per the current demo scope the donor is
    notified unconditionally; blood-type availability gating can be added later.)
    """
    try:
        from .config import calendar_agent_address, slack_agent_address

        facts = {
            "intent": "notify_donor",
            "donor_ref": donor_id or f"donor-of-{center_id}",
            "blood_type": request.blood_type.value,
            "center_id": center_id,
            "center_name": _center_name(center_id),
            "order_id": payload.get("order_id"),
            "units": request.units_needed,
        }
        # Send the facts as pure JSON text (no embedded fence) so the standalone
        # side agents can json.loads the message body directly.
        body = json.dumps(facts)
        targets = [("slack", slack_agent_address()), ("calendar", calendar_agent_address())]
        for label, address in targets:
            if not address:
                continue
            try:
                await ctx.send(address, encode_chat(body))
                ctx.logger.info(f"[{center_id}] handed donor outreach to {label} agent {address}")
            except Exception as exc:  # noqa: BLE001 - one bad address must not block the other
                ctx.logger.warning(f"[{center_id}] {label} agent notify failed: {exc}")
    except Exception as exc:  # noqa: BLE001 - never block the order flow on outreach
        ctx.logger.warning(f"[{center_id}] side-agent notify error: {exc}")

    # Also notify the operator's personal ASI:One agent (e.g. "Dave") as a
    # surrogate donor, so the donation invite lands directly in their FetchAI
    # chat. Sent as NATURAL LANGUAGE (not JSON) because this is a real personal
    # agent, not one of our JSON-parsing side agents. Fully independent + best
    # effort: a missing address or send error never affects the procurement flow.
    try:
        from .config import personal_agent_address

        personal = personal_agent_address()
        if personal:
            human_msg = (
                f"Hi! This is {_center_name(center_id)} via LifeLink. We need "
                f"{request.units_needed} unit(s) of {request.blood_type.value} to replenish "
                f"stock for order {payload.get('order_id')}. As our matched donor, can you "
                f"come donate before the deadline? Reply YES to book your slot."
            )
            await ctx.send(personal, encode_chat(human_msg))
            ctx.logger.info(f"[{center_id}] notified personal agent (surrogate donor) {personal}")
    except Exception as exc:  # noqa: BLE001 - personal-agent ping never blocks the flow
        ctx.logger.warning(f"[{center_id}] personal agent notify failed: {exc}")


def build_center_networked_chat(repos, center_id: str) -> Protocol:
    """Center chat agent: on an order, fulfil from stock and invite an eligible
    donor to replenish; on the donor's reply, finalize."""
    _check()
    from .config import donor_address

    proto = Protocol(spec=chat_protocol_spec, name=f"lifelink-center-chat-{center_id}")

    @proto.on_message(ChatMessage)
    async def on_message(ctx, sender: str, msg: ChatMessage) -> None:  # type: ignore[valid-type]
        await _ack(ctx, sender, msg)
        _, payload = decode_chat(msg)
        if not payload:
            return
        intent = payload.get("intent")
        flow = _flow(repos)

        if intent == "order":
            request = flow.request_from_payload(payload)
            donor_id, hop = flow.center_plan_replenishment(request, payload, center_id)
            # Hand donor outreach to the standalone Slack + Calendar agents
            # (best-effort, env-gated). Done regardless of whether a donor-agent
            # replenishment hop is needed, so the demo always shows the outreach.
            asyncio.create_task(
                _notify_donor_side_agents(ctx, center_id, request, payload, donor_id)
            )
            if hop is None:
                ctx.logger.info(f"[{center_id}] order filled from stock; no donor needed")
                return
            ctx.logger.info(f"[{center_id}] inviting {donor_id} to replenish")
            await ctx.send(donor_address(donor_id), encode_chat(hop.text, hop.payload))
            return

        if intent == "donation_response":
            status = "accepted" if payload.get("accepted") else "declined"
            ctx.logger.info(
                f"[{center_id}] donor {payload.get('donor_id')} {status} "
                f"replenishment for order {payload.get('order_id')}"
            )

    @proto.on_message(ChatAcknowledgement)
    async def on_ack(ctx, sender: str, msg: ChatAcknowledgement) -> None:  # type: ignore[valid-type]
        ctx.logger.info(f"[{center_id}] ack from {sender}")

    return proto


# --------------------------------------------------------------------------- #
# Donor — decide accept/decline and reply to the center
# --------------------------------------------------------------------------- #


def build_donor_networked_chat(repos, donor_id: str) -> Protocol:
    """Donor chat agent: decide accept/decline on a donation request and reply
    to the inviting center."""
    _check()
    proto = Protocol(spec=chat_protocol_spec, name=f"lifelink-donor-chat-{donor_id}")

    @proto.on_message(ChatMessage)
    async def on_message(ctx, sender: str, msg: ChatMessage) -> None:  # type: ignore[valid-type]
        await _ack(ctx, sender, msg)
        _, payload = decode_chat(msg)
        if not payload or payload.get("intent") != "donation_request":
            return
        flow = _flow(repos)
        accepted, hop = flow.donor_decide(payload, donor_id)
        ctx.logger.info(f"[{donor_id}] {'accepted' if accepted else 'declined'} donation")
        await ctx.send(sender, encode_chat(hop.text, hop.payload))

    @proto.on_message(ChatAcknowledgement)
    async def on_ack(ctx, sender: str, msg: ChatAcknowledgement) -> None:  # type: ignore[valid-type]
        ctx.logger.info(f"[{donor_id}] ack from {sender}")

    return proto
