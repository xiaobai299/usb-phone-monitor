"""归一化坐标映射 / 虚拟桌面绝对坐标 / SendInput 注入测试（任务 A）。"""

from __future__ import annotations

import ctypes
import sys

import pytest

from app.display_input import (
    EXPECTED_INPUT_SIZE,
    HARDWAREINPUT,
    INPUT,
    KEYBDINPUT,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    MOUSEINPUT,
    POINTER_ACTIONS,
    POINTER_BUTTONS,
    DesktopInputInjector,
    map_norm_to_monitor_px,
    px_to_virtual_desktop_abs,
)
from app.display_monitors import MonitorInfo, enumerate_monitors
from app.errors import ApiError, ErrorCode


# ---------------------------------------------------------------------------
# 测试用显示器
# ---------------------------------------------------------------------------


def _monitor(**overrides: object) -> MonitorInfo:
    base = {
        "id": "display-1",
        "index": 1,
        "device_name": "\\\\.\\DISPLAY2",
        "friendly_name": "虚拟扩展副屏",
        "adapter_name": "MTT Virtual Display Driver",
        "primary": False,
        "is_virtual": True,
        "x": 2560,
        "y": 0,
        "width": 2560,
        "height": 1600,
        "refresh_hz": 120,
        "scale_percent": 100,
    }
    base.update(overrides)
    return MonitorInfo(**base)  # type: ignore[arg-type]


PRIMARY = _monitor(
    id="display-0",
    index=0,
    device_name="\\\\.\\DISPLAY1",
    friendly_name="主显示器",
    adapter_name="NVIDIA GeForce RTX 4090",
    primary=True,
    is_virtual=False,
    x=0,
    y=0,
    width=2560,
    height=1600,
)
RIGHT_VIRTUAL = _monitor()  # x=2560
LEFT_VIRTUAL = _monitor(x=-2560, id="display-2", index=2)  # 副屏在主屏左侧


# ---------------------------------------------------------------------------
# map_norm_to_monitor_px
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("x_norm", "y_norm", "expected"),
    [
        (0.0, 0.0, (2560, 0)),
        (1.0, 1.0, (2560 + 2559, 1599)),
        (0.0, 1.0, (2560, 1599)),
        (1.0, 0.0, (5119, 0)),
        (0.5, 0.5, (2560 + 1280, 800)),
    ],
)
def test_map_norm_to_monitor_px_endpoints(
    x_norm: float, y_norm: float, expected: tuple[int, int]
) -> None:
    assert map_norm_to_monitor_px(RIGHT_VIRTUAL, x_norm, y_norm) == expected


def test_map_norm_to_monitor_px_covers_inclusive_pixel_range() -> None:
    seen_x = {map_norm_to_monitor_px(PRIMARY, step / 100.0, 0.0)[0] for step in range(101)}
    assert min(seen_x) == PRIMARY.x
    assert max(seen_x) == PRIMARY.x + PRIMARY.width - 1

    seen_y = {map_norm_to_monitor_px(PRIMARY, 0.0, step / 100.0)[1] for step in range(101)}
    assert min(seen_y) == PRIMARY.y
    assert max(seen_y) == PRIMARY.y + PRIMARY.height - 1


@pytest.mark.parametrize(("raw", "clamped"), [(-5.0, 0.0), (-0.001, 0.0), (1.5, 1.0), (99.0, 1.0)])
def test_map_norm_to_monitor_px_clamps_out_of_range(raw: float, clamped: float) -> None:
    expected = map_norm_to_monitor_px(PRIMARY, clamped, clamped)
    assert map_norm_to_monitor_px(PRIMARY, raw, raw) == expected


def test_map_norm_to_monitor_px_handles_negative_monitor_origin() -> None:
    px, py = map_norm_to_monitor_px(LEFT_VIRTUAL, 1.0, 1.0)
    assert px == -2560 + 2559
    assert py == 1599

    px0, py0 = map_norm_to_monitor_px(LEFT_VIRTUAL, 0.0, 0.0)
    assert (px0, py0) == (-2560, 0)
    assert px0 < 0  # 负坐标副屏必须保留负值


