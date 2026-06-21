"""Start the read-only LifeLink event stream API (Issue 013).

This service is fully decoupled from the uAgents bureau: it only reads the
append-only event log and streams it to the dashboard (Issue 014). Killing or
restarting it never affects agent execution.

Usage:
    python scripts/run_event_stream.py [--host 127.0.0.1] [--port 8088] [--cors-origin *]

Environment:
    MONGODB_URI / MONGODB_DB / LIFELINK_DRYRUN_PATH — selects the same store
        the agents write to (read-only here).
    LIFELINK_EVENT_STREAM_CORS_ORIGIN — default CORS origin if --cors-origin
        is not passed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.events.api import DEFAULT_CORS_ORIGIN, DEFAULT_HOST, DEFAULT_PORT, serve  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="LifeLink read-only event stream API")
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
    args = parser.parse_args()

    serve(host=args.host, port=args.port, cors_origin=args.cors_origin)


if __name__ == "__main__":
    main()
