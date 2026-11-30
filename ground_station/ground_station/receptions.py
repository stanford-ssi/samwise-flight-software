"""Normalize and store received telemetry on the ground station server."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ground_station.models import BeaconData

Framing = Literal["radiohead", "length-prefixed", "beacon-content"]
DecodeStatus = Literal["decoded", "unknown", "invalid"]
_MAX_FUTURE_SKEW_SECONDS = 5 * 60

_RADIOHEAD_HEADER_SIZE = 4
_BEACON_STATS_SIZE = 53
_BASE_ADCS_SIZE = 25
_ADCS_QUATERNION_END = 20
_ADCS_DIAGNOSTICS_SIZE = 52
_CALLSIGN_SIZE = 7
_DEFAULT_CALLSIGNS = frozenset((b"KC3WNY", b"TEMPCS"))


def validate_receive_time(received_at: float) -> None:
    """Check a timestamp supplied by an external sender or replay operator."""
    if not math.isfinite(received_at) or received_at <= 0:
        raise ValueError("received_at must be a positive UTC epoch timestamp")
    if received_at > time.time() + _MAX_FUTURE_SKEW_SECONDS:
        raise ValueError("received_at cannot be more than five minutes in the future")


@dataclass(frozen=True, slots=True)
class Reception:
    """One observation of a packet at one station, with its original bytes."""

    source: str
    event_id: str
    raw: bytes | None
    received_at: float
    station: str | None = None
    rssi: float | None = None
    snr: float | None = None
    framing: Framing | None = None
    crc_ok: bool | None = None
    # Collector defaults may evolve without changing what the sender delivered.
    framing_from_source: bool = True

    def __post_init__(self):
        if not self.source.strip() or not self.event_id.strip():
            raise ValueError("source and event_id must be nonempty")
        if self.station is not None and not self.station.strip():
            raise ValueError("station must be nonempty when supplied")
        if self.framing not in (None, "radiohead", "length-prefixed", "beacon-content"):
            raise ValueError("unknown frame format")
        if self.raw is not None and not isinstance(self.raw, bytes):
            raise TypeError("raw must be bytes")
        if not math.isfinite(self.received_at):
            raise ValueError("received_at must be finite")
        if any(value is not None and not math.isfinite(value) for value in (self.rssi, self.snr)):
            raise ValueError("signal metadata must be finite")


class ReceptionConflictError(ValueError):
    """A source reused a reception identity for different data."""


def _decode_received_beacon(
    reception: Reception, callsigns: frozenset[bytes]
) -> tuple[BeaconData | None, DecodeStatus]:
    """Decode only frames matching the two fixture-backed SAMWISE beacon layouts."""
    if reception.crc_ok is False:
        return None, "invalid"
    if reception.raw is None or reception.framing is None:
        return None, "unknown"

    frame = reception.raw
    if reception.framing == "radiohead":
        frame = frame[_RADIOHEAD_HEADER_SIZE:]
    if reception.framing == "beacon-content":
        if not 1 <= len(frame) <= 255:
            return None, "invalid"
        frame = bytes([len(frame)]) + frame
    if not frame or frame[0] == 0 or frame[0] != len(frame) - 1:
        return None, "invalid"

    payload = frame[1:]
    state_end = payload.find(b"\x00")
    stats_end = state_end + 1 + _BEACON_STATS_SIZE
    adcs_size = len(payload) - stats_end - _CALLSIGN_SIZE
    if state_end <= 0 or adcs_size not in (
        _BASE_ADCS_SIZE,
        _BASE_ADCS_SIZE + _ADCS_DIAGNOSTICS_SIZE,
    ):
        return None, "unknown"

    callsign = payload[-_CALLSIGN_SIZE:-1]
    if payload[-1] != 0 or callsign not in callsigns:
        return None, "unknown"
    try:
        if not payload[:state_end].decode("utf-8").isprintable():
            return None, "invalid"
    except UnicodeDecodeError:
        return None, "invalid"

    from ground_station.protocol import decode_beacon_data

    if adcs_size > _BASE_ADCS_SIZE:
        # Main inserts 13 floats after the quaternion. Project onto the v2 fields
        # for the shared decoder while storing the original received bytes.
        diagnostics_start = stats_end + _ADCS_QUATERNION_END
        payload = (
            payload[:diagnostics_start] + payload[diagnostics_start + _ADCS_DIAGNOSTICS_SIZE :]
        )
        frame = bytes([len(payload)]) + payload
    beacon = decode_beacon_data(frame)
    if beacon.stats is None or beacon.adcs is None:
        return None, "invalid"
    adcs = beacon.adcs
    q = adcs.quaternion
    if not all(math.isfinite(value) for value in (adcs.angular_velocity, q.q0, q.q1, q.q2, q.q3)):
        return None, "invalid"

    return beacon, "decoded"


def _beacon_json(beacon: BeaconData | None) -> str:
    if beacon is None:
        return '{"state_name":null,"callsign":null,"stats":null,"adcs":null}'
    data = json.loads(beacon.model_dump_json(exclude={"raw_hex"}))
    if beacon.stats is not None:
        data["stats"]["device_status_flags"] = beacon.stats.device_status_flags
    return json.dumps(data, allow_nan=False)


def _record(row: sqlite3.Row) -> dict:
    return {
        **json.loads(row["beacon"]),
        "receipt_id": row["receipt_id"],
        "source": row["source"],
        "station": row["station"] or None,
        "event_id": row["event_id"],
        "timestamp": row["received_at"],
        "ingested_at": row["ingested_at"],
        "raw_hex": row["raw"].hex() if row["raw"] is not None else None,
        "rssi": row["rssi"],
        "snr": row["snr"],
        "framing": row["framing"],
        "crc_ok": bool(row["crc_ok"]) if row["crc_ok"] is not None else None,
        "decode_status": row["decode_status"],
    }


class ReceptionStore:
    """Durable packet history backed by a local SQLite file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if str(self.path) == ":memory:":
            raise ValueError("a file path is required for reception storage")
        configured = os.environ.get("SAMWISE_BEACON_CALLSIGNS")
        if not configured:
            self.callsigns = _DEFAULT_CALLSIGNS
        else:
            callsigns = [value.strip() for value in configured.split(",")]
            if any(not re.fullmatch(r"[A-Za-z0-9]{6}", callsign) for callsign in callsigns):
                raise ValueError(
                    "SAMWISE_BEACON_CALLSIGNS requires comma-delimited six-character callsigns"
                )
            self.callsigns = frozenset(callsign.upper().encode("ascii") for callsign in callsigns)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        schema = """
        CREATE TABLE IF NOT EXISTS receptions (
            receipt_id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            station TEXT NOT NULL,
            event_id TEXT NOT NULL,
            received_at REAL NOT NULL,
            ingested_at REAL NOT NULL,
            raw BLOB,
            framing TEXT,
            crc_ok INTEGER,
            rssi REAL,
            snr REAL,
            beacon TEXT NOT NULL,
            decode_status TEXT NOT NULL,
            UNIQUE (source, station, event_id)
        );
        CREATE INDEX IF NOT EXISTS receptions_by_time
            ON receptions (received_at DESC, receipt_id DESC);
        CREATE INDEX IF NOT EXISTS decoded_receptions_by_time
            ON receptions (received_at DESC, receipt_id DESC)
            WHERE decode_status = 'decoded';
        """
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL").fetchone()
            connection.executescript(schema)

    def add(self, reception: Reception, *, beacon: BeaconData | None = None) -> tuple[dict, bool]:
        """Commit a reception and return its record and whether it was newly inserted."""
        if beacon is None:
            beacon, status = _decode_received_beacon(reception, self.callsigns)
        else:
            status = "decoded"

        identity = (reception.source, reception.station or "", reception.event_id)
        fields = {
            "received_at": reception.received_at,
            "raw": reception.raw,
            "framing": reception.framing,
            "crc_ok": reception.crc_ok,
            "rssi": reception.rssi,
            "snr": reception.snr,
        }
        with closing(self._connect()) as connection, connection:
            inserted = (
                connection.execute(
                    """
                INSERT INTO receptions (
                    source, station, event_id, received_at, raw, framing, crc_ok, rssi, snr,
                    ingested_at, beacon, decode_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (source, station, event_id) DO NOTHING
                """,
                    (*identity, *fields.values(), time.time(), _beacon_json(beacon), status),
                ).rowcount
                == 1
            )
            row = connection.execute(
                "SELECT * FROM receptions WHERE source = ? AND station = ? AND event_id = ?",
                identity,
            ).fetchone()
            if not inserted and any(
                row[name] != value
                for name, value in fields.items()
                if name != "framing" or reception.framing_from_source
            ):
                raise ReceptionConflictError(
                    "reception identity was reused with different packet data"
                )
            return _record(row), inserted

    def recent(self, limit: int = 100, *, before: int | None = None) -> list[dict]:
        """Return a chronological page strictly older than the optional receipt ID."""
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        with closing(self._connect()) as connection:
            if before is None:
                rows = connection.execute(
                    "SELECT * FROM receptions ORDER BY received_at DESC, receipt_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                cursor = connection.execute(
                    "SELECT received_at FROM receptions WHERE receipt_id = ?", (before,)
                ).fetchone()
                if cursor is None:
                    raise KeyError(before)
                rows = connection.execute(
                    """
                    SELECT * FROM receptions WHERE (received_at, receipt_id) < (?, ?)
                    ORDER BY received_at DESC, receipt_id DESC LIMIT ?
                    """,
                    (cursor["received_at"], before, limit),
                ).fetchall()
        return [_record(row) for row in reversed(rows)]

    def latest_beacon(self) -> dict | None:
        """Return the most recent decoded beacon, regardless of the replay limit."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM receptions WHERE decode_status = 'decoded' "
                "ORDER BY received_at DESC, receipt_id DESC LIMIT 1"
            ).fetchone()
        return _record(row) if row is not None else None

    def summary(self) -> tuple[int, float | None]:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT COUNT(*), MAX(received_at) FROM receptions").fetchone()
        return row[0], row[1]
