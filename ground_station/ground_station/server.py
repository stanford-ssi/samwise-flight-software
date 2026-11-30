"""
FastAPI ground station server.

Stores packet receptions before publishing them to dashboard WebSocket clients.
The optional local radio thread handles existing RX and queued commands.
"""

import asyncio
import os
import queue
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from uuid import uuid4

from anyio import create_task_group
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ground_station.intake import create_intake_router
from ground_station.logger import get_logger
from ground_station.receptions import Reception, ReceptionStore
from ground_station.state import state_manager

if TYPE_CHECKING:
    from ground_station.radio_commands import LoraRadio

logger = get_logger("GS.Server")

_STATIC_DIR = Path(__file__).with_name("static")
DEFAULT_RECEPTION_DB = "logs/receptions.sqlite3"
HISTORY_LIMIT = 100
LOCAL_RECEPTION_BUFFER = 1024


def _poll_loop(radio: "LoraRadio", tx_queue: queue.Queue, queue_reception, running, state):
    """Receive beacons and service outgoing commands without waiting for storage."""
    while running.is_set():
        try:
            beacon = radio.try_get_packet(timeout=0.01)
            if beacon is not None:
                received_at = time.time()
                state["packet_count"] += 1
                state["last_seen"] = received_at
                hardware_radio = getattr(radio, "radio", None)
                queue_reception(
                    Reception(
                        source="local",
                        event_id=uuid4().hex,
                        raw=bytes.fromhex(beacon.raw_hex) if beacon.raw_hex is not None else None,
                        received_at=received_at,
                        rssi=getattr(hardware_radio, "last_rssi", None),
                        snr=getattr(hardware_radio, "last_snr", None),
                        framing="length-prefixed",
                    ),
                    beacon,
                )
        except Exception as error:
            logger.error("Poll RX error: %s", error)

        try:
            cmd_fn = tx_queue.get_nowait()
        except queue.Empty:
            pass
        else:
            if not running.is_set():
                break
            try:
                cmd_fn()
            except Exception as error:
                logger.error("Command execution failed: %s", error)
        time.sleep(0.01)


