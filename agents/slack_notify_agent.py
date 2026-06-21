"""Slack donor-notify helper (Lane: notify).

A tiny, best-effort Slack notifier used to ping a donor (hypothetically
``donor-1``, tied to the operator's personal Slack via env keys). It mirrors the
repo's "runs without credentials" convention: every send is env-gated and wrapped
in ``try/except`` so the demo never hard-fails offline.

Two send paths, picked automatically:

* ``SLACK_WEBHOOK_URL`` — a Slack *incoming webhook*. We POST ``{"text": ...}``.
* ``SLACK_BOT_TOKEN`` + ``SLACK_CHANNEL`` — a Slack bot token used against
  ``chat.postMessage``.

If neither is configured (or ``requests`` is missing, or the network call fails)
we return a clearly-labeled simulated result instead of raising.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"


@dataclass(frozen=True)
class SlackResult:
    """Outcome of a Slack send.

    Fields
    ------
    success
        ``True`` when a message was sent (or simulated), ``False`` on real error.
    sent
        ``True`` only when a real Slack call succeeded (distinguishes a genuine
        send from the labeled simulated fallback).
    transport
        ``"webhook"`` / ``"bot"`` / ``"simulated"``.
    memo
        Human-readable note, suitable for chat narration.
    """

    success: bool
    sent: bool
    transport: str
    memo: str = ""


def slack_configured() -> bool:
    """True when either Slack transport has the env it needs."""
    if os.environ.get("SLACK_WEBHOOK_URL", "").strip():
        return True
    if os.environ.get("SLACK_BOT_TOKEN", "").strip():
        return True
    return False


def _requests():
    """Lazy import so the module loads even without ``requests`` installed."""
    import requests  # noqa: PLC0415

    return requests


def notify_slack(text: str) -> SlackResult:
    """Post ``text`` to Slack, best-effort.

    Tries the incoming webhook first (``SLACK_WEBHOOK_URL``), then a bot token
    (``SLACK_BOT_TOKEN`` + ``SLACK_CHANNEL``). Any missing config, missing
    dependency, or network error degrades to a labeled simulated result rather
    than raising.
    """
    webhook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    bot_token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    channel = os.environ.get("SLACK_CHANNEL", "").strip()

    if not webhook and not bot_token:
        return SlackResult(
            success=True,
            sent=False,
            transport="simulated",
            memo=f"[SIMULATED] Slack ping (no SLACK_WEBHOOK_URL / SLACK_BOT_TOKEN): {text}",
        )

    try:
        requests = _requests()
    except ImportError:
        return SlackResult(
            success=True,
            sent=False,
            transport="simulated",
            memo=f"[SIMULATED] Slack ping (requests not installed): {text}",
        )

    # Prefer the incoming webhook — simplest and needs no channel.
    if webhook:
        try:
            resp = requests.post(webhook, json={"text": text}, timeout=10)
            if resp.status_code == 200 and resp.text.strip() in {"ok", ""}:
                return SlackResult(
                    success=True,
                    sent=True,
                    transport="webhook",
                    memo="Slack message delivered via incoming webhook.",
                )
            return SlackResult(
                success=False,
                sent=False,
                transport="webhook",
                memo=f"Slack webhook returned {resp.status_code}: {resp.text[:120]}",
            )
        except Exception as exc:  # best-effort: never raise out of a notify
            return SlackResult(
                success=False,
                sent=False,
                transport="webhook",
                memo=f"Slack webhook error: {exc}",
            )

    # Fall back to a bot token + chat.postMessage.
    if not channel:
        return SlackResult(
            success=True,
            sent=False,
            transport="simulated",
            memo=f"[SIMULATED] Slack ping (SLACK_BOT_TOKEN set but no SLACK_CHANNEL): {text}",
        )
    try:
        resp = requests.post(
            SLACK_POST_MESSAGE_URL,
            headers={"Authorization": f"Bearer {bot_token}"},
            json={"channel": channel, "text": text},
            timeout=10,
        )
        data = resp.json()
        if data.get("ok"):
            return SlackResult(
                success=True,
                sent=True,
                transport="bot",
                memo=f"Slack message delivered to {channel} via chat.postMessage.",
            )
        return SlackResult(
            success=False,
            sent=False,
            transport="bot",
            memo=f"Slack chat.postMessage error: {data.get('error', 'unknown')}",
        )
    except Exception as exc:  # best-effort
        return SlackResult(
            success=False,
            sent=False,
            transport="bot",
            memo=f"Slack bot send error: {exc}",
        )


if __name__ == "__main__":  # pragma: no cover - manual/live demo
    import sys

    from lifelink.runtime import load_env

    # Emoji-friendly output on Windows consoles (cp1252 can't encode emoji).
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    load_env()
    result = notify_slack(
        ":drop_of_blood: LifeLink demo — donor-1, your help is needed this week. "
        "Are you free for a quick donation?"
    )
    print(f"configured={slack_configured()} transport={result.transport} "
          f"success={result.success} sent={result.sent}")
    print(result.memo)
