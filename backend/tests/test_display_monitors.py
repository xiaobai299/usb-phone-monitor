"""显示器枚举 / 虚拟屏检测 / VDD 分辨率片段生成测试（任务 A）。"""

from __future__ import annotations

import sys
from xml.etree import ElementTree as ET

import pytest

from app.display_monitors import (
    OPEN_SOURCE_VDD_KINDS,
    VIRTUAL_ADAPTER_KEYWORDS,
    MonitorInfo,
    VirtualDisplayStatus,
    _DISPLAYCONFIG_ADAPTER_NAME,
    _DISPLAYCONFIG_MODE_INFO,
    _DISPLAYCONFIG_PATH_INFO,
    _DISPLAYCONFIG_SOURCE_DEVICE_NAME,
    _DISPLAYCONFIG_TARGET_DEVICE_NAME,
    build_vdd_resolution_snippet,
    classify_virtual_adapter,
    ensure_dpi_aware,
    enumerate_monitors,
    get_virtual_display_status,
    set_virtual_display_active,
)
from app.errors import ApiError, ErrorCode


# ---------------------------------------------------------------------------
# mock 枚举
# ---------------------------------------------------------------------------


def test_mock_enumerate_returns_two_monitors_per_contract() -> None:
    monitors = enumerate_monitors(mock=True)
    assert len(monitors) == 2

    primary, virtual = monitors
    assert primary.id == "display-0"
    assert primary.index == 0
    assert primary.primary is True
    assert primary.is_virtual is False
    assert (primary.x, primary.y) == (0, 0)
    assert (primary.width, primary.height) == (2560, 1600)
    assert primary.refresh_hz == 120

    assert virtual.id == "display-1"
    assert virtual.index == 1
    assert virtual.primary is False
    assert virtual.is_virtual is True
    assert (virtual.x, virtual.y) == (2560, 0)
    assert (virtual.width, virtual.height) == (2560, 1600)
    assert virtual.refresh_hz == 120


def test_mock_monitor_to_api_shape_matches_contract() -> None:
    payload = enumerate_monitors(mock=True)[1].to_api()
    assert payload == {
        "id": "display-1",
        "index": 1,
        "deviceName": "\\\\.\\DISPLAY2",
        "friendlyName": "虚拟扩展副屏",
        "adapterName": "MTT Virtual Display Driver",
        "primary": False,
        "isVirtual": True,
        "bounds": {"x": 2560, "y": 0, "width": 2560, "height": 1600},
        "refreshHz": 120,
        "scalePercent": 100,
    }
    assert isinstance(payload["bounds"]["x"], int)


def test_mock_monitor_ids_are_unique_and_indexes_contiguous() -> None:
    monitors = enumerate_monitors(mock=True)
    assert [m.id for m in monitors] == ["display-0", "display-1"]
    assert [m.index for m in monitors] == [0, 1]
    assert len({m.id for m in monitors}) == len(monitors)


# ---------------------------------------------------------------------------
# Windows 实机枚举
# ---------------------------------------------------------------------------


def test_real_enumerate_does_not_crash_and_returns_sane_values() -> None:
    monitors = enumerate_monitors()

    assert isinstance(monitors, list)
    for monitor in monitors:
        assert isinstance(monitor, MonitorInfo)
        assert monitor.id == f"display-{monitor.index}"
        assert monitor.width > 0
        assert monitor.height > 0
        assert monitor.refresh_hz >= 1
        assert monitor.scale_percent >= 100
        assert isinstance(monitor.x, int) and isinstance(monitor.y, int)
        assert monitor.to_api()["bounds"]["width"] == monitor.width

    if sys.platform == "win32":
        # 真实 Windows 机器至少有一块活动显示器，且分辨率必须是物理像素量级。
        assert monitors, "Windows 上应至少枚举到一块显示器"
        assert monitors[0].width >= 640
        assert monitors[0].height >= 480
        assert sum(1 for m in monitors if m.primary) <= 1
        # 至少有一块显示器带标准 Win32 设备名（\\\\.\\DISPLAYn）
        assert any(m.device_name.upper().startswith("\\\\.\\DISPLAY") for m in monitors)
    else:
        assert monitors == []


