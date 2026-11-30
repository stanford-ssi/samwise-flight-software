import base64
import sqlite3
import time
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from ground_station.intake import create_intake_router
from ground_station.receptions import Reception, ReceptionConflictError, ReceptionStore

_TINYGS_HEADERS = {"Authorization": "Bearer tinygs-secret"}
_MERRY_HEADERS = {"Authorization": "Bearer merry-secret"}
_PIPPIN_HEADERS = {"Authorization": "Bearer pippin-secret"}
_TINYGS_PACKET = {
    "id": "tinygs-example-1",
    "satellite": "SAMWISE-test",
    "serverTime": 1_736_873_500_552,
    "raw": "AAH/",
    "station": "station-a",
    "rssi": -105,
    "snr": 7.25,
    "crc_error": False,
    "stationNumber": 2,
}
_PI_PACKET = {
    "id": "pi-example-1",
    "received_at": 1_736_873_500.552,
    "raw": "AAH/",
    "framing": "length-prefixed",
    "crc_ok": False,
}


def _client(submit, **settings):
    app = FastAPI()
    app.include_router(create_intake_router(submit, **settings))
    return TestClient(app)


@pytest.fixture
def submit():
    return AsyncMock(return_value=({"receipt_id": 13}, True))


@pytest.fixture
def intake(submit):
    return _client(
        submit,
        tinygs_mission="SAMWISE-test",
        tinygs_token="tinygs-secret",
        tinygs_framing="radiohead",
        pi_tokens={"merry": "merry-secret", "pippin": "pippin-secret"},
    )


def test_tinygs_normalizes_milliseconds_and_raw_bytes(intake, submit):
    response = intake.post("/ingest/tinygs", json=_TINYGS_PACKET, headers=_TINYGS_HEADERS)

    assert response.status_code == 201
    assert response.json() == {"receipt_id": 13, "created": True}
    submit.assert_awaited_once_with(
        Reception(
            source="tinygs",
            event_id="tinygs-example-1",
            received_at=1_736_873_500.552,
            raw=b"\x00\x01\xff",
            station="station-a",
            rssi=-105.0,
            snr=7.25,
            framing="radiohead",
            framing_from_source=False,
            crc_ok=True,
        )
    )


def test_tinygs_retry_survives_a_collector_framing_change(tmp_path):
    store = ReceptionStore(tmp_path / "retry.sqlite3")
    store.initialize()

    async def submit(reception):
        return store.add(reception)

    settings = {"tinygs_mission": "SAMWISE-test", "tinygs_token": "tinygs-secret"}
    unconfigured = _client(submit, **settings)
    original = unconfigured.post("/ingest/tinygs", json=_TINYGS_PACKET, headers=_TINYGS_HEADERS)
    assert original.status_code == 201
    stored = store.recent()[0]

    configured = _client(submit, tinygs_framing="radiohead", **settings)
    retry = configured.post("/ingest/tinygs", json=_TINYGS_PACKET, headers=_TINYGS_HEADERS)
    assert retry.status_code == 200
    assert retry.json() == {"receipt_id": original.json()["receipt_id"], "created": False}
    assert store.recent() == [stored]
    assert stored["framing"] is None

    different_crc = {**_TINYGS_PACKET, "crc_error": True}
    conflict = configured.post("/ingest/tinygs", json=different_crc, headers=_TINYGS_HEADERS)
    assert conflict.status_code == 409


@pytest.mark.parametrize("future_seconds, expected", [(240, 201), (360, 422)])
@pytest.mark.parametrize(
    ("endpoint", "headers", "body", "clock_key", "clock_multiplier"),
    [
        ("/ingest/tinygs", _TINYGS_HEADERS, _TINYGS_PACKET, "serverTime", 1000),
        ("/ingest/pi/merry", _MERRY_HEADERS, _PI_PACKET, "received_at", 1),
    ],
)
def test_intake_bounds_receive_clock_skew(
    intake, submit, endpoint, headers, body, clock_key, clock_multiplier, future_seconds, expected
):
    packet = {**body, clock_key: int((time.time() + future_seconds) * clock_multiplier)}
    response = intake.post(endpoint, json=packet, headers=headers)

    assert response.status_code == expected
    if expected == 422:
        assert "five minutes" in response.json()["detail"]
        submit.assert_not_awaited()
    else:
        submit.assert_awaited_once()


def test_unconfirmed_framing_and_station_remain_unset(submit):
    client = _client(submit, tinygs_mission="SAMWISE-test", tinygs_token="tinygs-secret")
    packet = {key: _TINYGS_PACKET[key] for key in ("id", "satellite", "serverTime", "raw")}
    packet["stationNumber"] = 3

    assert client.post("/ingest/tinygs", json=packet, headers=_TINYGS_HEADERS).status_code == 201

    reception = submit.await_args.args[0]
    assert reception.framing is None
    assert reception.station is None
    assert reception.crc_ok is None


