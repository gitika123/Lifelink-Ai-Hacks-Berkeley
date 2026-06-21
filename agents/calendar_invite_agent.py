"""LifeLink Calendar Donor-Invite Agent — standalone Agentverse HOSTED agent.

A self-contained uAgent that the **Center agent** calls (over the Chat Protocol)
to place a "come donate" event on the operator's Google Calendar for a donor.
The center hands this agent the relevant facts (donor reference, blood type,
center, slot); this agent *writes its own* event title/description (agentically
via ASI:One when a key is present) and creates the event through its OWN Google
credentials (held in its Agentverse Secrets), via a direct Calendar REST call.

Design (mirrors ``agents/hipaa_agent.py`` — the repo's hosted-agent pattern):

* INDEPENDENT of the rest of LifeLink (no ``lifelink``/``agents`` imports).
* Sandbox-safe imports only: ``uagents``, ``uagents_core``, ``os``, ``json``,
  ``requests``, plus stdlib ``datetime``/``uuid``.
* Best-effort: missing credentials / network errors degrade to a labeled status
  reply instead of raising.

--------------------------------------------------------------------------------
Inbound contract (ChatMessage text) — same JSON the Slack agent accepts
--------------------------------------------------------------------------------
    {"intent": "notify_donor", "donor_ref": "donor-1", "blood_type": "A-",
     "center_name": "Bay Area Blood Center", "units": 4,
     "when": "2026-06-28T10:00:00-07:00"}

``when`` may be an ISO datetime; if absent, the upcoming Sunday at 10:00 local
time is used. The donor's email comes from GOOGLE_DONOR_EMAIL (kept in this
agent's Secrets, so contact details never travel over the wire).

--------------------------------------------------------------------------------
Credentials (Agentverse "Secrets") — first present wins (requests-only paths)
--------------------------------------------------------------------------------
  GOOGLE_OAUTH_ACCESS_TOKEN                         a ready OAuth2 bearer token
  GOOGLE_REFRESH_TOKEN + GOOGLE_CLIENT_ID +
        GOOGLE_CLIENT_SECRET                        installed-app refresh token
  GOOGLE_DONOR_EMAIL    invitee email (the donor)
  GOOGLE_CALENDAR_ID    (optional)                  default "primary"
  GOOGLE_CALENDAR_TIMEZONE (optional IANA name)     omitted if unset
  ASI1_API_KEY / ASI1_MODEL (optional)              agentic event copy
  CALENDAR_AGENT_SEED / CALENDAR_AGENT_PORT (opt)   local-testing identity

(The service-account path is intentionally omitted here because it needs the
``google-auth`` package, which is not available in the hosted sandbox.)

================================================================================
HOW TO DEPLOY ON AGENTVERSE
================================================================================
 1. https://agentverse.ai -> + New Agent -> Blank Agent (Hosted); paste this file.
 2. Secrets: add the Google creds above (refresh-token trio recommended for a
    long demo) + GOOGLE_DONOR_EMAIL (+ optional ASI1_API_KEY).
 3. Start; copy the address and give it to the Center via env:
    LIFELINK_ADDR_CALENDAR_AGENT=<address>.

LOCAL TEST::

    pip install uagents requests
    set GOOGLE_OAUTH_ACCESS_TOKEN=ya29....
    set GOOGLE_DONOR_EMAIL=you@gmail.com
    set CALENDAR_AGENT_SEED=lifelink-calendar-agent
    set CALENDAR_AGENT_PORT=8041
    python agents/calendar_invite_agent.py
"""

import datetime as _dt
import json
import os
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
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #


def google_calendar_configured():
    if os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN", "").strip():
        return True
    return all(
        os.environ.get(k, "").strip()
        for k in ("GOOGLE_REFRESH_TOKEN", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")
    )


def _donor_email():
    return os.environ.get("GOOGLE_DONOR_EMAIL", "").strip()


def _resolve_access_token():
    """Resolve an OAuth2 access token via requests-only paths. (token, memo)."""
    direct = os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN", "").strip()
    if direct:
        return direct, "using GOOGLE_OAUTH_ACCESS_TOKEN"

    refresh = os.environ.get("GOOGLE_REFRESH_TOKEN", "").strip()
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if refresh and client_id and client_secret:
        try:
            import requests

            resp = requests.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh,
                    "grant_type": "refresh_token",
                },
                timeout=10,
            )
            resp.raise_for_status()
            token = resp.json().get("access_token", "").strip()
            if token:
                return token, "using GOOGLE_REFRESH_TOKEN"
            return None, "refresh-token exchange returned no access_token"
        except Exception as exc:  # noqa: BLE001
            return None, f"refresh-token error: {exc}"

    return None, "no GOOGLE_* credentials configured"


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #


