"""Windows 显示器枚举、虚拟显示器检测与开源 VDD 分辨率片段生成。

本模块属于「有线扩展副屏」的任务 A，只做三件事：

1. :func:`enumerate_monitors` —— 用 ``ctypes`` 直接调用 Win32 API
   （``EnumDisplayMonitors`` / ``GetMonitorInfoW`` / ``EnumDisplayDevicesW`` /
   ``EnumDisplaySettingsW`` / ``GetDpiForMonitor``）拿到**真实物理像素**的
   显示器列表，供 FFmpeg ``ddagrab`` 的 ``output_idx`` 使用。
2. :func:`get_virtual_display_status` —— 判断用户是否已经装好/激活了虚拟副屏
   （开源 ``mtt-vdd`` / ``idd-sample``，或 Parsec、GameViewer、ExtensoDesk 等），
   并给出下一步中文指引。
3. :func:`build_vdd_resolution_snippet` —— 生成开源 Virtual Display Driver
   ``vdd_settings.xml`` 的 ``<resolution>`` 片段。

设计要点：

- 进程必须处于 **Per-Monitor DPI Awareness V2**，否则 150% 缩放下
  ``GetMonitorInfoW`` 返回的是被缩小的逻辑坐标，抓屏区域和鼠标坐标都会错位。
- 全程不启动外部 PowerShell 子进程，避免 GUI 程序反复弹出黑色控制台窗口。
- 所有 Win32 调用都做异常兜底，非 Windows 平台返回空列表，绝不抛未捕获异常。
"""

from __future__ import annotations

import ctypes
import logging
import sys
from dataclasses import dataclass
from typing import Any, Final

from .errors import ApiError, ErrorCode

logger = logging.getLogger(__name__)

#: 识别虚拟显示适配器的关键词（不区分大小写）。
VIRTUAL_ADAPTER_KEYWORDS: Final[tuple[str, ...]] = (
    "virtual",
    "mtt",
    "mikethetech",
    "idd",
    "parsec",
    "gameviewer",
    "extensodesk",
    "spacedesk",
    "superdisplay",
    "indirect",
    "dummy",
)

#: 视为「开源虚拟显示驱动」的适配器分类。
OPEN_SOURCE_VDD_KINDS: Final[frozenset[str]] = frozenset({"mtt-vdd", "idd-sample"})

#: VDD 分辨率允许范围。
VDD_MIN_SIZE: Final = 640
VDD_MAX_SIZE: Final = 7680
VDD_MIN_REFRESH: Final = 30
VDD_MAX_REFRESH: Final = 240

_DISPLAY_DEVICE_ATTACHED_TO_DESKTOP: Final = 0x00000001
_MONITORINFOF_PRIMARY: Final = 0x00000001
_ENUM_CURRENT_SETTINGS: Final = 0xFFFFFFFF
_MDT_EFFECTIVE_DPI: Final = 0

#: ``ensure_dpi_aware`` 的结果缓存，保证幂等。
_DPI_AWARE_STATE: bool | None = None


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class MonitorInfo:
    """一块（活动的）显示器。坐标与宽高均为 Per-Monitor DPI V2 物理像素。"""

    id: str  # 稳定 ID，如 "display-0"
    index: int  # 0-based 序号，直接对应 ddagrab 的 output_idx
    device_name: str  # 如 "\\\\.\\DISPLAY1"
    friendly_name: str  # 可读名称，如 "主显示器" / "Virtual Display"
    adapter_name: str  # 显卡 / 虚拟显示驱动名
    primary: bool
    is_virtual: bool
    x: int
    y: int
    width: int
    height: int
    refresh_hz: int
    scale_percent: int

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "index": self.index,
            "deviceName": self.device_name,
            "friendlyName": self.friendly_name,
            "adapterName": self.adapter_name,
            "primary": self.primary,
            "isVirtual": self.is_virtual,
            "bounds": {"x": self.x, "y": self.y, "width": self.width, "height": self.height},
            "refreshHz": self.refresh_hz,
            "scalePercent": self.scale_percent,
        }


