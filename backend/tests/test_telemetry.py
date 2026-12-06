"""遥测脚本输出解析测试（纯函数，不依赖 adb）。"""

from __future__ import annotations

from app.mock import MockDevice, telemetry_fixture
from app.telemetry import (
    build_snapshot,
    parse_activity,
    parse_battery,
    parse_power,
    parse_props,
    parse_window,
    parse_window_policy,
    parse_wm_size,
    split_sections,
)


def test_split_sections_keeps_markers() -> None:
    raw = telemetry_fixture()
    sections = split_sections(raw)
    for key in ("PROPS", "WM", "POWER", "WINDOW", "POLICY", "BATTERY", "ACTIVITY"):
        assert key in sections


def test_parse_wm_size_physical_and_override() -> None:
    assert parse_wm_size("Physical size: 1080x2400") == (1080, 2400)
    assert parse_wm_size("Physical size: 1440x3200\nOverride size: 1080x2400") == (1080, 2400)
    assert parse_wm_size("") is None


def test_parse_power_wakefulness() -> None:
    assert parse_power("mWakefulness=Awake\nmHoldingDisplaySuspendBlocker=true") is True
    assert parse_power("mWakefulness=Asleep") is False
    assert parse_power("Display Power: state=OFF") is False
    assert parse_power("nothing useful") is None


def test_parse_window_keyguard_focus() -> None:
    window = parse_window(
        "mCurrentFocus=Window{3f2a u0 com.android.systemui/.keyguard.KeyguardView}\n"
        "isKeyguardShowing=true"
    )
    assert window["is_locked"] is True
    assert "Keyguard" in window["currentActivity"]

    unlocked = parse_window(
        "mCurrentFocus=Window{b1c2 u0 com.android.launcher3/.Launcher}\n"
        "isKeyguardShowing=false\nmShowingLockscreen=false"
    )
    assert unlocked["is_locked"] is False

    assert parse_window("mCurrentFocus=null")["is_locked"] is None


def test_parse_window_policy() -> None:
    policy = parse_window_policy("showing=true\noccluded=false\nsecure=true\ndreaming=false")
    assert policy == {"showing": True, "occluded": False, "secure": True, "dreaming": False}


def test_parse_battery() -> None:
    battery = parse_battery(
        "  level: 87\n  scale: 100\n  temperature: 312\n  status: 2\n"
        "  AC powered: false\n  USB powered: true"
    )
    assert battery["level"] == 87
    assert battery["charging"] is True
    assert battery["tempC"] == 31.2


def test_parse_props_and_activity() -> None:
    props = parse_props(
        "[ro.product.model]: [Pixel 8 Pro]\n[ro.product.brand]: [google]\n"
        "[ro.build.version.release]: [14]\n[ro.build.version.sdk]: [34]"
    )
    assert props["ro.product.model"] == "Pixel 8 Pro"
    assert props["ro.build.version.sdk"] == "34"
    assert (
        parse_activity("mResumedActivity: ActivityRecord{1 u0 com.android.launcher3/.Launcher t12}")
        == "com.android.launcher3/.Launcher"
    )


def test_build_snapshot_locked_device() -> None:
    device = MockDevice(serial="MOCK0001", model="Pixel 8 Pro", brand="google")
    snapshot = build_snapshot(device.telemetry_output())
    assert snapshot.width == 1080
    assert snapshot.height == 2400
    assert snapshot.is_awake is True
    assert snapshot.is_locked is True
    assert snapshot.has_secure_flag is False
    assert snapshot.battery_level == device.battery_level
    assert snapshot.model == "Pixel 8 Pro"
    assert snapshot.sdk == 34


def test_build_snapshot_unlocked_device() -> None:
    device = MockDevice(serial="MOCK0002", model="Xiaomi 14 Ultra", brand="Xiaomi", locked=False)
    snapshot = build_snapshot(device.telemetry_output())
    assert snapshot.is_locked is False
    assert "launcher" in snapshot.current_activity.lower()


def test_android16_unlocked_without_mshowinglockscreen() -> None:
    raw = """@@PROPS@@
PMA110
OPPO
16
36
@@WM@@
Physical size: 1080x2400
@@POWER@@
mWakefulness=Awake
@@WINDOW@@
  mCurrentFocus=Window{12ab u0 com.android.launcher/com.android.launcher.Launcher}
    mShowingDream=false mDreamingLockscreen=false
    isKeyguardShowing=false
@@POLICY@@
      showing=false
      occluded=false
      secure=true
      dreaming=false
@@BATTERY@@
  level: 80
  scale: 100
  temperature: 290
  status: 2
  USB powered: true
@@ACTIVITY@@
mResumedActivity: ActivityRecord{1 u0 com.android.launcher/.Launcher t5}
"""
    window = parse_window(
        "mCurrentFocus=Window{12ab u0 com.android.launcher/com.android.launcher.Launcher}\n"
        "isKeyguardShowing=false\nmDreamingLockscreen=false"
    )
    assert window["is_locked"] is False

    snapshot = build_snapshot(raw)
    assert snapshot.is_locked is False
    assert snapshot.is_awake is True
    assert snapshot.sdk == 36


def test_android16_locked_keyguard_takes_precedence() -> None:
    raw = """@@PROPS@@
PMA110
OPPO
16
36
@@WM@@
Physical size: 1080x2400
@@POWER@@
mWakefulness=Awake
@@WINDOW@@
  mCurrentFocus=Window{a3dd740 u0 NotificationShade}
    mShowingDream=false mDreamingLockscreen=true
    isKeyguardShowing=true
    isKeyguardShowing=false
@@POLICY@@
      showing=true
      occluded=false
      secure=true
      dreaming=false
@@BATTERY@@
  level: 80
  scale: 100
@@ACTIVITY@@
"""
    assert build_snapshot(raw).is_locked is True

    # Unknown window without policy showing flag still stays None
    assert build_snapshot("@@WINDOW@@\nmCurrentFocus=null\n@@POLICY@@\noccluded=false\n").is_locked is None
