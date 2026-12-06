"""设备遥测采集与 ``dumpsys`` 文本解析。

为了把每台设备每轮遥测的 adb 往返压缩到 **一次**，这里用「标记 + 分段」
的方式在设备端 shell 中一次性取回 props / wm size / power / window / battery /
activity 的关键行，再在纯函数里解析。所有解析函数都可以脱离真机用固定文本
样本做单元测试。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: 设备端采集脚本：只读取状态，不修改任何设置。
TELEMETRY_SCRIPT = r"""
echo '@@PROPS@@'
getprop ro.product.model
getprop ro.product.brand
getprop ro.build.version.release
getprop ro.build.version.sdk
echo '@@WM@@'
wm size
echo '@@POWER@@'
dumpsys power | grep -E 'mWakefulness=|mIsPowered=|Display Power:'
echo '@@WINDOW@@'
dumpsys window | grep -E 'mCurrentFocus|mFocusedApp|isKeyguardShowing|mDreamingLockscreen|mShowingLockscreen|Window #|FLAG_SECURE' | head -80
echo '@@POLICY@@'
dumpsys window policy | grep -E 'showing=|occluded=|secure=|dreaming=|mKeyguardOccluded' | head -20
echo '@@BATTERY@@'
dumpsys battery | grep -E 'level:|scale:|status:|temperature:|AC powered:|USB powered:'
echo '@@ACTIVITY@@'
dumpsys activity activities | grep -E 'mResumedActivity|topResumedActivity|mFocusedApp' | head -6
"""

_SECTION_RE = re.compile(r"@@([A-Z]+)@@")
_COMPONENT = r"(?P<name>[A-Za-z][\w.]*/[\w.$]+)"
_FOCUS_RE = re.compile(r"mCurrentFocus=Window\{[^}]*?" + _COMPONENT + r"[^}]*\}")
_FOCUSED_APP_RE = re.compile(
    r"mFocusedApp=(?:ActivityRecord\{[^}]*?" + _COMPONENT + r"[^}]*\}|null)"
)
_ACTIVITY_RE = re.compile(
    r"(?:mResumedActivity|topResumedActivity)(?::|=)\s*ActivityRecord\{[^}]*?" + _COMPONENT
)


@dataclass(slots=True)
class TelemetrySnapshot:
    """单台设备一次遥测采样的结构化结果。"""

    model: str = ""
    brand: str = ""
    android_version: str = ""
    sdk: int = 0
    width: int = 0
    height: int = 0
    is_awake: bool | None = None
    is_locked: bool | None = None
    has_secure_flag: bool = False
    current_activity: str = ""
    battery_level: int | None = None
    battery_charging: bool = False
    battery_temp_c: float | None = None
    raw_sections: dict[str, str] = field(default_factory=dict)

    @property
    def resolution(self) -> dict[str, int]:
        return {"width": self.width, "height": self.height}


def split_sections(output: str) -> dict[str, str]:
    """把带 ``@@NAME@@`` 标记的采集输出拆成 ``{NAME: content}``。"""
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in output.splitlines():
        match = _SECTION_RE.fullmatch(line.strip())
        if match:
            if current is not None:
                sections[current] = "\n".join(buf).strip()
            current = match.group(1)
            buf = []
            continue
        if current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "\n".join(buf).strip()
    return sections


def parse_wm_size(output: str) -> tuple[int, int] | None:
    """解析 ``wm size`` 输出，优先返回 Override size，其次 Physical size。"""
    match = re.search(r"Override size:\s*(\d+)x(\d+)", output or "")
    if match:
        return int(match.group(1)), int(match.group(2))
    match = re.search(r"Physical size:\s*(\d+)x(\d+)", output or "")
    if match:
        return int(match.group(1)), int(match.group(2))
    return None


def parse_power(output: str) -> bool | None:
    """解析 ``dumpsys power`` 片段，判断屏幕是否亮起。"""
    text = output or ""
    wakefulness = re.search(r"mWakefulness=(\w+)", text)
    if wakefulness:
        return wakefulness.group(1).lower() in {"awake", "dreaming"}
    display = re.search(r"Display Power:\s*state=(\w+)", text)
    if display:
        return display.group(1).upper() == "ON"
    return None


def parse_window(output: str) -> dict[str, object]:
    """解析 ``dumpsys window`` 片段。

    返回 ``{"is_locked": bool|None, "hasSecureFlag": bool, "currentActivity": str}``。
    ``is_locked`` 同时参考 ``dumpsys window policy`` 中的 ``showing`` 标志，
    因此这里只做 window dump 内的初步判断，最终结果由 :func:`build_snapshot` 合并。
    """
    text = output or ""
    focus_match = _FOCUS_RE.search(text)
    focus = focus_match.group("name") if focus_match else ""
    if not focus:
        app_match = _FOCUSED_APP_RE.search(text)
        focus = app_match.group("name") if app_match and app_match.group("name") else ""

    locked: bool | None = None
    if (
        "isKeyguardShowing=true" in text
        or "mDreamingLockscreen=true" in text
        or "mShowingLockscreen=true" in text
    ):
        locked = True
    elif "Keyguard" in focus:
        locked = True
    elif "isKeyguardShowing=false" in text or "mShowingLockscreen=false" in text:
        locked = False

    return {
        "is_locked": locked,
        "hasSecureFlag": "FLAG_SECURE" in text,
        "currentActivity": focus,
    }


def parse_window_policy(output: str) -> dict[str, bool]:
    """解析 ``dumpsys window policy`` 的键盘锁/安全标志。"""
    result: dict[str, bool] = {}
    for key in ("showing", "occluded", "secure", "dreaming"):
        match = re.search(rf"(?<![\w.]){key}=(true|false)", output or "")
        if match:
            result[key] = match.group(1) == "true"
    return result


def parse_battery(output: str) -> dict[str, object]:
    """解析 ``dumpsys battery`` 关键字段。"""
    text = output or ""
    level = re.search(r"\blevel:\s*(\d+)", text)
    temperature = re.search(r"\btemperature:\s*(-?\d+)", text)
    status = re.search(r"\bstatus:\s*(\d+)", text)
    charging = False
    if status:
        charging = int(status.group(1)) in {2, 5}  # 2=charging, 5=full
    if "AC powered: true" in text or "USB powered: true" in text:
        charging = True
    return {
        "level": int(level.group(1)) if level else None,
        "charging": charging,
        "tempC": round(int(temperature.group(1)) / 10.0, 1) if temperature else None,
    }


def parse_activity(output: str) -> str:
    """从 ``dumpsys activity activities`` 片段中取前台 Activity。"""
    match = _ACTIVITY_RE.search(output or "")
    return match.group("name") if match else ""


def parse_props(output: str) -> dict[str, str]:
    """解析 ``[key]: [value]`` 形式的 getprop 输出。"""
    props: dict[str, str] = {}
    for line in (output or "").splitlines():
        match = re.match(r"\[(?P<key>[^\]]+)\]:\s*\[(?P<value>.*)\]", line.strip())
        if match:
            props[match.group("key")] = match.group("value")
    return props


def build_snapshot(output: str) -> TelemetrySnapshot:
    """把一次标记分段采集的原始输出组装成 :class:`TelemetrySnapshot`。"""
    sections = split_sections(output)
    snapshot = TelemetrySnapshot(raw_sections=sections)

    props_lines = [line.strip() for line in sections.get("PROPS", "").splitlines() if line.strip()]
    if props_lines:
        snapshot.model = props_lines[0]
    if len(props_lines) > 1:
        snapshot.brand = props_lines[1]
    if len(props_lines) > 2:
        snapshot.android_version = props_lines[2]
    if len(props_lines) > 3:
        try:
            snapshot.sdk = int(props_lines[3])
        except ValueError:
            snapshot.sdk = 0

    size = parse_wm_size(sections.get("WM", ""))
    if size:
        snapshot.width, snapshot.height = size

    snapshot.is_awake = parse_power(sections.get("POWER", ""))

    window = parse_window(sections.get("WINDOW", ""))
    policy = parse_window_policy(sections.get("POLICY", ""))
    activity = parse_activity(sections.get("ACTIVITY", ""))

    locked = window.get("is_locked")
    if policy.get("showing") is True:
        locked = True
    elif policy.get("showing") is False and (policy.get("occluded") is True or locked is not True):
        locked = False
    snapshot.is_locked = locked if isinstance(locked, bool) else None
    snapshot.has_secure_flag = bool(window.get("hasSecureFlag"))
    snapshot.current_activity = activity or str(window.get("currentActivity") or "")

    battery = parse_battery(sections.get("BATTERY", ""))
    snapshot.battery_level = battery["level"]  # type: ignore[assignment]
    snapshot.battery_charging = bool(battery["charging"])
    snapshot.battery_temp_c = battery["tempC"]  # type: ignore[assignment]
    return snapshot
