"""scrcpy 会话参数传递与动态重配置测试（无真机）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.config import Settings
from app.device_monitor import DeviceMonitor, DeviceState, EventBus
from app.mock import MockAdb
from app.scrcpy_manager import ScrcpyManager
from app.streams import StreamHub


def _fake_manager() -> tuple[ScrcpyManager, list[tuple[int, int, int]], list[str]]:
    settings = Settings(mock=False, adb_path="adb", scrcpy_version="4.1")
    adb = MockAdb([])
    monitor = DeviceMonitor(settings, adb, EventBus())
    monitor.devices["SER120"] = DeviceState(serial="SER120", usb_state="device", width=1080, height=2400)
    streams = StreamHub(monitor)
    manager = ScrcpyManager(settings, adb, monitor, streams)

    started: list[tuple[int, int, int]] = []
    stopped: list[str] = []

    async def fake_start_scrcpy(
        serial: str,
        *,
        max_fps: int | None = None,
        max_size: int | None = None,
        bit_rate: int | None = None,
    ):
        eff = (
            settings.max_fps if max_fps is None else max_fps,
            settings.max_size if max_size is None else max_size,
            settings.bit_rate if bit_rate is None else bit_rate,
        )
        started.append(eff)
        session = SimpleNamespace(
            serial=serial,
            max_fps=eff[0],
            max_size=eff[1],
            bit_rate=eff[2],
            closed=False,
        )
        manager.sessions[serial] = session  # type: ignore[assignment]
        return session

    async def fake_stop_session(serial: str) -> None:
        if manager.sessions.pop(serial, None) is not None:
            stopped.append(serial)

    manager._start_scrcpy = fake_start_scrcpy  # type: ignore[method-assign]
    manager.stop_session = fake_stop_session  # type: ignore[method-assign]
    return manager, started, stopped


def test_server_command_accepts_120fps_and_original_size() -> None:
    settings = Settings(mock=False, adb_path="adb", scrcpy_version="4.1", max_fps=60, max_size=1600, bit_rate=8_000_000)
    adb = MockAdb([])
    monitor = DeviceMonitor(settings, adb, EventBus())
    manager = ScrcpyManager(settings, adb, monitor, StreamHub(monitor))

    cmd, _ = manager._server_command("SER120", max_fps=120, max_size=0, bit_rate=12_000_000)
    shell_arg = cmd[-1]
    assert "max_fps=120" in shell_arg
    assert "max_size=0" in shell_arg
    assert "video_bit_rate=12000000" in shell_arg
    assert "send_stream_meta=true" in shell_arg


def test_start_stream_reuses_same_params_and_reconfigures_on_change() -> None:
    async def scenario() -> None:
        manager, started, stopped = _fake_manager()

        assert await manager.start_stream("SER120", max_fps=60, max_size=1600, bit_rate=8_000_000) == "scrcpy"
        assert started == [(60, 1600, 8_000_000)]
        assert stopped == []

        # 参数未变时直接复用当前会话
        assert await manager.start_stream("SER120", max_fps=60, max_size=1600, bit_rate=8_000_000) == "scrcpy"
        assert len(started) == 1
        assert stopped == []

        # 切换到 120 FPS 时停止旧会话并按新参数启动
        assert await manager.start_stream("SER120", max_fps=120, max_size=1600, bit_rate=8_000_000) == "scrcpy"
        assert stopped == ["SER120"]
        assert started == [(60, 1600, 8_000_000), (120, 1600, 8_000_000)]

        # 切换 maxSize=0（原画）也触发重配置
        assert await manager.start_stream("SER120", max_fps=120, max_size=0, bit_rate=12_000_000) == "scrcpy"
        assert stopped == ["SER120", "SER120"]
        assert started[-1] == (120, 0, 12_000_000)

    asyncio.run(scenario())
