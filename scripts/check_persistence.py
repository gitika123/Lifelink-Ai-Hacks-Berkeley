"""Verify the active LifeLink persistence backend end-to-end.

Standalone smoke test that:

* loads the repo-root ``.env`` (so a real ``MONGODB_URI`` is picked up),
* prints the active backend (``get_database().backend``),
* runs ``ping()`` to confirm the backend is reachable,
* writes a tiny document through the repository layer and reads it back to
  prove writes/reads work against whatever backend is active (Atlas when
  ``MONGODB_URI`` is set, else the JSON dry-run store),
* prints a clear PASS/FAIL summary.

Usage:
    python scripts/check_persistence.py

Exits non-zero on any failure. If ``MONGODB_URI`` is set but ``pymongo`` is not
installed, prints the exact install command and exits non-zero without a raw
traceback.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.runtime import load_env  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

from lifelink.domain.models import Hospital  # noqa: E402
from lifelink.persistence import build_repositories, get_database  # noqa: E402

SEPARATOR = "=" * 72
PROBE_HOSPITAL_ID = "probe-hospital"


def _fail(message: str) -> int:
    print(f"[check] FAIL: {message}")
    print(SEPARATOR)
    return 1


def main() -> int:
    load_env(verbose=True)

    uri = os.environ.get("MONGODB_URI", "").strip()
    if uri:
        try:
            import pymongo  # noqa: F401
        except ImportError:
            print(SEPARATOR)
            print("[check] MONGODB_URI is set but pymongo is not installed.")
            print('[check] Install it with:  pip install "pymongo[srv]"')
            print(SEPARATOR)
            return 1

    print(SEPARATOR)
    print("LifeLink — persistence backend verifier")
    print(SEPARATOR)

    try:
        db = get_database()
    except Exception as exc:  # pragma: no cover - defensive
        return _fail(f"get_database() raised: {exc}")

    print(f"[check] backend = {db.backend}")

    # 1) ping
    try:
        ok = db.ping()
    except Exception as exc:
        return _fail(f"ping() raised: {exc}")
    if not ok:
        return _fail("ping() returned False")
    print(f"[check] ping          -> PASS ({db.backend})")

    # 2) round-trip write/read through the repository layer
    try:
        repos = build_repositories(db)
        hospital = Hospital(
            id=PROBE_HOSPITAL_ID,
            name="Persistence Probe Hospital",
            location="verifier",
        )
        repos.hospitals.replace(hospital)
        fetched = repos.hospitals.get(PROBE_HOSPITAL_ID)
    except Exception as exc:
        return _fail(f"round-trip raised: {exc}")

    if fetched is None:
        return _fail("round-trip read returned None after write")
    if fetched.id != PROBE_HOSPITAL_ID or fetched.name != hospital.name:
        return _fail(
            f"round-trip mismatch: got id={fetched.id!r} name={fetched.name!r}"
        )
    print(f"[check] round-trip    -> PASS (hospital {fetched.id!r} read back)")

    # 3) cleanup the probe doc so the verifier is repeatable
    try:
        repos.hospitals.delete(PROBE_HOSPITAL_ID)
    except Exception as exc:  # pragma: no cover - defensive
        return _fail(f"cleanup raised: {exc}")

    print(SEPARATOR)
    print(f"[check] SUMMARY: backend={db.backend} ping=PASS round-trip=PASS")
    print(SEPARATOR)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
