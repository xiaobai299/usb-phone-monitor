"""应用级依赖容器：把 adb / 监控 / 推流 / 控制 / 解锁 / 诊断串成一个上下文。"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from .adb import AdbClient, AdbError
from .config import Settings
from .control import ControlEngine
from .device_monitor import DeviceMonitor, EventBus
from .diagnose import Diagnoser
from .display_manager import ExtendDisplayManager
from .errors import ApiError
from .mock import MockAdb
from .scrcpy_manager import ScrcpyManager
from .streams import StreamHub
from .unlock import LockScreenEngine

logger = logging.getLogger(__name__)

ADB_VERSION_TTL = 15.0


@dataclass
class AppContext:
    settings: Settings
    adb: AdbClient | MockAdb
    bus: EventBus
    monitor: DeviceMonitor
    streams: StreamHub
    scrcpy: ScrcpyManager
    control: ControlEngine
    unlock: LockScreenEngine
    diagnose: Diagnoser
    display: ExtendDisplayManager
    started_at: float = field(default_factory=time.time)
    _adb_version: str = ""
    _adb_version_at: float = 0.0

    @classmethod
    def build(cls, settings: Settings) -> "AppContext":
        adb: AdbClient | MockAdb = MockAdb() if settings.mock else AdbClient(settings.adb_path)
        bus = EventBus()
        monitor = DeviceMonitor(settings, adb, bus)
        streams = StreamHub(monitor)
        scrcpy = ScrcpyManager(settings, adb, monitor, streams)
        control = ControlEngine(settings, adb, monitor, scrcpy.get_session)
        unlock = LockScreenEngine(
            settings,
            adb,
            monitor,
            control,
            scrcpy,
            jpeg_fallback=settings.jpeg_fallback,
        )
        return cls(
            settings=settings,
            adb=adb,
            bus=bus,
            monitor=monitor,
            streams=streams,
            scrcpy=scrcpy,
            control=control,
            unlock=unlock,
            diagnose=Diagnoser(settings, adb, monitor, scrcpy),
            display=ExtendDisplayManager(
                settings,
                adb,
                bus=bus,
                monitor=monitor,
                on_before_start=lambda: scrcpy.pause_idle_streams(force=False),
            ),
        )

    async def start(self) -> None:
        if self.settings.mock:
            logger.warning("以 Mock 模式启动：使用两台虚拟设备，不接触真实 adb")
        await self.monitor.start()
        await self.scrcpy.start()
        await self.display.start()
        logger.info("后端上下文已启动（mock=%s）", self.settings.mock)

    async def stop(self) -> None:
        await self.display.stop()
        await self.scrcpy.stop()
        await self.monitor.stop()
        closer = getattr(self.adb, "close", None)
        if callable(closer):
            closer()

    # ------------------------------------------------------------------ 工具
    async def adb_version(self) -> str:
        now = time.monotonic()
        if self._adb_version and now - self._adb_version_at < ADB_VERSION_TTL:
            return self._adb_version
        try:
            self._adb_version = await self.adb.version()  # type: ignore[union-attr]
        except (AdbError, OSError, ApiError) as exc:
            logger.debug("读取 adb 版本失败：%s", exc)
            self._adb_version = ""
        self._adb_version_at = now
        return self._adb_version

    async def health(self) -> dict[str, Any]:
        version = await self.adb_version()
        server = self.settings.scrcpy_server_path
        return {
            "status": "ok",
            "version": self.settings.app_version,
            "uptimeSeconds": int(time.time() - self.started_at),
            "mock": self.settings.mock,
            "adbAvailable": bool(version),
            "adbVersion": version,
            "scrcpyServerReady": bool(server and server.is_file()),
            "scrcpyVersion": self.settings.scrcpy_version,
            "deviceCount": len(self.monitor.device_list()),
        }