@dataclass(slots=True)
class VirtualDisplayStatus:
    """虚拟副屏就绪情况，供前端提示用户下一步操作。"""

    adapters: list[str]
    has_virtual_adapter: bool
    has_active_virtual_monitor: bool
    active_monitor_count: int
    open_source_vdd_installed: bool
    recommended_action: str

    def to_api(self) -> dict[str, Any]:
        return {
            "adapters": list(self.adapters),
            "hasVirtualAdapter": self.has_virtual_adapter,
            "hasActiveVirtualMonitor": self.has_active_virtual_monitor,
            "activeMonitorCount": self.active_monitor_count,
            "openSourceVddInstalled": self.open_source_vdd_installed,
            "recommendedAction": self.recommended_action,
        }


# ---------------------------------------------------------------------------
# Win32 结构体（全部用 ctypes 基础类型定义，避免非 Windows 平台导入 wintypes 失败）
# ---------------------------------------------------------------------------


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_int32),
        ("top", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("bottom", ctypes.c_int32),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_uint32),
        ("szDevice", ctypes.c_wchar * 32),
    ]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("DeviceName", ctypes.c_wchar * 32),
        ("DeviceString", ctypes.c_wchar * 128),
        ("StateFlags", ctypes.c_uint32),
        ("DeviceID", ctypes.c_wchar * 128),
        ("DeviceKey", ctypes.c_wchar * 128),
    ]


class _POINTL(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _DEVMODE_DISPLAY(ctypes.Structure):
    _fields_ = [
        ("dmPosition", _POINTL),
        ("dmDisplayOrientation", ctypes.c_uint32),
        ("dmDisplayFixedOutput", ctypes.c_uint32),
    ]


class _DEVMODE_PRINT(ctypes.Structure):
    _fields_ = [
        ("dmOrientation", ctypes.c_int16),
        ("dmPaperSize", ctypes.c_int16),
        ("dmPaperLength", ctypes.c_int16),
        ("dmPaperWidth", ctypes.c_int16),
        ("dmScale", ctypes.c_int16),
        ("dmCopies", ctypes.c_int16),
        ("dmDefaultSource", ctypes.c_int16),
        ("dmPrintQuality", ctypes.c_int16),
    ]


class _DEVMODE_UNION(ctypes.Union):
    _fields_ = [("print", _DEVMODE_PRINT), ("display", _DEVMODE_DISPLAY)]


class _DEVMODEW(ctypes.Structure):
    """``DEVMODEW``（x64 下 ``sizeof`` == 220）。只用到显示模式相关字段。"""

    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", ctypes.c_uint16),
        ("dmDriverVersion", ctypes.c_uint16),
        ("dmSize", ctypes.c_uint16),
        ("dmDriverExtra", ctypes.c_uint16),
        ("dmFields", ctypes.c_uint32),
        ("u", _DEVMODE_UNION),
        ("dmColor", ctypes.c_int16),
        ("dmDuplex", ctypes.c_int16),
        ("dmYResolution", ctypes.c_int16),
        ("dmTTOption", ctypes.c_int16),
        ("dmCollate", ctypes.c_int16),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", ctypes.c_uint16),
        ("dmBitsPerPel", ctypes.c_uint32),
        ("dmPelsWidth", ctypes.c_uint32),
        ("dmPelsHeight", ctypes.c_uint32),
        ("dmDisplayFlags", ctypes.c_uint32),
        ("dmDisplayFrequency", ctypes.c_uint32),
        ("dmICMMethod", ctypes.c_uint32),
        ("dmICMIntent", ctypes.c_uint32),
        ("dmMediaType", ctypes.c_uint32),
        ("dmDitherType", ctypes.c_uint32),
        ("dmReserved1", ctypes.c_uint32),
        ("dmReserved2", ctypes.c_uint32),
        ("dmPanningWidth", ctypes.c_uint32),
        ("dmPanningHeight", ctypes.c_uint32),
    ]


# ---------------------------------------------------------------------------
# DPI 感知
# ---------------------------------------------------------------------------


