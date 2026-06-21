"""Google Calendar donor-invite helper (Lane: notify).

Creates a friendly "come donate" event on the operator's Google Calendar for a
donor (hypothetically ``donor-1``, tied to the operator's personal Google
Calendar via ``GOOGLE_*`` env keys). Like the rest of the repo, it is best-effort
and env-gated: missing credentials, a missing dependency, or a network error all
degrade to a clearly-labeled simulated result instead of raising.

The Sunday slot is a fixed demo choice: when ``when`` is not supplied we schedule
the *upcoming Sunday* at 10:00 local time for a 1-hour donation window.

Credential resolution (first that is present wins), all from ``GOOGLE_*`` env:

1. ``GOOGLE_OAUTH_ACCESS_TOKEN`` — a ready-to-use OAuth2 bearer token.
2. ``GOOGLE_SERVICE_ACCOUNT_FILE`` / ``GOOGLE_SERVICE_ACCOUNT_JSON`` — a service
   account (optionally impersonating ``GOOGLE_CALENDAR_DELEGATED_USER`` via
   domain-wide delegation), minted into a token with ``google-auth``.
3. ``GOOGLE_REFRESH_TOKEN`` + ``GOOGLE_CLIENT_ID`` + ``GOOGLE_CLIENT_SECRET`` —
   an installed-app refresh token, exchanged for an access token.

The event is created with a direct REST call to the Calendar API (via
``requests``), so the heavier ``google-api-python-client`` package is not
required.

This module also hosts the shared :func:`notify_donor`, which fans out to both
Slack (``agents.slack_notify_agent``) and Calendar and returns a short, skimmable
human status string.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
from dataclasses import dataclass

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"
# Default donor email for the hypothetical donor-1 (override via env).
DEFAULT_DONOR_EMAIL_ENV = "GOOGLE_DONOR_EMAIL"


@dataclass(frozen=True)
class CalendarResult:
    """Outcome of a calendar-invite attempt.

    Fields
    ------
    success
        ``True`` when an event was created (or simulated), ``False`` on real error.
    created
        ``True`` only when a real Google Calendar event was created (distinguishes
        a genuine create from the labeled simulated fallback).
    event_id
        The Google event id (or a ``sim_evt_*`` id for the fallback).
    html_link
        Link to the created event when available.
    when_iso
        RFC3339 start time used for the event.
    memo
        Human-readable note, suitable for chat narration.
    """

    success: bool
    created: bool
    event_id: str = ""
    html_link: str = ""
    when_iso: str = ""
    memo: str = ""


def _requests():
    """Lazy import so the module loads even without ``requests`` installed."""
    import requests  # noqa: PLC0415

    return requests


def upcoming_sunday(hour: int = 10) -> _dt.datetime:
    """Return the upcoming Sunday at ``hour`` o'clock, local time.

    Fixed demo choice. If today is Sunday we pick the *next* Sunday (7 days out)
    so the slot is always in the future.
    """
    now = _dt.datetime.now().astimezone()
    # Monday=0 ... Sunday=6
    days_ahead = (6 - now.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    target_date = (now + _dt.timedelta(days=days_ahead)).date()
    return _dt.datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        hour,
        0,
        0,
        tzinfo=now.tzinfo,
    )


def _resolve_access_token() -> tuple[str | None, str]:
    """Resolve a Google OAuth2 access token from ``GOOGLE_*`` env.

    Returns ``(token, memo)``. ``token`` is ``None`` when no credentials are
    available or token acquisition failed; ``memo`` explains why.
    """
    direct = os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN", "").strip()
    if direct:
        return direct, "using GOOGLE_OAUTH_ACCESS_TOKEN"

    sa_file = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
    sa_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if sa_file or sa_json:
        try:
            from google.auth.transport.requests import Request  # noqa: PLC0415
            from google.oauth2 import service_account  # noqa: PLC0415

            if sa_file:
                creds = service_account.Credentials.from_service_account_file(
                    sa_file, scopes=[CALENDAR_SCOPE]
                )
            else:
                info = json.loads(sa_json)
                creds = service_account.Credentials.from_service_account_info(
                    info, scopes=[CALENDAR_SCOPE]
                )
            subject = os.environ.get("GOOGLE_CALENDAR_DELEGATED_USER", "").strip()
            if subject:
                creds = creds.with_subject(subject)
            creds.refresh(Request())
            return creds.token, "using GOOGLE service account"
        except Exception as exc:  # best-effort
            return None, f"service-account token error: {exc}"

    refresh_token = os.environ.get("GOOGLE_REFRESH_TOKEN", "").strip()
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if refresh_token and client_id and client_secret:
        try:
            requests = _requests()
            resp = requests.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=10,
            )
            data = resp.json()
            token = data.get("access_token")
            if token:
                return token, "using GOOGLE refresh token"
            return None, f"refresh-token error: {data.get('error', 'no access_token')}"
        except Exception as exc:  # best-effort
            return None, f"refresh-token error: {exc}"

    return None, "no GOOGLE_* credentials configured"


def google_calendar_configured() -> bool:
    """True when at least one Google credential source is present in env."""
    keys = (
        "GOOGLE_OAUTH_ACCESS_TOKEN",
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "GOOGLE_SERVICE_ACCOUNT_JSON",
    )
    if any(os.environ.get(k, "").strip() for k in keys):
        return True
    return all(
        os.environ.get(k, "").strip()
        for k in ("GOOGLE_REFRESH_TOKEN", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")
    )


def create_donation_invite(
    donor_email: str,
    when: _dt.datetime | None = None,
) -> CalendarResult:
    """Create a 1-hour Google Calendar donation invite for ``donor_email``.

    ``when`` defaults to the upcoming Sunday at 10:00 local time (a fixed demo
    slot). Best-effort: any missing config / dependency / network error degrades
    to a clearly-labeled simulated result instead of raising.
    """
    start = when or upcoming_sunday()
    if start.tzinfo is None:
        start = start.astimezone()
    end = start + _dt.timedelta(hours=1)
    start_iso = start.isoformat()
    end_iso = end.isoformat()
    # Only an explicit IANA zone (e.g. "America/Los_Angeles") is a valid Calendar
    # `timeZone`. We otherwise omit it: the `dateTime` ISO strings already carry the
    # UTC offset, which Google accepts for single events. (str(tzinfo) on Windows
    # yields names like "Pacific Daylight Time", which the API rejects with HTTP 400.)
    timezone = os.environ.get("GOOGLE_CALENDAR_TIMEZONE", "").strip()
    calendar_id = os.environ.get("GOOGLE_CALENDAR_ID", "").strip() or "primary"

    summary = "LifeLink — Blood Donation \U0001fa78"
    description = (
        "Thank you for being a LifeLink donor! \U0001f499\n\n"
        "A patient nearby needs your blood type. We've held a 1-hour slot for "
        "you this Sunday. If it works, just accept this invite — see you there!"
    )

    if not google_calendar_configured():
        return CalendarResult(
            success=True,
            created=False,
            event_id=f"sim_evt_{donor_email}_{start_iso}",
            when_iso=start_iso,
            memo=(
                f"[SIMULATED] Calendar invite for {donor_email} on {start_iso} "
                "(no GOOGLE_* credentials configured)"
            ),
        )

    token, token_memo = _resolve_access_token()
    if not token:
        return CalendarResult(
            success=True,
            created=False,
            event_id=f"sim_evt_{donor_email}_{start_iso}",
            when_iso=start_iso,
            memo=f"[SIMULATED] Calendar invite for {donor_email} on {start_iso} ({token_memo})",
        )

    try:
        requests = _requests()
    except ImportError:
        return CalendarResult(
            success=True,
            created=False,
            event_id=f"sim_evt_{donor_email}_{start_iso}",
            when_iso=start_iso,
            memo=f"[SIMULATED] Calendar invite for {donor_email} on {start_iso} (requests not installed)",
        )

    start_obj = {"dateTime": start_iso}
    end_obj = {"dateTime": end_iso}
    if timezone:
        start_obj["timeZone"] = timezone
        end_obj["timeZone"] = timezone
    event = {
        "summary": summary,
        "description": description,
        "start": start_obj,
        "end": end_obj,
        "attendees": [{"email": donor_email}],
    }
    url = (
        f"https://www.googleapis.com/calendar/v3/calendars/{calendar_id}/events"
        "?sendUpdates=all"
    )
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=event,
            timeout=15,
        )
        if resp.status_code in (200, 201):
            data = resp.json()
            return CalendarResult(
                success=True,
                created=True,
                event_id=data.get("id", ""),
                html_link=data.get("htmlLink", ""),
                when_iso=start_iso,
                memo=f"Calendar invite created for {donor_email} on {start_iso} ({token_memo}).",
            )
        return CalendarResult(
            success=False,
            created=False,
            when_iso=start_iso,
            memo=f"Calendar API returned {resp.status_code}: {resp.text[:160]}",
        )
    except Exception as exc:  # best-effort
        return CalendarResult(
            success=False,
            created=False,
            when_iso=start_iso,
            memo=f"Calendar API error: {exc}",
        )


# --------------------------------------------------------------------------- #
# Shared fan-out: Slack + Calendar
# --------------------------------------------------------------------------- #


def _donor_email(donor_id: str) -> str:
    """Resolve the email for ``donor_id`` (env override, then a demo default)."""
    env_email = os.environ.get(DEFAULT_DONOR_EMAIL_ENV, "").strip()
    if env_email:
        return env_email
    # Per-donor override, e.g. GOOGLE_DONOR_EMAIL_DONOR_1.
    keyed = os.environ.get(
        f"GOOGLE_DONOR_EMAIL_{donor_id.upper().replace('-', '_')}", ""
    ).strip()
    if keyed:
        return keyed
    return f"{donor_id}@example.com"


def notify_donor(
    donor_id: str = "donor-1",
    when: _dt.datetime | None = None,
) -> str:
    """Notify a donor over Slack + Google Calendar; return a skimmable status.

    Fans out to :func:`agents.slack_notify_agent.notify_slack` and
    :func:`create_donation_invite`, then returns a short, emoji-friendly,
    human-readable summary of what was sent.
    """
    from agents.slack_notify_agent import notify_slack  # local import: avoid cycles

    slot = when or upcoming_sunday()
    slot_label = slot.strftime("%A %b %d, %I:%M %p").lstrip("0")
    email = _donor_email(donor_id)

    slack_text = (
        f":drop_of_blood: *LifeLink* — hey {donor_id}, a patient near you needs "
        f"your blood type. We've held a 1-hour slot *{slot_label}*. Free to help? "
        f":pray: We just sent a calendar invite to {email}."
    )
    slack = notify_slack(slack_text)
    cal = create_donation_invite(email, when=slot)

    slack_icon = "\u2705" if slack.sent else ("\U0001f7e1" if slack.success else "\u274c")
    cal_icon = "\u2705" if cal.created else ("\U0001f7e1" if cal.success else "\u274c")

    lines = [
        f"\U0001f4e3 Notified *{donor_id}* for a donation {slot_label}:",
        f"{slack_icon} Slack ({slack.transport}): {slack.memo}",
        f"{cal_icon} Calendar -> {email}: {cal.memo}",
    ]
    if cal.html_link:
        lines.append(f"\U0001f517 {cal.html_link}")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover - manual/live demo
    import sys

    from lifelink.runtime import load_env

    # Emoji-friendly output on Windows consoles (cp1252 can't encode emoji).
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    load_env()
    print(notify_donor("donor-1"))
