"""LifeLink HIPAA / PHI Agent — standalone Agentverse HOSTED agent.

A self-contained "PHI / HIPAA" guardian agent that demonstrates HIPAA-style data
segregation for a hackathon demo. It connects to an isolated MongoDB database
that holds Protected Health Information (PHI) about blood donors and answers
natural-language chat requests such as:

    "find eligible donors for A-"

It replies with **opaque donor reference tokens only** (e.g. ``donor_3f9a…``).
Raw PHI (name, phone, email, MRN) NEVER leaves the vault and is NEVER written to
the logs — only the opaque tokens, blood types, and counts are ever logged.

This agent is intentionally INDEPENDENT of the rest of the LifeLink codebase:
it is REGISTERED / hosted standalone on Agentverse and shown working, but it is
NOT part of the procurement workflow. It is not imported by, and does not import,
``agents/networked_chat.py`` or anything under ``lifelink``.

--------------------------------------------------------------------------------
Hosted-agent constraints (Agentverse hosted runtime)
--------------------------------------------------------------------------------
Agentverse hosted agents run in a restricted sandbox that only whitelists a small
set of imports. This file uses ONLY:

  * ``uagents``           (Agent, Context, Protocol, Model)
  * ``uagents_core``      (the Chat Protocol spec/messages — ships with uagents)
  * ``pymongo``           (the isolated PHI database client)
  * ``os``                (read MONGODB_URI / config from the environment)
  * ``requests``          (available for optional call-outs; not required here)

There is NO Bureau, exactly ONE agent, and no ``lifelink`` imports. Because the
hosted runtime can reset module globals between calls, per-conversation state is
kept in ``ctx.storage`` and the Mongo client is opened per request (then closed).

--------------------------------------------------------------------------------
Environment variables (set these as Agentverse "Secrets")
--------------------------------------------------------------------------------
  MONGODB_URI   (required)  mongodb+srv://<user>:<pass>@<cluster>/?retryWrites=true&w=majority
  MONGODB_DB    (optional)  database name for the PHI vault   (default: phi_vault)
  PHI_DONOR_COLLECTION (optional) donor PHI collection name   (default: donor_phi)

For local runs the agent also falls back to LIFELINK_PHI_MONGO_URI / LIFELINK_PHI_DB
if MONGODB_URI / MONGODB_DB are not set, so it lines up with the rest of the repo's
PHI vault env vars without importing any of that code.

================================================================================
HOW TO DEPLOY ON AGENTVERSE (hosted editor) — exact steps
================================================================================
 1. Go to https://agentverse.ai and sign in.
 2. Click  Agents  ->  + New Agent  ->  "Blank Agent"  (Hosted).
 3. Give it a name, e.g. "LifeLink PHI / HIPAA Agent".
 4. Open the in-browser code editor for the new agent. Delete the template
    contents of ``agent.py`` and PASTE THIS ENTIRE FILE in its place.
    (You may drop the ``if __name__ == "__main__": agent.run()`` block at the
    bottom — the hosted runtime starts the agent for you — but leaving it in is
    harmless.)
 5. Open the agent's  Secrets  tab and add:
        MONGODB_URI = <your MongoDB Atlas connection string>
        MONGODB_DB  = phi_vault            (optional)
    Secrets are injected as environment variables, so ``os.environ`` picks them up.
 6. Click  Start  (or  Run ). Watch the Logs tab — you should see the agent's
    address printed and "PHI/HIPAA agent ready".
 7. Open the  Overview  /  Profile  tab and toggle the agent to  Public  so the
    Almanac/Chat manifest is published and ASI:One can discover it.
 8. Test it in https://asi1.ai (or the Agentverse "Chat with Agent" panel):
    paste the agent address and send:  "find eligible donors for A-".
    You should get back a short message listing opaque ``donor_…`` reference
    tokens. (On the very first query the agent seeds a few demo donor records if
    the collection is empty, so the demo works against a fresh database.)

================================================================================
HOW TO RUN / TEST LOCALLY
================================================================================
    pip install uagents pymongo
    set MONGODB_URI=mongodb://localhost:27017      (Windows: `set`, *nix: `export`)
    python agents/hipaa_agent.py
Then message it over the Chat Protocol from ASI:One (via a Mailbox) or import the
pure helper functions (``handle_chat_text`` / ``find_eligible_donors``) and call
them directly against your Mongo instance.
"""