def test_map_norm_to_monitor_px_accepts_numeric_strings() -> None:
    assert map_norm_to_monitor_px(PRIMARY, "0.0", "1.0") == (0, 1599)  # type: ignore[arg-type]


def test_map_norm_to_monitor_px_rejects_invalid_input() -> None:
    with pytest.raises(ApiError) as excinfo:
        map_norm_to_monitor_px(PRIMARY, "abc", 0.5)  # type: ignore[arg-type]
    assert excinfo.value.code == ErrorCode.BAD_REQUEST

    with pytest.raises(ApiError):
        map_norm_to_monitor_px(PRIMARY, None, 0.5)  # type: ignore[arg-type]

    with pytest.raises(ApiError):
        map_norm_to_monitor_px(PRIMARY, True, 0.5)  # type: ignore[arg-type]


def test_map_norm_to_monitor_px_degenerate_monitor_falls_back_to_origin() -> None:
    broken = _monitor(width=0, height=0, x=100, y=200)
    assert map_norm_to_monitor_px(broken, 0.5, 0.5) == (100, 200)


# ---------------------------------------------------------------------------
# px_to_virtual_desktop_abs
# ---------------------------------------------------------------------------


def test_abs_coords_primary_only_virtual_desktop() -> None:
    assert px_to_virtual_desktop_abs(0, 0, v_left=0, v_top=0, v_width=2560, v_height=1600) == (0, 0)
    assert px_to_virtual_desktop_abs(2559, 1599, v_left=0, v_top=0, v_width=2560, v_height=1600) == (
        65535,
        65535,
    )


def test_abs_coords_with_negative_left_virtual_desktop() -> None:
    # 副屏在主屏左侧：虚拟桌面 x 从 -2560 开始，总宽 5120
    abs_x, abs_y = px_to_virtual_desktop_abs(
        -2560, 0, v_left=-2560, v_top=0, v_width=5120, v_height=1600
    )
    assert (abs_x, abs_y) == (0, 0)

    abs_x, abs_y = px_to_virtual_desktop_abs(
        -1, 1599, v_left=-2560, v_top=0, v_width=5120, v_height=1600
    )
    assert abs_x == round((-1 - -2560) * 65535 / (5120 - 1))
    assert abs_y == 65535


def test_abs_coords_negative_top_and_both_negative() -> None:
    abs_x, abs_y = px_to_virtual_desktop_abs(
        0, -1080, v_left=0, v_top=-1080, v_width=2560, v_height=2680
    )
    assert (abs_x, abs_y) == (0, 0)

    # 左上角都为负的虚拟桌面中取一个内部点，验证双向偏移都正确
    abs_x, abs_y = px_to_virtual_desktop_abs(
        -1, 0, v_left=-2560, v_top=-1080, v_width=5120, v_height=2680
    )
    assert abs_x == round((-1 - -2560) * 65535 / (5120 - 1))
    assert abs_y == round((0 - -1080) * 65535 / (2680 - 1))
    assert 0 < abs_x < 65535
    assert 0 < abs_y < 65535


def test_abs_coords_are_clamped_into_uint16_range() -> None:
    # 坐标落在虚拟桌面之外时必须钳位到 [0, 65535]，不能溢出
    low = px_to_virtual_desktop_abs(-99999, -99999, v_left=0, v_top=0, v_width=1920, v_height=1080)
    high = px_to_virtual_desktop_abs(99999, 99999, v_left=0, v_top=0, v_width=1920, v_height=1080)
    assert low == (0, 0)
    assert high == (65535, 65535)


def test_abs_coords_guard_zero_or_negative_span() -> None:
    # v_width / v_height <= 1 时用 max(1, ...) 兜底，不能除零
    assert px_to_virtual_desktop_abs(0, 0, v_left=0, v_top=0, v_width=1, v_height=1) == (0, 0)
    assert px_to_virtual_desktop_abs(10, 10, v_left=0, v_top=0, v_width=0, v_height=0) == (
        65535,
        65535,
    )