def ensure_dpi_aware() -> bool:
    """幂等启用 Per-Monitor DPI Awareness V2，返回是否成功。

    顺序：``SetProcessDpiAwarenessContext(-4)`` →
    ``shcore.SetProcessDpiAwareness(2)`` → ``SetProcessDPIAware()``。
    失败也不抛异常（进程可能已由清单文件设置过 DPI 感知）。
    """

    global _DPI_AWARE_STATE
    if _DPI_AWARE_STATE is not None:
        return _DPI_AWARE_STATE

    if sys.platform != "win32":
        _DPI_AWARE_STATE = False
        return False

    ok = False
    try:  # Windows 10 1703+
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        setter = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if setter is not None:
            setter.argtypes = [ctypes.c_void_p]
            setter.restype = ctypes.c_int32
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (HANDLE)-4
            ok = bool(setter(ctypes.c_void_p(-4)))
    except (OSError, AttributeError, ValueError):
        ok = False

    if not ok:
        try:  # Windows 8.1+
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = ctypes.c_long
            ok = shcore.SetProcessDpiAwareness(2) == 0  # PROCESS_PER_MONITOR_DPI_AWARE
        except (OSError, AttributeError):
            ok = False

    if not ok:
        try:  # Vista+ 兜底：系统级 DPI 感知
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetProcessDPIAware.restype = ctypes.c_int32
            ok = bool(user32.SetProcessDPIAware())
        except (OSError, AttributeError):
            ok = False

    _DPI_AWARE_STATE = ok
    return ok


# ---------------------------------------------------------------------------
# 虚拟适配器分类
# ---------------------------------------------------------------------------


def classify_virtual_adapter(name: str) -> tuple[bool, str]:
    """把适配器 / 显示器名称分类为 ``(是否虚拟, 分类标签)``。

    标签取值：``mtt-vdd`` / ``idd-sample`` / ``parsec-vdd`` / ``gameviewer`` /
    ``extensodesk`` / ``spacedesk`` / ``superdisplay`` / ``usbmmidd`` /
    ``generic-virtual`` / ``physical``。
    """

    text = (name or "").strip().lower()
    if not text:
        return (False, "physical")

    # 注意顺序：usbmmidd 也包含 "idd" 子串，必须排在 idd 之前判断。
    if "mtt" in text or "mikethetech" in text or "virtual display driver" in text:
        return (True, "mtt-vdd")
    if "usbmmidd" in text:
        return (True, "usbmmidd")
    if "idd" in text:
        return (True, "idd-sample")
    if "parsec" in text:
        return (True, "parsec-vdd")
    if "gameviewer" in text:
        return (True, "gameviewer")
    if "extensodesk" in text:
        return (True, "extensodesk")
    if "spacedesk" in text:
        return (True, "spacedesk")
    if "superdisplay" in text:
        return (True, "superdisplay")
    if any(keyword in text for keyword in ("virtual", "indirect", "dummy")):
        return (True, "generic-virtual")
    return (False, "physical")


# ---------------------------------------------------------------------------
# Win32 枚举实现
# ---------------------------------------------------------------------------


def _query_devmode(user32: Any, device_name: str) -> _DEVMODEW | None:
    """``EnumDisplaySettingsW(device_name, ENUM_CURRENT_SETTINGS)``。"""

    if not device_name:
        return None
    try:
        mode = _DEVMODEW()
        mode.dmSize = ctypes.sizeof(_DEVMODEW)
        user32.EnumDisplaySettingsW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.POINTER(_DEVMODEW),
        ]
        user32.EnumDisplaySettingsW.restype = ctypes.c_int32
        if not user32.EnumDisplaySettingsW(device_name, _ENUM_CURRENT_SETTINGS, ctypes.byref(mode)):
            return None
        return mode
    except (OSError, AttributeError, ValueError):
        return None


def _snap_scale_percent(raw: float) -> int:
    """把任意 DPI 百分比吸附到常见的 25 的倍数（100/125/150/175/200...）。"""

    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 100
    snapped = int(round(value / 25.0)) * 25
    return max(100, min(500, snapped))


