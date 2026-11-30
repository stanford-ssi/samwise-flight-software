"""Top-level entry point.

Run the radio server, a receive-only collector, or the legacy radio UI.

Usage:
    python -m ground_station           # Defaults to server
    python -m ground_station server
    python -m ground_station collector
    python -m ground_station code
    python -m ground_station replay tests/test_data/beacon_packet.hex
    python -m ground_station send-capture --help
"""

import sys

DEFAULT_MODE = "server"


def main():
    mode = sys.argv[1] if len(sys.argv) >= 2 else DEFAULT_MODE

    if mode in ("server", "collector"):
        from ground_station.server import run

        run(receive_only=mode == "collector")
    elif mode in ("replay", "send-capture"):
        from ground_station.captures import run_capture

        run_capture(mode, sys.argv[2:])
    elif mode == "code":
        from ground_station.code import main as code_main

        code_main()
    else:
        raise SystemExit(
            f"unknown mode: {mode!r} (expected server|collector|replay|send-capture|code)"
        )