def test_abs_coords_result_always_fits_uint16() -> None:
    for px in range(-5000, 5001, 250):
        for py in range(-3000, 3001, 250):
            abs_x, abs_y = px_to_virtual_desktop_abs(
                px, py, v_left=-2560, v_top=-1080, v_width=5120, v_height=2680
            )
            assert 0 <= abs_x <= 65535
            assert 0 <= abs_y <= 65535


# ---------------------------------------------------------------------------
# 结构体大小校验
# ---------------------------------------------------------------------------


def test_input_struct_size_is_40_bytes_on_64bit_windows() -> None:
    pointer_size = ctypes.sizeof(ctypes.c_void_p)
    assert EXPECTED_INPUT_SIZE == (40 if pointer_size == 8 else 28)
    assert ctypes.sizeof(INPUT) == EXPECTED_INPUT_SIZE


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="仅 64 位平台检查 40 字节布局")
def test_input_struct_is_exactly_40_bytes_on_64bit() -> None:
    assert ctypes.sizeof(INPUT) == 40
    assert ctypes.sizeof(MOUSEINPUT) == 32
    assert ctypes.sizeof(KEYBDINPUT) == 24
    assert ctypes.sizeof(HARDWAREINPUT) == 8


def test_input_union_has_all_three_members() -> None:
    union_type = INPUT._fields_[1][1]
    assert {name for name, _ in union_type._fields_} == {"mi", "ki", "hi"}
    packet = INPUT()
    packet.type = 0
    packet.u.mi.dx = 1234
    packet.u.mi.dy = 5678
    packet.u.mi.mouseData = 0
    packet.u.mi.dwFlags = MOUSEEVENTF_MOVE
    packet.u.mi.time = 0
    packet.u.mi.dwExtraInfo = 0
    assert packet.u.mi.dx == 1234
    assert packet.u.mi.dy == 5678
    assert packet.u.mi.dwExtraInfo == 0


# ---------------------------------------------------------------------------
# dry_run 注入
# ---------------------------------------------------------------------------


def test_injector_dry_run_default_is_false() -> None:
    injector = DesktopInputInjector()
    assert injector.dry_run is False
    assert injector.recorded_events == []


def test_injector_real_mode_does_not_leak_recorded_events() -> None:
    injector = DesktopInputInjector(dry_run=False)

    class StubUser32:
        def __init__(self) -> None:
            self.sent = 0

        def SendInput(self, count: int, _ptr: object, _size: int) -> int:
            self.sent += count
            return count

    stub = StubUser32()
    injector._user32 = stub
    injector._virtual_desktop_bounds = lambda monitor: (  # type: ignore[method-assign]
        monitor.x,
        monitor.y,
        monitor.width,
        monitor.height,
    )
    res = injector.inject_event(PRIMARY, {"type": "pointer", "action": "move", "x": 0.5, "y": 0.5})
    assert res["ok"] is True
    assert res["dryRun"] is False
    assert stub.sent == 1
    assert injector.recorded_events == []


def test_injector_pointer_move_returns_contract_shape() -> None:
    injector = DesktopInputInjector(dry_run=True)
    result = injector.inject_event(
        RIGHT_VIRTUAL, {"type": "pointer", "action": "move", "x": 0.0, "y": 0.0}
    )
    assert result == {"ok": True, "type": "pointer", "px": 2560, "py": 0, "dryRun": True}
    assert len(injector.recorded_events) == 1

    record = injector.recorded_events[0]
    assert record["flags"] & MOUSEEVENTF_MOVE
    assert record["flags"] & MOUSEEVENTF_ABSOLUTE
    assert record["flags"] & MOUSEEVENTF_VIRTUALDESK
    assert 0 <= record["absX"] <= 65535
    assert 0 <= record["absY"] <= 65535


