"""Exercise packet intake, persistent history and the dashboard API together."""

import base64
import json
import os
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient

from ground_station.captures import run_capture
from ground_station.receptions import ReceptionStore
from ground_station.server import create_app

pytestmark = pytest.mark.integration

PROJECT = Path(__file__).resolve().parents[1]
FIXTURE = PROJECT / "tests" / "test_data" / "beacon_packet.hex"


@pytest.fixture
def collector_settings(monkeypatch, tmp_path):
    database = tmp_path / "receptions.sqlite3"
    settings = {
        "SAMWISE_RECEPTION_DB": str(database),
        "SAMWISE_TINYGS_TOKEN": "test-tinygs",
        "SAMWISE_TINYGS_MISSION": "samwise-integration-test",
        "SAMWISE_TINYGS_FRAMING": "beacon-content",
        "SAMWISE_MERRY_TOKEN": "test-merry",
        "SAMWISE_PIPPIN_TOKEN": "test-pippin",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    return database


def _pi_packet(event_id, raw, received_at, framing=None):
    return {
        "id": event_id,
        "received_at": received_at,
        "raw": base64.b64encode(raw).decode(),
        "framing": framing,
    }


def _post_pi(client, station, packet):
    return client.post(
        f"/ingest/pi/{station}",
        headers={"Authorization": f"Bearer test-{station}"},
        json=packet,
    )


def test_replay_and_mixed_sources_survive_collector_restart(collector_settings, tmp_path):
    raw = bytes.fromhex(FIXTURE.read_text())
    replay = subprocess.run(
        [
            sys.executable,
            "-m",
            "ground_station",
            "replay",
            str(FIXTURE),
            "--received-at",
            "1000",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(PROJECT), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert json.loads(replay.stdout.splitlines()[-1])["decode_status"] == "decoded"

    with TestClient(create_app(receive_only=True)) as client:
        status = client.get("/status").json()
        assert status["reception_count"] == 1
        assert status["commands_enabled"] is False
        assert client.post("/command/no-op").status_code == 503
        assert client.post("/command", json={"type": "payload-on"}).status_code == 503

        with client.websocket_connect("/ws") as socket:
            assert socket.receive_json()["source"] == "fixture"
            tinygs_delivery = {
                "id": "test-tinygs-packet",
                "satellite": "samwise-integration-test",
                "station": "network-station",
                "serverTime": 2_000_000,
                "raw": base64.b64encode(raw).decode(),
            }
            tinygs = client.post(
                "/ingest/tinygs",
                json=tinygs_delivery,
                headers={"Authorization": "Bearer test-tinygs"},
            )
            assert tinygs.status_code == 201
            live = socket.receive_json()
            assert live["receipt_id"] == tinygs.json()["receipt_id"]
            assert live["stats"]["battery_voltage"] == 4000
            assert live["raw_hex"] == raw.hex()

            merry_packet = _pi_packet("shared-id", raw, 3000, "beacon-content")
            merry = _post_pi(client, "merry", merry_packet)
            assert merry.status_code == 201
            assert socket.receive_json()["station"] == "merry"
            duplicate = _post_pi(client, "merry", merry_packet)
            assert duplicate.status_code == 200
            assert duplicate.json() == {"receipt_id": merry.json()["receipt_id"], "created": False}

            pippin = _post_pi(client, "pippin", merry_packet)
            assert pippin.status_code == 201
            assert pippin.json()["receipt_id"] != merry.json()["receipt_id"]
            assert socket.receive_json()["station"] == "pippin"

            unknown = _post_pi(client, "pippin", _pi_packet("unknown", b"unknown frame", 4000))
            assert unknown.status_code == 201
            last = socket.receive_json()
            assert last["decode_status"] == "unknown"
            assert last["raw_hex"] == b"unknown frame".hex()

    assert collector_settings.is_file()
    with TestClient(create_app(receive_only=True)) as restarted:
        history = restarted.get("/telemetry").json()
        assert [packet["source"] for packet in history] == ["fixture", "tinygs", "pi", "pi", "pi"]
        assert [packet["timestamp"] for packet in history] == [1000, 2000, 3000, 3000, 4000]
        page = restarted.get("/telemetry", params={"limit": 2}).json()
        assert page == history[3:]
        older = restarted.get(
            "/telemetry", params={"limit": 2, "before": page[0]["receipt_id"]}
        ).json()
        assert older == history[1:3]
        first = restarted.get("/telemetry", params={"before": older[0]["receipt_id"]}).json()
        assert first == history[:1]
        assert restarted.get("/telemetry", params={"before": first[0]["receipt_id"]}).json() == []
        assert restarted.get("/telemetry", params={"before": 999}).status_code == 404
        assert restarted.get("/telemetry", params={"limit": 101}).status_code == 422

        status = restarted.get("/status").json()
        assert (status["reception_count"], status["last_received_at"]) == (5, 4000)
        assert status["latest_beacon"]["station"] == "pippin"
        assert (status["packet_count"], status["last_seen"]) == (0, None)
        with restarted.websocket_connect("/ws") as reconnected:
            assert [reconnected.receive_json() for _ in history] == history


def test_commit_during_websocket_snapshot_is_sent_once(collector_settings, monkeypatch):
    started = Event()
    release = Event()
    recent = ReceptionStore.recent

    def paused_snapshot(store, limit):
        started.set()
        if not release.wait(timeout=5):
            raise RuntimeError("websocket snapshot was never released")
        return recent(store, limit)

    monkeypatch.setattr(ReceptionStore, "recent", paused_snapshot)
    with TestClient(create_app(receive_only=True)) as client, client.websocket_connect("/ws") as ws:
        try:
            assert started.wait(timeout=5)
            during = _post_pi(client, "merry", _pi_packet("during", b"frame", 1000))
            assert during.status_code == 201
        finally:
            release.set()
        assert ws.receive_json()["receipt_id"] == during.json()["receipt_id"]

        after = _post_pi(client, "merry", _pi_packet("after", b"frame", 2000))
        assert after.status_code == 201
        assert ws.receive_json()["receipt_id"] == after.json()["receipt_id"]


def test_station_capture_rejects_cleartext_remote_target(capsys, monkeypatch):
    monkeypatch.setenv("SAMWISE_PI_TOKEN", "test-token")
    with pytest.raises(SystemExit) as error:
        run_capture(
            "send-capture",
            [str(FIXTURE), "--station", "merry", "--url", "http://collector.example.org"],
        )
    assert error.value.code == 1
    assert "HTTPS for a non-loopback collector" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("status", "reply", "valid"),
    [
        (201, b'{"receipt_id": 17, "created": true}', True),
        (200, b'{"receipt_id": 17, "created": false}', True),
        (200, b'{"status": "ok"}', False),
        (201, b'{"receipt_id": 17, "created": false}', False),
        (201, b'{"receipt_id": true, "created": true}', False),
    ],
)
def test_station_capture_checks_the_collectors_receipt(status, reply, valid, capsys, monkeypatch):
    class Connection:
        def __init__(self, host, port, **kwargs):
            assert (host, port) == ("127.0.0.1", 8000)

        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/ingest/pi/merry")
            assert headers["Authorization"] == "Bearer test-token"
            assert base64.b64decode(json.loads(body)["raw"]) == bytes.fromhex(FIXTURE.read_text())

        def getresponse(self):
            response = BytesIO(reply)
            response.status = status
            return response

        def close(self):
            pass

    monkeypatch.setenv("SAMWISE_PI_TOKEN", "test-token")
    monkeypatch.setattr("ground_station.captures.http.client.HTTPConnection", Connection)
    args = [str(FIXTURE), "--station", "merry", "--url", "http://127.0.0.1:8000"]
    if valid:
        run_capture("send-capture", args)
        assert json.loads(capsys.readouterr().out) == json.loads(reply)
    else:
        with pytest.raises(SystemExit) as error:
            run_capture("send-capture", args)
        assert error.value.code == 1
        assert "invalid reception receipt" in capsys.readouterr().err


def test_replay_rejects_large_capture_text(tmp_path, capsys):
    capture = tmp_path / "large.hex"
    capture.write_bytes(b"aa " * 20_000)
    with pytest.raises(SystemExit) as error:
        run_capture("replay", [str(capture), "--db", str(tmp_path / "receptions.sqlite3")])
    assert error.value.code == 1
    assert "capture hex text exceeds 16 KiB" in capsys.readouterr().err


def test_replay_rejects_future_receive_time(tmp_path, capsys):
    database = tmp_path / "receptions.sqlite3"
    with pytest.raises(SystemExit) as error:
        run_capture(
            "replay",
            [
                str(FIXTURE),
                "--received-at",
                str(time.time() + 3600),
                "--db",
                str(database),
            ],
        )
    assert error.value.code == 1
    assert "future" in capsys.readouterr().err
    assert not database.exists()
