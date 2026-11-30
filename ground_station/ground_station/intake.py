"""HTTP adapters for external ground-station packet deliveries."""

import base64
import hmac
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, get_args

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, ValidationError

from ground_station.receptions import (
    Framing,
    Reception,
    ReceptionConflictError,
    validate_receive_time,
)

_MAX_REQUEST_BYTES = 16 * 1024
_MAX_RAW_BYTES = 4096
_MAX_BASE64_LENGTH = 4 * ((_MAX_RAW_BYTES + 2) // 3)
_PI_STATIONS = {"merry", "pippin"}

_Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
_Submit = Callable[[Reception], Awaitable[tuple[dict, bool]]]


class _PacketDelivery(BaseModel):
    model_config = ConfigDict(strict=True)

    packet_id: _Identifier = Field(alias="id")
    raw: str = Field(min_length=1, max_length=_MAX_BASE64_LENGTH)
    rssi: FiniteFloat | None = None
    snr: FiniteFloat | None = None

    def raw_bytes(self) -> bytes:
        try:
            raw = base64.b64decode(self.raw, validate=True)
        except ValueError as error:
            raise HTTPException(422, "Invalid base64 packet") from error
        if not 1 <= len(raw) <= _MAX_RAW_BYTES:
            raise HTTPException(422, "Packet bytes out of range")
        return raw


class _TinyGsDelivery(_PacketDelivery):
    """Provisional envelope based on the historical public TinyGS packet response."""

    satellite: _Identifier
    server_time_ms: int = Field(alias="serverTime", gt=0, le=253402300799999)
    station: _Identifier | None = None
    crc_error: bool | None = None


class _PiDelivery(_PacketDelivery):
    model_config = ConfigDict(strict=True, extra="forbid")

    received_at: FiniteFloat = Field(gt=0, lt=253402300800)
    framing: Framing | None = None
    crc_ok: bool | None = None


def _authorize(request: Request, token: str | None) -> None:
    if not token:
        raise HTTPException(404, "Intake disabled")
    headers = request.headers.getlist("authorization")
    scheme, _, submitted = headers[0].partition(" ") if len(headers) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not hmac.compare_digest(submitted.encode(), token.encode()):
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"})


async def _read_json(request: Request) -> bytearray:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "Expected application/json")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_REQUEST_BYTES:
            raise HTTPException(413, "Packet delivery too large")
        body.extend(chunk)
    return body


def _checked_receive_time(received_at: float) -> float:
    try:
        validate_receive_time(received_at)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return received_at


def create_intake_router(
    submit: _Submit,
    *,
    tinygs_token: str | None = None,
    pi_tokens: Mapping[str, str] | None = None,
    tinygs_mission: str | None = None,
    tinygs_framing: Framing | None = None,
) -> APIRouter:
    """Use station-specific credentials and acknowledge only committed receptions."""
    pi_tokens = dict(pi_tokens or {})
    if tinygs_token and not tinygs_mission:
        raise ValueError("TinyGS intake needs a mission identifier")
    if tinygs_framing is not None and tinygs_framing not in get_args(Framing):
        raise ValueError("Unknown TinyGS frame format")
    if pi_tokens.keys() - _PI_STATIONS:
        raise ValueError("Pi intake supports Merry and Pippin")
    enabled_tokens = [token for token in (tinygs_token, *pi_tokens.values()) if token]
    if len(enabled_tokens) != len(set(enabled_tokens)):
        raise ValueError("Each intake source needs a distinct token")

    router = APIRouter()

    async def persist(reception: Reception) -> JSONResponse:
        try:
            record, created = await submit(reception)
        except ReceptionConflictError as error:
            raise HTTPException(409, "Reception ID already used for a different packet") from error
        except sqlite3.Error as error:
            raise HTTPException(503, "Reception storage unavailable") from error
        return JSONResponse(
            {"receipt_id": record["receipt_id"], "created": created},
            status_code=201 if created else 200,
        )

    @router.post("/ingest/tinygs", status_code=201)
    async def ingest_tinygs(request: Request):
        _authorize(request, tinygs_token)
        try:
            packet = _TinyGsDelivery.model_validate_json(await _read_json(request))
        except ValidationError as error:
            raise HTTPException(422, "Invalid TinyGS delivery envelope") from error
        if packet.satellite != tinygs_mission:
            raise HTTPException(422, "Delivery does not match the configured TinyGS mission")
        return await persist(
            Reception(
                source="tinygs",
                event_id=packet.packet_id,
                raw=packet.raw_bytes(),
                received_at=_checked_receive_time(packet.server_time_ms / 1000),
                station=packet.station,
                rssi=packet.rssi,
                snr=packet.snr,
                framing=tinygs_framing,
                framing_from_source=False,
                crc_ok=None if packet.crc_error is None else not packet.crc_error,
            )
        )

    @router.post("/ingest/pi/{station}", status_code=201)
    async def ingest_pi(station: str, request: Request):
        _authorize(request, pi_tokens.get(station))
        try:
            packet = _PiDelivery.model_validate_json(await _read_json(request))
        except ValidationError as error:
            raise HTTPException(422, "Invalid Pi delivery envelope") from error
        return await persist(
            Reception(
                source="pi",
                event_id=packet.packet_id,
                raw=packet.raw_bytes(),
                received_at=_checked_receive_time(packet.received_at),
                station=station,
                rssi=packet.rssi,
                snr=packet.snr,
                framing=packet.framing,
                crc_ok=packet.crc_ok,
            )
        )

    return router