@pytest.mark.parametrize("action", sorted(POINTER_ACTIONS))
def test_injector_supports_every_pointer_action(action: str) -> None:
    injector = DesktopInputInjector(dry_run=True)
    result = injector.inject_event(
        PRIMARY, {"type": "pointer", "action": action, "x": 0.5, "y": 0.5, "button": "left"}
    )
    assert result["ok"] is True
    assert result["type"] == "pointer"
    assert result["dryRun"] is True
    assert injector.recorded_events, f"动作 {action} 应至少产生一条事件"


@pytest.mark.parametrize("button", sorted(POINTER_BUTTONS))
def test_injector_down_up_uses_matching_button_flags(button: str) -> None:
    expected = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]

    injector = DesktopInputInjector(dry_run=True)
    injector.inject_event(PRIMARY, {"type": "pointer", "action": "down", "x": 0.5, "y": 0.5, "button": button})
    injector.inject_event(PRIMARY, {"type": "pointer", "action": "up", "x": 0.5, "y": 0.5, "button": button})

    flags = [record["flags"] for record in injector.recorded_events]
    assert any(f & expected[0] for f in flags)
    assert any(f & expected[1] for f in flags)


def test_injector_click_emits_move_down_up() -> None:
    injector = DesktopInputInjector(dry_run=True)
    injector.inject_event(PRIMARY, {"type": "pointer", "action": "click", "x": 0.25, "y": 0.75})
    flags = [record["flags"] for record in injector.recorded_events]
    assert len(flags) == 3
    assert flags[0] & MOUSEEVENTF_MOVE
    assert flags[1] & MOUSEEVENTF_LEFTDOWN
    assert flags[2] & MOUSEEVENTF_LEFTUP


def test_injector_dblclick_emits_two_down_up_pairs() -> None:
    injector = DesktopInputInjector(dry_run=True)
    injector.inject_event(PRIMARY, {"type": "pointer", "action": "dblclick", "x": 0.5, "y": 0.5})
    flags = [record["flags"] for record in injector.recorded_events]
    assert len(flags) == 5
    assert sum(1 for f in flags if f & MOUSEEVENTF_LEFTDOWN) == 2
    assert sum(1 for f in flags if f & MOUSEEVENTF_LEFTUP) == 2


def test_injector_rightclick_ignores_button_field() -> None:
    injector = DesktopInputInjector(dry_run=True)
    injector.inject_event(
        PRIMARY, {"type": "pointer", "action": "rightclick", "x": 0.5, "y": 0.5, "button": "left"}
    )
    flags = [record["flags"] for record in injector.recorded_events]
    assert any(f & MOUSEEVENTF_RIGHTDOWN for f in flags)
    assert any(f & MOUSEEVENTF_RIGHTUP for f in flags)
    assert not any(f & MOUSEEVENTF_LEFTDOWN for f in flags)


def test_injector_default_button_is_left() -> None:
    injector = DesktopInputInjector(dry_run=True)
    injector.inject_event(PRIMARY, {"type": "pointer", "action": "click", "x": 0.5, "y": 0.5})
    assert any(record["flags"] & MOUSEEVENTF_LEFTDOWN for record in injector.recorded_events)


def test_injector_defaults_coordinates_to_center() -> None:
    injector = DesktopInputInjector(dry_run=True)
    result = injector.inject_event(PRIMARY, {"type": "pointer", "action": "move"})
    assert (result["px"], result["py"]) == map_norm_to_monitor_px(PRIMARY, 0.5, 0.5)


def test_injector_wheel_vertical_and_horizontal() -> None:
    injector = DesktopInputInjector(dry_run=True)
    result = injector.inject_event(
        PRIMARY, {"type": "wheel", "x": 0.5, "y": 0.5, "deltaX": 120, "deltaY": -240}
    )
    assert result == {"ok": True, "type": "wheel", "px": 1280, "py": 800, "dryRun": True}

    records = injector.recorded_events
    assert len(records) == 3  # move + vwheel + hwheel
    assert records[0]["flags"] & MOUSEEVENTF_MOVE
    vwheel = [r for r in records if r["flags"] & MOUSEEVENTF_WHEEL]
    hwheel = [r for r in records if r["flags"] & MOUSEEVENTF_HWHEEL]
    assert len(vwheel) == 1 and vwheel[0]["mouseData"] == -240
    assert len(hwheel) == 1 and hwheel[0]["mouseData"] == 120


