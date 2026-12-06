"""USB 监控与手机控制项目环境自检脚本。

用于只读检测本机 adb、scrcpy-server、Python/Node 版本及当前已连接 Android 设备的
USB 调试授权状态、亮屏/锁屏状态与潜在的安全拦截标志，不修改手机任何配置。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cmd(cmd: list[str], timeout: int = 8) -> tuple[int, str, str]:
    """执行只读命令并返回 (returncode, stdout, stderr)。"""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"未找到可执行文件: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"命令执行超时: {' '.join(cmd)}"


def find_adb() -> str | None:
    """查找本机 adb 可执行文件路径。"""
    in_path = shutil.which("adb")
    if in_path:
        return in_path

    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe",
        Path(os.environ.get("ANDROID_HOME", "")) / "platform-tools/adb.exe",
        Path("C:/scrcpy/adb.exe"),
    ]
    for drive in ("D:/", "C:/", "E:/"):
        root = Path(drive)
        if root.exists():
            candidates.extend(sorted(root.glob("scrcpy*/adb.exe"), reverse=True))
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def find_scrcpy_server() -> str | None:
    """查找本机 scrcpy-server 文件路径。"""
    project_bin = Path(__file__).resolve().parent.parent / "backend" / "bin" / "scrcpy-server"
    if project_bin.is_file():
        return str(project_bin)

    scrcpy_bin = shutil.which("scrcpy")
    if scrcpy_bin:
        sibling = Path(scrcpy_bin).resolve().parent / "scrcpy-server"
        if sibling.is_file():
            return str(sibling)

    for drive in ("D:/", "C:/", "E:/"):
        root = Path(drive)
        if root.exists():
            for match in sorted(root.glob("scrcpy*/scrcpy-server*"), reverse=True):
                if match.is_file():
                    return str(match)

    return None


def parse_devices(raw_output: str) -> list[dict[str, str]]:
    """解析 `adb devices -l` 输出。"""
    devices: list[dict[str, str]] = []
    for line in raw_output.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        model = ""
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1]
                break
        devices.append({"serial": serial, "usbState": state, "model": model})
    return devices


def inspect_device(adb_path: str, serial: str) -> dict[str, Any]:
    """采集单台在线设备的屏幕、锁屏与安全窗口特征（只读）。"""
    _, prop_brand, _ = run_cmd([adb_path, "-s", serial, "shell", "getprop", "ro.product.brand"])
    _, prop_ver, _ = run_cmd([adb_path, "-s", serial, "shell", "getprop", "ro.build.version.release"])
    _, wm_size, _ = run_cmd([adb_path, "-s", serial, "shell", "wm", "size"])
    _, dumpsys_power, _ = run_cmd([adb_path, "-s", serial, "shell", "dumpsys", "power"])
    _, dumpsys_window, _ = run_cmd([adb_path, "-s", serial, "shell", "dumpsys", "window"])

    is_awake = "mWakefulness=Awake" in dumpsys_power or "Display Power: state=ON" in dumpsys_power
    is_locked = (
        "isKeyguardShowing=true" in dumpsys_window
        or "mDreamingLockscreen=true" in dumpsys_window
        or "Keyguard" in dumpsys_window
    )
    has_secure_flag = "FLAG_SECURE" in dumpsys_window

    focus_match = re.search(r"mCurrentFocus=Window\{[^\}]+\s+([^\s\}]+)\}", dumpsys_window)
    current_focus = focus_match.group(1) if focus_match else ""

    return {
        "brand": prop_brand,
        "androidVersion": prop_ver,
        "wmSize": wm_size,
        "isAwake": is_awake,
        "isLocked": is_locked,
        "hasSecureFlagInWindowDump": has_secure_flag,
        "currentFocus": current_focus,
    }


def main() -> int:
    """运行环境检查并输出结构化 JSON 诊断报告。"""
    adb_path = find_adb()
    scrcpy_server = find_scrcpy_server()
    adb_version = ""
    devices: list[dict[str, Any]] = []

    if adb_path:
        _, ver_out, _ = run_cmd([adb_path, "version"])
        adb_version = ver_out.splitlines()[0] if ver_out else ""
        code, dev_out, err_out = run_cmd([adb_path, "devices", "-l"])
        if code == 0:
            for item in parse_devices(dev_out):
                if item["usbState"] == "device":
                    item["details"] = inspect_device(adb_path, item["serial"])
                devices.append(item)
        else:
            devices.append({"error": err_out})

    report = {
        "pythonVersion": sys.version.split()[0],
        "adbPath": adb_path,
        "adbVersion": adb_version,
        "scrcpyServerPath": scrcpy_server,
        "nodePath": shutil.which("node"),
        "npmPath": shutil.which("npm"),
        "devices": devices,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
