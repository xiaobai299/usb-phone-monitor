"""平板触控 / 滚轮 → Windows ``SendInput`` 精准注入。

本模块属于「有线扩展副屏」的任务 A，负责：

1. :func:`map_norm_to_monitor_px` —— 把平板传来的归一化坐标 ``[0, 1]``
   精确映射到**某一块显示器**的物理像素坐标。
2. :func:`px_to_virtual_desktop_abs` —— 把物理像素坐标转换成
   ``MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`` 需要的 ``0..65535``
   虚拟桌面绝对坐标（正确处理副屏在主屏左侧导致的负坐标）。
3. :class:`DesktopInputInjector` —— 真正调用 ``user32.SendInput`` 注入
   移动 / 按下 / 抬起 / 单击 / 双击 / 右键 / 滚轮事件；``dry_run=True`` 时
   只记录事件不注入，便于单元测试与无副作用演示。

关键实现细节：

- 64 位 Windows 上 ``sizeof(INPUT)`` 必须是 **40** 字节（``type`` 4 字节 +
  4 字节对齐填充 + 32 字节 union），结构体字段少一个 ``dwExtraInfo`` 就会
  变成 32 字节，``SendInput`` 会静默失败或注入错位。
- ``MOUSEEVENTF_VIRTUALDESK`` 让 ``0..65535`` 覆盖**整个虚拟桌面**（含负坐标
  副屏），否则坐标会被压缩到主屏范围内。
"""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Any, Final

from .display_monitors import MonitorInfo, ensure_dpi_aware, enumerate_monitors
from .errors import ApiError, ErrorCode

logger = logging.getLogger(__name__)

# --- SendInput 常量 ---------------------------------------------------------

INPUT_MOUSE: Final = 0
INPUT_KEYBOARD: Final = 1
INPUT_HARDWARE: Final = 2

MOUSEEVENTF_MOVE: Final = 0x0001
MOUSEEVENTF_LEFTDOWN: Final = 0x0002
MOUSEEVENTF_LEFTUP: Final = 0x0004
MOUSEEVENTF_RIGHTDOWN: Final = 0x0008
MOUSEEVENTF_RIGHTUP: Final = 0x0010
MOUSEEVENTF_MIDDLEDOWN: Final = 0x0020
MOUSEEVENTF_MIDDLEUP: Final = 0x0040
MOUSEEVENTF_WHEEL: Final = 0x0800
MOUSEEVENTF_HWHEEL: Final = 0x1000
MOUSEEVENTF_ABSOLUTE: Final = 0x8000
MOUSEEVENTF_VIRTUALDESK: Final = 0x4000

KEYEVENTF_KEYUP: Final = 0x0002
KEYEVENTF_UNICODE: Final = 0x0004

#: 允许平板侧边工具条触发的电脑快捷组合键白名单（虚拟键码）
DESKTOP_SHORTCUTS: Final[dict[str, tuple[int, ...]]] = {
    "desktop": (0x5B, 0x44),            # Win + D（显示/还原桌面）
    "task_view": (0x5B, 0x09),          # Win + Tab（任务视图）
    "screenshot": (0x5B, 0x10, 0x53),   # Win + Shift + S（系统区域截图）
    "copy": (0x11, 0x43),               # Ctrl + C（复制）
    "paste": (0x11, 0x56),              # Ctrl + V（粘贴）
    "undo": (0x11, 0x5A),               # Ctrl + Z（撤销）
    "redo": (0x11, 0x59),               # Ctrl + Y（重做）
    "select_all": (0x11, 0x41),         # Ctrl + A（全选）
    "save": (0x11, 0x53),               # Ctrl + S（保存）
    "find": (0x11, 0x46),               # Ctrl + F（查找）
    "alt_tab": (0x12, 0x09),            # Alt + Tab（切换应用）
    "close_tab": (0x11, 0x57),          # Ctrl + W（关闭标签）
    "reopen_tab": (0x11, 0x10, 0x54),   # Ctrl + Shift + T（恢复标签）
    "refresh": (0x74,),                 # F5（刷新）
    "fullscreen": (0x7A,),              # F11（窗口全屏）
    "media_play": (0xB3,),              # 媒体播放/暂停
    "vol_mute": (0xAD,),                # 静音切换
    "vol_up": (0xAF,),                  # 音量 +
    "vol_down": (0xAE,),                # 音量 −
    "lock_pc": (0x5B, 0x4C),            # Win + L（锁定电脑）
    "esc": (0x1B,),                     # Esc
    "enter": (0x0D,),                   # Enter
    "backspace": (0x08,),               # Backspace
}
MAX_TEXT_LENGTH: Final = 512

