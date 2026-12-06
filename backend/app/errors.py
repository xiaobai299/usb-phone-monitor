"""统一错误码与 ``{ code, data, message }`` 响应包装。

错误码约定（见 ``docs/PROTOCOL.md`` 第 1 节）：

=====  ==========================================
code   含义
=====  ==========================================
0      成功
1001   ADB 未就绪
1002   设备未找到
1003   设备未授权（未开启 USB 调试授权）
1004   模拟输入权限受限（INJECT_EVENTS 被 ROM 拦截）
1005   解锁失败
1006   视频流不可用
1007   scrcpy-server 未就绪
1400   参数错误
1500   服务内部错误
=====  ==========================================
"""

from __future__ import annotations

from typing import Any, Final

from fastapi.responses import JSONResponse


class ErrorCode:
    OK: Final = 0
    ADB_UNAVAILABLE: Final = 1001
    DEVICE_NOT_FOUND: Final = 1002
    DEVICE_UNAUTHORIZED: Final = 1003
    INJECT_DENIED: Final = 1004
    UNLOCK_FAILED: Final = 1005
    STREAM_UNAVAILABLE: Final = 1006
    SCRCPY_UNAVAILABLE: Final = 1007
    BAD_REQUEST: Final = 1400
    INTERNAL: Final = 1500


class ApiError(Exception):
    """可直接映射为统一错误响应的业务异常。"""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        data: Any = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
        self.http_status = http_status if http_status is not None else _default_status(code)


def _default_status(code: int) -> int:
    if code == ErrorCode.OK:
        return 200
    if code in (ErrorCode.DEVICE_NOT_FOUND,):
        return 404
    if code in (ErrorCode.DEVICE_UNAUTHORIZED, ErrorCode.INJECT_DENIED):
        return 409
    if code in (
        ErrorCode.ADB_UNAVAILABLE,
        ErrorCode.STREAM_UNAVAILABLE,
        ErrorCode.SCRCPY_UNAVAILABLE,
    ):
        return 503
    if code == ErrorCode.BAD_REQUEST:
        return 400
    if code == ErrorCode.UNLOCK_FAILED:
        return 200  # 解锁失败属于业务结果，返回 200 + 业务码
    return 500


def ok(data: Any = None, message: str = "ok") -> dict[str, Any]:
    """构造成功响应体。"""
    return {"code": ErrorCode.OK, "data": data if data is not None else {}, "message": message}


def fail(code: int, message: str, data: Any = None) -> dict[str, Any]:
    """构造失败响应体（供 WebSocket 或非 HTTP 场景使用）。"""
    return {"code": code, "data": data if data is not None else {}, "message": message}


def error_response(error: ApiError) -> JSONResponse:
    """把 :class:`ApiError` 转成 FastAPI 响应。"""
    return JSONResponse(
        status_code=error.http_status,
        content={"code": error.code, "data": error.data or {}, "message": error.message},
    )