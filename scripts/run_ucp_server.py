"""Start the LifeLink UCP merchant service (Issue 025).

A standalone stdlib HTTP service, fully decoupled from the uAgents bureau: it
exposes blood-unit procurement as a real UCP merchant (discovery + checkout +
orders) and settles completed checkouts in FET via ``get_fet_ledger()``. Killing
or restarting it never affects agent execution.

Usage:
    python scripts/run_ucp_server.py [--host 127.0.0.1] [--port 8090] [--cors-origin *]
                                     [--merchant-id ucp-merchant-lifelink]

Environment:
    MONGODB_URI / MONGODB_DB / LIFELINK_DRYRUN_PATH — selects the same store
        the agents write to.
    LIFELINK_UCP_AUTH_SECRET — bearer-token signing secret (defaults to a dev
        secret; the server prints a ready-made demo token on startup).
    FET_MNEMONIC — when set (with cosmpy installed), completion settles real
        on-chain FET on the dorado-1 testnet; otherwise the labeled-simulated
        fallback is used (Issue 012 pattern).
    LIFELINK_UCP_FET_PRICE_PER_UNIT — per-unit FET price for the catalog.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.ucp.api import (  # noqa: E402
    DEFAULT_CORS_ORIGIN,
    DEFAULT_HOST,
    DEFAULT_PORT,
    serve,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="LifeLink UCP merchant service")
    parser.add_argument(
        "--host", default=DEFAULT_HOST, help=f"bind host (default {DEFAULT_HOST})"
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"bind port (default {DEFAULT_PORT})"
    )
    parser.add_argument(
        "--cors-origin",
        default=DEFAULT_CORS_ORIGIN,
        help=f"CORS Access-Control-Allow-Origin value (default {DEFAULT_CORS_ORIGIN})",
    )
    parser.add_argument(
        "--merchant-id",
        default="ucp-merchant-lifelink",
        help="UCP merchant id advertised in the discovery profile",
    )
    args = parser.parse_args()

    serve(host=args.host, port=args.port, cors_origin=args.cors_origin)


if __name__ == "__main__":
    main()