def _query_scale_percent(
    handle: int,
    rect_width: int,
    rect_height: int,
    mode_width: int,
    mode_height: int,
) -> int:
    """优先 ``GetDpiForMonitor(MDT_EFFECTIVE_DPI)``，失败时按逻辑/物理比值兜底。"""

    if sys.platform == "win32" and handle:
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.GetDpiForMonitor.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long
            dpi_x = ctypes.c_uint32(96)
            dpi_y = ctypes.c_uint32(96)
            hresult = shcore.GetDpiForMonitor(
                ctypes.c_void_p(handle),
                _MDT_EFFECTIVE_DPI,
                ctypes.byref(dpi_x),
                ctypes.byref(dpi_y),
            )
            if hresult == 0 and dpi_x.value > 0:
                return _snap_scale_percent(dpi_x.value * 100.0 / 96.0)
        except (OSError, AttributeError, ValueError):
            pass

    # 兜底：物理模式宽 / 逻辑矩形宽
    if rect_width > 0 and mode_width > 0:
        ratio = mode_width / float(rect_width)
        if 0.5 <= ratio <= 4.0 and abs(ratio - 1.0) > 0.01:
            return _snap_scale_percent(ratio * 100.0)
    return 100


def _enum_active_monitors(user32: Any) -> list[tuple[int, _MONITORINFOEXW]]:
    """``EnumDisplayMonitors`` + ``GetMonitorInfoW``，返回 (HMONITOR, MONITORINFOEXW)。"""

    records: list[tuple[int, _MONITORINFOEXW]] = []

    monitor_enum_proc = ctypes.WINFUNCTYPE(
        ctypes.c_int32,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(_RECT),
        ctypes.c_ssize_t,
    )

    def _callback(hmonitor: int, _hdc: int, _rect: Any, _data: int) -> int:
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            records.append((int(hmonitor or 0), info))
        return 1

    callback = monitor_enum_proc(_callback)
    user32.EnumDisplayMonitors.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        monitor_enum_proc,
        ctypes.c_ssize_t,
    ]
    user32.EnumDisplayMonitors.restype = ctypes.c_int32
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = ctypes.c_int32

    if not user32.EnumDisplayMonitors(None, None, callback, 0):
        logger.debug("EnumDisplayMonitors 调用失败：%s", ctypes.get_last_error())
    return records


def _enum_display_devices() -> list[dict[str, Any]]:
    """枚举**所有**显示适配器（含未激活的虚拟适配器）及其子显示器。

    返回 ``[{"device_name", "adapter", "attached", "monitors": [...]}]``。
    这里只调用 ``user32``，不启动任何外部进程，不会闪黑框。
    """

    if sys.platform != "win32":
        return []

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.EnumDisplayDevicesW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.POINTER(_DISPLAY_DEVICEW),
            ctypes.c_uint32,
        ]
        user32.EnumDisplayDevicesW.restype = ctypes.c_int32
    except (OSError, AttributeError):
        return []

    adapters: list[dict[str, Any]] = []
    for adapter_index in range(32):
        adapter = _DISPLAY_DEVICEW()
        adapter.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, adapter_index, ctypes.byref(adapter), 0):
            break
        device_name = adapter.DeviceName or ""
        entry: dict[str, Any] = {
            "device_name": device_name,
            "adapter": adapter.DeviceString or "",
            "attached": bool(adapter.StateFlags & _DISPLAY_DEVICE_ATTACHED_TO_DESKTOP),
            "monitors": [],
            "monitor_ids": [],
        }
        for monitor_index in range(16):
            child = _DISPLAY_DEVICEW()
            child.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
            if not user32.EnumDisplayDevicesW(device_name, monitor_index, ctypes.byref(child), 0):
                break
            if child.DeviceString:
                entry["monitors"].append(child.DeviceString)
            if child.DeviceID:
                entry["monitor_ids"].append(child.DeviceID)
        adapters.append(entry)
    return adapters