def test_injector_wheel_vertical_only() -> None:
    injector = DesktopInputInjector(dry_run=True)
    injector.inject_event(PRIMARY, {"type": "wheel", "x": 0.1, "y": 0.1, "deltaY": 120})
    flags = [record["flags"] for record in injector.recorded_events]
    assert any(f & MOUSEEVENTF_WHEEL for f in flags)
    assert not any(f & MOUSEEVENTF_HWHEEL for f in flags)


def test_injector_wheel_horizontal_only() -> None:
    injector = DesktopInputInjector(dry_run=True)
    injector.inject_event(PRIMARY, {"type": "wheel", "x": 0.1, "y": 0.1, "deltaX": -120})
    flags = [record["flags"] for record in injector.recorded_events]
    assert any(f & MOUSEEVENTF_HWHEEL for f in flags)
    assert not any(f & MOUSEEVENTF_WHEEL for f in flags)


def test_injector_wheel_defaults_deltas_to_zero_and_rejects_both_zero() -> None:
    injector = DesktopInputInjector(dry_run=True)
    with pytest.raises(ApiError) as excinfo:
        injector.inject_event(PRIMARY, {"type": "wheel", "x": 0.5, "y": 0.5})
    assert excinfo.value.code == ErrorCode.BAD_REQUEST


def test_injector_dry_run_never_records_on_error() -> None:
    injector = DesktopInputInjector(dry_run=True)
    with pytest.raises(ApiError):
        injector.inject_event(PRIMARY, {"type": "pointer", "action": "nope", "x": 0.5, "y": 0.5})
    assert injector.recorded_events == []


def test_injector_accumulates_events_across_calls() -> None:
    injector = DesktopInputInjector(dry_run=True)
    # 固定虚拟桌面为当前显示器自身，避免受真实机器多屏布局影响
    injector._virtual_desktop_bounds = lambda monitor: (  # type: ignore[method-assign]
        monitor.x,
        monitor.y,
        monitor.width,
        monitor.height,
    )
    injector.inject_event(PRIMARY, {"type": "pointer", "action": "move", "x": 0.0, "y": 0.0})
    injector.inject_event(PRIMARY, {"type": "pointer", "action": "move", "x": 1.0, "y": 1.0})
    assert len(injector.recorded_events) == 2
    assert injector.recorded_events[0]["absX"] == 0
    assert injector.recorded_events[1]["absX"] == 65535
    assert injector.recorded_events[0]["absX"] < injector.recorded_events[1]["absX"]


def test_injector_uses_virtual_desktop_spanning_negative_left() -> None:
    """左置副屏时，负坐标必须换算成虚拟桌面内的正绝对坐标。"""

    injector = DesktopInputInjector(dry_run=True)
    injector._virtual_desktop_bounds = lambda monitor: (-2560, 0, 5120, 1600)  # type: ignore[method-assign]

    result = injector.inject_event(
        LEFT_VIRTUAL, {"type": "pointer", "action": "move", "x": 0.0, "y": 0.0}
    )
    assert result["px"] == -2560
    record = injector.recorded_events[0]
    assert record["absX"] == 0  # 虚拟桌面最左端
    assert 0 <= record["absY"] <= 65535


