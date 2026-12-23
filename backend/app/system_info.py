"""宿主机轻量系统遥测（CPU / 内存，零第三方依赖）与 GitHub Release 更新检查。"""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

GITHUB_REPO = "xiaobai299/usb-phone-monitor"
GITHUB_LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
ALLOWED_RELEASE_URL_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/"
UPDATE_CACHE_TTL_SEC = 6 * 3600.0

_STRICT_SEMVER_RE = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


def parse_semver_strict(raw: str | None) -> tuple[int, int, int, tuple[str, ...] | None] | None:
    """按 SemVer 2.0 严格解析版本号（如 ``v1.5.2``、``1.6.0-beta.1+build.2``）；非法格式返回 ``None``。"""
    if not raw:
        return None
    match = _STRICT_SEMVER_RE.fullmatch(str(raw).strip())
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    pre_raw = match.group(4)
    prerelease = tuple(pre_raw.split(".")) if pre_raw else None
    return (major, minor, patch, prerelease)


def parse_semver(raw: str | None) -> tuple[int, int, int]:
    """返回 ``(major, minor, patch)`` 数值三元组，非法格式返回 ``(0, 0, 0)``。"""
    parsed = parse_semver_strict(raw)
    if parsed is None:
        return (0, 0, 0)
    return (parsed[0], parsed[1], parsed[2])


def _compare_prerelease(left: tuple[str, ...] | None, right: tuple[str, ...] | None) -> int:
    if left is None and right is None:
        return 0
    if left is None:
        return 1  # 正式版优先级高于预发布版
    if right is None:
        return -1
    for a, b in zip(left, right):
        if a == b:
            continue
        a_num, b_num = a.isdigit(), b.isdigit()
        if a_num and b_num:
            return 1 if int(a) > int(b) else -1
        if a_num != b_num:
            return -1 if a_num else 1  # SemVer 2.0: 纯数字标识符优先级低于字母数字
        return 1 if a > b else -1
    if len(left) == len(right):
        return 0
    return 1 if len(left) > len(right) else -1


def is_newer_version(latest: str | None, current: str | None) -> bool:
    """按 SemVer 2.0 规则判断 ``latest`` 是否严格高于 ``current``；任一非法标签返回 ``False``。"""
    l_parsed = parse_semver_strict(latest)
    c_parsed = parse_semver_strict(current)
    if l_parsed is None or c_parsed is None:
        return False
    l_core, c_core = l_parsed[:3], c_parsed[:3]
    if l_core != c_core:
        return l_core > c_core
    return _compare_prerelease(l_parsed[3], c_parsed[3]) > 0


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _filetime_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


class HostTelemetrySampler:
    """基于 Win32 原生 API 的轻量 CPU / 内存采样器（零第三方依赖）。"""

    def __init__(self) -> None:
        self._last_idle: int | None = None
        self._last_total: int | None = None
        self._last_cpu_percent: float | None = None

    def _sample_cpu_win32(self) -> float | None:
        if sys.platform != "win32":
            return None
        try:
            idle_ft = _FILETIME()
            kernel_ft = _FILETIME()
            user_ft = _FILETIME()
            ok = ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle_ft),
                ctypes.byref(kernel_ft),
                ctypes.byref(user_ft),
            )
            if not ok:
                return self._last_cpu_percent
            idle = _filetime_to_int(idle_ft)
            total = _filetime_to_int(kernel_ft) + _filetime_to_int(user_ft)
            if self._last_idle is None or self._last_total is None:
                self._last_idle = idle
                self._last_total = total
                return self._last_cpu_percent
            delta_idle = idle - self._last_idle
            delta_total = total - self._last_total
            self._last_idle = idle
            self._last_total = total
            if delta_total <= 0:
                return self._last_cpu_percent
            busy = max(0.0, min(100.0, (1.0 - (delta_idle / delta_total)) * 100.0))
            self._last_cpu_percent = round(busy, 1)
            return self._last_cpu_percent
        except Exception:
            return self._last_cpu_percent

    @staticmethod
    def _sample_memory_win32() -> tuple[float | None, float | None, float | None]:
        if sys.platform != "win32":
            return None, None, None
        try:
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return None, None, None
            total_gb = round(stat.ullTotalPhys / (1024**3), 1)
            used_gb = round((stat.ullTotalPhys - stat.ullAvailPhys) / (1024**3), 1)
            percent = float(stat.dwMemoryLoad)
            return percent, used_gb, total_gb
        except Exception:
            return None, None, None

    def sample(self) -> dict[str, Any]:
        cpu = self._sample_cpu_win32()
        mem_pct, mem_used, mem_total = self._sample_memory_win32()
        return {
            "cpuPercent": cpu,
            "memPercent": mem_pct,
            "memUsedGb": mem_used,
            "memTotalGb": mem_total,
        }


_update_cache_at: float = 0.0
_update_cache_value: dict[str, Any] | None = None


def clear_update_cache() -> None:
    global _update_cache_at, _update_cache_value
    _update_cache_at = 0.0
    _update_cache_value = None


def _fetch_latest_release_sync(current_version: str, *, timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(
        GITHUB_LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"usb-phone-monitor/{current_version}",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
    data = json.loads(raw)
    tag_name = str(data.get("tag_name") or "").strip()
    html_url = str(data.get("html_url") or "").strip()
    if html_url and not html_url.startswith(ALLOWED_RELEASE_URL_PREFIX):
        html_url = f"{ALLOWED_RELEASE_URL_PREFIX}latest"
    if not html_url:
        html_url = f"{ALLOWED_RELEASE_URL_PREFIX}latest"
    latest_clean = tag_name.lstrip("vV") if tag_name else ""
    valid_tag = parse_semver_strict(tag_name) is not None
    return {
        "currentVersion": current_version,
        "latestVersion": latest_clean if valid_tag else current_version,
        "tagName": tag_name if valid_tag else f"v{current_version}",
        "hasUpdate": is_newer_version(tag_name, current_version) if valid_tag else False,
        "releaseUrl": html_url,
        "releaseName": str(data.get("name") or tag_name or ""),
        "publishedAt": str(data.get("published_at") or ""),
        "checkedAt": int(time.time() * 1000),
        "error": "" if valid_tag else "远端发布版本号格式异常，已忽略更新提示",
    }


async def check_github_release_update(
    current_version: str,
    *,
    force: bool = False,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """检查 GitHub Releases 最新版本，带 6 小时内存缓存与离线静默降级。"""
    global _update_cache_at, _update_cache_value
    now = time.monotonic()
    if (
        not force
        and _update_cache_value is not None
        and (now - _update_cache_at) < UPDATE_CACHE_TTL_SEC
        and _update_cache_value.get("currentVersion") == current_version
    ):
        return dict(_update_cache_value)

    try:
        result = await asyncio.to_thread(_fetch_latest_release_sync, current_version, timeout=timeout)
        _update_cache_at = now
        _update_cache_value = dict(result)
        return result
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        logger.debug("检查 GitHub 更新失败（静默降级）：%s", exc)
        return {
            "currentVersion": current_version,
            "latestVersion": current_version,
            "tagName": f"v{current_version}",
            "hasUpdate": False,
            "releaseUrl": f"{ALLOWED_RELEASE_URL_PREFIX}latest",
            "releaseName": "",
            "publishedAt": "",
            "checkedAt": int(time.time() * 1000),
            "error": "暂时无法连接 GitHub 检查更新，请稍后重试",
        }
