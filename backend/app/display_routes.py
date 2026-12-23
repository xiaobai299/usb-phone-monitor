"""有线扩展副屏（PC → Android 平板）REST 与 WebSocket 路由。

REST（统一 ``{code,data,message}``）：
- ``GET  /api/display/monitors``
- ``POST /api/display/start``
- ``POST /api/display/stop``
- ``POST /api/display/open-tablet``
- ``POST /api/display/touch``
- ``POST /api/display/virtual-display``
- ``POST /api/display/auto-manage``
- ``POST /api/display/auto-start``
- ``GET  /api/display/vdd-config``

WebSocket：
- ``/ws/display/stream?token=<token>``  10 字节大端头二进制视频流
- ``/ws/display/input?token=<token>``   平板触控/滚轮反控通道
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from .context import AppContext
from .display_manager import DisplaySessionConfig
from .display_monitors import build_vdd_resolution_snippet
from .errors import ApiError, ErrorCode, fail, ok
from .security import is_allowed_host, is_allowed_origin

logger = logging.getLogger(__name__)

display_router = APIRouter()

VDD_GUIDE_STEPS: list[str] = [
    "安装开源 Virtual Display Driver（如 GitHub MikeTheTech/Virtual-Display-Driver），或启用本机已有虚拟显示适配器。",
    "若需要平板原生比例与高刷（如 2560×1600 @ 120Hz），把下方 XML 片段写入驱动安装目录的 vdd_settings.xml 并重启虚拟显示适配器。",
    "按 Win + P 选择「扩展」，或在「系统 → 显示」中将虚拟副屏设为「扩展这些显示器」并拖动调整左右位置。",
    "点击本页「刷新显示器」，在副屏列表中选择虚拟显示器，再点击「启动有线副屏」并一键在平板打开全屏画面。",
]


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx  # type: ignore[attr-defined]


Ctx = Annotated[AppContext, Depends(get_ctx)]


class StartDisplayBody(BaseModel):
    monitorId: str = Field(min_length=1, max_length=128)
    serial: str | None = None
    fps: int = Field(default=60, ge=15, le=240)
    maxWidth: int = Field(default=1920, ge=0, le=7680)
    bitRate: int = Field(default=12_000_000, ge=1_000_000, le=50_000_000)
    encoder: str = Field(default="auto")
    captureMode: str = Field(default="auto")
    videoCodec: str = Field(default="h264")
    chroma: str = Field(default="420")
    sharpen: str = Field(default="off")
    touchEnabled: bool = True
    autoManageVirtual: bool | None = None


class OpenTabletBody(BaseModel):
    serial: str | None = None


class TouchToggleBody(BaseModel):
    enabled: bool


class SharpenToggleBody(BaseModel):
    sharpen: str = Field(default="off")


class VirtualDisplayToggleBody(BaseModel):
    active: bool


class AutoManageBody(BaseModel):
    enabled: bool


class AutoStartBody(BaseModel):
    enabled: bool | None = None
    serial: str | None = None
    openTablet: bool | None = None
    fps: int | None = Field(default=None, ge=15, le=240)
    maxWidth: int | None = Field(default=None, ge=0, le=7680)
    bitRate: int | None = Field(default=None, ge=1_000_000, le=50_000_000)
    encoder: str | None = None
    captureMode: str | None = None
    videoCodec: str | None = None
    chroma: str | None = None
    sharpen: str | None = None
    touchEnabled: bool | None = None


@display_router.get("/api/display/monitors")
async def display_monitors(ctx: Ctx) -> dict[str, Any]:
    return ok(await ctx.display.overview())


@display_router.post("/api/display/start")
async def display_start(request: Request, body: StartDisplayBody, ctx: Ctx) -> dict[str, Any]:
    server_port = request.url.port or ctx.settings.port
    cfg = DisplaySessionConfig(
        monitor_id=body.monitorId,
        serial=body.serial,
        fps=body.fps,
        max_width=body.maxWidth,
        bit_rate=body.bitRate,
        encoder=body.encoder,
        capture_mode=body.captureMode,
        video_codec=body.videoCodec,
        chroma=body.chroma,
        sharpen=body.sharpen,
        touch_enabled=body.touchEnabled,
        auto_manage_virtual=body.autoManageVirtual,
    )
    session = await ctx.display.start_session(cfg, server_port=server_port)
    return ok(session)


@display_router.post("/api/display/stop")
async def display_stop(ctx: Ctx) -> dict[str, Any]:
    return ok(await ctx.display.stop_session())


@display_router.post("/api/display/open-tablet")
async def display_open_tablet(body: OpenTabletBody, ctx: Ctx) -> dict[str, Any]:
    return ok(await ctx.display.open_on_tablet(body.serial))


@display_router.post("/api/display/tablet-token")
async def display_tablet_token(ctx: Ctx) -> dict[str, Any]:
    return ok(ctx.display.tablet_access_credentials())


@display_router.post("/api/display/touch")
async def display_touch(body: TouchToggleBody, ctx: Ctx) -> dict[str, Any]:
    return ok(ctx.display.set_touch_enabled(body.enabled))


@display_router.post("/api/display/sharpen")
async def display_sharpen(body: SharpenToggleBody, ctx: Ctx) -> dict[str, Any]:
    return ok(ctx.display.set_sharpen(body.sharpen))


@display_router.post("/api/display/virtual-display")
async def display_virtual_toggle(body: VirtualDisplayToggleBody, ctx: Ctx) -> dict[str, Any]:
    return ok(await ctx.display.set_virtual_display(body.active))


@display_router.post("/api/display/auto-manage")
async def display_auto_manage(body: AutoManageBody, ctx: Ctx) -> dict[str, Any]:
    return ok(ctx.display.set_auto_manage_virtual_display(body.enabled))


@display_router.post("/api/display/auto-start")
async def display_auto_start(body: AutoStartBody, ctx: Ctx) -> dict[str, Any]:
    return ok(
        ctx.display.update_auto_start_config(
            enabled=body.enabled,
            serial=body.serial,
            open_tablet=body.openTablet,
            fps=body.fps,
            max_width=body.maxWidth,
            bit_rate=body.bitRate,
            encoder=body.encoder,
            capture_mode=body.captureMode,
            video_codec=body.videoCodec,
            chroma=body.chroma,
            sharpen=body.sharpen,
            touch_enabled=body.touchEnabled,
        )
    )


@display_router.get("/api/display/vdd-config")
async def display_vdd_config(
    width: int = Query(2560, ge=640, le=7680),
    height: int = Query(1600, ge=480, le=4320),
    refreshHz: int = Query(120, ge=30, le=240),
) -> dict[str, Any]:
    snippet = build_vdd_resolution_snippet(width, height, refreshHz)
    return ok(
        {
            "width": width & ~1,
            "height": height & ~1,
            "refreshHz": refreshHz,
            "xmlSnippet": snippet,
            "guideSteps": VDD_GUIDE_STEPS,
        }
    )


async def _reject_ws_unauthorized(websocket: WebSocket) -> None:
    with contextlib.suppress(RuntimeError):
        await websocket.send_json(fail(ErrorCode.BAD_REQUEST, "无效的副屏访问令牌"))
    with contextlib.suppress(RuntimeError):
        await websocket.close(code=1008)


async def _guard_display_ws(websocket: WebSocket) -> bool:
    ctx: AppContext = websocket.app.state.ctx  # type: ignore[attr-defined]
    if not is_allowed_host(websocket.headers.get("host")):
        await websocket.close(code=1008)
        return False
    if not is_allowed_origin(websocket.headers.get("origin"), ctx.settings.cors_origins):
        await websocket.close(code=1008)
        return False
    return True


@display_router.websocket("/ws/display/stream")
async def ws_display_stream(websocket: WebSocket, token: str | None = Query(None)) -> None:
    if not await _guard_display_ws(websocket):
        return
    await websocket.accept()
    ctx: AppContext = websocket.app.state.ctx  # type: ignore[attr-defined]
    if not ctx.display.validate_token(token):
        await _reject_ws_unauthorized(websocket)
        return

    queue = ctx.display.subscribe()
    try:
        while True:
            frame = await queue.get()
            if frame is None:
                with contextlib.suppress(RuntimeError):
                    await websocket.close(code=1000, reason="session_stopped")
                break
            await websocket.send_bytes(frame)
    except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
        pass
    except Exception as exc:  # pragma: no cover - 断线保护
        logger.debug("display stream websocket 结束：%s", exc)
    finally:
        ctx.display.unsubscribe(queue)


@display_router.websocket("/ws/display/input")
async def ws_display_input(websocket: WebSocket, token: str | None = Query(None)) -> None:
    if not await _guard_display_ws(websocket):
        return
    await websocket.accept()
    ctx: AppContext = websocket.app.state.ctx  # type: ignore[attr-defined]
    if not ctx.display.validate_token(token):
        await _reject_ws_unauthorized(websocket)
        return

    stop_event = ctx.display.session_stop_event
    status = ctx.display.status()
    monitor = status.get("monitor") or {}
    with contextlib.suppress(RuntimeError):
        await websocket.send_json(
            {
                "type": "status",
                "touchEnabled": bool(status.get("touchEnabled", True)),
                "sharpen": str(status.get("sharpen") or "off"),
                "monitorId": str(monitor.get("id") or ""),
            }
        )

    stop_waiter = asyncio.create_task(stop_event.wait())
    try:
        while not stop_event.is_set():
            recv_task = asyncio.create_task(websocket.receive_json())
            done, _pending = await asyncio.wait(
                {recv_task, stop_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_waiter in done:
                recv_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await recv_task
                with contextlib.suppress(RuntimeError):
                    await websocket.close(code=1000, reason="session_stopped")
                break
            message = recv_task.result()
            if not isinstance(message, dict):
                await websocket.send_json({"type": "error", "code": ErrorCode.BAD_REQUEST, "message": "消息格式必须为 JSON 对象"})
                continue
            msg_type = str(message.get("type", "")).lower()
            if msg_type == "ping":
                await websocket.send_json({"type": "pong", "ts": message.get("ts")})
                continue
            if msg_type == "get_telemetry":
                await websocket.send_json({"type": "telemetry", **ctx.display.telemetry_snapshot()})
                continue
            if msg_type == "set_touch":
                updated = ctx.display.set_touch_enabled(bool(message.get("enabled", True)))
                cur_mon = updated.get("monitor") or {}
                await websocket.send_json(
                    {
                        "type": "status",
                        "touchEnabled": bool(updated.get("touchEnabled", True)),
                        "sharpen": str(updated.get("sharpen") or "off"),
                        "monitorId": str(cur_mon.get("id") or ""),
                    }
                )
                continue
            if msg_type == "set_sharpen":
                try:
                    updated = ctx.display.set_sharpen(str(message.get("sharpen") or "off"))
                    cur_mon = updated.get("monitor") or {}
                    await websocket.send_json(
                        {
                            "type": "status",
                            "touchEnabled": bool(updated.get("touchEnabled", True)),
                            "sharpen": str(updated.get("sharpen") or "off"),
                            "monitorId": str(cur_mon.get("id") or ""),
                        }
                    )
                except ApiError as exc:
                    await websocket.send_json({"type": "error", "code": exc.code, "message": exc.message})
                continue
            if msg_type == "disconnect_session":
                await websocket.send_json({"type": "session_stopping", "ok": True})
                asyncio.create_task(ctx.display.stop_session(), name="display-stop-from-tablet")
                break
            try:
                res = ctx.display.handle_input(message)
                await websocket.send_json({"type": "ack", "ok": bool(res.get("ok")), "data": res})
            except ApiError as exc:
                await websocket.send_json({"type": "error", "code": exc.code, "message": exc.message})
    except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
        pass
    except ValueError:
        with contextlib.suppress(RuntimeError):
            await websocket.send_json({"type": "error", "code": ErrorCode.BAD_REQUEST, "message": "消息不是合法 JSON"})
    finally:
        stop_waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await stop_waiter


__all__ = ["display_router"]