def test_real_enumerate_indexes_are_stable_and_ordered() -> None:
    monitors = enumerate_monitors()
    assert [m.index for m in monitors] == list(range(len(monitors)))
    assert [m.id for m in monitors] == [f"display-{i}" for i in range(len(monitors))]


def test_ensure_dpi_aware_is_idempotent_bool() -> None:
    first = ensure_dpi_aware()
    second = ensure_dpi_aware()
    assert isinstance(first, bool)
    assert first == second


# ---------------------------------------------------------------------------
# 虚拟适配器分类
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected_kind"),
    [
        ("MTT Virtual Display Driver", "mtt-vdd"),
        ("MikeTheTech Virtual Display Driver", "mtt-vdd"),
        ("IddSampleDriver Device", "idd-sample"),
        ("Parsec Virtual Display Adapter", "parsec-vdd"),
        ("GameViewer Virtual Display", "gameviewer"),
        ("ExtensoDesk Virtual Monitor", "extensodesk"),
        ("spacedesk Graphics Adapter", "spacedesk"),
        ("SuperDisplay Virtual Device", "superdisplay"),
        ("USBMMIDD Extender", "usbmmidd"),
        ("Generic Virtual Adapter", "generic-virtual"),
        ("Indirect Display Driver", "generic-virtual"),
        ("Dummy Display", "generic-virtual"),
        ("NVIDIA GeForce RTX 4090", "physical"),
        ("Intel(R) UHD Graphics 770", "physical"),
        ("AMD Radeon RX 7900 XTX", "physical"),
    ],
)
def test_classify_virtual_adapter_kinds(name: str, expected_kind: str) -> None:
    is_virtual, kind = classify_virtual_adapter(name)
    assert kind == expected_kind
    assert is_virtual is (expected_kind != "physical")


def test_classify_virtual_adapter_is_case_insensitive() -> None:
    for keyword in VIRTUAL_ADAPTER_KEYWORDS:
        is_virtual, kind = classify_virtual_adapter(keyword.upper())
        assert is_virtual is True
        assert kind != "physical"


def test_classify_virtual_adapter_handles_empty_and_whitespace() -> None:
    assert classify_virtual_adapter("") == (False, "physical")
    assert classify_virtual_adapter("   ") == (False, "physical")
    assert classify_virtual_adapter(None) == (False, "physical")  # type: ignore[arg-type]


def test_open_source_kinds_are_the_two_expected_labels() -> None:
    assert OPEN_SOURCE_VDD_KINDS == frozenset({"mtt-vdd", "idd-sample"})


# ---------------------------------------------------------------------------
# 虚拟显示器状态
# ---------------------------------------------------------------------------


def test_mock_virtual_display_status_is_active() -> None:
    status = get_virtual_display_status(mock=True)
    assert isinstance(status, VirtualDisplayStatus)
    assert status.has_virtual_adapter is True
    assert status.has_active_virtual_monitor is True
    assert status.active_monitor_count == 2
    assert status.open_source_vdd_installed is True
    assert status.recommended_action


def test_mock_virtual_status_to_api_keys_match_contract() -> None:
    payload = get_virtual_display_status(mock=True).to_api()
    assert set(payload) == {
        "adapters",
        "hasVirtualAdapter",
        "hasActiveVirtualMonitor",
        "activeMonitorCount",
        "openSourceVddInstalled",
        "recommendedAction",
    }
    assert isinstance(payload["adapters"], list)
    assert isinstance(payload["recommendedAction"], str)


def _monitor(**overrides: object) -> MonitorInfo:
    base = {
        "id": "display-0",
        "index": 0,
        "device_name": "\\\\.\\DISPLAY1",
        "friendly_name": "显示器 1",
        "adapter_name": "NVIDIA GeForce RTX 4090",
        "primary": True,
        "is_virtual": False,
        "x": 0,
        "y": 0,
        "width": 2560,
        "height": 1600,
        "refresh_hz": 120,
        "scale_percent": 100,
    }
    base.update(overrides)
    return MonitorInfo(**base)  # type: ignore[arg-type]


