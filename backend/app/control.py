"""电脑端输入注入引擎。

分层策略（``method="auto"`` 时按顺序尝试）：

1. **uhid**：scrcpy-server 以 ``keyboard=uhid`` 启动时，把字符编码成 USB HID
   键盘报告注入，系统会把它当作物理外设键盘，可绕开部分国产 ROM 对
   ``INJECT_EVENTS`` 的限制（锁屏输密码的关键通路）。
2. **scrcpy_text**：经 scrcpy 控制通道发送 ``INJECT_TEXT`` / ``INJECT_KEYCODE``。
3. **adb_input**：``adb shell input`` 兜底。

安全约束：任何日志、异常、审计记录都不得包含密码明文；本模块只记录
「注入了多少个字符」「使用了哪种通道」。
"""

from __future__ import annotations

import asyncio
import logging
import shlex
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from .adb import AdbClient, AdbError
from .device_monitor import DeviceMonitor
from .errors import ApiError, ErrorCode
from .scrcpy_protocol import (
    ACTION_DOWN,
    ACTION_MOVE,
    ACTION_UP,
    KEY_ACTION_DOWN,
    KEY_ACTION_UP,
    KEYCODE_ENTER,
    KEYCODE_SLEEP,
    KEYCODE_WAKEUP,
    SCREEN_POWER_NORMAL,
    SCREEN_POWER_OFF,
    ControlMessage,
    android_keycode_for_char,
    hid_report_for_char,
    hid_report_for_keycode,
    keycode_from_name,
)

logger = logging.getLogger(__name__)

#: scrcpy 控制通道上送 HID 报告时使用的默认 UHID 设备 id
UHID_KEYBOARD_ID = 1
#: 滚轮缩放（Android AXIS_VSCROLL 范围映射到 i16 [-32768, 32767]）
SCROLL_UNIT = 4096


class ControlSession(Protocol):
    """控制引擎需要的最小 scrcpy 会话接口。"""

    serial: str
    video_width: int
    video_height: int
    uhid_keyboard: bool
    control_available: bool

    def send_control(self, payload: bytes) -> None: ...


SessionProvider = Callable[[str], ControlSession | None]


class _NoopSession:
    """单元测试 / 无 scrcpy 时使用的空会话。"""

    serial = ""
    video_width = 0
    video_height = 0
    uhid_keyboard = False
    control_available = False

    def send_control(self, payload: bytes) -> None:
        raise ApiError(ErrorCode.STREAM_UNAVAILABLE, "scrcpy 控制通道未就绪")


@dataclass(slots=True)
class _TouchTrace:
    """adb 兜底模式下记录一次触摸手势，抬起时用 input swipe/tap 复现。"""

    start_x: int
    start_y: int
    last_x: int
    last_y: int
    started_at: float = field(default_factory=time.monotonic)
    points: int = 1


def _clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def _is_inject_denied(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        marker in lowered
        for marker in (
            "inject_events",
            "securityexception",
            "permission denial",
            "not allowed to inject",
            "requires android.permission",
        )
    )