import hashlib
import os
from datetime import datetime, timezone
from uuid import uuid4

try:
    from pymongo import MongoClient

    _HAS_PYMONGO = True
except Exception:  # noqa: BLE001 - hosted Agentverse runtimes may not ship pymongo
    MongoClient = None  # type: ignore[assignment]
    _HAS_PYMONGO = False

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    TextContent,
    chat_protocol_spec,
)

# --------------------------------------------------------------------------- #
# Configuration (read from the environment / Agentverse Secrets)
# --------------------------------------------------------------------------- #

DEFAULT_DB_NAME = "phi_vault"
DEFAULT_DONOR_COLLECTION = "donor_phi"

# Red-cell ABO/Rh compatibility: for a recipient of blood type KEY, an eligible
# donor must be one of the listed types. (Standard packed-red-cell rules.)
DONOR_COMPATIBILITY = {
    "O-": ["O-"],
    "O+": ["O-", "O+"],
    "A-": ["O-", "A-"],
    "A+": ["O-", "O+", "A-", "A+"],
    "B-": ["O-", "B-"],
    "B+": ["O-", "O+", "B-", "B+"],
    "AB-": ["O-", "A-", "B-", "AB-"],
    "AB+": ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"],
}

# Longest first so "AB+" is matched before "A+", etc.
_KNOWN_BLOOD_TYPES = ["AB+", "AB-", "A+", "A-", "B+", "B-", "O+", "O-"]

# Demo donor PHI seeded on first use when the collection is empty, so the agent
# works against a fresh database during a demo. The PHI fields below
# (name/phone/email/mrn) are EXACTLY what must stay inside the vault — they are
# never logged and never returned over chat.
def _donor(seed_id, blood_type, name, phone, email, mrn):
    return {
        "seed_id": seed_id,
        "blood_type": blood_type,
        "name": name,
        "phone": phone,
        "email": email,
        "mrn": mrn,
    }


_DEMO_DONORS = [
    _donor("seed-001", "O-", "Alice Okafor", "+1-202-555-0101", "alice@example.com", "MRN-0001"),
    _donor("seed-002", "O-", "Bruno Mendes", "+1-202-555-0102", "bruno@example.com", "MRN-0002"),
    _donor("seed-003", "A-", "Carla Nguyen", "+1-202-555-0103", "carla@example.com", "MRN-0003"),
    _donor("seed-004", "A+", "David Park", "+1-202-555-0104", "david@example.com", "MRN-0004"),
    _donor("seed-005", "B-", "Esi Boateng", "+1-202-555-0105", "esi@example.com", "MRN-0005"),
    _donor("seed-006", "AB+", "Farah Karimi", "+1-202-555-0106", "farah@example.com", "MRN-0006"),
    _donor("seed-007", "O+", "Grace Liu", "+1-202-555-0107", "grace@example.com", "MRN-0007"),
]


# --------------------------------------------------------------------------- #
# Pure helpers (no uAgents / no network dependency — unit-testable)
# --------------------------------------------------------------------------- #


def parse_blood_type(text):
    """Extract a normalized ABO/Rh blood type (e.g. ``"A-"``) from free text.

    Handles spellings like ``"A negative"``, ``"O neg"``, ``"B positive"`` and
    spaced signs like ``"A -"``. Returns ``None`` when no blood type is found.
    """
    t = (text or "").upper()
    t = t.replace("NEGATIVE", "-").replace("NEG", "-")
    t = t.replace("POSITIVE", "+").replace("POS", "+")
    t = t.replace(" -", "-").replace(" +", "+")
    for bt in _KNOWN_BLOOD_TYPES:
        if bt in t:
            return bt
    return None


def _mongo_uri():
    """Return the PHI Mongo URI from the environment (MONGODB_URI preferred)."""
    return (
        os.environ.get("MONGODB_URI", "").strip()
        or os.environ.get("LIFELINK_PHI_MONGO_URI", "").strip()
    )


def _db_name():
    return (
        os.environ.get("MONGODB_DB", "").strip()
        or os.environ.get("LIFELINK_PHI_DB", "").strip()
        or DEFAULT_DB_NAME
    )


