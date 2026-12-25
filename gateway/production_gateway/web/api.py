"""Operator interface: HTTP commands, WebSocket live updates, static HMI files.

HTTP:
    GET  /api/health
    GET  /api/status             snapshot of the system (no state change)
    GET  /api/config             infrastructure configuration (no examiner values)
    POST /api/batch/start        body: target, cycle_ms, insp_ms, N, K  (all required)
    POST /api/batch/pause
    POST /api/batch/resume
    POST /api/batch/stop
    GET  /api/batches            list of stored batch reports
    GET  /api/batches/{batch_id} one batch report
WebSocket:
    /ws                          first message: {"type":"snapshot"}, then every event
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..core.config import GatewayConfig
from ..core.events import EventBus
from ..orchestrator import ApiError, Orchestrator


class StartRequest(BaseModel):
    target: int = Field(ge=1, le=10_000, description="number of parts in the batch")
    cycle_ms: int = Field(ge=50, le=600_000, description="production cycle time (ms)")
    insp_ms: int = Field(ge=1, le=600_000, description="inspection time (ms)")
    N: int = Field(ge=1, le=1_000_000, description="inspection rule modulus")
    K: int = Field(ge=0, le=999_999, description="inspection rule offset (must be < N)")


class TransportRequest(BaseModel):
    transport: Literal["tcp", "udp", "mqtt", "modbus"]
    modbus_host: str | None = None


def create_app(cfg: GatewayConfig, orch: Orchestrator, bus: EventBus,
               batches_dir: Path, web_dir: Path, lifecycle: list[Any]) -> FastAPI:
    """Build the FastAPI app. `lifecycle` holds coroutine factories started with the app."""

    background: list[asyncio.Task] = []

    async def lifespan(_app: FastAPI):
        for factory in lifecycle:
            background.append(asyncio.create_task(factory()))
        yield
        for task in background:
            task.cancel()

    app = FastAPI(title="Production Network Production and Inspection Gateway", version="1.0.0",
                  lifespan=lifespan)

    @app.exception_handler(ApiError)
    async def _api_error(_request, exc: ApiError):
        return JSONResponse(status_code=exc.status,
                            content={"error": exc.code, "message": exc.message})

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "last_event_seq": bus.last_seq}

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return await orch.call("status")

    @app.get("/api/config")
    async def config() -> dict[str, Any]:
        data = asdict(cfg)
        data["serial"].pop("port", None)  # hardware detail not needed by the HMI
        data["network"]["b_transport"] = orch.current_transport
        if orch.transport_manager is not None:
            data["network"]["modbus_host"] = orch.transport_manager.modbus_host
        return data

    @app.post("/api/network/transport", status_code=202)
    async def set_transport(body: TransportRequest) -> dict[str, Any]:
        return await orch.call("transport", {
            "transport": body.transport,
            "modbus_host": body.modbus_host,
        })

    @app.post("/api/batch/start", status_code=202)
    async def start(body: StartRequest) -> dict[str, Any]:
        return await orch.call("start", body.model_dump())

    @app.post("/api/batch/pause", status_code=202)
    async def pause() -> dict[str, Any]:
        return await orch.call("pause")

    @app.post("/api/batch/resume", status_code=202)
    async def resume() -> dict[str, Any]:
        return await orch.call("resume")

    @app.post("/api/batch/stop", status_code=202)
    async def stop() -> dict[str, Any]:
        return await orch.call("stop")

    @app.get("/api/batches")
    async def batches() -> list[str]:
        return sorted(p.stem for p in batches_dir.glob("*.json"))

    @app.get("/api/batches/{batch_id}")
    async def batch_report(batch_id: str) -> dict[str, Any]:
        if not batch_id.replace("B", "").isdigit() or len(batch_id) != 7:
            raise HTTPException(status_code=400, detail="malformed batch id")
        path = batches_dir / f"{batch_id}.json"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="batch not found")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.websocket("/ws")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        queue = bus.subscribe()
        try:
            await ws.send_json({"type": "snapshot", "data": await orch.call("status")})
            while True:
                event = await queue.get()
                await ws.send_json(event)
        except (WebSocketDisconnect, RuntimeError, ConnectionError):
            pass
        finally:
            bus.unsubscribe(queue)

    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="hmi")
    return app
