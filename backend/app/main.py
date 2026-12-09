"""FastAPI 入口。

启动：``python -m app.main``（等价于 ``python -m app``），默认只监听
``127.0.0.1:8765``，与前端 Vite 开发服务器（``localhost:5173``）通过 CORS 联调。

Mock 模式：``UPHONE_MOCK=1 python -m app.main``，无需 adb/真机即可跑通全部 REST
与 WebSocket（两台虚拟设备、假视频流、模拟解锁）。
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import BACKEND_DIR, Settings
from .context import AppContext
from .display_routes import display_router
from .errors import ApiError, ErrorCode, error_response, ok
from .routes import router
from .security import (
    SecretRedactingFilter,
    extract_http_api_token,
    is_allowed_host,
    is_allowed_origin,
    validate_cors_origins,
    verify_api_token,
)


class _QuietPollingAccessFilter(logging.Filter):
    """过滤高频 200 OK 状态轮询日志，避免 desktop.log 无意义膨胀。"""

    _QUIET_PATHS = (
        '"GET /api/display/monitors HTTP/',
        '"GET /api/devices HTTP/',
        '"GET /api/system/health HTTP/',
    )

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if " 200" in msg and any(token in msg for token in self._QUIET_PATHS):
            return False
        return True


def configure_logging(level: str = "INFO") -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    # Windows 控制台默认 GBK，中文日志会变乱码；尽量切到 UTF-8（失败则忽略）。
    with contextlib.suppress(Exception):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
        force=True,
    )
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _QuietPollingAccessFilter) for f in access_logger.filters):
        access_logger.addFilter(_QuietPollingAccessFilter())
    for target_logger in (logging.getLogger(), access_logger, logging.getLogger("uvicorn.error")):
        if not any(isinstance(f, SecretRedactingFilter) for f in target_logger.filters):
            target_logger.addFilter(SecretRedactingFilter())
        for handler in target_logger.handlers:
            if not any(isinstance(f, SecretRedactingFilter) for f in handler.filters):
                handler.addFilter(SecretRedactingFilter())


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging(settings.log_level)
    context = AppContext.build(settings)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ARG001
        await context.start()
        try:
            yield
        finally:
            await context.stop()

    app = FastAPI(
        title="USB Phone Monitor Backend",
        version=__version__,
        description="USB/ADB 设备监控、scrcpy H.264 推流与锁屏密码解锁",
        lifespan=lifespan,
    )
    app.state.ctx = context

    cors_origins = validate_cors_origins(settings.cors_origins)

    @app.middleware("http")
    async def _local_security_guard(request: Request, call_next):
        if not is_allowed_host(request.headers.get("host")):
            return JSONResponse(
                status_code=403,
                content={"code": ErrorCode.BAD_REQUEST, "data": {}, "message": "拒绝非本机回环 Host 访问"},
            )
        if not is_allowed_origin(request.headers.get("origin"), cors_origins):
            return JSONResponse(
                status_code=403,
                content={"code": ErrorCode.BAD_REQUEST, "data": {}, "message": "拒绝未授权的来源 Origin"},
            )
        path = request.url.path
        if (
            request.method != "OPTIONS"
            and path.startswith("/api/")
            and path not in {"/api/system/health", "/api/system/shutdown"}
            and not verify_api_token(extract_http_api_token(request), settings.api_token)
        ):
            return JSONResponse(
                status_code=401,
                content={"code": ErrorCode.BAD_REQUEST, "data": {}, "message": "缺少或无效的本地引擎访问密钥"},
            )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cors_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )
    app.include_router(router)
    app.include_router(display_router)

    if settings.static_dir is not None:
        static_root = settings.static_dir.resolve()
        assets_dir = static_root / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

        @app.get("/{asset_path:path}", include_in_schema=False)
        async def serve_spa(asset_path: str) -> FileResponse:
            if asset_path.startswith(("api/", "ws/")):
                raise HTTPException(status_code=404, detail="Not Found")
            candidate = (static_root / asset_path).resolve()
            if asset_path and candidate.is_relative_to(static_root) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(static_root / "index.html")
    else:
        fallback_dist = (BACKEND_DIR.parent / "frontend" / "dist").resolve()
        if (fallback_dist / "index.html").is_file():
            assets_dir = fallback_dist / "assets"
            if assets_dir.is_dir():
                app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="tablet-frontend-assets")

            @app.get("/tablet", include_in_schema=False)
            @app.get("/tablet/{_rest:path}", include_in_schema=False)
            async def serve_tablet_spa(_rest: str = "") -> FileResponse:
                return FileResponse(fallback_dist / "index.html")

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # 只回传字段位置与原因，绝不回显请求值（解锁请求里可能含有密码）
        errors = [
            {"loc": list(err.get("loc", [])), "msg": err.get("msg", ""), "type": err.get("type", "")}
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=400,
            content={"code": ErrorCode.BAD_REQUEST, "data": {"errors": errors}, "message": "请求参数不合法"},
        )

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:
        logging.getLogger(__name__).exception("未处理异常：%s", exc)
        return JSONResponse(
            status_code=500,
            content={"code": ErrorCode.INTERNAL, "data": {}, "message": "服务内部错误"},
        )

    return app


app = create_app()


def main() -> None:
    settings = app.state.ctx.settings
    logging.getLogger(__name__).info(
        "启动 USB Phone Monitor 后端：http://%s:%s（mock=%s）",
        settings.host,
        settings.port,
        settings.mock,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level.lower(),
            use_colors=bool(getattr(sys.stdout, "isatty", lambda: False)()),
            timeout_graceful_shutdown=1,
        )
    )
    app.state.uvicorn_server = server
    server.run()


if __name__ == "__main__":
    main()