@pytest.mark.parametrize(
    ("station", "headers"), [("merry", _MERRY_HEADERS), ("pippin", _PIPPIN_HEADERS)]
)
def test_pi_intake_sets_source_from_authenticated_route(intake, submit, station, headers):
    response = intake.post(f"/ingest/pi/{station}", json=_PI_PACKET, headers=headers)

    assert response.status_code == 201
    submit.assert_awaited_once_with(
        Reception(
            source="pi",
            event_id="pi-example-1",
            received_at=1_736_873_500.552,
            raw=b"\x00\x01\xff",
            station=station,
            framing="length-prefixed",
            crc_ok=False,
        )
    )


@pytest.mark.parametrize("path", ["/ingest/tinygs", "/ingest/pi/merry", "/ingest/pi/pippin"])
def test_intake_disabled_without_tokens(submit, path):
    assert _client(submit).post(path, json={}).status_code == 404
    submit.assert_not_awaited()


def test_credentials_are_scoped_to_one_intake(intake, submit):
    assert intake.post("/ingest/tinygs").status_code == 401
    denied = intake.post("/ingest/pi/pippin", headers=_MERRY_HEADERS)
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"] == "Bearer"
    assert intake.post("/ingest/pi/merry", headers=_TINYGS_HEADERS).status_code == 401
    assert intake.post("/ingest/pi/unknown", headers=_PIPPIN_HEADERS).status_code == 404
    assert (
        intake.post(
            "/ingest/tinygs",
            headers=[("Authorization", "Bearer tinygs-secret"), ("Authorization", "Bearer bad")],
        ).status_code
        == 401
    )
    submit.assert_not_awaited()


@pytest.mark.parametrize(
    "change",
    [
        {"satellite": "another-mission"},
        {"id": "   "},
        {"id": 123},
        {"serverTime": "1736873500552"},
        {"raw": "bad base64!"},
        {"raw": "AAH/\n"},
        {"raw": base64.b64encode(bytes(4097)).decode()},
        {"crc_error": "false"},
    ],
)
def test_tinygs_rejects_wrong_mission_and_invalid_envelopes(intake, submit, change):
    packet = _TINYGS_PACKET | change

    assert intake.post("/ingest/tinygs", json=packet, headers=_TINYGS_HEADERS).status_code == 422
    submit.assert_not_awaited()


def test_pi_metadata_is_strict_and_cannot_spoof_station(intake, submit):
    for change in ({"received_at": True}, {"framing": "guess"}, {"station": "pippin"}):
        response = intake.post("/ingest/pi/merry", json=_PI_PACKET | change, headers=_MERRY_HEADERS)
        assert response.status_code == 422
    response = intake.post(
        "/ingest/pi/merry",
        content='{"id":"test","received_at":1,"raw":"AAH/","rssi":NaN}',
        headers=_MERRY_HEADERS | {"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    submit.assert_not_awaited()


def test_stream_limit_applies_without_content_length(intake, submit):
    response = intake.post(
        "/ingest/tinygs",
        content=iter([b"{" + b" " * 8191, b" " * 8192, b"}"]),
        headers=_TINYGS_HEADERS | {"Content-Type": "application/json"},
    )

    assert response.status_code == 413
    submit.assert_not_awaited()


def test_json_body_required(intake, submit):
    assert intake.post("/ingest/tinygs", content="{}", headers=_TINYGS_HEADERS).status_code == 415
    assert (
        intake.post(
            "/ingest/tinygs",
            content="{",
            headers=_TINYGS_HEADERS | {"Content-Type": "application/json; charset=utf-8"},
        ).status_code
        == 422
    )
    submit.assert_not_awaited()


def test_only_committed_packets_are_acknowledged(intake, submit):
    submit.side_effect = [
        ({"receipt_id": 13}, False),
        ReceptionConflictError("different bytes"),
        sqlite3.OperationalError("database unavailable"),
    ]

    retry, conflict, failure = [
        intake.post("/ingest/tinygs", json=_TINYGS_PACKET, headers=_TINYGS_HEADERS)
        for _ in range(3)
    ]
    assert retry.status_code == 200
    assert retry.json() == {"receipt_id": 13, "created": False}
    assert conflict.status_code == 409
    assert failure.status_code == 503


@pytest.mark.parametrize(
    "configuration",
    [
        {"tinygs_token": "missing-mission"},
        {"tinygs_framing": "guess"},
        {"pi_tokens": {"unknown": "token"}},
        {"pi_tokens": {"merry": "shared", "pippin": "shared"}},
    ],
)
def test_misconfigured_intake_fails_at_startup(submit, configuration):
    with pytest.raises(ValueError):
        _client(submit, **configuration)
