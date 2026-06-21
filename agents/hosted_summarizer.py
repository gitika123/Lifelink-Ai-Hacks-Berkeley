"""LifeLink Hosted Summarizer Agent (Lane 6).

This is the ONE real, Agentverse-hosted helper agent that is actually used by
the LifeLink workflow. The Hospital agent does all of the procurement decision
making locally (discovery, ranking, pricing, compatibility, UCP inventory) and
then hands the FINISHED, STRUCTURED FACTS to this agent. This agent's only job
is to turn those grounded facts into a warm, skimmable, emoji-rich,
ChatGPT-style summary for the clinician by calling ASI:One.

Critically: this agent NEVER invents numbers. Every figure (price/unit, total,
ETA, deadline, units available, inventory lines, compatibility pool) is passed
IN by the caller; the LLM is instructed to reproduce them verbatim and only
rephrase / format. If ASI:One is unavailable, a deterministic offline fallback
formats the same facts so the workflow never blocks.

--------------------------------------------------------------------------------
Allowed-imports note (hosted-safe)
--------------------------------------------------------------------------------
Agentverse-hosted agents may only import from a small allow-list. This file
uses ONLY: ``uagents`` (Agent, Context, Protocol, Model), ``requests`` and
``os``. There are NO ``lifelink`` imports and NO ``uagents_core`` imports, so it
runs unchanged in the Agentverse hosted runtime.

--------------------------------------------------------------------------------
Message schema (exact request / response shape)
--------------------------------------------------------------------------------
The hospital agent calls this agent with a typed ``SummaryRequest`` message and
awaits a typed ``SummaryResponse`` reply on the same protocol.

Request  -> ``SummaryRequest``
    facts:        str   (REQUIRED) the structured fact sheet to summarize. The
                        agent treats this as the single source of truth and will
                        not introduce any numbers not present here.
    request_id:   str   (optional) opaque id echoed back so the caller can match
                        the reply to the request.
    instruction:  str   (optional) extra one-off formatting instruction (e.g.
                        "include an exact header line 'From the UCP protocol:'").
                        Style/format only — must not add facts.

Response -> ``SummaryResponse``
    summary:      str   the clinician-facing Markdown summary.
    request_id:   str   echoes the request's request_id (or "").
    used_llm:     bool   True if ASI:One produced the text, False if the
                        deterministic fallback was used.
    error:        str   "" on success, otherwise a short reason the LLM path was
                        skipped/failed (the summary is still populated via
                        fallback).

Example ``facts`` payload (exactly the kind the hospital builds post-discovery)::

    Request: 4 units of O-, deadline 2025-01-01T12:00:00+00:00.
    Centers evaluated (3):
    - center-1: $220.0/unit, ETA 35min, 12u available, tier gold
    - center-2: $240.0/unit, ETA 50min, 8u available, tier silver
    - center-3: $260.0/unit, ETA 70min, 20u available, tier bronze
    Rejected centers: none.
    Chosen center: center-1 (reason code: best_price_meets_deadline).
    Compatibility/substitution: exact-type match.
    Chosen center inventory (from the UCP protocol):
    - O-: 12 units
    - O+: 30 units
    Order total: $880.00.

--------------------------------------------------------------------------------
Environment / Secrets
--------------------------------------------------------------------------------
    ASI1_API_KEY    (required for the LLM path; without it the agent still runs
                    and uses the deterministic fallback)
    ASI1_BASE_URL   (optional, default https://api.asi1.ai/v1)
    ASI1_MODEL      (optional, default asi1-mini)
    SUMMARIZER_SEED (optional, default below) — fixes the agent address so the
                    hospital agent can hard-code/await it.

--------------------------------------------------------------------------------
Paste-into-Agentverse + register instructions
--------------------------------------------------------------------------------
1. Go to https://agentverse.ai -> "Agents" -> "+ New Agent" -> "Blank Agent".
2. Paste the ENTIRE contents of this file into the editor.
3. Open the agent's "Secrets" and add:
       ASI1_API_KEY = <your ASI:One key>
   (optionally ASI1_MODEL / ASI1_BASE_URL / SUMMARIZER_SEED).
4. Click "Start". The dashboard shows the agent's address (agent1q...).
5. Copy that address into the hospital agent's config (the INTEGRATION HOOK in
   ``agents/networked_chat.py`` near ``_summarize_discovery``): send a
   ``SummaryRequest(facts=...)`` to this address and await the ``SummaryResponse``.
6. Because ``agent.include(..., publish_manifest=True)`` is used, the message
   schema is published to the Almanac so the protocol is discoverable.

--------------------------------------------------------------------------------
Local run / verification
--------------------------------------------------------------------------------
    # Summarize sample facts and print the result (default; no network needed
    # if ASI1_API_KEY is unset — uses the deterministic fallback):
    python agents/hosted_summarizer.py

    # Same, but exercising the live ASI:One path:
    set ASI1_API_KEY=...        # PowerShell: $env:ASI1_API_KEY="..."
    python agents/hosted_summarizer.py

    # Run as the actual hosted agent (starts the uAgents runtime / endpoint):
    python agents/hosted_summarizer.py --serve
"""

