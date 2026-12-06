"""锁屏唤醒、上滑与密码/图案解锁引擎。

完整链路（对应协议 ``POST /api/devices/{serial}/unlock``）：

1. ``dumpsys`` 判定 ``isAwake`` / ``isLocked``（已解锁则直接返回）；
2. 息屏先发 ``KEYCODE_WAKEUP``（224）点亮；
3. 上滑展开密码键盘（默认 ``(0.5,0.85) -> (0.5,0.25)``）；
4. 按 ``method`` 选择通道注入口令：UHID 虚拟键盘 → scrcpy 文本注入 → ADB ``input``；
5. 必要时回车，再次 ``dumpsys`` 复检，返回 ``unlocked`` / ``isLocked`` / ``methodUsed``。

安全约束：口令只在内存中短暂存在，不写日志、不落盘、不进入任何返回值。
图案解锁通过 scrcpy 控制通道在 3x3 点阵上做连续手势（坐标按屏幕中心方形估算，
属于启发式布局；PIN/密码是首选方式）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from .adb import AdbClient, AdbError
from .config import Settings
from .control import ControlEngine, ControlSession
from .device_monitor import DeviceMonitor
from .errors import ApiError, ErrorCode

logger = logging.getLogger(__name__)

KEYCODE_WAKEUP = 224
KEYCODE_SLEEP = 223

#: 上滑起点/终点（归一化坐标）
SWIPE_START = (0.5, 0.85)
SWIPE_END = (0.5, 0.25)
SWIPE_DURATION_MS = 220

#: 图案点阵在屏幕上的估算区域（相对屏幕宽高的中心方形）
PATTERN_SIZE_RATIO = 0.55
PATTERN_TOP_RATIO = 0.38

MAX_CREDENTIAL_LEN = 128


@dataclass
class UnlockRequest:
    mode: str = "pin_or_password"
    credential: str | None = None
    pattern_nodes: list[int] = field(default_factory=list)
    method: str = "auto"
    swipe_before_input: bool = True
    press_enter: bool = False


@dataclass
class UnlockResult:
    unlocked: bool
    is_locked: bool
    method_used: str

    def to_api(self) -> dict[str, Any]:
        return {"unlocked": self.unlocked, "isLocked": self.is_locked, "methodUsed": self.method_used}


class LockScreenEngine:
    def __init__(
        self,
        settings: Settings,
        adb: AdbClient,
        monitor: DeviceMonitor,
        control: ControlEngine,
        sessions: Any,
        *,
        jpeg_fallback: bool = True,
    ) -> None:
        self.settings = settings
        self.adb = adb
        self.monitor = monitor
        self.control = control
        self.sessions = sessions  # 提供 get_session(serial) 的 ScrcpyManager
        self.jpeg_fallback = jpeg_fallback
        self._secure_flag_alerted: set[str] = set()

    # ------------------------------------------------------------------ 公共入口
    async def unlock(self, serial: str, request: UnlockRequest) -> UnlockResult:
        device = self.monitor.require_device(serial)
        started = time.monotonic()

        secret = self._secret_from_request(request)
        if secret is None:
            raise ApiError(ErrorCode.BAD_REQUEST, "缺少凭据：pin_or_password 需要 credential，pattern 需要 patternNodes")
        validate_secret_len(secret)

        snapshot = await self.monitor.refresh(serial, force=True)
        if snapshot is None:
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, "设备遥测不可用，无法判断解锁状态")

        if not snapshot.is_awake:
            await self._wake(serial)
            snapshot = await self.monitor.refresh(serial, force=True) or snapshot

        if not snapshot.is_locked:
            logger.info("解锁跳过：设备已是解锁状态（serial=%s）", serial)
            return UnlockResult(unlocked=True, is_locked=False, method_used="none")

        if snapshot.has_secure_flag and serial not in self._secure_flag_alerted:
            self._secure_flag_alerted.add(serial)
            self.monitor.alert(serial, "secure_flag_detected", "锁屏存在安全锁标记（FLAG_SECURE），解锁后建议复检")

        session = self._session(serial)
        method = self._resolve_method(request.method, session)

        if request.mode == "pattern":
            if request.swipe_before_input:
                await self.swipe_up(serial)
                await asyncio.sleep(0.45)
            await self._gesture_pattern(serial, request.pattern_nodes)
            method_used = "pattern_gesture"
        else:
            if request.swipe_before_input:
                await self.swipe_up(serial)
                await asyncio.sleep(0.45)
            target_method = "auto" if request.method == "auto" else method
            method_used = await self.control.type_secret(serial, secret, target_method)
            if request.press_enter:
                await asyncio.sleep(0.15)
                await self.control.press_enter(serial)
            await asyncio.sleep(0.35)

        # 复检：刷新两次给系统输入法/锁屏一些时间
        locked = True
        for _ in range(3):
            refreshed = await self.monitor.refresh(serial, force=True)
            if refreshed is not None:
                locked = refreshed.is_locked
            if not locked:
                break
            await asyncio.sleep(0.4)

        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "解锁%s：serial=%s mode=%s method=%s locked=%s 耗时=%sms",
            "成功" if not locked else "失败", serial, request.mode, method_used, locked, elapsed_ms,
        )
        if locked:
            self.monitor.alert(serial, "unlock_failed", "密码校验未通过或注入被系统拒绝")
        return UnlockResult(unlocked=not locked, is_locked=locked, method_used=method_used)

    async def swipe_up(self, serial: str) -> None:
        self.monitor.require_device(serial)
        await self.control.swipe(
            serial, SWIPE_START[0], SWIPE_START[1], SWIPE_END[0], SWIPE_END[1], SWIPE_DURATION_MS
        )

    async def power(self, serial: str, action: str) -> dict[str, Any]:
        self.monitor.require_device(serial)
        snapshot = await self.monitor.refresh(serial, force=True)
        awake = bool(snapshot.is_awake) if snapshot else True
        if action == "wake":
            await self._wake(serial)
        elif action == "sleep":
            await self.control.keyevent(serial, KEYCODE_SLEEP)
        elif action == "toggle":
            await self.control.keyevent(serial, KEYCODE_WAKEUP if not awake else KEYCODE_SLEEP)
        else:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的 power action：{action}")
        await asyncio.sleep(0.4)
        refreshed = await self.monitor.refresh(serial, force=True)
        screen = refreshed.to_api()["screen"] if refreshed else {}
        return {"action": action, "screen": screen}

    async def screenshot(self, serial: str) -> bytes:
        self.monitor.require_device(serial)
        return await self.control.screenshot(serial)

    # ------------------------------------------------------------------ 内部
    async def _wake(self, serial: str) -> None:
        await self.control.keyevent(serial, KEYCODE_WAKEUP)
        await asyncio.sleep(0.35)

    def _session(self, serial: str) -> ControlSession | None:
        try:
            return self.sessions.get_session(serial)
        except Exception:  # pragma: no cover - 防御性
            return None

    def _resolve_method(self, method: str, session: ControlSession | None) -> str:
        if method not in {"auto", "uhid", "scrcpy_text", "adb_input"}:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的解锁方式：{method}")
        if method == "auto":
            if session is not None and session.uhid_keyboard:
                return "uhid"
            if session is not None:
                return "scrcpy_text"
            return "adb_input"
        return method

    def _secret_from_request(self, request: UnlockRequest) -> str | None:
        if request.mode == "pin_or_password":
            credential = (request.credential or "").strip()
            return credential or None
        if request.mode == "pattern":
            nodes = request.pattern_nodes
            if not nodes:
                return None
            if len(nodes) < 4 or len(nodes) > 9:
                raise ApiError(ErrorCode.BAD_REQUEST, "图案节点数量应为 4~9")
            if len(set(nodes)) != len(nodes) or any(n < 1 or n > 9 for n in nodes):
                raise ApiError(ErrorCode.BAD_REQUEST, "图案节点必须为 1~9 且不重复")
            return "".join(str(n) for n in nodes)
        raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的解锁模式：{request.mode}")

    async def _gesture_pattern(self, serial: str, nodes: list[int]) -> None:
        device = self.monitor.require_device(serial)
        width = device.width or 1080
        height = device.height or 2400
        session = self._session(serial)
        points = pattern_points(width, height, nodes)
        if not points:
            raise ApiError(ErrorCode.BAD_REQUEST, "图案节点为空")
        if session is None:
            # ADB 无法做多点连续手势，退化为逐点 swipe（兼容性有限）
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                await self.control.swipe(
                    serial, x1 / width, y1 / height, x2 / width, y2 / height, 120
                )
            return
        first = points[0]
        await self.control.touch(serial, "down", first[0] / width, first[1] / height)
        for x, y in points[1:]:
            await asyncio.sleep(0.03)
            await self.control.touch(serial, "move", x / width, y / height)
        await asyncio.sleep(0.05)
        await self.control.touch(serial, "up", points[-1][0] / width, points[-1][1] / height)


def pattern_points(width: int, height: int, nodes: list[int]) -> list[tuple[int, int]]:
    """把 1~9 的图案节点映射到屏幕像素坐标（3x3 点阵）。"""
    side = int(min(width, height) * PATTERN_SIZE_RATIO)
    left = int(width / 2 - side / 2)
    top = int(height * PATTERN_TOP_RATIO - side / 2)
    step = side / 2.0
    points: list[tuple[int, int]] = []
    for node in nodes:
        row, col = divmod(node - 1, 3)
        points.append((int(left + col * step), int(top + row * step)))
    return points


def validate_secret_len(secret: str) -> None:
    if len(secret) == 0:
        raise ApiError(ErrorCode.BAD_REQUEST, "凭据不能为空")
    if len(secret) > MAX_CREDENTIAL_LEN:
        raise ApiError(ErrorCode.BAD_REQUEST, "凭据长度超限")