def create_app(
    radio_override: "LoraRadio | None" = None,
    *,
    db_path: str | Path | None = None,
    receive_only: bool = False,
) -> FastAPI:
    """Create a radio server or a collector that runs without radio hardware."""
    if receive_only and radio_override is not None:
        raise ValueError("receive_only cannot be used with a radio override")

    store = ReceptionStore(
        db_path or os.environ.get("SAMWISE_RECEPTION_DB") or DEFAULT_RECEPTION_DB
    )
    state = {"packet_count": 0, "last_seen": None}
    tx_queue: queue.Queue | None = None
    subscribers: set[asyncio.Queue] = set()
    radio = radio_override

    def publish(record):
        # Called on the server event loop. A stalled client can reconnect and
        # read committed history without delaying storage or other clients.
        for pending in tuple(subscribers):
            try:
                pending.put_nowait(record)
            except asyncio.QueueFull:
                subscribers.discard(pending)
                pending.get_nowait()
                pending.put_nowait(None)

    async def submit(reception: Reception, *, beacon=None):
        record, created = await run_in_threadpool(store.add, reception, beacon=beacon)
        if created:
            publish(record)
        return record, created

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal radio, tx_queue
        await run_in_threadpool(store.initialize)
        if receive_only:
            yield
            return

        if radio_override is None:
            from ground_station import radio_initialization as hardware
            from ground_station.radio_commands import get_radio

            hardware.initialize()
            radio = get_radio()

        loop = asyncio.get_running_loop()
        running = threading.Event()
        running.set()
        tx_queue = queue.Queue()

        local_receptions: asyncio.Queue = asyncio.Queue(maxsize=LOCAL_RECEPTION_BUFFER)

        def offer_local(reception, beacon):
            try:
                local_receptions.put_nowait((reception, beacon))
            except asyncio.QueueFull:
                logger.error("Local reception buffer is full; skipping SQLite storage for beacon")

        def queue_reception(reception, beacon):
            loop.call_soon_threadsafe(offer_local, reception, beacon)

        async def persist_local():
            while True:
                reception, beacon = await local_receptions.get()
                try:
                    await submit(reception, beacon=beacon)
                except Exception as error:
                    logger.error("Unable to store local beacon: %s", error)
                finally:
                    local_receptions.task_done()

        storage_task = asyncio.create_task(persist_local())
        poll_thread = threading.Thread(
            target=_poll_loop,
            args=(radio, tx_queue, queue_reception, running, state),
            daemon=True,
            name="radio-poll",
        )
        poll_thread.start()
        try:
            yield
        finally:
            running.clear()
            tx_queue = None
            await run_in_threadpool(poll_thread.join, 2.0)
            try:
                async with asyncio.timeout(6):
                    await local_receptions.join()
            except TimeoutError:
                logger.error("Timed out saving local beacons during shutdown")
            finally:
                storage_task.cancel()
                await asyncio.gather(storage_task, return_exceptions=True)
                state_manager.shutdown()

    app = FastAPI(title="Samwise Ground Station", lifespan=lifespan)
    app.include_router(
        create_intake_router(
            submit,
            tinygs_token=os.environ.get("SAMWISE_TINYGS_TOKEN"),
            tinygs_mission=os.environ.get("SAMWISE_TINYGS_MISSION"),
            tinygs_framing=os.environ.get("SAMWISE_TINYGS_FRAMING"),
            pi_tokens={
                station: token
                for station in ("merry", "pippin")
                if (token := os.environ.get(f"SAMWISE_{station.upper()}_TOKEN"))
            },
        )
    )

    # -----------------------------------------------------------------------
    # REST endpoints
    # -----------------------------------------------------------------------

    @app.get("/")
    async def dashboard():
        """Serve the HTML dashboard."""
        return FileResponse(_STATIC_DIR / "index.html", media_type="text/html")

    @app.get("/status")
    async def status():
        """Return current radio status and the durable reception summary."""
        reception_count, last_received_at = await run_in_threadpool(store.summary)
        return {
            "boot_count": state_manager.boot_count,
            "msg_id": state_manager.msg_id,
            "packet_count": state["packet_count"],
            "last_seen": state["last_seen"],
            "reception_count": reception_count,
            "last_received_at": last_received_at,
            "latest_beacon": await run_in_threadpool(store.latest_beacon),
            "commands_enabled": radio is not None and tx_queue is not None,
        }

    @app.get("/telemetry")
    async def telemetry(
        limit: Annotated[int, Query(ge=1, le=HISTORY_LIMIT)] = HISTORY_LIMIT,
        before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    ):
        """Return one page of committed receptions in receive-time order."""
        try:
            return await run_in_threadpool(store.recent, limit, before=before)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Reception cursor not found") from error

    @app.post("/command/no-op")
    async def cmd_no_op():
        """Queue a NO_OP (ping) command — dedicated endpoint for quick diagnostics."""
        if radio is None or tx_queue is None:
            raise HTTPException(status_code=503, detail="Command radio unavailable")
        tx_queue.put_nowait(radio.send_no_op)
        return {"status": "queued", "type": "no-op"}

    class CommandRequest(BaseModel):
        type: str
        arg: str | None = None

    @app.post("/command")
    async def cmd_generic(req: CommandRequest):
        """Queue a command by type.

        Supported types: payload-exec, payload-on, payload-off,
                         state-override, payload-shutdown

        Types that require an argument (arg field):
            payload-exec   — the command string to execute
            state-override — the target state name
        """
        if radio is None or tx_queue is None:
            raise HTTPException(status_code=503, detail="Command radio unavailable")
        cmd_type = req.type.lower().strip()

        if cmd_type == "payload-exec":
            if not req.arg:
                raise HTTPException(status_code=422, detail="'arg' required for payload-exec")
            arg = req.arg
            tx_queue.put_nowait(lambda: radio.send_payload_exec(arg))

        elif cmd_type == "payload-on":
            tx_queue.put_nowait(radio.send_payload_turn_on)

        elif cmd_type == "payload-off":
            tx_queue.put_nowait(radio.send_payload_turn_off)

        elif cmd_type == "state-override":
            if not req.arg:
                raise HTTPException(status_code=422, detail="'arg' required for state-override")
            arg = req.arg
            tx_queue.put_nowait(lambda: radio.send_manual_state_override(arg))

        elif cmd_type == "payload-shutdown":
            tx_queue.put_nowait(radio.send_payload_shutdown)

        else:
            raise HTTPException(status_code=400, detail=f"Unknown command type: '{req.type}'")

        return {"status": "queued", "type": cmd_type}

    # -----------------------------------------------------------------------
    # WebSocket endpoint
    # -----------------------------------------------------------------------

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        """Replay stored history then stream new commits to this connection."""
        await ws.accept()
        pending: asyncio.Queue = asyncio.Queue(maxsize=HISTORY_LIMIT)
        subscribers.add(pending)

        async def forward(stop):
            with suppress(WebSocketDisconnect):
                history = await run_in_threadpool(store.recent, HISTORY_LIMIT)
                replayed = {record["receipt_id"] for record in history}
                for record in history:
                    await ws.send_json(record)
                while (record := await pending.get()) is not None:
                    # A commit during the snapshot may be in both history and the queue.
                    if record["receipt_id"] not in replayed:
                        await ws.send_json(record)
                await ws.close(code=1013)
            stop()

        try:
            async with create_task_group() as tasks:
                tasks.start_soon(forward, tasks.cancel_scope.cancel)
                # This socket only sends telemetry. Ignore input until the client leaves.
                while (await ws.receive())["type"] != "websocket.disconnect":
                    pass
                tasks.cancel_scope.cancel()
        finally:
            subscribers.discard(pending)

    return app


# ---------------------------------------------------------------------------
# Production singleton
# ---------------------------------------------------------------------------

app = create_app()


def run(host: str = "127.0.0.1", port: int = 8000, *, receive_only: bool = False):
    import uvicorn

    application = create_app(receive_only=True) if receive_only else app
    uvicorn.run(application, host=host, port=port)


if __name__ == "__main__":
    run()