def upcoming_sunday(hour=10):
    """Upcoming Sunday at ``hour`` o'clock, local time (next Sunday if today)."""
    now = _dt.datetime.now().astimezone()
    days_ahead = (6 - now.weekday()) % 7 or 7
    target = (now + _dt.timedelta(days=days_ahead)).date()
    return _dt.datetime(target.year, target.month, target.day, hour, 0, 0, tzinfo=now.tzinfo)


def parse_facts(text):
    text = (text or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except Exception:  # noqa: BLE001
            pass
    return {}


def _resolve_when(facts):
    """Return a tz-aware start datetime from facts['when'] or the next Sunday."""
    raw = (facts.get("when") or "").strip() if facts else ""
    if raw:
        try:
            start = _dt.datetime.fromisoformat(raw)
            if start.tzinfo is None:
                start = start.astimezone()
            return start
        except Exception:  # noqa: BLE001 - not ISO; fall back to next Sunday
            pass
    return upcoming_sunday()


def _llm_event_copy(facts):
    """Agentic (summary, description) via ASI:One. Returns ("","") on failure."""
    key = os.environ.get("ASI1_API_KEY", "").strip()
    if not key:
        return "", ""
    try:
        import requests

        donor = facts.get("donor_ref") or "the donor"
        bt = facts.get("blood_type") or "blood"
        center = facts.get("center_name") or facts.get("center_id") or "a blood center"
        situation = f"Donor reference: {donor}. Blood type: {bt}. Center: {center}."
        resp = requests.post(
            ASI1_CHAT_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": os.environ.get("ASI1_MODEL", "asi1-mini"),
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are LifeLink's donor-outreach assistant. Write a calendar "
                            "invite for a 1-hour blood donation. Reply with ONLY a JSON "
                            'object {"summary": <short title>, "description": <2-3 warm '
                            "sentences thanking the donor and explaining a nearby patient "
                            "needs their blood type>}. Refer to the donor only by their "
                            "reference; invent no personal data. Use ONLY the facts given."
                        ),
                    },
                    {"role": "user", "content": situation},
                ],
                "temperature": 0.6,
                "max_tokens": 220,
            },
            timeout=15,
        )
        resp.raise_for_status()
        raw = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        s, e = raw.find("{"), raw.rfind("}")
        if s != -1 and e != -1:
            data = json.loads(raw[s : e + 1])
            return (data.get("summary") or "").strip(), (data.get("description") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    return "", ""


def _event_copy(facts):
    """Return (summary, description), LLM-written when possible else templated."""
    summary, description = _llm_event_copy(facts)
    if summary and description:
        return summary, description
    bt = facts.get("blood_type") or ""
    bt_part = f" ({bt})" if bt else ""
    return (
        f"LifeLink \u2014 Blood Donation{bt_part}",
        (
            "Thank you for being a LifeLink donor! A patient nearby needs your blood "
            "type. We've held a 1-hour slot for you. If it works, just accept this "
            "invite \u2014 see you there!"
        ),
    )


def create_invite(facts):
    """Create the Google Calendar invite. Returns a status memo string."""
    donor_email = _donor_email()
    start = _resolve_when(facts)
    end = start + _dt.timedelta(hours=1)
    start_iso, end_iso = start.isoformat(), end.isoformat()

    if not donor_email:
        return "[SIMULATED] No GOOGLE_DONOR_EMAIL set; cannot address the invite."
    if not google_calendar_configured():
        return f"[SIMULATED] Calendar invite for {donor_email} on {start_iso} (no GOOGLE_* creds)"

    token, token_memo = _resolve_access_token()
    if not token:
        return f"[SIMULATED] Calendar invite for {donor_email} on {start_iso} ({token_memo})"

    try:
        import requests
    except ImportError:
        return f"[SIMULATED] Calendar invite for {donor_email} on {start_iso} (requests not installed)"

    summary, description = _event_copy(facts)
    start_obj = {"dateTime": start_iso}
    end_obj = {"dateTime": end_iso}
    tz = os.environ.get("GOOGLE_CALENDAR_TIMEZONE", "").strip()
    if tz:
        start_obj["timeZone"] = tz
        end_obj["timeZone"] = tz
    event = {
        "summary": summary,
        "description": description,
        "start": start_obj,
        "end": end_obj,
        "attendees": [{"email": donor_email}],
    }
    calendar_id = os.environ.get("GOOGLE_CALENDAR_ID", "").strip() or "primary"
    url = (
        f"https://www.googleapis.com/calendar/v3/calendars/{calendar_id}/events"
        "?sendUpdates=all"
    )
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            data=json.dumps(event),
            timeout=15,
        )
        if resp.status_code in (200, 201):
            data = resp.json()
            link = data.get("htmlLink", "")
            return f"Calendar invite created for {donor_email} on {start_iso} ({token_memo}). {link}".strip()
        return f"Calendar API returned {resp.status_code}: {resp.text[:200]}"
    except Exception as exc:  # noqa: BLE001
        return f"Calendar send error: {exc}"