from __future__ import annotations

import os

import requests
from uagents import Agent, Context, Model, Protocol

# ASI:One configuration (OpenAI-compatible chat-completions API).
ASI1_BASE_URL = os.environ.get("ASI1_BASE_URL", "https://api.asi1.ai/v1")
ASI1_MODEL = os.environ.get("ASI1_MODEL", "asi1-mini")
_TIMEOUT_SECONDS = 30

# Style guide kept in sync (by intent) with the hospital's clinician-facing
# prompts. It constrains only the FORMAT — never the content or the numbers.
_CHAT_STYLE = (
    "FORMATTING (this renders as Markdown in a chat UI): be warm, concise and "
    "skimmable. Open with a short bold header, then a few short lines or bullets "
    "- avoid dense paragraphs. Use tasteful emojis (e.g. blood drop, check mark, "
    "card, pin, magnifier, stopwatch, package, money). Render any tool/agent call "
    "as its OWN single status line starting with an emoji, with details on the "
    "lines below it - never bury a tool call mid-sentence. If you were instructed "
    "to include an exact header line or exact numbers, reproduce them verbatim. "
    "Keep it brief; do not pad."
)

_SYSTEM_PROMPT = (
    "You are LifeLink's hospital procurement assistant writing a final message to "
    "a clinician AFTER the procurement decision has already been made. You are "
    "given a structured fact sheet. Rewrite it into a warm, skimmable, "
    "ChatGPT-style summary. STRICT RULES: (1) use ONLY the facts provided - never "
    "invent, infer, round, or alter any number, price, ETA, deadline, unit count, "
    "center name, or inventory line; reproduce every figure exactly as written; "
    "(2) say the Discovery agent was contacted and how many centers it evaluated; "
    "(3) name the recommended center and WHY it is best, citing its real price, "
    "ETA, availability and how it meets the deadline; (4) if the "
    "compatibility/substitution fact indicates a compatible substitute is used, "
    "clearly highlight that the exact requested type was not on hand and which "
    "compatible type fulfils it; (5) if an inventory section is present, list it "
    "under a header line that reads exactly 'From the UCP protocol:', one bullet "
    "per line, same numbers; (6) end by asking the clinician to confirm placing "
    "the order for the stated total, telling them to reply 'yes' to pay or 'no' "
    "to cancel. Do NOT claim the order is placed; payment happens first.\n\n"
    + _CHAT_STYLE
)


# --------------------------------------------------------------------------- #
# Message schema (the clean, await-able request/response contract).
# --------------------------------------------------------------------------- #
class SummaryRequest(Model):
    """Structured facts to be summarized. See module docstring for the shape."""

    facts: str
    request_id: str = ""
    instruction: str = ""


class SummaryResponse(Model):
    """The clinician-facing summary plus call metadata."""

    summary: str
    request_id: str = ""
    used_llm: bool = False
    error: str = ""


# --------------------------------------------------------------------------- #
# Core summarization (pure function — unit-runnable without the uAgents runtime).
# --------------------------------------------------------------------------- #
def _fallback_summary(facts: str) -> str:
    """Deterministic offline summary: re-skim the facts without inventing data.

    This never calls the network and never adds numbers; it just reframes the
    provided fact sheet so the workflow degrades gracefully when ASI:One is
    unavailable.
    """
    facts = (facts or "").strip()
    if not facts:
        return (
            "**Procurement summary**\n"
            "I don't have any procurement facts to summarize yet."
        )
    return (
        "**Blood procurement summary**\n"
        "Contacted the Discovery agent and evaluated the available centers.\n\n"
        "Details (as evaluated):\n"
        + facts
        + "\n\nReply 'yes' to pay and place the order, or 'no' to cancel."
    )