def _enumerate_monitors_win32() -> list[MonitorInfo]:
    """Windows 实机枚举：返回按 index 稳定排序的 :class:`MonitorInfo` 列表。"""

    ensure_dpi_aware()

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
    except (OSError, AttributeError):
        logger.warning("无法加载 user32，显示器枚举返回空列表")
        return []

    records = _enum_active_monitors(user32)
    if not records:
        logger.warning("EnumDisplayMonitors 未返回任何显示器")
        return []

    adapter_map: dict[str, dict[str, Any]] = {}
    for entry in _enum_display_devices():
        key = (entry.get("device_name") or "").upper()
        if key:
            adapter_map[key] = entry

    monitors: list[MonitorInfo] = []
    for handle, info in records:
        device_name = (info.szDevice or "").strip()
        rect_width = int(info.rcMonitor.right - info.rcMonitor.left)
        rect_height = int(info.rcMonitor.bottom - info.rcMonitor.top)
        if rect_width <= 0 or rect_height <= 0:
            logger.debug("跳过尺寸非法的显示器 %s (%sx%s)", device_name, rect_width, rect_height)
            continue

        entry = adapter_map.get(device_name.upper(), {})
        adapter_name = str(entry.get("adapter") or "")
        child_names = entry.get("monitors") or []
        friendly_name = str(child_names[0]) if child_names else ""

        mode = _query_devmode(user32, device_name)
        mode_width = int(mode.dmPelsWidth) if mode is not None else 0
        mode_height = int(mode.dmPelsHeight) if mode is not None else 0
        mode_refresh = int(mode.dmDisplayFrequency) if mode is not None else 0

        # DPI 感知生效时，GetMonitorInfoW 的矩形已经是物理像素，与 DEVMODE 一致。
        # 宽高优先取 DEVMODE 的 dmPelsWidth/dmPelsHeight（始终是物理像素）；
        # 位置取 GetMonitorInfoW 的矩形，若两者尺寸不一致说明 DPI 感知未生效，
        # 按物理/逻辑比值把逻辑坐标还原成物理坐标。
        if mode_width > 0 and mode_height > 0:
            width, height = mode_width, mode_height
        else:
            width, height = rect_width, rect_height

        rect_x = int(info.rcMonitor.left)
        rect_y = int(info.rcMonitor.top)
        if (mode_width, mode_height) == (rect_width, rect_height) or rect_width <= 0:
            x, y = rect_x, rect_y
        else:
            factor = width / float(rect_width)
            x, y = int(round(rect_x * factor)), int(round(rect_y * factor))
            logger.debug(
                "显示器 %s 的 DEVMODE 尺寸 %sx%s 与桌面矩形 %sx%s 不一致，已按缩放比 %.3f 还原物理坐标",
                device_name,
                mode_width,
                mode_height,
                rect_width,
                rect_height,
                factor,
            )

        refresh_hz = mode_refresh if 1 <= mode_refresh <= 500 else 60
        scale_percent = _query_scale_percent(handle, rect_width, rect_height, mode_width, mode_height)
        primary = bool(info.dwFlags & _MONITORINFOF_PRIMARY)
        is_virtual, _kind = classify_virtual_adapter(adapter_name)
        if not is_virtual and friendly_name:
            is_virtual, _kind = classify_virtual_adapter(friendly_name)
        if not is_virtual:
            for mon_id in entry.get("monitor_ids") or []:
                matched, _kind = classify_virtual_adapter(str(mon_id))
                if matched:
                    is_virtual = True
                    break

        if not friendly_name:
            friendly_name = f"显示器 {len(monitors) + 1}"
        if primary:
            friendly_name = f"主显示器（{friendly_name}）" if friendly_name else "主显示器"
        elif is_virtual and "虚拟" not in friendly_name:
            friendly_name = f"虚拟显示器（{friendly_name}）"

        monitors.append(
            MonitorInfo(
                id="",  # 排序后再分配
                index=0,
                device_name=device_name,
                friendly_name=friendly_name,
                adapter_name=adapter_name or "未知显示适配器",
                primary=primary,
                is_virtual=is_virtual,
                x=x,
                y=y,
                width=width,
                height=height,
                refresh_hz=refresh_hz,
                scale_percent=scale_percent,
            )
        )

    # 主屏优先，其次按桌面位置排序，保证 id/index 在多屏环境下稳定。
    monitors.sort(key=lambda item: (0 if item.primary else 1, item.x, item.y, item.device_name.lower()))
    for index, monitor in enumerate(monitors):
        monitor.index = index
        monitor.id = f"display-{index}"
    return monitors


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------


