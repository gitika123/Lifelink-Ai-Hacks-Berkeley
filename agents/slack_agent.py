"""LifeLink Slack Donor-Outreach Agent — standalone Agentverse HOSTED agent.

A self-contained uAgent that the **Center agent** calls (over the Chat Protocol)
to ping a donor on Slack and ask them to come donate. The center hands this agent
all the relevant facts (donor reference, blood type, center, units); this agent
then *writes its own message* (agentically, via ASI:One when a key is present)
and delivers it through its OWN hardcoded Slack transport (an Incoming Webhook or
a bot token held in its Agentverse Secrets).

Design (mirrors ``agents/hipaa_agent.py`` — the repo's hosted-agent pattern):

* INDEPENDENT of the rest of LifeLink: it imports nothing from ``lifelink`` or
  ``agents`` and is registered/hosted standalone on Agentverse.
* Sandbox-safe imports only: ``uagents``, ``uagents_core``, ``os``, ``json``,
  ``requests``, plus stdlib ``datetime``/``uuid``.
* Best-effort: a missing webhook, missing key, or network error degrades to a
  clearly-labeled status reply instead of raising.

--------------------------------------------------------------------------------
Inbound contract (what the Center sends as the ChatMessage text)
--------------------------------------------------------------------------------
A JSON object (preferred), e.g.::

    {"intent": "notify_donor", "donor_ref": "donor-1", "blood_type": "A-",
     "center_id": "center-1", "center_name": "Bay Area Blood Center",
     "order_id": "ord_123", "units": 4, "when": "Sunday Jun 28, 10:00 AM"}

Plain natural-language text also works (it is passed straight to the LLM as the
situation to write about).

--------------------------------------------------------------------------------
Environment variables (set these as Agentverse "Secrets")
--------------------------------------------------------------------------------
  SLACK_WEBHOOK_URL   (preferred)  a Slack Incoming Webhook URL
  SLACK_BOT_TOKEN     (alt)        a bot token used with chat.postMessage
  SLACK_CHANNEL       (with bot)   target channel id/name for the bot token
  ASI1_API_KEY        (optional)   ASI:One key so the message is LLM-written
  ASI1_MODEL          (optional)   default "asi1-mini"
  SLACK_AGENT_SEED    (optional)   stable local identity (for local testing)
  SLACK_AGENT_PORT    (optional)   local port + endpoint (for local testing)

================================================================================
HOW TO DEPLOY ON AGENTVERSE (hosted editor)
================================================================================
 1. https://agentverse.ai -> Agents -> + New Agent -> Blank Agent (Hosted).
 2. Paste THIS ENTIRE FILE into the in-browser ``agent.py``.
 3. Secrets tab: add SLACK_WEBHOOK_URL (and optionally ASI1_API_KEY).
 4. Start the agent; copy its address from the Logs/Overview tab.
 5. Give that address to the Center via env: LIFELINK_ADDR_SLACK_AGENT=<address>.
 6. (Optional) toggle Public so ASI:One can also message it directly.

LOCAL TEST::

    pip install uagents requests
    set SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
    set SLACK_AGENT_SEED=lifelink-slack-agent
    set SLACK_AGENT_PORT=8040
    python agents/slack_agent.py
"""

import json
import os
from datetime import datetime, timezone
from uuid import uuid4

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    TextContent,
    chat_protocol_spec,
)

ASI1_CHAT_URL = "https://api.asi1.ai/v1/chat/completions"
SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"


# --------------------------------------------------------------------------- #
# Config (read from the environment / Agentverse Secrets)
# --------------------------------------------------------------------------- #


def _webhook():
    return os.environ.get("SLACK_WEBHOOK_URL", "").strip()


def _bot_token():
    return os.environ.get("SLACK_BOT_TOKEN", "").strip()


def _channel():
    return os.environ.get("SLACK_CHANNEL", "").strip()


def slack_configured():
    """True when either Slack transport has the env it needs."""
    return bool(_webhook() or _bot_token())


# --------------------------------------------------------------------------- #
# Pure helpers (testable; no uAgents dependency)
# --------------------------------------------------------------------------- #


def parse_facts(text):
    """Best-effort parse of the inbound text into a facts dict.

    Returns the parsed JSON object when the text is a JSON object, else an empty
    dict (the raw text is then treated as a free-form situation description).
    """
    text = (text or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except Exception:  # noqa: BLE001 - fall back to NL handling
            pass
    return {}


def _facts_summary(facts, raw_text):
    """A compact, human-readable description of the situation for the LLM."""
    if not facts:
        return raw_text
    donor = facts.get("donor_ref") or facts.get("donor_id") or "the donor"
    bt = facts.get("blood_type") or "blood"
    center = facts.get("center_name") or facts.get("center_id") or "a blood center"
    units = facts.get("units")
    when = facts.get("when") or "this Sunday at 10:00 AM"
    bits = [f"Donor reference: {donor}", f"Blood type needed: {bt}",
            f"Center: {center}", f"Proposed donation slot: {when}"]
    if units:
        bits.append(f"Units requested in the order: {units}")
    return "\n".join(bits)


def _llm_write(situation):
    """Write the Slack message agentically via ASI:One. Empty string on failure."""
    key = os.environ.get("ASI1_API_KEY", "").strip()
    if not key:
        return ""
    try:
        import requests

        resp = requests.post(
            ASI1_CHAT_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": os.environ.get("ASI1_MODEL", "asi1-mini"),
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are LifeLink's donor-outreach assistant. Write ONE short, "
                            "warm Slack message (1-2 sentences) inviting the donor to come "
                            "donate blood to help a nearby patient. Be friendly and human, "
                            "you may use a tasteful emoji. Refer to the donor only by their "
                            "donor reference (never invent a real name) and do not include "
                            "any other personal data. Use ONLY the facts given."
                        ),
                    },
                    {"role": "user", "content": situation},
                ],
                "temperature": 0.7,
                "max_tokens": 160,
            },
            timeout=15,
        )
        resp.raise_for_status()
        return (resp.json()["choices"][0]["message"]["content"] or "").strip()
    except Exception:  # noqa: BLE001 - LLM is optional; fall back to a template
        return ""


