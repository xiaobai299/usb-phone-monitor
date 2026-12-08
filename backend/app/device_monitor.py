"""设备状态池、USB 热插拔守护与遥测广播。

设计要点：
- **热插拔**：优先 ``adb track-devices`` 长连接（插拔 < 1s 感知）；连续失败
  时退化为 ``adb devices`` 轮询，保证 adb 版本差异下依然可用。
- **状态池**：``serial -> DeviceState``，REST 与 WebSocket 读同一份状态。
- **遥测**：每 ``telemetry_interval`` 秒对在线设备并发采集一次，通过
  :class:`EventBus` 推送 ``telemetry_update``，并在锁屏态/安全窗口变化时
  推送 ``device_state_changed`` / ``alert``。
- **只读**：遥测阶段只执行 ``getprop`` / ``wm size`` / ``dumpsys``，不修改设备。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from .adb import AdbClient, AdbError
from .config import Settings
from .errors import ApiError, ErrorCode
from .telemetry import TELEMETRY_SCRIPT, TelemetrySnapshot, build_snapshot

logger = logging.getLogger(__name__)

#: ``adb devices`` 中出现、但未授权/离线时也保留的状态集合
KNOWN_STATES = {"device", "unauthorized", "offline", "connecting", "authorizing", "recovery"}


def _now_ms() -> int:
    return int(time.time() * 1000)


class EventBus:
    """极简广播总线：每个订阅者一个队列，慢客户端丢弃最旧事件。"""

    def __init__(self, max_queue: int = 256) -> None:
        self._subscribers: set[asyncio.Queue[dict]] = set()
        self._max_queue = max_queue

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=self._max_queue)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event: dict) -> None:
        """非阻塞广播；队列满时丢弃最旧事件，保证监视端永不阻塞设备循环。"""
        for queue in list(self._subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)


@dataclass(slots=True)
class DeviceState:
    """单台设备在状态池中的完整快照。"""

    serial: str
    usb_state: str = "device"
    model: str = ""
    brand: str = ""
    android_version: str = ""
    sdk: int = 0
    width: int = 0
    height: int = 0
    is_awake: bool | None = None
    is_locked: bool | None = None
    has_secure_flag: bool = False
    current_activity: str = ""
    battery_level: int | None = None
    battery_charging: bool = False
    battery_temp_c: float | None = None
    stream_active: bool = False
    stream_fps: float = 0.0
    stream_codec: str = "h264"
    touch_inject: bool = True
    uhid_keyboard: bool = False
    last_seen: float = field(default_factory=time.time)
    last_telemetry: float = 0.0
    telemetry_error: str = ""

    def apply(self, snapshot: TelemetrySnapshot) -> None:
        self.model = snapshot.model or self.model
        self.brand = snapshot.brand or self.brand
        self.android_version = snapshot.android_version or self.android_version
        self.sdk = snapshot.sdk or self.sdk
        self.width = snapshot.width or self.width
        self.height = snapshot.height or self.height
        if snapshot.is_awake is not None:
            self.is_awake = snapshot.is_awake
        if snapshot.is_locked is not None:
            self.is_locked = snapshot.is_locked
        self.has_secure_flag = snapshot.has_secure_flag
        self.current_activity = snapshot.current_activity or self.current_activity
        if snapshot.battery_level is not None:
            self.battery_level = snapshot.battery_level
        self.battery_charging = snapshot.battery_charging
        if snapshot.battery_temp_c is not None:
            self.battery_temp_c = snapshot.battery_temp_c
        self.last_telemetry = time.time()
        self.last_seen = time.time()
        self.telemetry_error = ""

    def to_api(self) -> dict:
        """转换为 ``docs/PROTOCOL.md`` 2.2 节约定的设备对象。"""
        return {
            "serial": self.serial,
            "usbState": self.usb_state,
            "model": self.model,
            "brand": self.brand,
            "androidVersion": self.android_version,
            "sdk": self.sdk,
            "resolution": {"width": self.width, "height": self.height},
            "screen": {
                "isAwake": bool(self.is_awake) if self.is_awake is not None else False,
                "isLocked": bool(self.is_locked) if self.is_locked is not None else False,
                "hasSecureFlag": self.has_secure_flag,
                "currentActivity": self.current_activity,
            },
            "battery": {
                "level": self.battery_level if self.battery_level is not None else 0,
                "charging": self.battery_charging,
                "tempC": self.battery_temp_c if self.battery_temp_c is not None else 0.0,
            },
            "stream": {
                "active": self.stream_active,
                "fps": self.stream_fps,
                "codec": self.stream_codec,
            },
            "capabilities": {
                "touchInject": self.touch_inject,
                "uhidKeyboard": self.uhid_keyboard,
            },
        }


class DeviceMonitor:
    """USB 设备监控守护。"""

    def __init__(self, settings: Settings, adb: AdbClient, bus: EventBus | None = None) -> None:
        self.settings = settings
        self.adb = adb
        self.bus = bus or EventBus()
        self.devices: dict[str, DeviceState] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()
        self._running = False
        self._unauthorized_alerted: set[str] = set()
        self._secure_alerted: set[str] = set()
        self._track_failures = 0

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._spawn(self._track_supervisor())
        self._spawn(self._telemetry_loop())
        logger.info("设备监控已启动（adb=%s, mock=%s）", self.adb.adb_path if isinstance(self.adb, AdbClient) else "custom", self.settings.mock)

    async def stop(self) -> None:
        self._running = False
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()
        self.devices.clear()

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ 热插拔
    def _reconcile_events(self, events: list[tuple[str, str]]) -> None:
        """按当前全量设备快照增量同步连接、状态变化与已拔出设备。"""
        current = {serial for serial, _state in events}
        for serial, state in events:
            self._handle_track_event(serial, state)
        for serial in list(self.devices):
            if serial not in current:
                self._handle_track_event(serial, "disconnected")

    async def sync_devices(self) -> list[dict[str, Any]]:
        """主动通过 ``adb devices`` 对齐一次当前在线设备列表。"""
        if not self.adb.available:
            return self.device_list()
        try:
            events = await self.adb.list_devices()
        except (AdbError, OSError) as exc:
            logger.debug("同步设备列表失败：%s", exc)
            return self.device_list()
        self._reconcile_events(events)
        return self.device_list()

    async def _track_supervisor(self) -> None:
        """track-devices 优先；连续失败则退回轮询。"""
        while self._running:
            if not self.adb.available:
                await asyncio.sleep(2.0)
                continue
            try:
                track_snapshots = getattr(self.adb, "track_snapshots", None)
                if callable(track_snapshots):
                    async for snapshot in track_snapshots():
                        self._track_failures = 0
                        self._reconcile_events(snapshot)
                else:
                    async for serial, state in self.adb.track_devices():
                        self._track_failures = 0
                        self._handle_track_event(serial, state)
            except asyncio.CancelledError:
                raise
            except (AdbError, OSError, RuntimeError) as exc:
                self._track_failures += 1
                logger.warning("track-devices 中断（第 %s 次）：%s", self._track_failures, exc)
                if self._track_failures >= 2:
                    await self._poll_loop()
                    continue
            if self._running:
                await asyncio.sleep(min(5.0, 0.5 * self._track_failures + 0.5))

    async def _poll_loop(self) -> None:
        """``adb devices`` 轮询兜底。"""
        logger.info("切换到 adb devices 轮询模式")
        while self._running and self._track_failures >= 2:
            try:
                events = await self.adb.list_devices()
                self._reconcile_events(events)
            except asyncio.CancelledError:
                raise
            except (AdbError, OSError) as exc:
                logger.debug("设备轮询失败：%s", exc)
            await asyncio.sleep(1.0)

    def _handle_track_event(self, serial: str, state: str) -> None:
        state = (state or "").strip()
        if not serial:
            return
        if state in {"disconnected", "absent", "noserial"}:
            device = self.devices.pop(serial, None)
            self._unauthorized_alerted.discard(serial)
            self._secure_alerted.discard(serial)
            if device is not None:
                self.bus.publish(
                    {"type": "device_disconnected", "serial": serial, "ts": _now_ms()}
                )
                logger.info("设备已断开：%s", serial)
            return

        device = self.devices.get(serial)
        is_new = device is None
        if device is None:
            device = DeviceState(serial=serial, usb_state=state)
            self.devices[serial] = device
            self._locks.setdefault(serial, asyncio.Lock())
            self.bus.publish(
                {
                    "type": "device_connected",
                    "serial": serial,
                    "device": device.to_api(),
                    "ts": _now_ms(),
                }
            )
            logger.info("设备已连接：%s（%s）", serial, state)
            # 仅设备处于 device 可用态时立即采集遥测，避免 offline/unauthorized 抛未捕获异常
            if state == "device":
                self._spawn(self.refresh(serial, force=True))
        elif device.usb_state != state:
            prev_state = device.usb_state
            device.usb_state = state
            self.bus.publish(
                {
                    "type": "device_state_changed",
                    "serial": serial,
                    "device": device.to_api(),
                    "ts": _now_ms(),
                }
            )
            if state == "device" and prev_state != "device":
                self._spawn(self.refresh(serial, force=True))
        device.last_seen = time.time()

        if state == "unauthorized" and serial not in self._unauthorized_alerted:
            self._unauthorized_alerted.add(serial)
            self.bus.publish(
                {
                    "type": "alert",
                    "level": "warn",
                    "code": "unauthorized",
                    "serial": serial,
                    "message": "设备未授权 USB 调试：请在手机上点击「允许 USB 调试」并勾选始终允许。",
                    "ts": _now_ms(),
                }
            )
        elif state == "device":
            self._unauthorized_alerted.discard(serial)
        if is_new and state == "device":
            self.bus.publish({"type": "telemetry_update", "devices": self.device_list(), "ts": _now_ms()})

    # ------------------------------------------------------------------ 遥测
    async def _telemetry_loop(self) -> None:
        while self._running:
            started = time.monotonic()
            await self.sync_devices()
            targets = [d for d in self.devices.values() if d.usb_state == "device"]
            if targets:
                await asyncio.gather(
                    *(self.refresh(device.serial) for device in targets),
                    return_exceptions=True,
                )
                self.bus.publish({"type": "telemetry_update", "devices": self.device_list(), "ts": _now_ms()})
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(0.2, self.settings.telemetry_interval - elapsed))

    async def refresh(self, serial: str, *, force: bool = False) -> DeviceState:
        """采集单台设备遥测并更新状态池（并发安全）。"""
        device = self.devices.get(serial)
        if device is None:
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, f"设备未连接：{serial}")
        if device.usb_state == "unauthorized":
            raise ApiError(ErrorCode.DEVICE_UNAUTHORIZED, "设备未授权 USB 调试，请先在手机上允许调试")
        if device.usb_state != "device":
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, f"设备当前不可用（{device.usb_state}）：{serial}")

        lock = self._locks.setdefault(serial, asyncio.Lock())
        if lock.locked() and not force:
            return device
        async with lock:
            previous_locked = device.is_locked
            previous_secure = device.has_secure_flag
            try:
                output = await self.adb.shell(serial, TELEMETRY_SCRIPT, timeout=10.0)
                device.apply(build_snapshot(output))
            except (AdbError, OSError) as exc:
                device.telemetry_error = str(exc)
                logger.debug("遥测失败 %s：%s", serial, exc)
                return device

        if previous_locked != device.is_locked:
            self.bus.publish(
                {
                    "type": "device_state_changed",
                    "serial": serial,
                    "device": device.to_api(),
                    "ts": _now_ms(),
                }
            )
        if device.has_secure_flag and serial not in self._secure_alerted:
            self._secure_alerted.add(serial)
            self.bus.publish(
                {
                    "type": "alert",
                    "level": "warn",
                    "code": "secure_flag_detected",
                    "serial": serial,
                    "message": "当前窗口带 FLAG_SECURE（常见于国产 ROM 安全键盘），截屏可能为黑屏；建议关闭系统“安全键盘”或使用盲输解锁面板。",
                    "ts": _now_ms(),
                }
            )
        elif not device.has_secure_flag:
            self._secure_alerted.discard(serial)
        return device

    # ------------------------------------------------------------------ 查询
    def device_list(self) -> list[dict]:
        return [self.devices[serial].to_api() for serial in sorted(self.devices)]

    def require_device(self, serial: str) -> DeviceState:
        device = self.devices.get(serial)
        if device is None:
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, f"设备未找到：{serial}")
        if device.usb_state == "unauthorized":
            raise ApiError(ErrorCode.DEVICE_UNAUTHORIZED, "设备未授权 USB 调试，请先在手机上允许调试")
        if device.usb_state != "device":
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, f"设备当前不可用（{device.usb_state}）：{serial}")
        return device

    def get(self, serial: str) -> DeviceState | None:
        return self.devices.get(serial)

    def set_stream_state(self, serial: str, *, active: bool, fps: float, codec: str) -> None:
        device = self.devices.get(serial)
        if device is None:
            return
        device.stream_active = active
        device.stream_fps = round(fps, 1)
        device.stream_codec = codec

    def set_capabilities(self, serial: str, *, touch_inject: bool, uhid_keyboard: bool) -> None:
        device = self.devices.get(serial)
        if device is None:
            return
        device.touch_inject = touch_inject
        device.uhid_keyboard = uhid_keyboard

    def snapshot_event(self) -> dict:
        return {"type": "snapshot", "devices": self.device_list(), "ts": _now_ms()}

    def alert(self, serial: str | None, code: str, message: str, level: str = "warn") -> None:
        self.bus.publish(
            {
                "type": "alert",
                "level": level,
                "code": code,
                "serial": serial,
                "message": message,
                "ts": _now_ms(),
            }
        )

    async def subscribe(self) -> AsyncIterator[dict]:
        """监控事件异步迭代器（供 WebSocket 使用）。"""
        queue = self.bus.subscribe()
        try:
            while True:
                yield await queue.get()
        finally:
            self.bus.unsubscribe(queue)