class ControlEngine:
    """触摸 / 滚轮 / 按键 / 文本注入。"""

    def __init__(
        self,
        settings,
        adb: AdbClient,
        monitor: DeviceMonitor,
        sessions: SessionProvider,
    ) -> None:
        self.settings = settings
        self.adb = adb
        self.monitor = monitor
        self.sessions = sessions
        self._touch_traces: dict[str, _TouchTrace] = {}

    # ------------------------------------------------------------------ 基础
    def _session(self, serial: str) -> ControlSession | None:
        session = self.sessions(serial)
        if session is not None and session.control_available:
            return session
        return None

    async def _screen_size(self, serial: str) -> tuple[int, int]:
        session = self._session(serial)
        if session is not None and session.video_width > 0 and session.video_height > 0:
            return session.video_width, session.video_height
        device = self.monitor.require_device(serial)
        width, height = device.width, device.height
        if width <= 0 or height <= 0:
            refreshed = await self.monitor.refresh(serial, force=True)
            width, height = refreshed.width, refreshed.height
        if width <= 0 or height <= 0:
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, "无法获取设备分辨率，请先唤醒设备并重试")
        return width, height

    # ------------------------------------------------------------------ 触摸
    async def touch(
        self,
        serial: str,
        action: str,
        x_norm: float,
        y_norm: float,
        pointer_id: int = 0,
    ) -> str:
        """注入归一化坐标触摸事件，返回实际使用的通道。"""
        action_name = (action or "").lower()
        mapping = {"down": ACTION_DOWN, "move": ACTION_MOVE, "up": ACTION_UP, "cancel": 3}
        if action_name not in mapping:
            raise ApiError(ErrorCode.BAD_REQUEST, f"非法触摸动作：{action}")
        session = self._session(serial)
        width, height = await self._screen_size(serial)
        px = int(_clamp(float(x_norm), 0.0, 1.0) * max(0, width - 1))
        py = int(_clamp(float(y_norm), 0.0, 1.0) * max(0, height - 1))
        action_code = mapping[action_name]

        if session is not None:
            pressure = 0 if action_code == ACTION_UP else 0xFFFF
            session.send_control(
                ControlMessage.inject_touch(
                    action_code,
                    pointer_id,
                    px,
                    py,
                    width,
                    height,
                    pressure=pressure,
                )
            )
            return "scrcpy"

        # ---- ADB 兜底：只支持 tap / swipe（记录起止点，抬起时补发）
        if action_code == ACTION_DOWN:
            self._touch_traces[serial] = _TouchTrace(px, py, px, py)
            return "adb_input"
        trace = self._touch_traces.get(serial)
        if trace is None:
            return "adb_input"
        if action_code == ACTION_MOVE:
            trace.last_x, trace.last_y = px, py
            trace.points += 1
            return "adb_input"
        self._touch_traces.pop(serial, None)
        duration = max(1, int((time.monotonic() - trace.started_at) * 1000))
        if trace.points == 1 and abs(px - trace.start_x) <= 4 and abs(py - trace.start_y) <= 4:
            command = f"input tap {trace.start_x} {trace.start_y}"
        else:
            command = f"input swipe {trace.start_x} {trace.start_y} {px} {py} {min(duration, 3000)}"
        await self._shell_input(serial, command)
        return "adb_input"

    async def swipe(
        self,
        serial: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration_ms: int = 220,
        steps: int = 12,
    ) -> str:
        """沿归一化轨迹注入一次滑动（上滑解锁 / 图案解锁的基础操作）。"""
        session = self._session(serial)
        width, height = await self._screen_size(serial)
        x1p, y1p = int(_clamp(x1, 0, 1) * (width - 1)), int(_clamp(y1, 0, 1) * (height - 1))
        x2p, y2p = int(_clamp(x2, 0, 1) * (width - 1)), int(_clamp(y2, 0, 1) * (height - 1))
        if session is not None:
            session.send_control(
                ControlMessage.inject_touch(ACTION_DOWN, 0, x1p, y1p, width, height, pressure=0xFFFF)
            )
            delay = max(0.005, (duration_ms / 1000.0) / max(1, steps))
            for index in range(1, steps + 1):
                ratio = index / steps
                px = int(x1p + (x2p - x1p) * ratio)
                py = int(y1p + (y2p - y1p) * ratio)
                await asyncio.sleep(delay)
                session.send_control(
                    ControlMessage.inject_touch(ACTION_MOVE, 0, px, py, width, height, pressure=0xFFFF)
                )
            session.send_control(
                ControlMessage.inject_touch(ACTION_UP, 0, x2p, y2p, width, height, pressure=0)
            )
            return "scrcpy"
        await self._shell_input(
            serial, f"input swipe {x1p} {y1p} {x2p} {y2p} {max(60, min(duration_ms, 5000))}"
        )
        return "adb_input"

    # ------------------------------------------------------------------ 滚轮
    async def scroll(
        self,
        serial: str,
        x_norm: float,
        y_norm: float,
        h_scroll: float = 0.0,
        v_scroll: float = 0.0,
    ) -> str:
        session = self._session(serial)
        width, height = await self._screen_size(serial)
        px = int(_clamp(x_norm, 0, 1) * (width - 1))
        py = int(_clamp(y_norm, 0, 1) * (height - 1))
        if session is not None:
            h_fixed = int(_clamp(h_scroll * SCROLL_UNIT, -32768.0, 32767.0))
            v_fixed = int(_clamp(v_scroll * SCROLL_UNIT, -32768.0, 32767.0))
            session.send_control(
                ControlMessage.inject_scroll(
                    px,
                    py,
                    width,
                    height,
                    h_fixed,
                    v_fixed,
                )
            )
            return "scrcpy"
        # ADB 兜底：滚轮映射为一次反向短滑动（vScroll<0 表示内容上移）
        delta = 180 if v_scroll < 0 else -180
        await self._shell_input(
            serial,
            f"input swipe {px} {py - delta} {px} {max(1, py + delta)} 120",
        )
        return "adb_input"

    # ------------------------------------------------------------------ 按键
    async def key(
        self,
        serial: str,
        action: str,
        key: str = "",
        code: str = "",
        text: str = "",
    ) -> str:
        """注入按键。``action`` 支持 ``down`` / ``up`` / ``press``。"""
        keycode = keycode_from_name(code or key)
        action_name = (action or "press").lower()
        session = self._session(serial)

        if keycode is not None and session is not None and session.uhid_keyboard:
            report = hid_report_for_keycode(keycode)
            if report is not None:
                if action_name in ("down", "press"):
                    session.send_control(ControlMessage.uhid_input(UHID_KEYBOARD_ID, report))
                if action_name in ("up", "press"):
                    session.send_control(
                        ControlMessage.uhid_input(UHID_KEYBOARD_ID, b"\x00" * 8)
                    )
                return "uhid"

        if keycode is not None and session is not None:
            if action_name in ("down", "press"):
                session.send_control(ControlMessage.inject_keycode(KEY_ACTION_DOWN, keycode))
            if action_name in ("up", "press"):
                session.send_control(ControlMessage.inject_keycode(KEY_ACTION_UP, keycode))
            return "scrcpy"

        if keycode is not None:
            await self._adb_keyevent(serial, keycode)
            return "adb_input"

        if text:
            return await self.text(serial, text)
        raise ApiError(ErrorCode.BAD_REQUEST, f"无法识别的按键：{code or key}")

    async def keyevent(self, serial: str, keycode: int) -> str:
        """直接注入 Android KeyEvent（Home / Back / Power 等）。"""
        session = self._session(serial)
        if session is not None and session.uhid_keyboard and hid_report_for_keycode(keycode):
            report = hid_report_for_keycode(keycode)
            assert report is not None
            session.send_control(ControlMessage.uhid_input(UHID_KEYBOARD_ID, report))
            session.send_control(ControlMessage.uhid_input(UHID_KEYBOARD_ID, b"\x00" * 8))
            return "uhid"
        if session is not None:
            session.send_control(ControlMessage.inject_keycode(KEY_ACTION_DOWN, keycode))
            session.send_control(ControlMessage.inject_keycode(KEY_ACTION_UP, keycode))
            return "scrcpy"
        await self._adb_keyevent(serial, keycode)
        return "adb_input"

    # ------------------------------------------------------------------ 文本
    async def text(self, serial: str, value: str) -> str:
        """注入普通文本；锁屏状态下若 UHID 就绪则优先走 UHID（避免 PIN 框拦截 INJECT_TEXT）。"""
        if not value:
            return "none"
        session = self._session(serial)
        device = self.monitor.get(serial)
        if (
            session is not None
            and session.uhid_keyboard
            and device is not None
            and device.is_locked
            and all(hid_report_for_char(ch) is not None for ch in value)
        ):
            await self._type_uhid(serial, value)
            return "uhid"
        if session is not None:
            session.send_control(ControlMessage.inject_text(value))
            return "scrcpy"
        await self._adb_input_text(serial, value)
        return "adb_input"

    async def type_secret(self, serial: str, secret: str, method: str = "auto") -> str:
        """按指定通道注入一段敏感文本，返回实际成功的通道。

        只记录通道名，不记录内容；失败时抛 :class:`ApiError`。
        """
        if not secret:
            raise ApiError(ErrorCode.BAD_REQUEST, "密码不能为空")
        normalized = (method or "auto").lower()
        if normalized == "auto":
            order = ["uhid", "scrcpy_text", "adb_input"]
        elif normalized in {"uhid", "scrcpy_text", "adb_input"}:
            order = [normalized]
        else:
            raise ApiError(ErrorCode.BAD_REQUEST, f"未知注入方式：{method}")

        last_error: ApiError | None = None
        for candidate in order:
            try:
                if candidate == "uhid":
                    await self._type_uhid(serial, secret)
                elif candidate == "scrcpy_text":
                    await self._type_scrcpy_text(serial, secret)
                else:
                    await self._type_adb(serial, secret)
                logger.info("密码注入完成：serial=%s method=%s chars=%d", serial, candidate, len(secret))
                return candidate
            except ApiError as exc:
                last_error = exc
                logger.info("注入通道 %s 不可用（serial=%s, code=%s）", candidate, serial, exc.code)
            except (AdbError, OSError, RuntimeError) as exc:
                last_error = ApiError(ErrorCode.INJECT_DENIED, f"输入注入失败：{exc}")
                logger.info("注入通道 %s 异常（serial=%s, %s）", candidate, serial, type(exc).__name__)
        raise last_error or ApiError(ErrorCode.INJECT_DENIED, "所有输入通道均不可用")

    async def _type_uhid(self, serial: str, secret: str) -> None:
        session = self._session(serial)
        if session is None or not session.uhid_keyboard:
            raise ApiError(ErrorCode.INJECT_DENIED, "UHID 键盘尚未就绪（scrcpy 未以 keyboard=uhid 启动）")
        reports: list[bytes] = []
        for char in secret:
            report = hid_report_for_char(char)
            if report is None:
                raise ApiError(ErrorCode.INJECT_DENIED, "UHID 通道不支持该字符")
            reports.append(report)
        for report in reports:
            session.send_control(ControlMessage.uhid_input(UHID_KEYBOARD_ID, report))
            await asyncio.sleep(0.02)
            session.send_control(ControlMessage.uhid_input(UHID_KEYBOARD_ID, b"\x00" * 8))
            await asyncio.sleep(0.02)

    async def _type_scrcpy_text(self, serial: str, secret: str) -> None:
        session = self._session(serial)
        if session is None:
            raise ApiError(ErrorCode.STREAM_UNAVAILABLE, "scrcpy 控制通道未就绪")
        session.send_control(ControlMessage.inject_text(secret))

    async def _type_adb(self, serial: str, secret: str) -> None:
        # 数字/字母优先用 keyevent（锁屏 PIN 输入框对 INJECT_TEXT 支持不稳定）
        keycodes: list[int] = []
        for char in secret:
            keycode = android_keycode_for_char(char)
            if keycode is None:
                keycodes = []
                break
            keycodes.append(keycode)
        if keycodes:
            command = "; ".join(f"input keyevent {code}" for code in keycodes)
            await self._shell_input(serial, command)
            return
        await self._adb_input_text(serial, secret)

    async def press_enter(self, serial: str) -> str:
        return await self.keyevent(serial, KEYCODE_ENTER)

    # ------------------------------------------------------------------ 剪贴板
    async def set_clipboard(self, serial: str, text: str, paste: bool = True) -> str:
        session = self._session(serial)
        if session is None:
            if paste:
                await self._adb_keyevent(serial, 279)  # KEYCODE_PASTE
                return "adb_input"
            raise ApiError(ErrorCode.STREAM_UNAVAILABLE, "设置剪贴板需要 scrcpy 控制通道")
        session.send_control(
            ControlMessage.set_clipboard(text, int(time.time() * 1000) & 0xFFFFFFFF, paste=paste)
        )
        return "scrcpy"

    # ------------------------------------------------------------------ 电源
    async def power(self, serial: str, action: str) -> bool:
        """唤醒 / 息屏 / 切换，返回操作后是否亮屏。"""
        action_name = (action or "").lower()
        if action_name not in {"wake", "sleep", "toggle"}:
            raise ApiError(ErrorCode.BAD_REQUEST, f"非法电源操作：{action}")
        if action_name == "toggle":
            device = self.monitor.require_device(serial)
            action_name = "sleep" if device.is_awake else "wake"
        if action_name == "wake":
            await self.keyevent(serial, KEYCODE_WAKEUP)
        else:
            await self.keyevent(serial, KEYCODE_SLEEP)
        await asyncio.sleep(0.4)
        device = await self.monitor.refresh(serial, force=True)
        return bool(device.is_awake)

    async def screen_power(self, serial: str, on: bool) -> str:
        """经 scrcpy 控制屏幕电源（不产生 KEYCODE_POWER 的按键副作用）。"""
        session = self._session(serial)
        if session is None:
            await self.keyevent(serial, KEYCODE_WAKEUP if on else KEYCODE_SLEEP)
            return "adb_input"
        session.send_control(
            ControlMessage.screen_power_mode(SCREEN_POWER_NORMAL if on else SCREEN_POWER_OFF)
        )
        return "scrcpy"

    # ------------------------------------------------------------------ 截图
    async def screenshot(self, serial: str) -> bytes:
        """返回设备当前 PNG 截图（兜底诊断用，可能受 FLAG_SECURE 影响为黑屏）。"""
        try:
            data = await self.adb.exec_out(serial, "screencap -p", timeout=12.0)
        except (AdbError, OSError) as exc:
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, f"截图失败：{exc}") from exc
        if not data.startswith(b"\x89PNG"):
            raise ApiError(ErrorCode.DEVICE_NOT_FOUND, "截图失败：设备返回的非 PNG 数据")
        return data

    # ------------------------------------------------------------------ ADB 原语
    async def _shell_input(self, serial: str, command: str) -> None:
        result = await self.adb.run(["shell", command], serial=serial, timeout=10.0)
        if result.returncode != 0 or _is_inject_denied(result.err_text):
            self.monitor.alert(
                serial,
                "inject_denied",
                "模拟输入被系统拒绝（常见于 MIUI/HyperOS/ColorOS 的 USB 调试安全设置），请开启“USB 调试（安全设置）”或使用 UHID 通道。",
            )
            raise ApiError(ErrorCode.INJECT_DENIED, "模拟输入被系统拒绝，请检查 USB 调试（安全设置）权限")
        if _is_inject_denied(result.text):
            self.monitor.alert(serial, "inject_denied", "模拟输入被系统拒绝，请检查 USB 调试安全设置。")
            raise ApiError(ErrorCode.INJECT_DENIED, "模拟输入被系统拒绝，请检查 USB 调试安全设置权限")

    async def _adb_keyevent(self, serial: str, keycode: int) -> None:
        await self._shell_input(serial, f"input keyevent {int(keycode)}")

    async def _adb_input_text(self, serial: str, value: str) -> None:
        # adb input text 用 %s 表示空格；整体再做一次 shell 引号转义
        escaped = value.replace("%", "%25").replace(" ", "%s")
        payload = shlex.quote(escaped)
        await self._shell_input(serial, f"input text {payload}")