# ---------------------------------------------------------------------------
# 非法参数
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "event",
    [
        {"type": "keyboard", "action": "down"},
        {"type": "", "x": 0.5, "y": 0.5},
        {"x": 0.5, "y": 0.5},
        {"type": None},
        {"type": "pointer", "action": "tripleclick", "x": 0.5, "y": 0.5},
        {"type": "pointer", "action": "click", "x": 0.5, "y": 0.5, "button": "side"},
        {"type": "pointer", "action": None, "x": 0.5, "y": 0.5},
        {"type": "wheel", "x": 0.5, "y": 0.5, "deltaY": "abc"},
        {"type": "wheel", "x": 0.5, "y": 0.5, "deltaX": 10**9},
        {"type": "pointer", "action": "move", "x": "abc", "y": 0.5},
    ],
)
def test_injector_rejects_invalid_events(event: dict[str, object]) -> None:
    injector = DesktopInputInjector(dry_run=True)
    with pytest.raises(ApiError) as excinfo:
        injector.inject_event(PRIMARY, event)
    assert excinfo.value.code == ErrorCode.BAD_REQUEST
    assert excinfo.value.message
    assert injector.recorded_events == []


def test_injector_rejects_non_dict_event() -> None:
    injector = DesktopInputInjector(dry_run=True)
    with pytest.raises(ApiError) as excinfo:
        injector.inject_event(PRIMARY, ["pointer"])  # type: ignore[arg-type]
    assert excinfo.value.code == ErrorCode.BAD_REQUEST


def test_injector_bool_delta_is_rejected() -> None:
    injector = DesktopInputInjector(dry_run=True)
    with pytest.raises(ApiError):
        injector.inject_event(PRIMARY, {"type": "wheel", "x": 0.5, "y": 0.5, "deltaY": True})


# ---------------------------------------------------------------------------
# 真实枚举结果可直接注入（不崩）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="仅在 Windows 上校验真实显示器注入路径")
def test_injector_works_with_real_enumerated_monitor() -> None:
    monitors = enumerate_monitors()
    assert monitors, "Windows 上应至少枚举到一块显示器"

    injector = DesktopInputInjector(dry_run=True)
    for monitor in monitors:
        for corner in ((0.0, 0.0), (1.0, 1.0), (0.5, 0.5)):
            result = injector.inject_event(
                monitor,
                {"type": "pointer", "action": "move", "x": corner[0], "y": corner[1]},
            )
            assert result["ok"] is True
            assert monitor.x <= result["px"] <= monitor.x + monitor.width - 1
            assert monitor.y <= result["py"] <= monitor.y + monitor.height - 1


def test_injector_shortcuts_and_unicode_text() -> None:
    from app.display_input import DESKTOP_SHORTCUTS, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE

    injector = DesktopInputInjector(dry_run=True)

    # Win+D 快捷键：先顺序按下，再逆序抬起
    res = injector.inject_event(PRIMARY, {"type": "shortcut", "name": "desktop"})
    assert res == {"ok": True, "type": "shortcut", "name": "desktop", "dryRun": True}
    assert len(injector.recorded_events) == len(DESKTOP_SHORTCUTS["desktop"]) * 2
    assert injector.recorded_events[0]["wVk"] == 0x5B
    assert injector.recorded_events[0]["flags"] == 0
    assert injector.recorded_events[-1]["wVk"] == 0x5B
    assert injector.recorded_events[-1]["flags"] == KEYEVENTF_KEYUP

    # 非白名单快捷键拒绝
    with pytest.raises(ApiError) as excinfo:
        injector.inject_event(PRIMARY, {"type": "shortcut", "name": "format_c"})
    assert excinfo.value.code == ErrorCode.BAD_REQUEST

    # 中英文 + 换行 Unicode 文本输入
    injector.recorded_events.clear()
    res_txt = injector.inject_event(PRIMARY, {"type": "text", "value": "你好A\n"})
    assert res_txt == {"ok": True, "type": "text", "length": 4, "dryRun": True}
    assert len(injector.recorded_events) == 8
    assert injector.recorded_events[0]["wScan"] == ord("你")
    assert injector.recorded_events[0]["flags"] == KEYEVENTF_UNICODE
    assert injector.recorded_events[-2]["wVk"] == 0x0D  # '\n' -> Enter

    with pytest.raises(ApiError):
        injector.inject_event(PRIMARY, {"type": "text", "value": ""})
