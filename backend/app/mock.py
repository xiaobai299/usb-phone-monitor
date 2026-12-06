"""Mock 设备与模拟器。

没有真机 / 没有 adb 时，``UPHONE_MOCK=1`` 会启用本模块：``MockAdb`` 实现
``AdbClient`` 的同一套接口（``available`` / ``run`` / ``shell`` / ``exec_out`` /
``list_devices`` / ``track_devices`` / ``version``），并维护两台虚拟设备的状态
（亮屏/锁屏/电量/密码）。

用途：
- 前端联调：无需 USB 设备即可看到设备列表、遥测、假视频流与解锁流程；
- 单元测试：``MockAdb`` 可注入任意状态，解锁引擎可以端到端跑通。

模拟密码为 ``123456``：锁屏时通过 ``input text`` 或数字 ``input keyevent`` 输入
正确的 6 位密码后，虚拟设备会切换为已解锁（其余输入被忽略）。
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import shlex
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from .adb import AdbResult

logger = logging.getLogger(__name__)

MOCK_PASSWORD = "123456"
#: KEYCODE_0 .. KEYCODE_9
_DIGIT_KEYCODES = {7: "0", 8: "1", 9: "2", 10: "3", 11: "4", 12: "5", 13: "6", 14: "7", 15: "8", 16: "9"}

_1PX_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)


@dataclass
class MockDevice:
    serial: str
    model: str
    brand: str
    android_version: str = "14"
    sdk: int = 34
    width: int = 1080
    height: int = 2400
    awake: bool = True
    locked: bool = True
    battery_level: int = 87
    charging: bool = True
    battery_temp_c: float = 30.1
    focus: str = ""
    typed: str = field(default="", repr=False)
    inject_denied: bool = False

    def telemetry_output(self) -> str:
        if self.locked:
            focus = self.focus or "com.android.systemui/com.android.systemui.keyguard.KeyguardView"
            window = f"mCurrentFocus=Window{{1 u0 {focus}}}\nisKeyguardShowing=true"
            policy = "showing=true\noccluded=false\nsecure=false\ndreaming=false"
            activity = f"mResumedActivity: ActivityRecord{{1 u0 {focus}}}"
        else:
            focus = self.focus or "com.android.launcher3/com.android.launcher3.Launcher"
            window = (
                f"mCurrentFocus=Window{{1 u0 {focus}}}\n"
                "isKeyguardShowing=false\nmShowingLockscreen=false"
            )
            policy = "showing=false\noccluded=false\nsecure=false\ndreaming=false"
            activity = f"mResumedActivity: ActivityRecord{{1 u0 {focus}}}"
        wakefulness = "Awake" if self.awake else "Asleep"
        return "\n".join(
            [
                "@@PROPS@@",
                self.model,
                self.brand,
                self.android_version,
                str(self.sdk),
                "@@WM@@",
                f"Physical size: {self.width}x{self.height}",
                "@@POWER@@",
                f"mWakefulness={wakefulness}",
                "Display Power: state=" + ("ON" if self.awake else "OFF"),
                "@@WINDOW@@",
                window,
                "@@POLICY@@",
                policy,
                "@@BATTERY@@",
                f"level: {self.battery_level}",
                "status: 2",
                f"temperature: {int(self.battery_temp_c * 10)}",
                "AC powered: false",
                "USB powered: true",
                "@@ACTIVITY@@",
                activity,
            ]
        )


class MockAdb:
    """与 :class:`app.adb.AdbClient` 行为对齐的模拟器。"""

    def __init__(self, devices: list[MockDevice] | None = None) -> None:
        self.adb_path = "adb(mock)"
        self.devices: dict[str, MockDevice] = {}
        for device in devices or _default_devices():
            self.devices[device.serial] = device
        self._events: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._closed = False

    # ------------------------------------------------------------------ 基础
    @property
    def available(self) -> bool:
        return True

    async def version(self) -> str:
        return "Android Debug Bridge version 1.0.41 (mock)"

    async def run(
        self,
        args: list[str],
        *,
        serial: str | None = None,
        timeout: float | None = None,
    ) -> AdbResult:
        del timeout
        command = " ".join(args)
        if args and args[0] == "shell":
            output = await self.shell(serial or "", command[len("shell") :].strip())
            return AdbResult(0, output.encode("utf-8"), b"")
        if args and args[0] in {"devices", "forward", "push"}:
            return AdbResult(0, b"", b"")
        if args and args[0] == "version":
            return AdbResult(0, (await self.version()).encode(), b"")
        return AdbResult(0, b"", b"")

    async def shell(self, serial: str, command: str, timeout: float | None = None) -> str:
        del timeout
        device = self.devices.get(serial)
        if device is None:
            raise RuntimeError(f"mock 设备不存在：{serial}")
        text = (command or "").strip()
        if "@@PROPS@@" in text:
            return device.telemetry_output()
        if text.startswith("input "):
            self._handle_input(device, text[len("input ") :].strip())
            return ""
        if text.startswith("wm size"):
            return f"Physical size: {device.width}x{device.height}"
        if text.startswith("getprop"):
            return ""
        return ""

    async def exec_out(self, serial: str, command: str, timeout: float | None = None) -> bytes:
        del timeout
        device = self.devices.get(serial)
        if device is None:
            raise RuntimeError(f"mock 设备不存在：{serial}")
        if "screencap" in (command or ""):
            return render_mock_png(device.width, device.height, device)
        return b""

    async def list_devices(self) -> list[tuple[str, str]]:
        return [(serial, "device") for serial in self.devices]

    async def track_devices(self) -> AsyncIterator[tuple[str, str]]:
        for serial in self.devices:
            yield serial, "device"
        while not self._closed:
            try:
                event = await asyncio.wait_for(self._events.get(), timeout=5.0)
            except asyncio.TimeoutError:
                continue
            yield event

    # ------------------------------------------------------------------ 控制
    def connect(self, serial: str) -> None:
        self._events.put_nowait((serial, "device"))

    def disconnect(self, serial: str) -> None:
        self._events.put_nowait((serial, "disconnected"))

    def close(self) -> None:
        self._closed = True

    def _handle_input(self, device: MockDevice, command: str) -> None:
        for chunk in (command or "").split(";"):
            self._handle_input_chunk(device, chunk)

    def _handle_input_chunk(self, device: MockDevice, command: str) -> None:
        tokens = _split_shell(command)
        # 复合命令里后续分段形如 ``input keyevent 9``，先剥掉重复的 input 前缀
        while tokens and tokens[0] == "input":
            tokens = tokens[1:]
        if not tokens:
            return
        action, *args = tokens
        if action == "keyevent":
            for token in args:
                try:
                    keycode = int(token)
                except ValueError:
                    continue
                if keycode == 224:  # WAKEUP
                    device.awake = True
                elif keycode == 223:  # SLEEP
                    device.awake = False
                elif keycode in _DIGIT_KEYCODES:
                    self._append_secret(device, _DIGIT_KEYCODES[keycode])
                elif keycode == 66:  # ENTER
                    self._check_secret(device)
            return
        if action == "text":
            value = " ".join(args).replace("%s", " ").replace("%25", "%")
            digits = "".join(ch for ch in value if ch.isdigit()) or value
            self._append_secret(device, digits)
            return
        if action == "tap":
            device.awake = True
            return
        if action == "swipe":
            device.awake = True
            return

    def _append_secret(self, device: MockDevice, value: str) -> None:
        if not device.locked:
            return
        device.typed = (device.typed + value)[-32:]
        self._check_secret(device)

    def _check_secret(self, device: MockDevice) -> None:
        if device.typed.endswith(MOCK_PASSWORD):
            device.locked = False
            device.typed = ""
            logger.info("mock 解锁成功：%s", device.serial)
        elif len(device.typed) > len(MOCK_PASSWORD) * 2:
            device.typed = device.typed[-len(MOCK_PASSWORD) :]


def _split_shell(command: str) -> list[str]:
    """把 ``input keyevent 8; input keyevent 9`` 这类复合命令拆成 token 列表。"""
    tokens: list[str] = []
    for chunk in (command or "").split(";"):
        try:
            tokens.extend(shlex.split(chunk))
        except ValueError:
            tokens.extend(chunk.split())
    return tokens


def _default_devices() -> list[MockDevice]:
    return [
        MockDevice(
            serial="MOCK0001",
            model="Pixel 8 Pro",
            brand="Google",
            battery_level=87,
            awake=True,
            locked=True,
        ),
        MockDevice(
            serial="MOCK0002",
            model="Xiaomi 14 Ultra",
            brand="Xiaomi",
            battery_level=64,
            awake=True,
            locked=False,
        ),
    ]


# ---------------------------------------------------------------------- 渲染
def _load_font(size: int):
    try:
        from PIL import ImageFont

        for candidate in ("consola.ttf", "arial.ttf", "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(candidate, size)
            except Exception:
                continue
        return ImageFont.load_default()
    except Exception:  # pragma: no cover
        return None


def render_mock_png(width: int, height: int, device: MockDevice | None = None) -> bytes:
    """生成一帧 mock PNG（渐变背景 + 文字），用于截图与 JPEG 兜底。"""
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:  # pragma: no cover
        return b""
    width = max(64, int(width))
    height = max(64, int(height))
    image = Image.new("RGB", (width, height), "#0b1020")
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = y / max(1, height - 1)
        draw.line([(0, y), (width, y)], fill=(int(12 + 18 * ratio), int(16 + 40 * ratio), int(32 + 60 * ratio)))
    serial = device.serial if device else "MOCK"
    locked = device.locked if device else True
    font_big = _load_font(max(18, width // 22))
    font = _load_font(max(12, width // 40))
    draw.text((width * 0.08, height * 0.36), "USB PHONE MONITOR", font=font_big, fill=(255, 255, 255))
    draw.text((width * 0.08, height * 0.44), f"MOCK STREAM · {serial}", font=font, fill=(120, 220, 255))
    draw.text(
        (width * 0.08, height * 0.48),
        f"{'LOCKED' if locked else 'UNLOCKED'} · {'AWAKE' if (device.awake if device else True) else 'ASLEEP'}",
        font=font,
        fill=(255, 170, 120) if locked else (130, 255, 170),
    )
    draw.text(
        (width * 0.08, height * 0.54),
        time.strftime("%Y-%m-%d %H:%M:%S"),
        font=font,
        fill=(180, 190, 210),
    )
    draw.rectangle(
        [width * 0.08, height * 0.61, width * 0.92, height * 0.62],
        fill=(90, 120, 200),
    )
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def render_mock_jpeg(width: int, height: int, frame: int = 0, device: MockDevice | None = None) -> bytes:
    png = render_mock_png(width, height, device)
    if not png:
        return _1PX_JPEG
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(png)) as image:
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="JPEG", quality=72)
            return buffer.getvalue()
    except Exception:  # pragma: no cover
        return _1PX_JPEG


def telemetry_fixture(**overrides) -> str:
    """测试用：快速构造一段合法遥测输出。"""
    device = MockDevice(serial=overrides.pop("serial", "TEST0001"), model="Test Phone", brand="Test")
    for key, value in overrides.items():
        setattr(device, key, value)
    return device.telemetry_output()