#: 虚拟桌面度量（``GetSystemMetrics`` 索引）
SM_XVIRTUALSCREEN: Final = 76
SM_YVIRTUALSCREEN: Final = 77
SM_CXVIRTUALSCREEN: Final = 78
SM_CYVIRTUALSCREEN: Final = 79

#: 支持的指针动作与按键。
POINTER_ACTIONS: Final[frozenset[str]] = frozenset(
    {"move", "down", "up", "click", "dblclick", "rightclick"}
)
POINTER_BUTTONS: Final[frozenset[str]] = frozenset({"left", "right", "middle"})

#: 单次滚轮增量的合理上限（Windows 一格为 120）。
MAX_WHEEL_DELTA: Final = 100_000


# ---------------------------------------------------------------------------
# Win32 结构体
# ---------------------------------------------------------------------------

#: 指针宽度整数（``ULONG_PTR``），64 位为 8 字节，32 位为 4 字节。
_ULONG_PTR = ctypes.c_size_t
_DWORD = ctypes.c_uint32
_LONG = ctypes.c_int32
_WORD = ctypes.c_uint16


class MOUSEINPUT(ctypes.Structure):
    """``MOUSEINPUT``：x64 下 32 字节。"""

    _fields_ = [
        ("dx", _LONG),
        ("dy", _LONG),
        ("mouseData", _DWORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    """``KEYBDINPUT``：x64 下 24 字节。"""

    _fields_ = [
        ("wVk", _WORD),
        ("wScan", _WORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    """``HARDWAREINPUT``：8 字节。"""

    _fields_ = [
        ("uMsg", _DWORD),
        ("wParamL", _WORD),
        ("wParamH", _WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    """``INPUT``：64 位 Windows 上必须为 40 字节，32 位上为 28 字节。"""

    _fields_ = [
        ("type", _DWORD),
        ("u", _INPUTUNION),
    ]


#: 期望的 ``INPUT`` 大小（用于自检）。
EXPECTED_INPUT_SIZE: Final = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28


def _build_user32() -> Any | None:
    """加载 ``user32`` 并声明 ``SendInput`` 签名；失败返回 ``None``。"""

    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SendInput.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(INPUT),
            ctypes.c_int,
        ]
        user32.SendInput.restype = ctypes.c_uint32
        return user32
    except (OSError, AttributeError):
        logger.warning("无法加载 user32.SendInput，输入注入将不可用")
        return None


def _clamp01(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return value


def _coerce_norm(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise ApiError(ErrorCode.BAD_REQUEST, f"{field} 必须是 0.0~1.0 之间的数字")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ApiError(ErrorCode.BAD_REQUEST, f"{field} 必须是 0.0~1.0 之间的数字") from None


def _coerce_int(value: Any, field: str, *, limit: int | None = None) -> int:
    if isinstance(value, bool):
        raise ApiError(ErrorCode.BAD_REQUEST, f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ApiError(ErrorCode.BAD_REQUEST, f"{field} 必须是整数，收到 {value!r}") from None
    if limit is not None and abs(number) > limit:
        raise ApiError(ErrorCode.BAD_REQUEST, f"{field} 超出允许范围 ±{limit}")
    return number


# ---------------------------------------------------------------------------
# 坐标换算
# ---------------------------------------------------------------------------


def map_norm_to_monitor_px(monitor: MonitorInfo, x_norm: float, y_norm: float) -> tuple[int, int]:
    """把归一化坐标映射到指定显示器的物理像素坐标（含端点）。

    ``[0.0, 1.0]`` 会被钳位后映射到
    ``[monitor.x, monitor.x + monitor.width - 1]`` 与
    ``[monitor.y, monitor.y + monitor.height - 1]``。
    """

    nx = _clamp01(_coerce_norm(x_norm, "x"))
    ny = _clamp01(_coerce_norm(y_norm, "y"))

    width = int(monitor.width)
    height = int(monitor.height)
    if width <= 0 or height <= 0:
        return (int(monitor.x), int(monitor.y))

    px = int(monitor.x) + int(round(nx * (width - 1)))
    py = int(monitor.y) + int(round(ny * (height - 1)))

    px = max(int(monitor.x), min(int(monitor.x) + width - 1, px))
    py = max(int(monitor.y), min(int(monitor.y) + height - 1, py))
    return (px, py)


def px_to_virtual_desktop_abs(
    px: int,
    py: int,
    *,
    v_left: int,
    v_top: int,
    v_width: int,
    v_height: int,
) -> tuple[int, int]:
    """物理像素 → 虚拟桌面绝对坐标 ``0..65535``（``MOUSEEVENTF_ABSOLUTE`` 用）。

    公式：``round((px - v_left) * 65535 / max(1, v_width - 1))``，结果钳位
    到 ``[0, 65535]``。``v_left`` / ``v_top`` 可为负（副屏在主屏左侧 / 上方）。
    """

    width = max(1, int(v_width))
    height = max(1, int(v_height))
    span_x = max(1, width - 1)
    span_y = max(1, height - 1)

    abs_x = int(round((int(px) - int(v_left)) * 65535.0 / span_x))
    abs_y = int(round((int(py) - int(v_top)) * 65535.0 / span_y))
    return (max(0, min(65535, abs_x)), max(0, min(65535, abs_y)))


# ---------------------------------------------------------------------------
# 注入器
# ---------------------------------------------------------------------------


class DesktopInputInjector:
    """把平板事件注入为 Windows 鼠标事件。

    ``dry_run=True`` 时不调用 ``SendInput``，只把事件追加到
    :attr:`recorded_events`，返回结构与真实注入完全一致。
    """

    def __init__(self, *, dry_run: bool = False) -> None:
        self.dry_run = bool(dry_run)
        self.recorded_events: list[dict[str, Any]] = []
        self._user32 = _build_user32()
        ensure_dpi_aware()

    # -- 虚拟桌面范围 ------------------------------------------------------

    def _virtual_desktop_bounds(self, monitor: MonitorInfo) -> tuple[int, int, int, int]:
        """返回 ``(left, top, width, height)`` 的虚拟桌面范围。

        优先 ``GetSystemMetrics``；失败时退化为所有显示器外接矩形；再失败
        则退化为当前显示器自身。
        """

        if sys.platform == "win32" and self._user32 is not None:
            try:
                get_metric = self._user32.GetSystemMetrics
                get_metric.argtypes = [ctypes.c_int]
                get_metric.restype = ctypes.c_int32
                left = int(get_metric(SM_XVIRTUALSCREEN))
                top = int(get_metric(SM_YVIRTUALSCREEN))
                width = int(get_metric(SM_CXVIRTUALSCREEN))
                height = int(get_metric(SM_CYVIRTUALSCREEN))
                if width > 0 and height > 0:
                    return (left, top, width, height)
            except (OSError, AttributeError, ValueError):
                pass

        try:
            monitors = enumerate_monitors()
        except Exception:  # pragma: no cover - 防御性兜底
            monitors = []
        if monitors:
            left = min(item.x for item in monitors)
            top = min(item.y for item in monitors)
            right = max(item.x + item.width for item in monitors)
            bottom = max(item.y + item.height for item in monitors)
            if right > left and bottom > top:
                return (left, top, right - left, bottom - top)

        return (int(monitor.x), int(monitor.y), max(1, int(monitor.width)), max(1, int(monitor.height)))

    # -- 底层发送 ----------------------------------------------------------

    def _dispatch(self, records: list[dict[str, Any]]) -> None:
        """真实发送（``dry_run`` 时只记录）。"""

        if self.dry_run:
            self.recorded_events.extend(records)
            return

        if self._user32 is None:
            raise ApiError(ErrorCode.INTERNAL, "当前系统不支持 SendInput 输入注入")

        for record in records:
            packet = INPUT()
            if record.get("inputKind") == "keyboard":
                packet.type = INPUT_KEYBOARD
                packet.u.ki.wVk = int(record.get("wVk", 0)) & 0xFFFF
                packet.u.ki.wScan = int(record.get("wScan", 0)) & 0xFFFF
                packet.u.ki.dwFlags = int(record.get("flags", 0)) & 0xFFFFFFFF
                packet.u.ki.time = 0
                packet.u.ki.dwExtraInfo = 0
            else:
                packet.type = INPUT_MOUSE
                packet.u.mi.dx = int(record["absX"])
                packet.u.mi.dy = int(record["absY"])
                packet.u.mi.mouseData = int(record["mouseData"]) & 0xFFFFFFFF
                packet.u.mi.dwFlags = int(record["flags"]) & 0xFFFFFFFF
                packet.u.mi.time = 0
                packet.u.mi.dwExtraInfo = 0
            sent = self._user32.SendInput(1, ctypes.byref(packet), ctypes.sizeof(INPUT))
            if not sent:
                raise ApiError(
                    ErrorCode.INTERNAL,
                    f"SendInput 注入失败（Win32 错误码 {ctypes.get_last_error()}）",
                )

    # -- 事件构造 ----------------------------------------------------------

    @staticmethod
    def _button_flags(button: str, *, down: bool) -> int:
        if button == "right":
            return MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
        if button == "middle":
            return MOUSEEVENTF_MIDDLEDOWN if down else MOUSEEVENTF_MIDDLEUP
        return MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP

    def _pointer_records(self, button: str, action: str) -> list[tuple[int, int]]:
        """把动作展开成 ``[(flags, mouseData), ...]`` 序列。"""

        down_flag = self._button_flags(button, down=True)
        up_flag = self._button_flags(button, down=False)
        if action == "move":
            return [(MOUSEEVENTF_MOVE, 0)]
        if action == "down":
            return [(MOUSEEVENTF_MOVE, 0), (down_flag, 0)]
        if action == "up":
            return [(MOUSEEVENTF_MOVE, 0), (up_flag, 0)]
        if action == "rightclick":
            return [(MOUSEEVENTF_MOVE, 0), (MOUSEEVENTF_RIGHTDOWN, 0), (MOUSEEVENTF_RIGHTUP, 0)]
        if action == "dblclick":
            return [
                (MOUSEEVENTF_MOVE, 0),
                (down_flag, 0),
                (up_flag, 0),
                (down_flag, 0),
                (up_flag, 0),
            ]
        # click
        return [(MOUSEEVENTF_MOVE, 0), (down_flag, 0), (up_flag, 0)]

    # -- 对外入口 ----------------------------------------------------------

    def inject_event(self, monitor: MonitorInfo, event: dict[str, Any]) -> dict[str, Any]:
        """注入一条平板事件，返回 ``{"ok", "type", "px", "py", "dryRun"}``。"""

        if not isinstance(event, dict):
            raise ApiError(ErrorCode.BAD_REQUEST, "输入事件必须是 JSON 对象")

        event_type = event.get("type")
        if event_type == "shortcut":
            name = str(event.get("name") or "").strip().lower()
            vks = DESKTOP_SHORTCUTS.get(name)
            if vks is None:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的快捷操作：{name!r}")
            records: list[dict[str, Any]] = [
                {"type": "shortcut", "name": name, "inputKind": "keyboard", "wVk": vk, "wScan": 0, "flags": 0}
                for vk in vks
            ] + [
                {
                    "type": "shortcut",
                    "name": name,
                    "inputKind": "keyboard",
                    "wVk": vk,
                    "wScan": 0,
                    "flags": KEYEVENTF_KEYUP,
                }
                for vk in reversed(vks)
            ]
            self._dispatch(records)
            return {"ok": True, "type": "shortcut", "name": name, "dryRun": self.dry_run}

        if event_type == "text":
            raw_text = event.get("value")
            if not isinstance(raw_text, str) or not raw_text:
                raise ApiError(ErrorCode.BAD_REQUEST, "文本内容不能为空")
            if len(raw_text) > MAX_TEXT_LENGTH:
                raise ApiError(ErrorCode.BAD_REQUEST, f"单次发送文本长度不能超过 {MAX_TEXT_LENGTH} 个字符")
            records = []
            # 使用 UTF-16LE code units 发送 KEYEVENTF_UNICODE，兼容中文、标点与常用表情
            encoded = raw_text.replace("\r\n", "\n").encode("utf-16-le")
            for idx in range(0, len(encoded), 2):
                unit = encoded[idx] | (encoded[idx + 1] << 8)
                if unit == 0x000A:  # '\n' -> Enter
                    records.append({"type": "text", "inputKind": "keyboard", "wVk": 0x0D, "wScan": 0, "flags": 0})
                    records.append(
                        {"type": "text", "inputKind": "keyboard", "wVk": 0x0D, "wScan": 0, "flags": KEYEVENTF_KEYUP}
                    )
                else:
                    records.append(
                        {"type": "text", "inputKind": "keyboard", "wVk": 0, "wScan": unit, "flags": KEYEVENTF_UNICODE}
                    )
                    records.append(
                        {
                            "type": "text",
                            "inputKind": "keyboard",
                            "wVk": 0,
                            "wScan": unit,
                            "flags": KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                        }
                    )
            self._dispatch(records)
            return {"ok": True, "type": "text", "length": len(raw_text), "dryRun": self.dry_run}

        if event_type not in ("pointer", "wheel"):
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的事件类型：{event_type!r}")

        px, py = map_norm_to_monitor_px(
            monitor,
            _coerce_norm(event.get("x", 0.5), "x"),
            _coerce_norm(event.get("y", 0.5), "y"),
        )

        v_left, v_top, v_width, v_height = self._virtual_desktop_bounds(monitor)
        abs_x, abs_y = px_to_virtual_desktop_abs(
            px,
            py,
            v_left=v_left,
            v_top=v_top,
            v_width=v_width,
            v_height=v_height,
        )

        base_flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK

        if event_type == "pointer":
            action = event.get("action")
            if action not in POINTER_ACTIONS:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的指针动作：{action!r}")
            button = event.get("button") or "left"
            if button not in POINTER_BUTTONS:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的鼠标按键：{button!r}")

            records = [
                {
                    "type": "pointer",
                    "action": action,
                    "button": button,
                    "px": px,
                    "py": py,
                    "absX": abs_x,
                    "absY": abs_y,
                    "flags": base_flags | extra_flags,
                    "mouseData": mouse_data,
                }
                for extra_flags, mouse_data in self._pointer_records(button, action)
            ]
            self._dispatch(records)
            return {"ok": True, "type": "pointer", "px": px, "py": py, "dryRun": self.dry_run}

        # wheel
        delta_x = _coerce_int(event.get("deltaX", 0), "deltaX", limit=MAX_WHEEL_DELTA)
        delta_y = _coerce_int(event.get("deltaY", 0), "deltaY", limit=MAX_WHEEL_DELTA)
        if delta_x == 0 and delta_y == 0:
            raise ApiError(ErrorCode.BAD_REQUEST, "滚轮事件 deltaX 与 deltaY 不能同时为 0")

        records = [
            {
                "type": "wheel",
                "action": "move",
                "px": px,
                "py": py,
                "absX": abs_x,
                "absY": abs_y,
                "flags": base_flags,
                "mouseData": 0,
            }
        ]
        if delta_y:
            records.append(
                {
                    "type": "wheel",
                    "action": "vwheel",
                    "px": px,
                    "py": py,
                    "absX": abs_x,
                    "absY": abs_y,
                    "flags": base_flags | MOUSEEVENTF_WHEEL,
                    "mouseData": delta_y,
                }
            )
        if delta_x:
            records.append(
                {
                    "type": "wheel",
                    "action": "hwheel",
                    "px": px,
                    "py": py,
                    "absX": abs_x,
                    "absY": abs_y,
                    "flags": base_flags | MOUSEEVENTF_HWHEEL,
                    "mouseData": delta_x,
                }
            )
        self._dispatch(records)
        return {"ok": True, "type": "wheel", "px": px, "py": py, "dryRun": self.dry_run}


__all__ = [
    "DesktopInputInjector",
    "INPUT",
    "MOUSEINPUT",
    "KEYBDINPUT",
    "HARDWAREINPUT",
    "EXPECTED_INPUT_SIZE",
    "MOUSEEVENTF_MOVE",
    "MOUSEEVENTF_ABSOLUTE",
    "MOUSEEVENTF_VIRTUALDESK",
    "MOUSEEVENTF_WHEEL",
    "MOUSEEVENTF_HWHEEL",
    "MOUSEEVENTF_LEFTDOWN",
    "MOUSEEVENTF_LEFTUP",
    "MOUSEEVENTF_RIGHTDOWN",
    "MOUSEEVENTF_RIGHTUP",
    "MOUSEEVENTF_MIDDLEDOWN",
    "MOUSEEVENTF_MIDDLEUP",
    "POINTER_ACTIONS",
    "POINTER_BUTTONS",
    "DESKTOP_SHORTCUTS",
    "KEYEVENTF_KEYUP",
    "KEYEVENTF_UNICODE",
    "map_norm_to_monitor_px",
    "px_to_virtual_desktop_abs",
]
