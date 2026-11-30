"""Tests for shared reception decoding and durable history."""

import struct
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from ground_station.models import ADCSData, BeaconData, BeaconStats
from ground_station.receptions import Reception, ReceptionConflictError, ReceptionStore


@pytest.fixture
def content():
    return bytes.fromhex((Path(__file__).parent / "test_data" / "beacon_packet.hex").read_text())


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("SAMWISE_BEACON_CALLSIGNS", raising=False)
    store = ReceptionStore(tmp_path / "data" / "receptions.sqlite3")
    assert not store.path.exists()
    store.initialize()
    return store


@pytest.mark.parametrize("framing", ["beacon-content", "length-prefixed", "radiohead"])
def test_v2_beacon_decodes_and_preserves_original_bytes(store, content, framing):
    packet = {
        "beacon-content": content,
        "length-prefixed": bytes([len(content)]) + content,
        "radiohead": b"\xff\x72\x03\x00" + bytes([len(content)]) + content,
    }[framing]

    result, inserted = store.add(
        Reception("test", "sample-1", packet, 1700000000.5, "Merry", -115, 3.25, framing, True)
    )

    assert inserted
    assert result["receipt_id"] > 0
    assert result["source"] == "test"
    assert result["station"] == "Merry"
    assert result["raw_hex"] == packet.hex()
    assert result["timestamp"] == 1700000000.5
    assert result["rssi"] == -115
    assert result["snr"] == 3.25
    assert result["framing"] == framing
    assert result["crc_ok"] is True
    assert result["decode_status"] == "decoded"
    assert result["state_name"] == "mock_state beat cal!"
    assert result["stats"]["battery_voltage"] == 4000
    assert result["callsign"] == "KC3WNY"


def test_main_beacon_decodes_shared_fields_and_preserves_diagnostic_bytes(store):
    # Unmodified firmware-generated fixture from main at 21e7652a8157.
    content = bytes.fromhex(
        (Path(__file__).parent / "test_data" / "beacon_packet_main.hex").read_text()
    )
    frame = b"\xff\x72\x03\x00" + bytes([len(content)]) + content
    result, inserted = store.add(Reception("tinygs", "main", frame, 10.0, framing="radiohead"))
    assert inserted
    assert result["decode_status"] == "decoded"
    assert result["raw_hex"] == frame.hex()
    assert result["callsign"] == "TEMPCS"
    assert result["stats"]["battery_voltage"] == 4000
    assert result["adcs"]["quaternion"]["q3"] == pytest.approx(0.4)
    assert result["adcs"]["state"] == ord("A")
    assert result["adcs"]["boot_count"] == 42


def test_foreign_callsign_preserves_raw_without_replacing_latest_beacon(store, content):
    known, _ = store.add(Reception("pi", "known", content, 10.0, framing="beacon-content"))
    foreign_content = content[:-7] + b"K9AAAA\0"
    foreign, _ = store.add(
        Reception("pi", "foreign", foreign_content, 11.0, framing="beacon-content")
    )

    assert foreign["decode_status"] == "unknown"
    assert foreign["raw_hex"] == foreign_content.hex()
    assert store.latest_beacon() == known


def test_configured_callsigns_support_future_fixtures(tmp_path, monkeypatch, content):
    monkeypatch.setenv("SAMWISE_BEACON_CALLSIGNS", " k9aaaa , TEMPCS ")
    store = ReceptionStore(tmp_path / "custom.sqlite3")
    store.initialize()
    old, _ = store.add(Reception("pi", "old", content, 10.0, framing="beacon-content"))
    new_content = content[:-7] + b"K9AAAA\0"
    new, _ = store.add(Reception("pi", "new", new_content, 11.0, framing="beacon-content"))

    assert old["decode_status"] == "unknown"
    assert new["decode_status"] == "decoded"
    assert new["callsign"] == "K9AAAA"


@pytest.mark.parametrize("configuration", ["ABC", "\ufb03BCD"])
def test_incorrect_callsign_config_fails_clearly(tmp_path, monkeypatch, configuration):
    monkeypatch.setenv("SAMWISE_BEACON_CALLSIGNS", configuration)
    with pytest.raises(ValueError, match="SAMWISE_BEACON_CALLSIGNS"):
        ReceptionStore(tmp_path / "custom.sqlite3")


def test_retry_preserves_receive_and_ingest_identity_across_reopen(store, content):
    reception = Reception("tinygs", "one", content, 100.5, station="station-a")
    first, inserted = store.add(reception)
    assert inserted

    reopened = ReceptionStore(store.path)
    reopened.initialize()
    retry, inserted = reopened.add(reception)
    assert not inserted
    assert retry == first
    assert reopened.recent() == [first]
    assert reopened.summary() == (1, 100.5)

    second, inserted = reopened.add(replace(reception, station="station-b"))
    assert inserted
    third, inserted = reopened.add(replace(reception, source="merry"))
    assert inserted
    assert len({first["receipt_id"], second["receipt_id"], third["receipt_id"]}) == 3
    assert reopened.summary() == (3, 100.5)