def _mock_monitors() -> list[MonitorInfo]:
    """``mock=True`` 时的两块模拟屏（主屏 + 虚拟扩展副屏）。"""

    primary = MonitorInfo(
        id="display-0",
        index=0,
        device_name="\\\\.\\DISPLAY1",
        friendly_name="主显示器",
        adapter_name="Mock Primary Display Adapter",
        primary=True,
        is_virtual=False,
        x=0,
        y=0,
        width=2560,
        height=1600,
        refresh_hz=120,
        scale_percent=100,
    )
    virtual = MonitorInfo(
        id="display-1",
        index=1,
        device_name="\\\\.\\DISPLAY2",
        friendly_name="虚拟扩展副屏",
        adapter_name="MTT Virtual Display Driver",
        primary=False,
        is_virtual=True,
        x=2560,
        y=0,
        width=2560,
        height=1600,
        refresh_hz=120,
        scale_percent=100,
    )
    return [primary, virtual]


def enumerate_monitors(*, mock: bool = False) -> list[MonitorInfo]:
    """枚举显示器。

    ``mock=True`` 返回固定两块模拟屏；否则在 Windows 上走真实 Win32 枚举，
    其他平台返回空列表。任何 Win32 异常都被吞掉并记录日志，保证接口可用。
    """

    if mock:
        return _mock_monitors()

    if sys.platform != "win32":
        return []

    try:
        return _enumerate_monitors_win32()
    except Exception:  # pragma: no cover - 防御性兜底，避免拖垮整个 API
        logger.exception("枚举 Windows 显示器失败")
        return []


def _installed_virtual_adapters() -> list[str]:
    """扫描所有已安装显示适配器（含未激活），返回虚拟适配器名称列表。"""

    names: list[str] = []
    for entry in _enum_display_devices():
        adapter = str(entry.get("adapter") or "")
        is_virtual, _kind = classify_virtual_adapter(adapter)
        if is_virtual and adapter:
            names.append(adapter)
            continue
        for child in entry.get("monitors") or []:
            child_virtual, _child_kind = classify_virtual_adapter(str(child))
            if child_virtual:
                names.append(str(child))
                break
    return names


def _recommended_action(
    *,
    has_active_virtual_monitor: bool,
    has_virtual_adapter: bool,
) -> str:
    if has_active_virtual_monitor:
        return (
            "已检测到虚拟显示器并已激活，可直接选择该虚拟屏（如 display-1）开始扩展副屏。"
        )
    if has_virtual_adapter:
        return (
            "已检测到虚拟显示适配器但尚未启用，请打开 Windows「设置 → 系统 → 显示」，"
            "选择该虚拟显示器并设为「扩展这些显示器」，然后重新检测。"
        )
    return (
        "未检测到虚拟显示器，建议安装开源 Virtual Display Driver (MTT) 或 IddSampleDriver 后重启；"
        "也可以先选择主屏镜像体验。"
    )


