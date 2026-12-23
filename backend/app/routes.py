"""REST 与 WebSocket 路由。

REST（统一 ``{code,data,message}``）：
- ``GET  /api/system/health``
- ``GET  /api/devices``
- ``GET  /api/devices/{serial}``
- ``GET  /api/devices/{serial}/diagnose``
- ``POST /api/devices/{serial}/power``
- ``POST /api/devices/{serial}/lockscreen/swipe-up``
- ``POST /api/devices/{serial}/unlock``
- ``POST /api/devices/{serial}/keyevent``
- ``POST /api/devices/{serial}/clipboard``
- ``GET  /api/devices/{serial}/screenshot``

WebSocket：
- ``/ws/monitor``           设备事件 / 遥测 / 告警
- ``/ws/stream/{serial}``   10 字节大端头二进制帧（0x01 配置 / 0x02 H.264 / 0x03 JPEG）
- ``/ws/control/{serial}``  输入事件（touch / scroll / key / text）

安全：解锁口令只在本请求的栈上短暂存在，任何日志与响应都不包含明文。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import secrets
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .context import AppContext
from .device_monitor import DeviceMonitor
from .errors import ApiError, ErrorCode, error_response, fail, ok
from .scrcpy_protocol import MSG_CONFIG, MSG_JPEG, MSG_VIDEO
from .security import extract_ws_api_token, is_allowed_host, is_allowed_origin, verify_api_token
from .system_info import check_github_release_update
from .unlock import UnlockRequest

logger = logging.getLogger(__name__)

router = APIRouter()


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx  # type: ignore[attr-defined]


Ctx = Annotated[AppContext, Depends(get_ctx)]


# ---------------------------------------------------------------------- 请求体
class PowerRequest(BaseModel):
    action: str = Field(pattern="^(wake|sleep|toggle)$")


class UnlockBody(BaseModel):
    mode: str = Field(default="pin_or_password", pattern="^(pin_or_password|pattern)$")
    credential: str | None = None
    patternNodes: list[int] | None = None
    method: str = Field(default="auto", pattern="^(auto|uhid|scrcpy_text|adb_input)$")
    swipeBeforeInput: bool = True
    pressEnter: bool = False


class KeyEventBody(BaseModel):
    keycode: int = Field(ge=0, le=1000)


class ClipboardBody(BaseModel):
    text: str = Field(max_length=4096)
    paste: bool = True


class PauseStreamsBody(BaseModel):
    force: bool = False
    serial: str | None = None


# ---------------------------------------------------------------------- 健康
@router.get("/api/system/health")
async def health(ctx: Ctx) -> dict[str, Any]:
    return ok(await ctx.health())


@router.get("/api/system/check-update")
async def check_update(ctx: Ctx, force: bool = False) -> dict[str, Any]:
    """检查 GitHub Releases 最新版本（6 小时内存缓存，离线静默降级）。"""
    return ok(await check_github_release_update(ctx.settings.app_version, force=force))


@router.post("/api/system/shutdown")
async def shutdown_system(request: Request, ctx: Ctx) -> dict[str, Any]:
    """仅限桌面外壳携带随机启动令牌从本机回环发起的优雅退出接口。"""
    expected = ctx.settings.shutdown_token
    provided = request.headers.get("X-Shutdown-Token", "")
    client_host = request.client.host if request.client else ""
    if (
        not expected
        or not provided
        or not secrets.compare_digest(provided, expected)
        or client_host not in {"127.0.0.1", "::1", "localhost"}
    ):
        raise ApiError(ErrorCode.BAD_REQUEST, "未授权的关闭请求", http_status=403)
    server = getattr(request.app.state, "uvicorn_server", None)
    if server is not None:
        server.should_exit = True
    return ok({"shuttingDown": True})


@router.get("/")
async def root(ctx: Ctx) -> Any:
    if ctx.settings.static_dir is not None:
        index_file = ctx.settings.static_dir / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
    return ok(
        {
            "name": "usb-phone-monitor-backend",
            "version": ctx.settings.app_version,
            "docs": "/docs",
            "websockets": ["/ws/monitor", "/ws/stream/{serial}", "/ws/control/{serial}"],
        }
    )


# ---------------------------------------------------------------------- 设备
@router.get("/api/devices")
async def list_devices(ctx: Ctx, scan: bool = False) -> dict[str, Any]:
    if scan:
        await ctx.monitor.sync_devices()
    return ok({"devices": ctx.monitor.device_list()})


@router.post("/api/streams/pause")
async def pause_streams(ctx: Ctx, body: PauseStreamsBody | None = None) -> dict[str, Any]:
    force = bool(body.force) if body is not None else False
    serial = body.serial.strip() if (body is not None and body.serial) else None
    paused = await ctx.scrcpy.pause_idle_streams(force=force, serial=serial)
    return ok({"paused": paused, "count": len(paused)})


@router.get("/api/devices/{serial}")
async def get_device(serial: str, ctx: Ctx) -> dict[str, Any]:
    return ok(ctx.monitor.require_device(serial).to_api())


@router.get("/api/devices/{serial}/diagnose")
async def diagnose_device(serial: str, ctx: Ctx, probe: bool = True) -> dict[str, Any]:
    report = await ctx.diagnose.diagnose(serial, probe=probe)
    return ok(report.to_api())


@router.post("/api/devices/{serial}/power")
async def power_device(serial: str, body: PowerRequest, ctx: Ctx) -> dict[str, Any]:
    return ok(await ctx.unlock.power(serial, body.action))


@router.post("/api/devices/{serial}/lockscreen/swipe-up")
async def swipe_up(serial: str, ctx: Ctx) -> dict[str, Any]:
    await ctx.unlock.swipe_up(serial)
    return ok({"serial": serial, "swiped": True})


@router.post("/api/devices/{serial}/unlock")
async def unlock_device(serial: str, body: UnlockBody, ctx: Ctx) -> Any:
    request = UnlockRequest(
        mode=body.mode,
        credential=body.credential,
        pattern_nodes=list(body.patternNodes or []),
        method=body.method,
        swipe_before_input=body.swipeBeforeInput,
        press_enter=body.pressEnter,
    )
    result = await ctx.unlock.unlock(serial, request)
    if not result.unlocked:
        return error_response(
            ApiError(
                ErrorCode.UNLOCK_FAILED,
                "解锁失败：密码/图案校验未通过，或输入注入被系统拒绝",
                data=result.to_api(),
            )
        )
    return ok(result.to_api())


@router.post("/api/devices/{serial}/keyevent")
async def send_keyevent(serial: str, body: KeyEventBody, ctx: Ctx) -> dict[str, Any]:
    channel = await ctx.control.keyevent(serial, body.keycode)
    return ok({"serial": serial, "keycode": body.keycode, "channel": channel})


@router.post("/api/devices/{serial}/clipboard")
async def set_clipboard(serial: str, body: ClipboardBody, ctx: Ctx) -> dict[str, Any]:
    channel = await ctx.control.set_clipboard(serial, body.text, body.paste)
    return ok({"serial": serial, "channel": channel, "length": len(body.text)})


@router.get("/api/devices/{serial}/screenshot")
async def screenshot(serial: str, ctx: Ctx, format: str = Query("png", pattern="^(png|json)$")) -> Any:
    png = await ctx.unlock.screenshot(serial)
    if format == "json":
        return ok({"format": "png", "base64": base64.b64encode(png).decode("ascii")})
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="screenshot.png"'},
    )


async def _accept_authorized_ws(websocket: WebSocket) -> bool:
    """校验本机 Host、Origin 与进程级共享密钥，通过后再接受 WebSocket 握手。"""
    ctx: AppContext = websocket.app.state.ctx  # type: ignore[attr-defined]
    if not is_allowed_host(websocket.headers.get("host")):
        await websocket.close(code=1008)
        return False
    if not is_allowed_origin(websocket.headers.get("origin"), ctx.settings.cors_origins):
        await websocket.close(code=1008)
        return False
    provided, subproto = extract_ws_api_token(websocket)
    if not verify_api_token(provided, ctx.settings.api_token):
        await websocket.close(code=1008)
        return False
    await websocket.accept(subprotocol=subproto)
    return True


# ---------------------------------------------------------------------- WS 监控
@router.websocket("/ws/monitor")
async def ws_monitor(websocket: WebSocket) -> None:
    if not await _accept_authorized_ws(websocket):
        return
    ctx: AppContext = websocket.app.state.ctx  # type: ignore[attr-defined]
    queue = ctx.bus.subscribe()
    try:
        await websocket.send_json(ctx.monitor.snapshot_event())
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping", "ts": int(time.time() * 1000)})
                continue
            await websocket.send_json(event)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except asyncio.CancelledError:
        pass
    except Exception as exc:  # pragma: no cover - 断线保护
        logger.debug("monitor websocket 结束：%s", exc)
    finally:
        ctx.bus.unsubscribe(queue)


# ---------------------------------------------------------------------- WS 推流
class _FpsGate:
    """仅对 JPEG 兜底帧按 ``maxFps`` 限流；H.264 帧间依赖严禁随意丢弃 P 帧。"""

    def __init__(self, max_fps: int) -> None:
        self.interval = 1.0 / max(1, max_fps)
        self._last = 0.0

    def allow(self, frame: bytes) -> bool:
        if not frame:
            return False
        msg_type = frame[0]
        if msg_type != MSG_JPEG:
            return True
        now = time.monotonic()
        if now - self._last < self.interval:
            return False
        self._last = now
        return True


@router.websocket("/ws/stream/{serial}")
async def ws_stream(
    websocket: WebSocket,
    serial: str,
    maxFps: int | None = Query(None, ge=1, le=120),
    maxSize: int | None = Query(None, ge=0, le=4096),
    bitRate: int | None = Query(None, ge=100_000, le=50_000_000),
) -> None:
    if not await _accept_authorized_ws(websocket):
        return
    ctx: AppContext = websocket.app.state.ctx  # type: ignore[attr-defined]
    target_fps = maxFps if maxFps is not None else ctx.settings.max_fps
    target_size = maxSize if maxSize is not None else ctx.settings.max_size
    target_bitrate = bitRate if bitRate is not None else ctx.settings.bit_rate

    try:
        ctx.monitor.require_device(serial)
    except ApiError as exc:
        await _ws_fail(websocket, exc)
        return

    try:
        mode = await ctx.scrcpy.start_stream(
            serial,
            max_fps=target_fps,
            max_size=target_size,
            bit_rate=target_bitrate,
        )
    except ApiError as exc:
        await _ws_fail(websocket, exc)
        return
    if mode == "jpeg":
        target_fps = min(target_fps, max(1, int(ctx.settings.jpeg_fps)))

    queue = ctx.streams.subscribe(serial)
    gate = _FpsGate(target_fps)

    async def _watch_client_close() -> None:
        try:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    return
        except (WebSocketDisconnect, RuntimeError):
            return

    close_watcher = asyncio.create_task(_watch_client_close())
    try:
        while not close_watcher.done():
            get_task = asyncio.create_task(queue.get())
            done, _pending = await asyncio.wait(
                {get_task, close_watcher},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if close_watcher in done:
                get_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await get_task
                break
            frame = get_task.result()
            if gate.allow(frame):
                await websocket.send_bytes(frame)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except asyncio.CancelledError:
        # 优雅停机取消时静默收尾，不向日志打印冗长 ASGI 异常堆栈
        pass
    except Exception as exc:  # pragma: no cover
        logger.debug("stream websocket 结束（%s）：%s", serial, exc)
    finally:
        close_watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await close_watcher
        ctx.streams.unsubscribe(serial, queue)
        ctx.scrcpy.schedule_idle_stop(serial)


async def _ws_fail(websocket: WebSocket, error: ApiError) -> None:
    with contextlib.suppress(RuntimeError):
        await websocket.send_json(fail(error.code, error.message))
    with contextlib.suppress(RuntimeError):
        await websocket.close(code=1011)


# ---------------------------------------------------------------------- WS 控制
@router.websocket("/ws/control/{serial}")
async def ws_control(websocket: WebSocket, serial: str) -> None:
    if not await _accept_authorized_ws(websocket):
        return
    ctx: AppContext = websocket.app.state.ctx  # type: ignore[attr-defined]
    try:
        ctx.monitor.require_device(serial)
    except ApiError as exc:
        await _ws_fail(websocket, exc)
        return

    try:
        while True:
            message = await websocket.receive_json()
            try:
                payload = await _dispatch_control(ctx, serial, message)
                await websocket.send_json({"type": "ack", "code": 0, "message": "ok", "data": payload})
            except ApiError as exc:
                await websocket.send_json(
                    {"type": "error", "code": exc.code, "message": exc.message, "data": exc.data or {}}
                )
    except (WebSocketDisconnect, RuntimeError):
        pass
    except asyncio.CancelledError:
        pass
    except ValueError:
        with contextlib.suppress(RuntimeError):
            await websocket.send_json({"type": "error", "code": 1400, "message": "消息不是合法 JSON"})


async def _dispatch_control(ctx: AppContext, serial: str, message: dict[str, Any]) -> dict[str, Any]:
    msg_type = str(message.get("type", "")).lower()
    control = ctx.control
    if msg_type == "touch":
        action = str(message.get("action", "")).lower()
        channel = await control.touch(
            serial, action, float(message.get("x", 0.0)), float(message.get("y", 0.0)),
            int(message.get("pointerId", 0)),
        )
        return {"channel": channel}
    if msg_type == "scroll":
        channel = await control.scroll(
            serial,
            float(message.get("x", 0.0)),
            float(message.get("y", 0.0)),
            float(message.get("hScroll", 0.0)),
            float(message.get("vScroll", 0.0)),
        )
        return {"channel": channel}
    if msg_type == "key":
        channel = await control.key(
            serial,
            str(message.get("action", "press")),
            str(message.get("key", "")),
            str(message.get("code", "")),
            str(message.get("text", "")),
        )
        return {"channel": channel}
    if msg_type == "text":
        channel = await control.text(serial, str(message.get("value", "")))
        return {"channel": channel}
    if msg_type in {"ping", "heartbeat"}:
        return {"pong": True}
    raise ApiError(ErrorCode.BAD_REQUEST, f"未知控制消息类型：{message.get('type')!r}")


# ---------------------------------------------------------------------- 监控便捷函数
def _now_ms() -> int:
    return int(time.time() * 1000)


def device_count(monitor: DeviceMonitor) -> int:
    return len(monitor.device_list())


__all__ = ["router", "MSG_CONFIG", "MSG_JPEG", "MSG_VIDEO"]