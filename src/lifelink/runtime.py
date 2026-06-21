"""Runtime bootstrap helpers for LifeLink entrypoints.

``load_env()`` loads the repo-root ``.env`` into ``os.environ`` so that runtime
entrypoints (the ``scripts/`` runners and the agent launch paths) pick up real
credentials — Stripe, MongoDB, Agentverse, ASI:One.

IMPORTANT: this is intentionally NOT called on package import. Tests must stay
fully offline (they construct their own repos and never read ``.env``), so only
actual entrypoints call ``load_env()``.
"""

from __future__ import annotations

from pathlib import Path

# Repo root = .../src/lifelink/runtime.py -> parents[2]
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_PATH = _REPO_ROOT / ".env"

_loaded = False


def load_env(verbose: bool = False) -> bool:
    """Load the repo-root ``.env`` into the environment (idempotent).

    Returns True if a ``.env`` file was found and loaded, False otherwise.
    Safe to call multiple times; existing environment variables are not
    overridden. If ``python-dotenv`` is not installed this is a no-op.
    """
    global _loaded
    if _loaded:
        return True
    try:
        from dotenv import load_dotenv
    except ImportError:
        if verbose:
            print("  [runtime] python-dotenv not installed; skipping .env load")
        return False
    found = _ENV_PATH.exists()
    if found:
        # override=False: real environment variables win over .env values.
        load_dotenv(dotenv_path=str(_ENV_PATH), override=False)
        _loaded = True
        if verbose:
            print(f"  [runtime] loaded .env from {_ENV_PATH}")
    elif verbose:
        print(f"  [runtime] no .env found at {_ENV_PATH}")
    return found


def active_backends() -> dict[str, str]:
    """Return the currently selected backends (for diagnostics).

    Calls the same selectors the app uses, so this reflects exactly what a run
    would pick given the current environment.
    """
    from lifelink.adapters.payment_gateway import get_payment_gateway
    from lifelink.persistence.db import get_database

    return {
        "database": get_database().backend,
        "payments": get_payment_gateway().backend,
    }
