"""Issue 036 — LLM Mode Flags + Mock-LLM Test Harness.

A single, consistent way to toggle LLM mode (globally + per agent), and a
reusable mock-LLM harness so the whole suite stays green, deterministic, and
offline.

Hard constraints (see Issue 036):

* With flags OFF (default), all existing tests pass unchanged.
* No live LLM call in the test suite; everything via the mock.
"""

from __future__ import annotations

import os


def _env_truthy(name: str, default: bool = False) -> bool:
    """Check if an environment variable is truthy.

    Truthy values are: ``"1"``, ``"true"``, ``"True"``, ``"yes"``, ``"YES"``.
    """
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    return value in {"1", "true", "True", "yes", "YES"}


def llm_agents_enabled() -> bool:
    """Check if LLM agents are globally enabled.

    Controlled by the ``LIFELINK_LLM_AGENTS`` environment variable.
    Defaults to ``False`` (off) for backward compatibility.
    """
    return _env_truthy("LIFELINK_LLM_AGENTS", default=False)


def llm_hospital_enabled() -> bool:
    """Check if the Hospital LLM agent is enabled.

    Controlled by the ``LIFELINK_LLM_HOSPITAL`` environment variable.
    Falls back to the global ``LIFELINK_LLM_AGENTS`` setting.
    """
    if "LIFELINK_LLM_HOSPITAL" in os.environ:
        return _env_truthy("LIFELINK_LLM_HOSPITAL")
    return llm_agents_enabled()


def llm_center_enabled() -> bool:
    """Check if the Center LLM agent is enabled.

    Controlled by the ``LIFELINK_LLM_CENTER`` environment variable.
    Falls back to the global ``LIFELINK_LLM_AGENTS`` setting.
    """
    if "LIFELINK_LLM_CENTER" in os.environ:
        return _env_truthy("LIFELINK_LLM_CENTER")
    return llm_agents_enabled()


def llm_donor_enabled() -> bool:
    """Check if the Donor LLM agent is enabled.

    Controlled by the ``LIFELINK_LLM_DONOR`` environment variable.
    Falls back to the global ``LIFELINK_LLM_AGENTS`` setting.
    """
    if "LIFELINK_LLM_DONOR" in os.environ:
        return _env_truthy("LIFELINK_LLM_DONOR")
    return llm_agents_enabled()


def llm_max_turns() -> int:
    """Get the maximum number of LLM turns per conversation.

    Controlled by the ``LIFELINK_LLM_MAX_TURNS`` environment variable.
    Defaults to 6.
    """
    try:
        return int(os.environ.get("LIFELINK_LLM_MAX_TURNS", "6"))
    except ValueError:
        return 6


def llm_timeout() -> float:
    """Get the LLM timeout in seconds.

    Controlled by the ``LIFELINK_LLM_TIMEOUT`` environment variable.
    Defaults to 30.0 seconds.
    """
    try:
        return float(os.environ.get("LIFELINK_LLM_TIMEOUT", "30.0"))
    except ValueError:
        return 30.0


def llm_token_budget() -> int | None:
    """Get the optional per-conversation token budget.

    Controlled by the ``LIFELINK_LLM_TOKEN_BUDGET`` environment variable.
    Returns ``None`` if not set (no budget enforcement).
    """
    try:
        value = os.environ.get("LIFELINK_LLM_TOKEN_BUDGET")
        return int(value) if value else None
    except ValueError:
        return None