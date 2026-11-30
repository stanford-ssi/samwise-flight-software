"""Replay a hexadecimal capture locally or submit it from an SSI station."""

import argparse
import base64
import hashlib
import http.client
import json
import os
import sqlite3
from pathlib import Path
from typing import get_args
from urllib.parse import urlsplit

from ground_station.receptions import Framing, Reception, ReceptionStore, validate_receive_time

FRAMINGS = (*get_args(Framing), "unknown")
MAX_CAPTURE_BYTES = 4096
MAX_CAPTURE_TEXT = 4 * MAX_CAPTURE_BYTES


def run_capture(command: str, argv: list[str]):
    parser = argparse.ArgumentParser(prog=f"python -m ground_station {command}")
    parser.add_argument("capture", type=Path, help="file containing one hexadecimal frame")
    default_framing = "unknown" if command == "send-capture" else "beacon-content"
    parser.add_argument("--framing", choices=FRAMINGS, default=default_framing)
    parser.add_argument("--event-id", help="stable ID to use for retries")
    parser.add_argument(
        "--received-at", type=float, help="UTC epoch seconds (defaults to file mtime)"
    )
    if command == "send-capture":
        parser.add_argument("--station", required=True, choices=("merry", "pippin"))
        parser.add_argument("--url", required=True, help="collector base URL")
    else:
        parser.add_argument("--db", type=Path, help="override SAMWISE_RECEPTION_DB")

    args = parser.parse_args(argv)
    try:
        with args.capture.open(encoding="ascii") as capture:
            text = capture.read(MAX_CAPTURE_TEXT + 1)
            received_at = (
                args.received_at
                if args.received_at is not None
                else os.fstat(capture.fileno()).st_mtime
            )
        if len(text) > MAX_CAPTURE_TEXT:
            raise ValueError("capture hex text exceeds 16 KiB")
        raw = bytes.fromhex(text)
        if not 0 < len(raw) <= MAX_CAPTURE_BYTES:
            raise ValueError("the capture must contain between 1 and 4,096 bytes")
        validate_receive_time(received_at)
        framing = None if args.framing == "unknown" else args.framing
        if args.event_id is None:
            identity = f"{received_at}:{framing}:".encode() + raw
            event_id = hashlib.sha256(identity).hexdigest()
        else:
            event_id = args.event_id.strip()
            if not 1 <= len(event_id) <= 128:
                raise ValueError("event-id must contain between 1 and 128 characters")

        if command == "send-capture":
            result = _send_to_collector(args.url, args.station, event_id, raw, received_at, framing)
        else:
            store = ReceptionStore(
                args.db or os.environ.get("SAMWISE_RECEPTION_DB") or "logs/receptions.sqlite3"
            )
            store.initialize()
            record, created = store.add(
                Reception(
                    source="fixture",
                    event_id=event_id,
                    raw=raw,
                    received_at=received_at,
                    framing=framing,
                )
            )
            result = {
                "receipt_id": record["receipt_id"],
                "created": created,
                "decode_status": record["decode_status"],
            }
    except (OSError, ValueError, sqlite3.Error, http.client.HTTPException) as error:
        parser.exit(1, f"{command}: {error}\n")
    print(json.dumps(result))


def _send_to_collector(url, station, event_id, raw, received_at, framing):
    target = urlsplit(url)
    if (
        target.scheme not in ("http", "https")
        or not target.hostname
        or target.path not in ("", "/")
        or target.username is not None
        or target.query
        or target.fragment
    ):
        raise ValueError("use a collector base URL such as https://collector.example.org")
    if target.scheme == "http" and target.hostname not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("use HTTPS for a non-loopback collector")
    token = os.environ.get("SAMWISE_PI_TOKEN")
    if not token:
        raise ValueError("set SAMWISE_PI_TOKEN to the token for this station")

    connection_type = (
        http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_type(target.hostname, target.port, timeout=10)
    body = json.dumps(
        {
            "id": event_id,
            "received_at": received_at,
            "raw": base64.b64encode(raw).decode("ascii"),
            "framing": framing,
        }
    )
    try:
        connection.request(
            "POST",
            f"/ingest/pi/{station}",
            body,
            {"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        response = connection.getresponse()
        if response.status not in (200, 201):
            raise ValueError(f"collector returned HTTP {response.status}")
        reply = response.read(4097)
        if len(reply) > 4096:
            raise ValueError("collector returned an oversized receipt")
        receipt = json.loads(reply)
        receipt_id = receipt.get("receipt_id") if isinstance(receipt, dict) else None
        if (
            not isinstance(receipt_id, int)
            or isinstance(receipt_id, bool)
            or receipt_id <= 0
            or receipt.get("created") is not (response.status == 201)
        ):
            raise ValueError("collector returned an invalid reception receipt")
        return receipt
    finally:
        connection.close()