def compose_message(facts, raw_text):
    """Return the Slack message text (LLM-written when possible, else templated)."""
    situation = _facts_summary(facts, raw_text)
    written = _llm_write(situation)
    if written:
        return written
    donor = facts.get("donor_ref") or facts.get("donor_id") or "there"
    bt = facts.get("blood_type") or "blood"
    center = facts.get("center_name") or facts.get("center_id") or "a nearby center"
    when = facts.get("when") or "this Sunday"
    return (
        f":drop_of_blood: LifeLink: Hi {donor}! A patient near {center} needs {bt}. "
        f"Could you come donate {when}? Reply here to confirm — thank you! :blue_heart:"
    )


def post_slack(text):
    """Deliver ``text`` to Slack. Returns a short status memo string."""
    if not slack_configured():
        return f"[SIMULATED] Slack ping (no SLACK_WEBHOOK_URL/SLACK_BOT_TOKEN): {text}"
    try:
        import requests
    except ImportError:
        return f"[SIMULATED] Slack ping (requests not installed): {text}"

    webhook = _webhook()
    if webhook:
        try:
            resp = requests.post(webhook, json={"text": text}, timeout=10)
            if resp.status_code == 200 and resp.text.strip() in {"ok", ""}:
                return "Slack message delivered via incoming webhook."
            return f"Slack webhook returned {resp.status_code}: {resp.text[:120]}"
        except Exception as exc:  # noqa: BLE001
            return f"Slack webhook error: {exc}"

    channel = _channel()
    if not channel:
        return f"[SIMULATED] Slack ping (SLACK_BOT_TOKEN set but no SLACK_CHANNEL): {text}"
    try:
        resp = requests.post(
            SLACK_POST_MESSAGE_URL,
            headers={"Authorization": f"Bearer {_bot_token()}"},
            json={"channel": channel, "text": text},
            timeout=10,
        )
        data = resp.json()
        if data.get("ok"):
            return f"Slack message delivered to {channel} via chat.postMessage."
        return f"Slack chat.postMessage error: {data.get('error', 'unknown')}"
    except Exception as exc:  # noqa: BLE001
        return f"Slack bot send error: {exc}"


def handle_chat_text(text):
    """Top-level testable handler: inbound text in, (reply, memo) out."""
    facts = parse_facts(text)
    message = compose_message(facts, text)
    memo = post_slack(message)
    reply = f"Slack outreach sent.\n> {message}\n({memo})"
    return reply, memo


# --------------------------------------------------------------------------- #
# The single hosted uAgent + Chat Protocol
# --------------------------------------------------------------------------- #


def _build_agent():
    """Build the agent. Honors optional SLACK_AGENT_SEED/PORT for local testing."""
    kwargs = {}
    seed = os.environ.get("SLACK_AGENT_SEED", "").strip()
    port = os.environ.get("SLACK_AGENT_PORT", "").strip()
    if seed:
        kwargs["seed"] = seed
    if port:
        kwargs["port"] = int(port)
        kwargs["endpoint"] = f"http://127.0.0.1:{port}/submit"
    return Agent(**kwargs)


def _create_text_chat(text):
    return ChatMessage(
        timestamp=datetime.now(timezone.utc),
        msg_id=uuid4(),
        content=[TextContent(type="text", text=text), EndSessionContent(type="end-session")],
    )


def build_chat_proto() -> Protocol:
    """Build the Chat Protocol with the Slack donor-outreach handlers.

    Exposed so this agent can run BOTH standalone (the module-level ``agent``
    below, for Agentverse hosted-editor deployment) AND embedded as a
    seed-derived mailbox agent in the networked system (see
    ``agents.networked_agents.create_networked_slack``).
    """
    proto = Protocol(spec=chat_protocol_spec)

    @proto.on_message(ChatMessage)
    async def handle_chat(ctx: Context, sender: str, msg: ChatMessage):
        await ctx.send(
            sender,
            ChatAcknowledgement(
                timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id
            ),
        )
        text = ""
        for item in msg.content:
            if isinstance(item, TextContent):
                text += item.text
        ctx.logger.info(f"[slack-agent] request from {sender}: {text[:200]!r}")
        try:
            reply, memo = handle_chat_text(text)
            ctx.logger.info(f"[slack-agent] {memo}")
        except Exception as err:  # noqa: BLE001 - defensive boundary
            ctx.logger.error(f"[slack-agent] handler error: {err}")
            reply = "The Slack outreach agent hit an internal error. Please retry."
        await ctx.send(sender, _create_text_chat(reply))

    @proto.on_message(ChatAcknowledgement)
    async def handle_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        ctx.logger.info(f"[slack-agent] ack from {sender}: {msg.acknowledged_msg_id}")

    return proto


agent = _build_agent()
chat_proto = build_chat_proto()


@agent.on_event("startup")
async def on_startup(ctx: Context):
    ctx.logger.info(f"[slack-agent] ready at {agent.address}")
    if slack_configured():
        ctx.logger.info("[slack-agent] Slack transport configured")
    else:
        ctx.logger.warning("[slack-agent] no SLACK_WEBHOOK_URL/SLACK_BOT_TOKEN — replies will be simulated")


agent.include(chat_proto, publish_manifest=True)


if __name__ == "__main__":
    agent.run()
