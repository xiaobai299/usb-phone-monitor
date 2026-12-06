"""收集并构建 Electron 桌面打包所需的前端静态资源、后端可执行文件与 ADB/scrcpy 工具。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = DESKTOP_DIR.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
BACKEND_DIR = ROOT_DIR / "backend"
STAGED_DIR = DESKTOP_DIR / "resources-staged"

TOOL_FILES = (
    "adb.exe",
    "AdbWinApi.dll",
    "AdbWinUsbApi.dll",
    "scrcpy-server",
    "scrcpy-server.jar",
    "uphone-display-client.apk",
)


def run(cmd: list[str], cwd: Path) -> None:
    print(f"[stage] ({cwd}) > {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def find_tool_source_dirs() -> list[Path]:
    dirs: list[Path] = []
    explicit_adb = os.environ.get("UPHONE_ADB", "").strip()
    if explicit_adb and Path(explicit_adb).is_file():
        dirs.append(Path(explicit_adb).resolve().parent)
    explicit_srv = os.environ.get("UPHONE_SCRCPY_SERVER", "").strip()
    if explicit_srv and Path(explicit_srv).is_file():
        dirs.append(Path(explicit_srv).resolve().parent)
    dirs.append(BACKEND_DIR / "bin")
    for drive in ("D:/", "C:/", "E:/"):
        root = Path(drive)
        if root.exists():
            dirs.extend(sorted(root.glob("scrcpy*"), reverse=True))
    adb_in_path = shutil.which("adb")
    if adb_in_path:
        dirs.append(Path(adb_in_path).resolve().parent)
    return dirs


def build_frontend() -> None:
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    run([npm_cmd, "run", "build"], cwd=FRONTEND_DIR)
    dist_dir = FRONTEND_DIR / "dist"
    if not (dist_dir / "index.html").is_file():
        raise FileNotFoundError(f"前端构建产物不存在: {dist_dir}")
    target = STAGED_DIR / "static"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(dist_dir, target)
    print(f"[stage] 前端静态页已就绪 -> {target}")


def build_backend() -> None:
    pyinstaller_work = STAGED_DIR / ".pyinstaller-work"
    pyinstaller_dist = STAGED_DIR / ".pyinstaller-dist"
    pyinstaller_spec = STAGED_DIR / ".pyinstaller-spec"
    for p in (pyinstaller_work, pyinstaller_dist, pyinstaller_spec):
        if p.exists():
            shutil.rmtree(p)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console" if os.environ.get("UPHONE_BACKEND_CONSOLE") == "1" else "--noconsole",
        "--name",
        "uphone-backend",
        "--distpath",
        str(pyinstaller_dist),
        "--workpath",
        str(pyinstaller_work),
        "--specpath",
        str(pyinstaller_spec),
        "--collect-submodules",
        "uvicorn",
        "--collect-submodules",
        "websockets",
        "--hidden-import",
        "multipart",
        "--hidden-import",
        "PIL",
        "--hidden-import",
        "app.display_monitors",
        "--hidden-import",
        "app.display_input",
        "--hidden-import",
        "app.display_capture",
        "--hidden-import",
        "app.display_manager",
        "--hidden-import",
        "app.display_routes",
        str(BACKEND_DIR / "run_backend.py"),
    ]
    run(cmd, cwd=BACKEND_DIR)

    built_dir = pyinstaller_dist / "uphone-backend"
    if not (built_dir / "uphone-backend.exe").is_file():
        raise FileNotFoundError(f"未找到 PyInstaller 生成文件: {built_dir / 'uphone-backend.exe'}")

    target = STAGED_DIR / "backend"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(built_dir, target)
    print(f"[stage] 独立后端引擎已就绪 -> {target}")


def stage_tools() -> None:
    target = STAGED_DIR / "tools"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    copied: set[str] = set()
    for src_dir in find_tool_source_dirs():
        if not src_dir.is_dir():
            continue
        for filename in TOOL_FILES:
            if filename in copied:
                continue
            candidate = src_dir / filename
            if candidate.is_file():
                shutil.copy2(candidate, target / filename)
                copied.add(filename)
        lic = src_dir / "LICENSE.txt"
        if lic.is_file() and "LICENSE.txt" not in copied:
            shutil.copy2(lic, target / "scrcpy-LICENSE.txt")
            copied.add("LICENSE.txt")

    if "adb.exe" not in copied or ("scrcpy-server" not in copied and "scrcpy-server.jar" not in copied):
        raise RuntimeError(f"缺少打包所需的 adb.exe 或 scrcpy-server，已找到: {sorted(copied)}")
    print(f"[stage] ADB/scrcpy 工具已打包 ({sorted(copied)}) -> {target}")


def main() -> int:
    STAGED_DIR.mkdir(parents=True, exist_ok=True)
    build_frontend()
    build_backend()
    stage_tools()
    print("[stage] 全部桌面打包资源准备完毕")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