def get_virtual_display_status(
    monitors: list[MonitorInfo] | None = None,
    *,
    mock: bool = False,
) -> VirtualDisplayStatus:
    """汇总虚拟副屏状态并给出中文下一步指引。"""

    if mock:
        mock_monitors = monitors if monitors is not None else _mock_monitors()
        active_count = len(mock_monitors)
        has_active = any(item.is_virtual for item in mock_monitors)
        adapters = ["MTT Virtual Display Driver"] if has_active else []
        return VirtualDisplayStatus(
            adapters=adapters,
            has_virtual_adapter=bool(adapters),
            has_active_virtual_monitor=has_active,
            active_monitor_count=active_count,
            open_source_vdd_installed=has_active,
            recommended_action=_recommended_action(
                has_active_virtual_monitor=has_active,
                has_virtual_adapter=bool(adapters),
            ),
        )

    current = monitors if monitors is not None else enumerate_monitors()

    adapter_names: dict[str, None] = {}
    for monitor in current:
        for candidate in (monitor.adapter_name, monitor.friendly_name):
            is_virtual, _kind = classify_virtual_adapter(candidate)
            if is_virtual and candidate:
                adapter_names.setdefault(candidate, None)

    # 已安装但未激活的虚拟适配器（EnumDisplayDevicesW 全量扫描，不弹子进程窗口）
    for candidate in _installed_virtual_adapters():
        adapter_names.setdefault(candidate, None)

    adapters = list(adapter_names.keys())
    has_virtual_adapter = bool(adapters)
    has_active_virtual_monitor = any(item.is_virtual for item in current)
    open_source_vdd_installed = False
    for candidate in adapters:
        _is_virtual, kind = classify_virtual_adapter(candidate)
        if kind in OPEN_SOURCE_VDD_KINDS:
            open_source_vdd_installed = True
            break

    return VirtualDisplayStatus(
        adapters=adapters,
        has_virtual_adapter=has_virtual_adapter,
        has_active_virtual_monitor=has_active_virtual_monitor,
        active_monitor_count=len(current),
        open_source_vdd_installed=open_source_vdd_installed,
        recommended_action=_recommended_action(
            has_active_virtual_monitor=has_active_virtual_monitor,
            has_virtual_adapter=has_virtual_adapter,
        ),
    )


def _coerce_int(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise ApiError(ErrorCode.BAD_REQUEST, f"{field} 必须是整数")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ApiError(ErrorCode.BAD_REQUEST, f"{field} 必须是整数，收到 {value!r}") from None


def build_vdd_resolution_snippet(width: int, height: int, refresh_hz: int = 60) -> str:
    """生成开源 Virtual Display Driver ``vdd_settings.xml`` 的 ``<resolution>`` 片段。

    参数会被规范化：宽高对齐到偶数并钳位到 ``640..7680``，刷新率钳位到
    ``30..240``。非整型参数抛 :class:`ApiError`（``BAD_REQUEST``）。
    """

    width_value = _coerce_int(width, "width")
    height_value = _coerce_int(height, "height")
    refresh_value = _coerce_int(refresh_hz, "refreshHz")

    width_value = max(VDD_MIN_SIZE, min(VDD_MAX_SIZE, width_value))
    height_value = max(VDD_MIN_SIZE, min(VDD_MAX_SIZE, height_value))
    # 宽高必须是偶数（H.264 4:2:0 编码要求）
    if width_value % 2:
        width_value = min(VDD_MAX_SIZE, width_value + 1)
    if height_value % 2:
        height_value = min(VDD_MAX_SIZE, height_value + 1)
    refresh_value = max(VDD_MIN_REFRESH, min(VDD_MAX_REFRESH, refresh_value))

    return (
        "<!-- 开源 Virtual Display Driver (MTT) 分辨率配置片段 -->\n"
        "<!-- 将下面这段粘贴到 vdd_settings.xml 的 <monitors><monitor> 节点内，保存后重启驱动 -->\n"
        "<!-- 宽高必须为偶数，建议与平板物理分辨率一致以获得最佳清晰度 -->\n"
        "<resolution>\n"
        f"    <width>{width_value}</width>\n"
        f"    <height>{height_value}</height>\n"
        f"    <refresh_rate>{refresh_value}</refresh_rate>\n"
        "</resolution>\n"
    )


__all__ = [
    "MonitorInfo",
    "VirtualDisplayStatus",
    "VIRTUAL_ADAPTER_KEYWORDS",
    "OPEN_SOURCE_VDD_KINDS",
    "ensure_dpi_aware",
    "classify_virtual_adapter",
    "enumerate_monitors",
    "get_virtual_display_status",
    "build_vdd_resolution_snippet",
]