def _collection_name():
    return os.environ.get("PHI_DONOR_COLLECTION", "").strip() or DEFAULT_DONOR_COLLECTION


def _open_collection():
    """Open a fresh Mongo client + donor PHI collection.

    Returns ``(client, collection)``. The caller MUST close the client. Raises
    ``RuntimeError`` when no URI is configured.
    """
    uri = _mongo_uri()
    if not uri:
        raise RuntimeError("MONGODB_URI is not set")
    client = MongoClient(uri, serverSelectionTimeoutMS=8000)
    collection = client[_db_name()][_collection_name()]
    return client, collection


def seed_demo_donors(collection):
    """Idempotently seed demo donor PHI when the collection is empty.

    Uses an upsert keyed on ``seed_id`` so repeated runs never duplicate, and
    only assigns the opaque ``donor_ref`` once (``$setOnInsert``). Returns the
    number of records inserted.
    """
    if collection.estimated_document_count() > 0:
        return 0
    inserted = 0
    for donor in _DEMO_DONORS:
        result = collection.update_one(
            {"seed_id": donor["seed_id"]},
            {
                "$setOnInsert": {
                    "donor_ref": "donor_" + os.urandom(8).hex(),
                    "blood_type": donor["blood_type"],
                    # PHI lives here and ONLY here — never logged, never returned.
                    "phi": {
                        "name": donor["name"],
                        "phone": donor["phone"],
                        "email": donor["email"],
                        "mrn": donor["mrn"],
                    },
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
            },
            upsert=True,
        )
        if result.upserted_id is not None:
            inserted += 1
    return inserted


def _opaque_ref(seed_id):
    """Deterministic opaque donor reference derived from the seed id.

    Stable across calls (so repeated queries show the same token) without ever
    exposing PHI. Used by the in-memory vault fallback.
    """
    return "donor_" + hashlib.sha256(seed_id.encode("utf-8")).hexdigest()[:16]


def _inmemory_donors(compatible):
    """In-memory PHI lookup used when pymongo/Mongo is unavailable.

    Returns ONLY opaque tokens + blood types — the PHI fields in ``_DEMO_DONORS``
    (name/phone/email/mrn) are never included, mirroring the Mongo projection so
    the privacy guarantee is identical regardless of backend.
    """
    return [
        {"donor_ref": _opaque_ref(d["seed_id"]), "blood_type": d["blood_type"]}
        for d in _DEMO_DONORS
        if d["blood_type"] in compatible
    ]


def find_eligible_donors(text):
    """Resolve a chat request to eligible donor refs (opaque tokens only).

    Returns a dict describing the outcome. The ``donors`` list contains ONLY
    ``{"donor_ref", "blood_type"}`` — never any PHI. Prefers the live Mongo PHI
    vault when pymongo + ``MONGODB_URI`` are available; otherwise (e.g. hosted
    Agentverse runtimes without pymongo, or an unreachable/firewalled DB) it
    transparently falls back to an in-memory vault so the agent always answers.
    """
    blood_type = parse_blood_type(text)
    if blood_type is None:
        return {"ok": False, "reason": "no_blood_type"}

    compatible = DONOR_COMPATIBILITY[blood_type]

    # Prefer the live PHI vault (Mongo) when it's actually usable.
    if _HAS_PYMONGO and _mongo_uri():
        try:
            client, collection = _open_collection()
            try:
                seeded = seed_demo_donors(collection)
                cursor = collection.find(
                    {"blood_type": {"$in": compatible}},
                    # Projection EXCLUDES the ``phi`` sub-document — PHI never leaves Mongo.
                    {"_id": 0, "donor_ref": 1, "blood_type": 1},
                )
                donors = [
                    {"donor_ref": doc["donor_ref"], "blood_type": doc["blood_type"]}
                    for doc in cursor
                    if doc.get("donor_ref")
                ]
            finally:
                client.close()
            return {
                "ok": True,
                "blood_type": blood_type,
                "compatible": compatible,
                "donors": donors,
                "seeded": seeded,
                "backend": "mongo",
            }
        except Exception:  # noqa: BLE001 - any DB error -> fall back to in-memory
            pass

    # Fallback: in-memory vault (no pymongo, no URI, or DB unreachable).
    return {
        "ok": True,
        "blood_type": blood_type,
        "compatible": compatible,
        "donors": _inmemory_donors(compatible),
        "seeded": 0,
        "backend": "memory",
    }


def format_reply(result):
    """Turn a ``find_eligible_donors`` result into a chat reply string."""
    if not result.get("ok"):
        reason = result.get("reason")
        if reason == "no_blood_type":
            return (
                "I couldn't find a blood type in that request. Try something like "
                '"find eligible donors for A-".'
            )
        if reason == "no_mongo":
            return (
                "PHI vault is not configured (MONGODB_URI is unset), so I can't "
                "look up donors right now."
            )
        return "Sorry, I couldn't process that PHI request."

    blood_type = result["blood_type"]
    compatible = ", ".join(result["compatible"])
    donors = result["donors"]
    if not donors:
        return (
            f"No eligible donors found for {blood_type} "
            f"(compatible donor types: {compatible})."
        )

    refs = ", ".join(d["donor_ref"] for d in donors)
    return (
        f"Found {len(donors)} eligible donor(s) for {blood_type} "
        f"(compatible donor types: {compatible}): {refs}. "
        "These are opaque reference tokens — raw PHI never leaves the vault."
    )


def handle_chat_text(text):
    """Top-level testable chat handler: text in, reply text out."""
    return format_reply(find_eligible_donors(text))


# --------------------------------------------------------------------------- #
# The single hosted uAgent + Chat Protocol
# --------------------------------------------------------------------------- #

agent = Agent()

chat_proto = Protocol(spec=chat_protocol_spec)


def _create_text_chat(text):
    """Build a ChatMessage reply with a single text block + end-of-session."""
    return ChatMessage(
        timestamp=datetime.now(timezone.utc),
        msg_id=uuid4(),
        content=[TextContent(type="text", text=text), EndSessionContent(type="end-session")],
    )


@chat_proto.on_message(ChatMessage)
async def handle_chat(ctx: Context, sender: str, msg: ChatMessage):
    # Acknowledge receipt immediately.
    await ctx.send(
        sender,
        ChatAcknowledgement(timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id),
    )

    # Collect inbound text chunks.
    text = ""
    for item in msg.content:
        if isinstance(item, TextContent):
            text += item.text

    # NOTE: we deliberately log only the request text and counts — never PHI.
    ctx.logger.info(f"[PHI/HIPAA] chat from {sender}: {text!r}")

    try:
        result = find_eligible_donors(text)
        reply = format_reply(result)
        if result.get("ok"):
            # Log opaque refs + counts ONLY (no names/contacts/MRNs).
            ctx.logger.info(
                f"[PHI/HIPAA] {result['blood_type']} -> {len(result['donors'])} donor refs "
                f"{[d['donor_ref'] for d in result['donors']]}"
            )
        # Persist a little state in ctx.storage (hosted globals reset per call).
        queries = int(ctx.storage.get("queries") or 0) + 1
        ctx.storage.set("queries", queries)
    except Exception as err:  # pragma: no cover - defensive boundary
        ctx.logger.error(f"[PHI/HIPAA] handler error: {err}")
        reply = "The PHI vault hit an internal error processing that request. Please retry."

    await ctx.send(sender, _create_text_chat(reply))


@chat_proto.on_message(ChatAcknowledgement)
async def handle_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
    ctx.logger.info(f"[PHI/HIPAA] ack from {sender}: {msg.acknowledged_msg_id}")


@agent.on_event("startup")
async def on_startup(ctx: Context):
    ctx.logger.info(f"[PHI/HIPAA] agent ready at {agent.address}")
    if _HAS_PYMONGO and _mongo_uri():
        ctx.logger.info(
            f"[PHI/HIPAA] live Mongo PHI vault db={_db_name()} collection={_collection_name()}"
        )
    else:
        why = "pymongo unavailable" if not _HAS_PYMONGO else "MONGODB_URI unset"
        ctx.logger.info(
            f"[PHI/HIPAA] using in-memory PHI vault ({why}) — opaque tokens only, no PHI exposed"
        )


agent.include(chat_proto, publish_manifest=True)


if __name__ == "__main__":
    agent.run()
