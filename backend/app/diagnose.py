"""设备诊断：``GET /api/devices/{serial}/diagnose``。

输出一组可操作的检查项，直接对应前端「诊断」面板：

- ``adb``：adb 可执行文件是否可用与版本；
- ``authorization``：USB 调试是否已授权（``usbState == "device"``）；
- ``inject_permission``：``input keyevent 0`` 探针，检测国产 ROM 是否拦截 INJECT_EVENTS；
- ``scrcpy_server``：本机是否准备好 scrcpy-server 与其版本；
- ``stream``：当前推流通道（scrcpy / jpeg / 无）；
- ``screen``：亮屏 / 锁屏 / FLAG_SECURE；
- ``resolution``：是否已取到分辨率；
- ``telemetry``：遥测是否新鲜。

``status`` 取值 ``ok`` / ``warn`` / ``error``，并附带 ``recommendation`` 供前端直接展示。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .adb import AdbClient, AdbError
from .config import Settings
from .device_monitor import DeviceMonitor
from .errors import ApiError, ErrorCode
from .scrcpy_manager import ScrcpyManager

PROBE_COMMAND = "input keyevent 0"  # KEYCODE_UNKNOWN，作为无副作用的注入探针
PROBE_TIMEOUT_SECONDS = 6.0
TELEMETRY_STALE_SECONDS = 8.0


@dataclass
class Check:
    id: str
    label: str
    status: str
    detail: str
    recommendation: str = ""

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "status": self.status,
            "detail": self.detail,
            "recommendation": self.recommendation,
        }


@dataclass
class DiagnoseReport:
    serial: str
    checks: list[Check] = field(default_factory=list)

    @property
    def summary(self) -> dict[str, int]:
        counts = {"ok": 0, "warn": 0, "error": 0}
        for check in self.checks:
            counts[check.status] = counts.get(check.status, 0) + 1
        return counts

    def to_api(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "generatedAt": int(time.time() * 1000),
            "summary": self.summary,
            "checks": [check.to_api() for check in self.checks],
            "recommendations": [c.recommendation for c in self.checks if c.recommendation],
        }


class Diagnoser:
    def __init__(
        self,
        settings: Settings,
        adb: AdbClient | Any,
        monitor: DeviceMonitor,
        scrcpy: ScrcpyManager,
    ) -> None:
        self.settings = settings
        self.adb = adb
        self.monitor = monitor
        self.scrcpy = scrcpy
        self._adb_version: str = ""

    async def adb_version(self) -> str:
        if self._adb_version:
            return self._adb_version
        try:
            self._adb_version = await self.adb.version()
        except (AdbError, OSError, ApiError):
            self._adb_version = ""
        return self._adb_version

    async def diagnose(self, serial: str, *, probe: bool = True) -> DiagnoseReport:
        device = self.monitor.require_device(serial)
        report = DiagnoseReport(serial=serial)

        version = await self.adb_version()
        report.checks.append(
            Check(
                "adb",
                "ADB 工具链",
                "ok" if version else "error",
                version or "未找到 adb 可执行文件",
                "" if version else "安装 Android Platform Tools，并把 adb 加入 PATH（或设置 UPHONE_ADB）",
            )
        )

        authorized = device.usb_state == "device"
        report.checks.append(
            Check(
                "authorization",
                "USB 调试授权",
                "ok" if authorized else "error",
                f"当前状态：{device.usb_state}",
                ""
                if authorized
                else "在手机「开发者选项」中开启 USB 调试，并在弹窗中允许本机调试密钥",
            )
        )

        if probe and authorized:
            report.checks.append(await self._probe_injection(serial))
        else:
            report.checks.append(
                Check("inject_permission", "模拟输入权限", "warn", "未执行注入探针（设备未授权或已关闭探针）", "")
            )

        server = self.settings.scrcpy_server_path
        server_ready = bool(server and server.is_file())
        report.checks.append(
            Check(
                "scrcpy_server",
                "scrcpy-server",
                "ok" if server_ready else "error",
                f"{server}（版本 {self.settings.scrcpy_version}）" if server_ready else "未找到 scrcpy-server 文件",
                ""
                if server_ready
                else "安装 scrcpy 并设置 UPHONE_SCRCPY_SERVER，或把 scrcpy-server 放到 backend/bin/",
            )
        )

        session = self.scrcpy.get_session(serial)
        mode = self.scrcpy.status(serial)["mode"]
        stream_detail = {
            "scrcpy": f"H.264 直推（{session.video_width}x{session.video_height}）" if session else "",
            "jpeg": "scrcpy 不可用，已降级为周期截图（JPEG）",
            "mock": "Mock 模式：模拟视频帧，不产生真实 scrcpy 编码流",
            "none": "尚未建立推流；打开前端预览即可自动启动",
        }.get(mode, f"未知推流模式（{mode}）")
        report.checks.append(
            Check(
                "stream",
                "视频流通道",
                "ok" if mode in {"scrcpy", "mock"} else "warn",
                stream_detail,
                "" if mode in {"scrcpy", "mock"} else "安装/更新 scrcpy-server 以获得 H.264 低延迟画面",
            )
        )

        if device.is_locked:
            screen_status, screen_detail = "warn", "设备处于锁屏状态（可调用解锁接口）"
        elif device.is_awake:
            screen_status, screen_detail = "ok", "屏幕亮起且已解锁"
        else:
            screen_status, screen_detail = "warn", "屏幕息屏（将自动唤醒后解锁）"
        if device.has_secure_flag:
            screen_detail += "；检测到 FLAG_SECURE（截图可能为黑屏）"
        report.checks.append(Check("screen", "屏幕状态", screen_status, screen_detail))

        has_resolution = device.width > 0 and device.height > 0
        report.checks.append(
            Check(
                "resolution",
                "屏幕分辨率",
                "ok" if has_resolution else "error",
                f"{device.width}x{device.height}" if has_resolution else "尚未取到分辨率",
                "" if has_resolution else "唤醒屏幕后重试，或确认设备未被「无线调试」代理",
            )
        )

        age = time.time() - device.last_telemetry if device.last_telemetry else None
        fresh = age is not None and age <= TELEMETRY_STALE_SECONDS
        report.checks.append(
            Check(
                "telemetry",
                "遥测新鲜度",
                "ok" if fresh else "warn",
                f"{age:.1f}s 前更新" if age is not None else "尚未采集到遥测",
                "" if fresh else "检查 adb 连接稳定性；遥测每 1~2 秒自动刷新",
            )
        )

        if device.telemetry_error:
            report.checks.append(Check("telemetry_error", "遥测错误", "warn", device.telemetry_error))
        return report

    async def _probe_injection(self, serial: str) -> Check:
        try:
            result = await self.adb.run(
                ["shell", PROBE_COMMAND], serial=serial, timeout=PROBE_TIMEOUT_SECONDS
            )
        except (AdbError, OSError) as exc:
            return Check("inject_permission", "模拟输入权限", "warn", f"探针执行失败：{exc}")
        denied = result.returncode != 0 or _is_inject_denied_command(result.text + result.err_text)
        if denied:
            return Check(
                "inject_permission",
                "模拟输入权限",
                "warn",
                "系统拒绝 INJECT_EVENTS（探针命中 SecurityException）",
                "开启「USB 调试（安全设置）」，或使用 UHID 虚拟键盘通道注入密码",
            )
        return Check("inject_permission", "模拟输入权限", "ok", "探针通过，可注入触摸/按键")


def _is_inject_denied_command(text: str) -> bool:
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