"""锁屏解锁引擎测试（MockAdb，无真机）。"""

from __future__ import annotations

import asyncio
import logging

import pytest

from app.config import Settings
from app.control import ControlEngine
from app.device_monitor import DeviceMonitor, EventBus
from app.errors import ApiError, ErrorCode
from app.mock import MOCK_PASSWORD, MockAdb, MockDevice
from app.unlock import LockScreenEngine, UnlockRequest, pattern_points


async def _make_engine(devices: list[MockDevice] | None = None):
    adb = MockAdb(devices)
    monitor = DeviceMonitor(Settings(mock=True, adb_path=None), adb, EventBus())
    await monitor.start()
    await _wait_for_device(monitor, (devices or [MockDevice(serial="MOCK0001", model="Pixel 8 Pro", brand="google")])[0].serial)
    control = ControlEngine(Settings(mock=True, adb_path=None), adb, monitor, lambda serial: None)

    class _NoSessions:
        def get_session(self, serial: str):
            return None

    engine = LockScreenEngine(
        Settings(mock=True, adb_path=None), adb, monitor, control, _NoSessions(), jpeg_fallback=True
    )
    return engine, monitor, adb


async def _wait_for_device(monitor: DeviceMonitor, serial: str, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if monitor.get(serial) is not None:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"设备 {serial} 未在 {timeout}s 内出现")


def test_unlock_with_correct_pin(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        engine, monitor, adb = await _make_engine()
        try:
            result = await engine.unlock(
                "MOCK0001",
                UnlockRequest(mode="pin_or_password", credential=MOCK_PASSWORD, method="auto"),
            )
            assert result.unlocked is True
            assert result.is_locked is False
            assert result.method_used == "adb_input"
            assert adb.devices["MOCK0001"].locked is False
            assert result.to_api() == {"unlocked": True, "isLocked": False, "methodUsed": "adb_input"}
        finally:
            await monitor.stop()

    asyncio.run(scenario())
    assert MOCK_PASSWORD not in caplog.text, "日志中不得出现口令明文"


def test_unlock_with_wrong_pin_stays_locked() -> None:
    async def scenario() -> None:
        engine, monitor, adb = await _make_engine()
        try:
            result = await engine.unlock(
                "MOCK0001",
                UnlockRequest(mode="pin_or_password", credential="000000", method="adb_input", press_enter=True),
            )
            assert result.unlocked is False
            assert result.is_locked is True
            assert adb.devices["MOCK0001"].locked is True
        finally:
            await monitor.stop()

    asyncio.run(scenario())


def test_unlock_skips_when_already_unlocked() -> None:
    devices = [MockDevice(serial="MOCK0002", model="Xiaomi 14 Ultra", brand="Xiaomi", locked=False)]

    async def scenario() -> None:
        engine, monitor, _adb = await _make_engine(devices)
        try:
            result = await engine.unlock(
                "MOCK0002", UnlockRequest(mode="pin_or_password", credential="whatever")
            )
            assert result.unlocked is True
            assert result.method_used == "none"
        finally:
            await monitor.stop()

    asyncio.run(scenario())


def test_unlock_rejects_missing_credential() -> None:
    async def scenario() -> None:
        engine, monitor, _adb = await _make_engine()
        try:
            with pytest.raises(ApiError) as excinfo:
                await engine.unlock("MOCK0001", UnlockRequest(mode="pin_or_password", credential="  "))
            assert excinfo.value.code == ErrorCode.BAD_REQUEST
        finally:
            await monitor.stop()

    asyncio.run(scenario())


def test_unlock_unknown_device() -> None:
    async def scenario() -> None:
        engine, monitor, _adb = await _make_engine()
        try:
            with pytest.raises(ApiError) as excinfo:
                await engine.unlock("NOPE", UnlockRequest(credential="123456"))
            assert excinfo.value.code == ErrorCode.DEVICE_NOT_FOUND
        finally:
            await monitor.stop()

    asyncio.run(scenario())


def test_pattern_validation() -> None:
    async def scenario() -> None:
        engine, monitor, _adb = await _make_engine()
        try:
            with pytest.raises(ApiError) as excinfo:
                await engine.unlock("MOCK0001", UnlockRequest(mode="pattern", pattern_nodes=[1, 2, 3]))
            assert excinfo.value.code == ErrorCode.BAD_REQUEST
            with pytest.raises(ApiError):
                await engine.unlock("MOCK0001", UnlockRequest(mode="pattern", pattern_nodes=[1, 1, 2, 3, 4]))
            with pytest.raises(ApiError):
                await engine.unlock("MOCK0001", UnlockRequest(mode="pattern", pattern_nodes=[1, 2, 3, 10]))
        finally:
            await monitor.stop()

    asyncio.run(scenario())


def test_pattern_points_map_to_pixels() -> None:
    points = pattern_points(1080, 2400, [1, 2, 3, 6, 9])
    assert len(points) == 5
    for x, y in points:
        assert 0 <= x < 1080 and 0 <= y < 2400
    # 节点 1 在左上、节点 9 在右下
    assert points[0][0] < 540 and points[0][1] < 1200
    assert points[-1][0] > 540 and points[-1][1] > 1200