def handle_chat_text(text):
    """Top-level testable handler: inbound text in, (reply, memo) out."""
    facts = parse_facts(text)
    memo = create_invite(facts)
    return f"Calendar invite handled.\n({memo})", memo


# --------------------------------------------------------------------------- #
# The single hosted uAgent + Chat Protocol
# --------------------------------------------------------------------------- #


def _build_agent():
    kwargs = {}
    seed = os.environ.get("CALENDAR_AGENT_SEED", "").strip()
    port = os.environ.get("CALENDAR_AGENT_PORT", "").strip()
    if seed:
        kwargs["seed"] = seed
    if port:
        kwargs["port"] = int(port)
        kwargs["endpoint"] = f"http://127.0.0.1:{port}/submit"
    return Agent(**kwargs)


def _create_text_chat(text):
    return ChatMessage(
        timestamp=_dt.datetime.now(_dt.timezone.utc),
        msg_id=uuid4(),
        content=[TextContent(type="text", text=text), EndSessionContent(type="end-session")],
    )


def build_chat_proto() -> Protocol:
    """Build the Chat Protocol with the calendar donor-invite handlers.

    Exposed so this agent can run BOTH standalone (the module-level ``agent``
    below, for Agentverse hosted-editor deployment) AND embedded as a
    seed-derived mailbox agent in the networked system (see
    ``agents.networked_agents.create_networked_calendar``).
    """
    proto = Protocol(spec=chat_protocol_spec)

    @proto.on_message(ChatMessage)
    async def handle_chat(ctx: Context, sender: str, msg: ChatMessage):
        await ctx.send(
            sender,
            ChatAcknowledgement(
                timestamp=_dt.datetime.now(_dt.timezone.utc), acknowledged_msg_id=msg.msg_id
            ),
        )
        text = ""
        for item in msg.content:
            if isinstance(item, TextContent):
                text += item.text
        ctx.logger.info(f"[calendar-agent] request from {sender}: {text[:200]!r}")
        try:
            reply, memo = handle_chat_text(text)
            ctx.logger.info(f"[calendar-agent] {memo}")
        except Exception as err:  # noqa: BLE001 - defensive boundary
            ctx.logger.error(f"[calendar-agent] handler error: {err}")
            reply = "The calendar agent hit an internal error. Please retry."
        await ctx.send(sender, _create_text_chat(reply))

    @proto.on_message(ChatAcknowledgement)
    async def handle_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        ctx.logger.info(f"[calendar-agent] ack from {sender}: {msg.acknowledged_msg_id}")

    return proto


agent = _build_agent()
chat_proto = build_chat_proto()


@agent.on_event("startup")
async def on_startup(ctx: Context):
    ctx.logger.info(f"[calendar-agent] ready at {agent.address}")
    if google_calendar_configured():
        ctx.logger.info("[calendar-agent] Google Calendar transport configured")
    else:
        ctx.logger.warning("[calendar-agent] no GOOGLE_* creds — invites will be simulated")


agent.include(chat_proto, publish_manifest=True)


if __name__ == "__main__":
    agent.run()
