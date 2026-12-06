"""零 Gradle 极简构建脚本：使用官方 Android Command-Line Tools (aapt2 + d8 + zipalign + apksigner)
直接把 android-client 编译并签名为 ~40KB 纯原生系统级沉浸全屏 APK。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ANDROID_CLIENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = ANDROID_CLIENT_DIR.parent
OUTPUT_APK = ROOT_DIR / "backend" / "bin" / "uphone-display-client.apk"
SDK_DIR = Path(os.environ.get("UPHONE_ANDROID_SDK", "")) if os.environ.get("UPHONE_ANDROID_SDK") else (
    Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "uphone-android-sdk"
)
WORK_DIR = ANDROID_CLIENT_DIR / ".build"
CMDLINE_URL = "https://dl.google.com/android/repository/commandlinetools-win_latest.zip"
COMPILE_SDK = "35"
BUILD_TOOLS_VER = "35.0.0"


def run(cmd: list[str], *, input_text: str | None = None, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    print(f"[apk] > {' '.join(cmd)}", flush=True)
    subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        input=input_text,
        text=True if input_text is not None else False,
        check=True,
    )


def _jdk_major_version(path: Path) -> int:
    javac = path / "bin" / ("javac.exe" if os.name == "nt" else "javac")
    if not javac.is_file():
        return -1
    proc = subprocess.run([str(javac), "-version"], capture_output=True, text=True, errors="replace")
    text = (proc.stdout + " " + proc.stderr).strip()
    import re

    m = re.search(r"(\d+)(?:\.(\d+))?", text)
    if not m:
        return 0
    major = int(m.group(1))
    if major == 1 and m.group(2):
        return int(m.group(2))
    return major


def find_java_home() -> str | None:
    candidates: list[Path] = []
    if os.environ.get("JAVA_HOME"):
        candidates.append(Path(os.environ["JAVA_HOME"]))
    for base in (Path("C:/Program Files/Java"), Path("C:/Program Files/Eclipse Adoptium"), Path("C:/Program Files/Microsoft")):
        if base.is_dir():
            candidates.extend(base.glob("jdk*"))
    javac = shutil.which("javac")
    if javac:
        resolved = Path(javac).resolve()
        candidates.append(resolved.parent.parent)
    scored = sorted(
        ((_jdk_major_version(cand), cand) for cand in candidates),
        key=lambda item: item[0],
        reverse=True,
    )
    for ver, cand in scored:
        if ver >= 11:
            return str(cand)
    return None


def ensure_sdk(env: dict[str, str]) -> tuple[Path, Path]:
    latest_dir = SDK_DIR / "cmdline-tools" / "latest"
    sdkmanager = latest_dir / "bin" / ("sdkmanager.bat" if os.name == "nt" else "sdkmanager")

    if not sdkmanager.is_file():
        SDK_DIR.mkdir(parents=True, exist_ok=True)
        zip_path = SDK_DIR / "commandlinetools.zip"
        if not zip_path.is_file():
            print(f"[apk] 正在下载官方 Android Command-Line Tools: {CMDLINE_URL}", flush=True)
            urllib.request.urlretrieve(CMDLINE_URL, zip_path)
        tmp_extract = SDK_DIR / "_extract_cmdline"
        if tmp_extract.exists():
            shutil.rmtree(tmp_extract)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmp_extract)
        extracted_inner = tmp_extract / "cmdline-tools"
        if latest_dir.exists():
            shutil.rmtree(latest_dir)
        latest_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(extracted_inner), str(latest_dir))
        shutil.rmtree(tmp_extract, ignore_errors=True)
        zip_path.unlink(missing_ok=True)

    android_jar = SDK_DIR / "platforms" / f"android-{COMPILE_SDK}" / "android.jar"
    build_tools = SDK_DIR / "build-tools" / BUILD_TOOLS_VER
    if not android_jar.is_file() or not (build_tools / "aapt2.exe").is_file():
        print("[apk] 正在安装 android-35 平台与 build-tools 35.0.0 ...", flush=True)
        if os.name == "nt":
            # Windows .bat 经 cmd.exe 解析时会把分号当作分隔符，必须显式加引号
            cmd_line = (
                f'"{sdkmanager}" "--sdk_root={SDK_DIR}" '
                f'"platforms;android-{COMPILE_SDK}" "build-tools;{BUILD_TOOLS_VER}"'
            )
            print(f"[apk] > {cmd_line}", flush=True)
            subprocess.run(
                cmd_line,
                shell=True,
                env=env,
                input="y\n" * 20,
                text=True,
                check=True,
            )
        else:
            run(
                [
                    str(sdkmanager),
                    f"--sdk_root={SDK_DIR}",
                    f"platforms;android-{COMPILE_SDK}",
                    f"build-tools;{BUILD_TOOLS_VER}",
                ],
                input_text="y\n" * 20,
                env=env,
            )

    if not android_jar.is_file():
        raise FileNotFoundError(f"缺少 {android_jar}")
    return android_jar, build_tools


def ensure_launcher_icon() -> None:
    icon_out = ANDROID_CLIENT_DIR / "res" / "mipmap-xxhdpi" / "ic_launcher.png"
    icon_out.parent.mkdir(parents=True, exist_ok=True)
    desktop_icon = ROOT_DIR / "desktop" / "assets" / "icon.png"
    if desktop_icon.is_file():
        from PIL import Image

        with Image.open(desktop_icon) as img:
            img.convert("RGBA").resize((192, 192), Image.Resampling.LANCZOS).save(icon_out, format="PNG")
            return
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (192, 192), (11, 20, 33, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([18, 36, 174, 156], radius=24, outline=(56, 189, 248, 255), width=10)
    draw.rectangle([58, 166, 134, 176], fill=(56, 189, 248, 255))
    img.save(icon_out, format="PNG")


def ensure_keystore(java_home: str, env: dict[str, str]) -> Path:
    keystore = SDK_DIR / "uphone-debug.keystore"
    if keystore.is_file():
        return keystore
    keytool = Path(java_home) / "bin" / ("keytool.exe" if os.name == "nt" else "keytool")
    run(
        [
            str(keytool),
            "-genkeypair",
            "-v",
            "-keystore",
            str(keystore),
            "-storepass",
            "uphone1234",
            "-alias",
            "uphone",
            "-keypass",
            "uphone1234",
            "-keyalg",
            "RSA",
            "-keysize",
            "2048",
            "-validity",
            "10000",
            "-dname",
            "CN=USB Display Client, OU=Local, O=USBPhoneMonitor, L=Local, S=Local, C=CN",
        ],
        env=env,
    )
    return keystore


def build_apk() -> Path:
    java_home = find_java_home()
    if not java_home:
        raise RuntimeError("未检测到 JDK (JAVA_HOME / javac)")
    env = os.environ.copy()
    env["JAVA_HOME"] = java_home
    env["PATH"] = str(Path(java_home) / "bin") + os.pathsep + env.get("PATH", "")
    env["ANDROID_HOME"] = str(SDK_DIR)
    env["ANDROID_SDK_ROOT"] = str(SDK_DIR)

    android_jar, build_tools = ensure_sdk(env)
    ensure_launcher_icon()

    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    aapt2 = build_tools / "aapt2.exe"
    d8 = build_tools / "d8.bat"
    zipalign = build_tools / "zipalign.exe"
    apksigner = build_tools / "apksigner.bat"
    javac = Path(java_home) / "bin" / "javac.exe"

    res_zip = WORK_DIR / "res.zip"
    gen_java = WORK_DIR / "gen"
    classes_dir = WORK_DIR / "classes"
    dex_dir = WORK_DIR / "dex"
    gen_java.mkdir(parents=True)
    classes_dir.mkdir(parents=True)
    dex_dir.mkdir(parents=True)

    # 1. 编译资源
    run([str(aapt2), "compile", "--dir", str(ANDROID_CLIENT_DIR / "res"), "-o", str(res_zip)], env=env)

    # 2. 链接资源与 Manifest 生成基础 APK 与 R.java
    base_apk = WORK_DIR / "base.apk"
    run(
        [
            str(aapt2),
            "link",
            "-o",
            str(base_apk),
            "-I",
            str(android_jar),
            "--manifest",
            str(ANDROID_CLIENT_DIR / "AndroidManifest.xml"),
            "--java",
            str(gen_java),
            "--min-sdk-version",
            "28",
            "--target-sdk-version",
            COMPILE_SDK,
            str(res_zip),
        ],
        env=env,
    )

    # 3. 编译 Java 源码（含生成的 R.java）
    java_sources = sorted(
        [str(p) for p in (ANDROID_CLIENT_DIR / "src").rglob("*.java")]
        + [str(p) for p in gen_java.rglob("*.java")]
    )
    run(
        [
            str(javac),
            "--release",
            "11",
            "-encoding",
            "UTF-8",
            "-classpath",
            str(android_jar),
            "-d",
            str(classes_dir),
            *java_sources,
        ],
        env=env,
    )

    # 4. 打包为 classes.dex
    class_files = sorted(str(p) for p in classes_dir.rglob("*.class"))
    run(
        [
            str(d8),
            "--release",
            "--min-api",
            "28",
            "--lib",
            str(android_jar),
            "--output",
            str(dex_dir),
            *class_files,
        ],
        env=env,
    )

    # 5. 将 classes.dex 写入 APK
    unaligned_apk = WORK_DIR / "unaligned.apk"
    shutil.copy2(base_apk, unaligned_apk)
    with zipfile.ZipFile(unaligned_apk, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(dex_dir / "classes.dex", "classes.dex")

    # 6. 4 字节对齐 + V2/V3 签名
    aligned_apk = WORK_DIR / "aligned.apk"
    run([str(zipalign), "-p", "-f", "4", str(unaligned_apk), str(aligned_apk)], env=env)

    keystore = ensure_keystore(java_home, env)
    OUTPUT_APK.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            str(apksigner),
            "sign",
            "--ks",
            str(keystore),
            "--ks-key-alias",
            "uphone",
            "--ks-pass",
            "pass:uphone1234",
            "--key-pass",
            "pass:uphone1234",
            "--out",
            str(OUTPUT_APK),
            str(aligned_apk),
        ],
        env=env,
    )
    run([str(apksigner), "verify", "--verbose", str(OUTPUT_APK)], env=env)

    shutil.rmtree(WORK_DIR, ignore_errors=True)
    size_kb = OUTPUT_APK.stat().st_size / 1024.0
    print(f"[apk] 构建完成: {OUTPUT_APK} ({size_kb:.1f} KB)", flush=True)
    return OUTPUT_APK


if __name__ == "__main__":
    build_apk()