def summarize_facts(facts: str, instruction: str = "") -> tuple[str, bool, str]:
    """Turn structured facts into a clinician-facing summary via ASI:One.

    Returns ``(summary, used_llm, error)``. On any failure (missing key, network
    error, empty response) it returns the deterministic fallback with
    ``used_llm=False`` and a short ``error`` reason. Never raises.
    """
    api_key = os.environ.get("ASI1_API_KEY")
    if not api_key:
        return _fallback_summary(facts), False, "ASI1_API_KEY not set"

    system_prompt = _SYSTEM_PROMPT
    if instruction.strip():
        system_prompt += "\n\nADDITIONAL FORMATTING INSTRUCTION (format only, no new facts):\n" + instruction.strip()

    try:
        resp = requests.post(
            f"{ASI1_BASE_URL.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": ASI1_MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": facts or ""},
                ],
                "temperature": 0.3,
            },
            timeout=_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        data = resp.json()
        text = (data["choices"][0]["message"]["content"] or "").strip()
        if not text:
            return _fallback_summary(facts), False, "empty ASI:One response"
        return text, True, ""
    except Exception as err:  # noqa: BLE001 - never block the workflow on the LLM
        return _fallback_summary(facts), False, f"ASI:One call failed: {err}"


# --------------------------------------------------------------------------- #
# The hosted agent.
# --------------------------------------------------------------------------- #
agent = Agent(
    name="lifelink-hosted-summarizer",
    seed=os.environ.get("SUMMARIZER_SEED", "lifelink-hosted-summarizer-seed-v1"),
)

summary_protocol = Protocol(name="lifelink-summary", version="1.0.0")


@summary_protocol.on_message(model=SummaryRequest, replies=SummaryResponse)
async def handle_summary_request(ctx: Context, sender: str, msg: SummaryRequest) -> None:
    """Summarize the inbound facts and reply with a ``SummaryResponse``."""
    ctx.logger.info(f"[summarizer] request from {sender} (request_id={msg.request_id!r})")
    summary, used_llm, error = summarize_facts(msg.facts, msg.instruction)
    if error:
        ctx.logger.info(f"[summarizer] used fallback: {error}")
    await ctx.send(
        sender,
        SummaryResponse(
            summary=summary,
            request_id=msg.request_id,
            used_llm=used_llm,
            error=error,
        ),
    )


# publish_manifest=True registers the schema with the Almanac when hosted.
agent.include(summary_protocol, publish_manifest=True)


# Sample facts mirroring exactly what the hospital builds after discovery
# (see agents/networked_chat.py :: _summarize_discovery). Used for local
# verification only.
_SAMPLE_FACTS = (
    "Request: 4 units of O-, deadline 2025-01-01T12:00:00+00:00.\n"
    "Centers evaluated (3):\n"
    "- center-1: $220.0/unit, ETA 35min, 12u available, tier gold\n"
    "- center-2: $240.0/unit, ETA 50min, 8u available, tier silver\n"
    "- center-3: $260.0/unit, ETA 70min, 20u available, tier bronze\n"
    "Rejected centers: none.\n"
    "Chosen center: center-1 (reason code: best_price_meets_deadline).\n"
    "Compatibility/substitution: exact-type match.\n"
    "Chosen center inventory (from the UCP protocol):\n"
    "- O-: 12 units\n"
    "- O+: 30 units\n"
    "Order total: $880.00."
)


if __name__ == "__main__":
    import sys

    if "--serve" in sys.argv:
        # Run the actual hosted agent (uAgents runtime + endpoint).
        print(f"Starting hosted summarizer; address = {agent.address}")
        agent.run()
    else:
        # Local verification: send sample facts through the summarizer and print.
        text, used_llm, error = summarize_facts(_SAMPLE_FACTS)
        print(f"[agent address] {agent.address}")
        print(f"[used_llm] {used_llm}   [error] {error or 'none'}")
        print("-" * 72)
        print(text)
