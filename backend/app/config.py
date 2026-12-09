"""运行期配置与本地可执行文件探测。

所有配置均可通过环境变量覆盖，便于联调与无真机环境下的 Mock 演示：

======================  =========================================  ==============
环境变量                含义                                        默认值
======================  =========================================  ==============
``UPHONE_HOST``         监听地址                                      ``127.0.0.1``
``UPHONE_PORT``         监听端口                                      ``8765``
``UPHONE_ADB``          adb 可执行文件路径                           自动探测
``UPHONE_SCRCPY_SERVER`` scrcpy-server 文件路径                        自动探测
``UPHONE_SCRCPY_VERSION`` scrcpy-server 版本号（用于启动参数）           自动解析
``UPHONE_MOCK``         置 1 启用无设备 Mock 模式                      ``0``
``UPHONE_TELEMETRY_INTERVAL`` 遥测采集周期（秒）                        ``1.5``
``UPHONE_MAX_FPS``      推流最大帧率                                  ``60``
``UPHONE_MAX_SIZE``     推流最大边长（像素）                            ``1080``
``UPHONE_BIT_RATE``     推流码率（bit/s）                             ``4000000``
``UPHONE_JPEG_FALLBACK`` 无 scrcpy 时是否用 JPEG 帧兜底                 ``1``
``UPHONE_JPEG_FPS``     JPEG 兜底帧率                                 ``2``
``UPHONE_CORS_ORIGINS`` CORS 白名单（逗号分隔）                        本地 Vite 两个源
``UPHONE_LOG_LEVEL``    日志级别                                      ``INFO``
======================  =========================================  ==============
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .security import validate_cors_origins

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _bundle_dirs() -> list[Path]:
    """返回运行期资源根目录候选列表（兼容 PyInstaller 打包与源码运行）。"""
    roots: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        roots.extend([exe_dir, exe_dir.parent])
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
    roots.extend([BACKEND_DIR, BACKEND_DIR.parent])
    unique: list[Path] = []
    for item in roots:
        if item not in unique:
            unique.append(item)
    return unique

DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def find_adb() -> str | None:
    """按 环境变量 → 内置工具目录 → PATH → 常见 Android SDK 安装目录 的顺序查找 adb。"""
    explicit = os.environ.get("UPHONE_ADB", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit

    candidates: list[Path] = []
    for root in _bundle_dirs():
        candidates.extend(
            [
                root / "tools" / "adb.exe",
                root / "tools" / "adb",
                root / "bin" / "adb.exe",
                root / "bin" / "adb",
            ]
        )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    in_path = shutil.which("adb")
    if in_path:
        return in_path

    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe",
        Path(os.environ.get("ANDROID_HOME", "")) / "platform-tools/adb.exe",
        Path(os.environ.get("ANDROID_SDK_ROOT", "")) / "platform-tools/adb.exe",
        Path("C:/platform-tools/adb.exe"),
        Path("C:/scrcpy/adb.exe"),
        Path("C:/adb/adb.exe"),
    ]
    for drive in ("D:/", "C:/", "E:/"):
        root = Path(drive)
        if root.exists():
            candidates.extend(sorted(root.glob("scrcpy*/adb.exe"), reverse=True))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def find_scrcpy_server() -> Path | None:
    """查找 scrcpy-server 文件（环境变量 → 内置工具目录 → 系统 scrcpy 安装目录）。"""
    explicit = os.environ.get("UPHONE_SCRCPY_SERVER", "").strip()
    if explicit and Path(explicit).is_file():
        return Path(explicit)

    candidates: list[Path] = []
    for root in _bundle_dirs():
        candidates.extend(
            [
                root / "tools" / "scrcpy-server",
                root / "tools" / "scrcpy-server.jar",
                root / "bin" / "scrcpy-server",
                root / "bin" / "scrcpy-server.jar",
            ]
        )
    scrcpy_bin = shutil.which("scrcpy")
    if scrcpy_bin:
        sibling = Path(scrcpy_bin).resolve().parent / "scrcpy-server"
        candidates.append(sibling)
    candidates += [
        Path("C:/scrcpy/scrcpy-server"),
        Path("C:/scrcpy/scrcpy-server.jar"),
    ]
    for drive in ("D:/", "C:/", "E:/"):
        root = Path(drive)
        if root.exists():
            candidates.extend(sorted(root.glob("scrcpy*/scrcpy-server"), reverse=True))
            candidates.extend(sorted(root.glob("scrcpy*/scrcpy-server.jar"), reverse=True))
    for candidate in candidates:
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def find_static_dir() -> Path | None:
    """查找桌面模式需要托管的前端构建目录（需包含 ``index.html``）。"""
    explicit = os.environ.get("UPHONE_STATIC_DIR", "").strip()
    if explicit:
        path = Path(explicit)
        if (path / "index.html").is_file():
            return path
    if getattr(sys, "frozen", False):
        for root in _bundle_dirs():
            candidate = root / "static"
            if (candidate / "index.html").is_file():
                return candidate
    return None


_VERSION_RE = re.compile(r"\b(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)\b")


def detect_scrcpy_version(server_path: Path | None) -> str:
    """从 scrcpy-server jar 中解析版本号。

    scrcpy-server 的 ``AndroidManifest.xml`` 是二进制 XML，其中的
    ``android:versionName="2.7"`` 以 UTF-16LE 字符串存放；这里用宽松的
    UTF-16 解码 + 正则提取，失败则回退到环境变量或默认值。
    """
    override = os.environ.get("UPHONE_SCRCPY_VERSION", "").strip()
    if override:
        return override

    if server_path is not None:
        try:
            with zipfile.ZipFile(server_path) as archive:
                manifest = archive.read("AndroidManifest.xml")
            text = manifest.decode("utf-16-le", errors="ignore")
            versions = [m.group(1) for m in _VERSION_RE.finditer(text)]
            plausible = [v for v in versions if not v.startswith("1.0.") and v != "1.0"]
            if plausible:
                return plausible[0]
        except (OSError, KeyError, zipfile.BadZipFile):
            pass

        # 退化路径：直接在二进制中搜索 "x.y" 的 UTF-16 序列。
        try:
            raw = server_path.read_bytes()
            text = raw.decode("utf-16-le", errors="ignore")
            match = _VERSION_RE.search(text)
            if match:
                return match.group(1)
        except OSError:
            pass

    return "2.7"


@dataclass(slots=True)
class Settings:
    """后端运行期设置（通过 :func:`Settings.from_env` 构造）。"""

    host: str = "127.0.0.1"
    port: int = 8765
    adb_path: str | None = None
    scrcpy_server_path: Path | None = None
    scrcpy_version: str = "2.7"
    mock: bool = False
    telemetry_interval: float = 1.5
    max_fps: int = 60
    max_size: int = 1600
    bit_rate: int = 8_000_000
    jpeg_fallback: bool = True
    jpeg_fps: float = 2.0
    cors_origins: tuple[str, ...] = field(default_factory=lambda: DEFAULT_CORS_ORIGINS)
    log_level: str = "INFO"
    static_dir: Path | None = None
    shutdown_token: str = ""
    api_token: str = ""
    app_version: str = "1.5.1"

    def __post_init__(self) -> None:
        self.cors_origins = validate_cors_origins(self.cors_origins)

    @property
    def scrcpy_ready(self) -> bool:
        return self.scrcpy_server_path is not None and self.scrcpy_server_path.is_file()

    @classmethod
    def from_env(cls) -> "Settings":
        origins_raw = os.environ.get("UPHONE_CORS_ORIGINS", "").strip()
        origins = (
            tuple(part.strip() for part in origins_raw.split(",") if part.strip())
            if origins_raw
            else DEFAULT_CORS_ORIGINS
        )
        server = find_scrcpy_server()
        return cls(
            host=os.environ.get("UPHONE_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int("UPHONE_PORT", 8765),
            adb_path=find_adb(),
            scrcpy_server_path=server,
            scrcpy_version=detect_scrcpy_version(server),
            mock=_env_bool("UPHONE_MOCK", False),
            telemetry_interval=max(0.5, _env_float("UPHONE_TELEMETRY_INTERVAL", 1.5)),
            max_fps=max(1, _env_int("UPHONE_MAX_FPS", 60)),
            max_size=max(0, _env_int("UPHONE_MAX_SIZE", 1600)),
            bit_rate=max(100_000, _env_int("UPHONE_BIT_RATE", 8_000_000)),
            jpeg_fallback=_env_bool("UPHONE_JPEG_FALLBACK", True),
            jpeg_fps=max(0.2, _env_float("UPHONE_JPEG_FPS", 2.0)),
            cors_origins=origins,
            log_level=os.environ.get("UPHONE_LOG_LEVEL", "INFO").upper(),
            static_dir=find_static_dir(),
            shutdown_token=os.environ.get("UPHONE_SHUTDOWN_TOKEN", "").strip(),
            api_token=os.environ.get("UPHONE_API_TOKEN", "").strip(),
        )