def test_conflicting_reuse_does_not_replace_original(store):
    reception = Reception("tinygs", "one", b"frame", 100.5)
    original, _ = store.add(reception)
    with pytest.raises(ReceptionConflictError):
        store.add(replace(reception, raw=b"changed"))
    with pytest.raises(ReceptionConflictError):
        store.add(replace(reception, received_at=101.5))
    with pytest.raises(ReceptionConflictError):
        store.add(replace(reception, framing="beacon-content"))
    assert store.recent() == [original]


def test_concurrent_retries_create_one_record(store):
    reception = Reception("pippin", "duplicate", b"same", 101.5)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(store.add, [reception] * 12))
    assert sum(inserted for _, inserted in results) == 1
    assert len({result["receipt_id"] for result, _ in results}) == 1
    assert store.summary() == (1, 101.5)


def test_recent_uses_receive_time_then_receipt_identity(store):
    for name, timestamp in [("first", 5.0), ("oldest", 1.0), ("second", 5.0), ("latest", 7.0)]:
        store.add(Reception("merry", name, b"x", timestamp))

    assert store.recent(0) == []
    assert [item["event_id"] for item in store.recent(3)] == ["first", "second", "latest"]
    assert store.summary() == (4, 7.0)


def test_history_pages_by_receive_time_then_id(store):
    for name, timestamp in [("first-tie", 5.0), ("latest", 7.0), ("second-tie", 5.0)]:
        store.add(Reception("merry", name, b"x", timestamp))

    latest_page = store.recent(2)
    assert [item["event_id"] for item in latest_page] == ["second-tie", "latest"]

    # The oldest reception arrived after the newest page had been read.
    store.add(Reception("merry", "oldest", b"x", 1.0))
    older_page = store.recent(2, before=latest_page[0]["receipt_id"])
    assert [item["event_id"] for item in older_page] == ["oldest", "first-tie"]
    assert store.recent(2, before=older_page[0]["receipt_id"]) == []


def test_history_rejects_unknown_cursor(store):
    with pytest.raises(KeyError):
        store.recent(10, before=1234)


def test_latest_beacon_uses_receive_time_and_outlives_the_replay_window(store, content):
    assert store.latest_beacon() is None
    first = Reception("tinygs", "first", content, 2.0, framing="beacon-content")
    store.add(first)
    latest, _ = store.add(replace(first, event_id="later-at-same-time"))
    store.add(replace(first, event_id="oldest", received_at=1.0))

    for event_number in range(101):
        store.add(Reception("merry", str(event_number), b"x", 3.0 + event_number))

    assert latest not in store.recent()
    assert store.latest_beacon() == latest


@pytest.mark.parametrize(
    ("raw", "framing", "crc_ok", "expected"),
    [
        (b"\x01x", None, None, "unknown"),
        (b"\x01x", "length-prefixed", None, "unknown"),
        (b"\x02x", "length-prefixed", None, "invalid"),
        (b"\x01x", "radiohead", None, "invalid"),
        (b"", "beacon-content", None, "invalid"),
        (b"x" * 256, "beacon-content", None, "invalid"),
        (b"\x01x", None, False, "invalid"),
    ],
)
def test_unrecognized_or_invalid_payload_retains_raw(store, raw, framing, crc_ok, expected):
    result, _ = store.add(Reception("tinygs", "one", raw, 10.0, framing=framing, crc_ok=crc_ok))
    assert result["decode_status"] == expected
    assert result["raw_hex"] == raw.hex()
    assert result["stats"] is None
    assert result["adcs"] is None


def test_beacon_with_nonfinite_float_is_retained_without_invalid_json(store, content):
    adcs_start = content.index(b"\0") + 1 + 53
    packet = content[:adcs_start] + struct.pack("<f", float("nan")) + content[adcs_start + 4 :]
    result, _ = store.add(Reception("tinygs", "one", packet, 10.0, framing="beacon-content"))
    assert result["decode_status"] == "invalid"
    assert result["raw_hex"] == packet.hex()
    assert result["adcs"] is None


def test_predecoded_local_beacon_preserves_legacy_fields(store):
    local = BeaconData(
        state_name="local",
        stats=BeaconStats(device_status=2),
        adcs=ADCSData(angular_velocity=float("inf")),
    )
    result, _ = store.add(Reception("local", "one", None, 10.0), beacon=local)
    assert result["decode_status"] == "decoded"
    assert result["raw_hex"] is None
    assert result["stats"]["device_status_flags"] == ["solar_charge"]
    assert result["adcs"]["angular_velocity"] is None