@pytest.fixture()
def no_installed_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离真实机器的 ``EnumDisplayDevicesW`` 全量扫描结果，保证断言可复现。"""

    monkeypatch.setattr(
        "app.display_monitors._installed_virtual_adapters", lambda: []
    )


def test_status_without_any_virtual_adapter_recommends_installing_vdd(
    no_installed_adapters: None,
) -> None:
    status = get_virtual_display_status([_monitor()])
    assert status.has_virtual_adapter is False
    assert status.has_active_virtual_monitor is False
    assert status.open_source_vdd_installed is False
    assert status.active_monitor_count == 1
    assert "Virtual Display Driver" in status.recommended_action
    assert "镜像" in status.recommended_action


def test_status_with_active_open_source_virtual_monitor(no_installed_adapters: None) -> None:
    monitors = [
        _monitor(),
        _monitor(
            id="display-1",
            index=1,
            device_name="\\\\.\\DISPLAY2",
            friendly_name="Virtual Display",
            adapter_name="MTT Virtual Display Driver",
            primary=False,
            is_virtual=True,
            x=2560,
        ),
    ]
    status = get_virtual_display_status(monitors)
    assert status.has_active_virtual_monitor is True
    assert status.open_source_vdd_installed is True
    assert status.active_monitor_count == 2
    assert "已激活" in status.recommended_action
    assert "MTT Virtual Display Driver" in status.adapters


def test_status_with_installed_but_inactive_virtual_adapter(
    no_installed_adapters: None,
) -> None:
    monitors = [_monitor(friendly_name="虚拟显示器（Virtual Display）")]
    status = get_virtual_display_status(monitors)
    assert status.has_virtual_adapter is True
    assert status.has_active_virtual_monitor is False
    assert "扩展这些显示器" in status.recommended_action


def test_status_with_installed_but_inactive_adapter_from_devices_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.display_monitors._installed_virtual_adapters",
        lambda: ["MTT Virtual Display Driver"],
    )
    status = get_virtual_display_status([_monitor()])
    assert status.has_virtual_adapter is True
    assert status.has_active_virtual_monitor is False
    assert status.open_source_vdd_installed is True
    assert "扩展这些显示器" in status.recommended_action


def test_status_reports_non_open_source_virtual_adapter_as_not_vdd(
    no_installed_adapters: None,
) -> None:
    monitors = [_monitor(adapter_name="Parsec Virtual Display Adapter", is_virtual=True)]
    status = get_virtual_display_status(monitors)
    assert status.has_active_virtual_monitor is True
    assert status.open_source_vdd_installed is False


def test_status_deduplicates_repeated_adapters(no_installed_adapters: None) -> None:
    monitors = [
        _monitor(adapter_name="Parsec Virtual Display Adapter", is_virtual=True),
        _monitor(
            id="display-1",
            index=1,
            adapter_name="Parsec Virtual Display Adapter",
            is_virtual=True,
            x=2560,
        ),
    ]
    status = get_virtual_display_status(monitors)
    assert status.adapters.count("Parsec Virtual Display Adapter") == 1


def test_status_uses_enumeration_when_monitors_is_none() -> None:
    expected = enumerate_monitors()
    status = get_virtual_display_status()
    assert isinstance(status, VirtualDisplayStatus)
    assert status.active_monitor_count == len(expected)
    assert status.has_active_virtual_monitor is any(m.is_virtual for m in expected)
    assert status.recommended_action


# ---------------------------------------------------------------------------
# VDD 分辨率片段
# ---------------------------------------------------------------------------


def test_vdd_snippet_is_parseable_xml_with_expected_values() -> None:
    snippet = build_vdd_resolution_snippet(2560, 1600, 120)
    assert "<!--" in snippet  # 带中文注释
    assert "Virtual Display Driver" in snippet

    # 去掉注释后应能被 XML 解析
    body = "\n".join(
        line for line in snippet.splitlines() if not line.strip().startswith("<!--")
    )
    root = ET.fromstring(body)
    assert root.tag == "resolution"
    assert root.findtext("width") == "2560"
    assert root.findtext("height") == "1600"
    assert root.findtext("refresh_rate") == "120"


def test_vdd_snippet_defaults_to_60hz() -> None:
    snippet = build_vdd_resolution_snippet(1920, 1080)
    assert "<refresh_rate>60</refresh_rate>" in snippet


@pytest.mark.parametrize(
    ("width", "height", "expected_w", "expected_h"),
    [
        (641, 1081, 642, 1082),  # 奇数向上对齐到偶数
        (1, 1, 640, 640),  # 低于下限 → 钳位到 640（偶数）
        (100000, 100000, 7680, 7680),  # 高于上限 → 钳位到 7680
        (639, 7690, 640, 7680),
        (1920, 1080, 1920, 1080),
    ],
)
def test_vdd_snippet_clamps_and_aligns_dimensions(
    width: int, height: int, expected_w: int, expected_h: int
) -> None:
    snippet = build_vdd_resolution_snippet(width, height, 60)
    assert f"<width>{expected_w}</width>" in snippet
    assert f"<height>{expected_h}</height>" in snippet
    assert expected_w % 2 == 0
    assert expected_h % 2 == 0


@pytest.mark.parametrize(
    ("refresh", "expected"),
    [(0, 30), (1, 30), (29, 30), (60, 60), (240, 240), (241, 240), (10000, 240)],
)
def test_vdd_snippet_clamps_refresh_rate(refresh: int, expected: int) -> None:
    snippet = build_vdd_resolution_snippet(1920, 1080, refresh)
    assert f"<refresh_rate>{expected}</refresh_rate>" in snippet


def test_vdd_snippet_rejects_non_integer_arguments() -> None:
    with pytest.raises(ApiError) as excinfo:
        build_vdd_resolution_snippet("abc", 1080)  # type: ignore[arg-type]
    assert excinfo.value.code == ErrorCode.BAD_REQUEST

    with pytest.raises(ApiError):
        build_vdd_resolution_snippet(1920, None)  # type: ignore[arg-type]

    with pytest.raises(ApiError):
        build_vdd_resolution_snippet(1920, 1080, "60hz")  # type: ignore[arg-type]


def test_vdd_snippet_rejects_bool_arguments() -> None:
    with pytest.raises(ApiError):
        build_vdd_resolution_snippet(True, 1080)  # type: ignore[arg-type]


def test_vdd_snippet_accepts_numeric_strings() -> None:
    snippet = build_vdd_resolution_snippet("2560", "1600", "120")  # type: ignore[arg-type]
    assert "<width>2560</width>" in snippet
    assert "<height>1600</height>" in snippet
    assert "<refresh_rate>120</refresh_rate>" in snippet


# ---------------------------------------------------------------------------
# Win32 CCD 结构体大小校验与 Mock 虚拟屏开关
# ---------------------------------------------------------------------------


def test_ccd_struct_sizes_match_win32_abi() -> None:
    import ctypes

    assert ctypes.sizeof(_DISPLAYCONFIG_PATH_INFO) == 72
    assert ctypes.sizeof(_DISPLAYCONFIG_MODE_INFO) == 64
    assert ctypes.sizeof(_DISPLAYCONFIG_SOURCE_DEVICE_NAME) == 84
    assert ctypes.sizeof(_DISPLAYCONFIG_TARGET_DEVICE_NAME) == 420
    assert ctypes.sizeof(_DISPLAYCONFIG_ADAPTER_NAME) == 276


def test_mock_set_virtual_display_active_toggles_and_restores() -> None:
    try:
        off_res = set_virtual_display_active(False, mock=True)
        assert off_res["active"] is False
        assert off_res["activeMonitorCount"] == 1
        assert len(enumerate_monitors(mock=True)) == 1
        st_off = get_virtual_display_status(mock=True)
        assert st_off.has_virtual_adapter is True
        assert st_off.has_active_virtual_monitor is False

        on_res = set_virtual_display_active(True, mock=True)
        assert on_res["active"] is True
        assert on_res["changed"] is True
        assert on_res["activeMonitorCount"] == 2
        assert len(enumerate_monitors(mock=True)) == 2
        st_on = get_virtual_display_status(mock=True)
        assert st_on.has_active_virtual_monitor is True
    finally:
        set_virtual_display_active(True, mock=True)
