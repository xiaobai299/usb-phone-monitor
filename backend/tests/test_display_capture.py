"""任务 B 单元测试：FFmpeg 抓屏命令、Annex-B 切分、DisplayHub 与 ExtendDisplayManager。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from app import display_capture, display_manager
from app.adb import AdbResult
from app.config import Settings
from app.display_capture import (
    AnnexBSplitter,
    build_ffmpeg_capture_cmd,
    clear_encoder_cache,
    compute_output_size,
    find_ffmpeg,
    probe_encoders,
)
from app.display_manager import DisplayHub, DisplaySessionConfig, ExtendDisplayManager
from app.errors import ApiError, ErrorCode
from app.scrcpy_protocol import (
    FLAG_CODEC_CONFIG,
    FLAG_KEYFRAME,
    FRAME_HEADER_SIZE,
    MSG_CONFIG,
    MSG_JPEG,
    MSG_VIDEO,
    decode_frame_header,
)


# ------------------------------------------------------------------ 测试桩
@dataclass(slots=True)
class StubMonitor:
    id: str = "display-1"
    index: int = 1
    device_name: str = r"\\.\DISPLAY2"
    friendly_name: str = "Virtual Display"
    adapter_name: str = "Virtual Display Driver"
    primary: bool = False
    is_virtual: bool = True
    x: int = 2560
    y: int = 0
    width: int = 2560
    height: int = 1600
    refresh_hz: int = 120
    scale_percent: int = 100

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "index": self.index,
            "deviceName": self.device_name,
            "friendlyName": self.friendly_name,
            "adapterName": self.adapter_name,
            "primary": self.primary,
            "isVirtual": self.is_virtual,
            "bounds": {"x": self.x, "y": self.y, "width": self.width, "height": self.height},
            "refreshHz": self.refresh_hz,
            "scalePercent": self.scale_percent,
        }


class StubVirtualDisplayStatus:
    def to_api(self) -> dict[str, Any]:
        return {
            "adapters": ["Virtual Display Driver"],
            "hasVirtualAdapter": True,
            "hasActiveVirtualMonitor": True,
            "activeMonitorCount": 2,
            "openSourceVddInstalled": True,
            "recommendedAction": "ready",
        }


class StubInjector:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def inject_event(self, monitor: Any, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append((monitor.id, event))
        return {"ok": True, "type": event.get("type", "pointer"), "px": 100, "py": 200, "dryRun": True}


class FakeAdb:
    def __init__(self) -> None:
        self.available = True
        self.calls: list[tuple[list[str], str | None]] = []

    async def run(self, args: list[str], *, serial: str | None = None, timeout: float | None = None) -> AdbResult:
        del timeout
        self.calls.append((list(args), serial))
        return AdbResult(0, b"ok", b"")


# ------------------------------------------------------------------ 1. find_ffmpeg & probe_encoders
def test_find_ffmpeg_priority_and_winget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit_bin = tmp_path / "explicit_ffmpeg.exe"
    explicit_bin.write_bytes(b"exe")
    env_bin = tmp_path / "env_ffmpeg.exe"
    env_bin.write_bytes(b"exe")

    monkeypatch.setenv("UPHONE_FFMPEG", str(env_bin))
    assert find_ffmpeg(str(explicit_bin)) == str(explicit_bin)
    assert find_ffmpeg(None) == str(env_bin)

    # 清除显式与环境变量，验证 WinGet 路径查找
    monkeypatch.delenv("UPHONE_FFMPEG", raising=False)
    monkeypatch.setattr(display_capture, "_bundle_dirs", lambda: [tmp_path / "empty_bundle"])
    monkeypatch.setattr(display_capture.shutil, "which", lambda _: None)

    winget_exe = (
        tmp_path
        / "LocalAppData"
        / "Microsoft"
        / "WinGet"
        / "Packages"
        / "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe"
        / "ffmpeg-7.1-full_build"
        / "bin"
        / "ffmpeg.exe"
    )
    winget_exe.parent.mkdir(parents=True)
    winget_exe.write_bytes(b"exe")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))

    assert find_ffmpeg() == str(winget_exe)


def test_probe_encoders_priority_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_encoder_cache()
    calls = 0

    sample_stdout = (
        b"Encoders:\n"
        b" V..... = Video\n"
        b" ------\n"
        b" V....D libx264              libx264 H.264 (codec h264)\n"
        b" V..... h264_qsv             Intel QSV H.264\n"
        b" V..... h264_nvenc           NVIDIA NVENC H.264\n"
        b" A..... aac                  AAC\n"
    )

    class FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return sample_stdout, b""

    async def fake_exec(*args: Any, **kwargs: Any) -> FakeProc:
        nonlocal calls
        calls += 1
        assert "-hide_banner" in args
        assert "-encoders" in args
        assert kwargs.get("stdin") == asyncio.subprocess.DEVNULL
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def _run() -> None:
        assert await probe_encoders(None) == []
        first = await probe_encoders("C:/fake/ffmpeg.exe")
        second = await probe_encoders("C:/fake/ffmpeg.exe")
        assert first == ["h264_nvenc", "h264_qsv", "libx264"]
        assert second == ["h264_nvenc", "h264_qsv", "libx264"]
        assert calls == 1  # 命中进程内缓存

    asyncio.run(_run())
    clear_encoder_cache()


# ------------------------------------------------------------------ 2. compute_output_size
@pytest.mark.parametrize(
    ("src_w", "src_h", "max_w", "expected"),
    [
        (2560, 1600, 1920, (1920, 1200)),
        (2560, 1600, 0, (2560, 1600)),
        (1920, 1080, 2560, (1920, 1080)),
        (1366, 768, 1000, (1000, 562)),
        (1001, 501, 0, (1000, 500)),
        (200, 100, 50, (64, 64)),
        (32, 32, 0, (64, 64)),
    ],
)
def test_compute_output_size(src_w: int, src_h: int, max_w: int, expected: tuple[int, int]) -> None:
    out_w, out_h = compute_output_size(src_w, src_h, max_w)
    assert (out_w, out_h) == expected
    assert out_w % 2 == 0 and out_h % 2 == 0
    assert out_w >= 64 and out_h >= 64


# ------------------------------------------------------------------ 3. build_ffmpeg_capture_cmd
def test_build_ffmpeg_capture_cmd_ddagrab_nvenc() -> None:
    mon = StubMonitor(index=1, width=2560, height=1600)
    cmd = build_ffmpeg_capture_cmd(
        "ffmpeg.exe",
        mon,
        fps=60,
        max_width=1920,
        bit_rate=12_000_000,
        encoder="h264_nvenc",
        capture_mode="ddagrab",
    )
    assert cmd[:7] == ["ffmpeg.exe", "-hide_banner", "-loglevel", "warning", "-fflags", "nobuffer", "-flags"]
    assert "low_delay" in cmd
    fc_idx = cmd.index("-filter_complex")
    assert cmd[fc_idx + 1] == (
        "ddagrab=output_idx=1:framerate=60:draw_mouse=1,"
        "hwdownload,format=bgra,scale=1920:1200:flags=fast_bilinear,format=yuv420p"
    )
    assert "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
    assert "-preset" in cmd and cmd[cmd.index("-preset") + 1] == "p1"
    assert "-tune" in cmd and cmd[cmd.index("-tune") + 1] == "ull"
    assert "-zerolatency" in cmd and cmd[cmd.index("-zerolatency") + 1] == "1"
    assert "-forced-idr" in cmd and cmd[cmd.index("-forced-idr") + 1] == "1"
    assert "-g" in cmd and cmd[cmd.index("-g") + 1] == "120"
    assert "-bf" in cmd and cmd[cmd.index("-bf") + 1] == "0"
    assert "-bufsize" in cmd and cmd[cmd.index("-bufsize") + 1] == "6000000"
    assert cmd[-3:] == ["-f", "h264", "pipe:1"]

    # 原画分辨率零拷贝模式：跳过 hwdownload 与 scale
    cmd_zc = build_ffmpeg_capture_cmd(
        "ffmpeg.exe",
        mon,
        fps=120,
        max_width=0,
        bit_rate=20_000_000,
        encoder="h264_nvenc",
        capture_mode="ddagrab",
        zero_copy=True,
    )
    assert cmd_zc[cmd_zc.index("-filter_complex") + 1] == "ddagrab=output_idx=1:framerate=120:draw_mouse=1"

    # 原画分辨率非零拷贝兜底：跳过多余 scale
    cmd_noscale = build_ffmpeg_capture_cmd(
        "ffmpeg.exe",
        mon,
        fps=120,
        max_width=0,
        bit_rate=20_000_000,
        encoder="h264_nvenc",
        capture_mode="ddagrab",
        zero_copy=False,
    )
    assert cmd_noscale[cmd_noscale.index("-filter_complex") + 1] == (
        "ddagrab=output_idx=1:framerate=120:draw_mouse=1,hwdownload,format=bgra,format=yuv420p"
    )


def test_build_ffmpeg_capture_cmd_gdigrab_amf_and_libx264() -> None:
    mon = StubMonitor(index=0, x=-1920, y=100, width=1920, height=1080)
    cmd_amf = build_ffmpeg_capture_cmd(
        "ffmpeg",
        mon,
        fps=30,
        max_width=0,
        bit_rate=8_000_000,
        encoder="h264_amf",
        capture_mode="gdigrab",
    )
    assert "-f" in cmd_amf and cmd_amf[cmd_amf.index("-f") + 1] == "gdigrab"
    assert cmd_amf[cmd_amf.index("-offset_x") + 1] == "-1920"
    assert cmd_amf[cmd_amf.index("-offset_y") + 1] == "100"
    assert cmd_amf[cmd_amf.index("-video_size") + 1] == "1920x1080"
    assert cmd_amf[cmd_amf.index("-vf") + 1] == "format=yuv420p"
    assert cmd_amf[cmd_amf.index("-c:v") + 1] == "h264_amf"
    assert cmd_amf[cmd_amf.index("-usage") + 1] == "ultralowlatency"
    assert cmd_amf[cmd_amf.index("-quality") + 1] == "speed"

    cmd_x264 = build_ffmpeg_capture_cmd(
        "ffmpeg",
        mon,
        fps=60,
        max_width=1280,
        bit_rate=4_000_000,
        encoder="libx264",
        capture_mode="gdigrab",
    )
    assert cmd_x264[cmd_x264.index("-vf") + 1] == "scale=1280:720:flags=fast_bilinear,format=yuv420p"
    assert cmd_x264[cmd_x264.index("-c:v") + 1] == "libx264"
    assert cmd_x264[cmd_x264.index("-preset") + 1] == "ultrafast"
    assert cmd_x264[cmd_x264.index("-tune") + 1] == "zerolatency"
    assert cmd_x264[cmd_x264.index("-bufsize") + 1] == "2000000"

    with pytest.raises(ValueError):
        build_ffmpeg_capture_cmd(
            "ffmpeg", mon, fps=60, max_width=1920, bit_rate=4_000_000, encoder="unknown", capture_mode="ddagrab"
        )
    with pytest.raises(ValueError):
        build_ffmpeg_capture_cmd(
            "ffmpeg", mon, fps=60, max_width=1920, bit_rate=4_000_000, encoder="libx264", capture_mode="bad"
        )


# ------------------------------------------------------------------ 4. AnnexBSplitter
def _make_sample_annexb_stream() -> tuple[bytes, list[tuple[bytes, bool, bool]]]:
    # 关键帧 AU1：AUD(4B) + SPS(4B) + PPS(3B) + SEI(3B) + IDR(4B, first_mb=0 -> 0x88)
    aud = b"\x00\x00\x00\x01\x09\x10"
    sps = b"\x00\x00\x00\x01\x67\x64\x00\x28\xac\xd9"
    pps = b"\x00\x00\x01\x68\xeb\xe3\xcb\x22"
    sei = b"\x00\x00\x01\x06\x05\x04\xaa\xbb"
    idr = b"\x00\x00\x00\x01\x65\x88\x84\x00\x11\x22"
    au1 = aud + sps + pps + sei + idr

    # P 帧 AU2：含同帧双 slice（sliced-threads: slice1 bit7=1, slice2 bit7=0）
    p1_s1 = b"\x00\x00\x00\x01\x41\x9a\x11\x22\x33"
    p1_s2 = b"\x00\x00\x01\x41\x21\x44\x55"
    au2 = p1_s1 + p1_s2

    # P 帧 AU3：3 字节起始码独立新 P 帧（first_mb=0 -> 0x9e）
    au3 = b"\x00\x00\x01\x41\x9e\x66\x77\x88"

    # 关键帧 AU4：SPS + PPS + IDR（无 AUD）
    au4 = sps + pps + b"\x00\x00\x00\x01\x65\x88\x99\xaa"

    expected = [
        (au1, True, True),
        (au2, False, False),
        (au3, False, False),
        (au4, True, True),
    ]
    return au1 + au2 + au3 + au4, expected


def test_annexb_splitter_whole_and_chunked_consistency() -> None:
    stream, expected = _make_sample_annexb_stream()

    # 1. 整块喂入 + flush
    splitter = AnnexBSplitter()
    out = splitter.feed(stream) + splitter.flush()
    assert out == expected

    # 2. 按各种碎片粒度（1B, 2B, 3B, 5B, 7B）分块喂入，结果完全一致
    for step in (1, 2, 3, 5, 7):
        s = AnnexBSplitter()
        got: list[tuple[bytes, bool, bool]] = []
        for offset in range(0, len(stream), step):
            got.extend(s.feed(stream[offset : offset + step]))
        got.extend(s.flush())
        assert got == expected, f"step={step} 分块解析不一致"


def test_annexb_splitter_zero_frame_latency_on_next_frame_start() -> None:
    sps = b"\x00\x00\x00\x01\x67\x42\x00\x1e"
    pps = b"\x00\x00\x00\x01\x68\xce\x3c\x80"
    idr = b"\x00\x00\x00\x01\x65\x88\xaa\xbb"
    p1_header_only = b"\x00\x00\x00\x01\x41\x9a"  # 下一帧刚到达前 6 字节，尚未闭合

    splitter = AnnexBSplitter()
    assert splitter.feed(sps + pps + idr) == []
    # 下一帧起始头刚到达，应立刻吐出前一个完整关键帧 AU，无需等下一帧结束
    emitted = splitter.feed(p1_header_only)
    assert emitted == [(sps + pps + idr, True, True)]
    assert splitter.flush() == [(p1_header_only, False, False)]
    assert splitter.flush() == []


# ------------------------------------------------------------------ 5. DisplayHub
def test_display_hub_cache_overflow_and_fps() -> None:
    hub = DisplayHub(max_queue=3)

    hub.publish_config({"width": 1920, "height": 1200, "codec": "avc1.640028"})
    hub.publish_video(b"\x00\x00\x00\x01\x67\x64\x00\x28\x00\x00\x00\x01\x65\x88", pts_us=1000, keyframe=True, codec_config=True)
    hub.publish_video(b"\x00\x00\x00\x01\x41\x9a", pts_us=2000, keyframe=False, codec_config=False)

    # 新订阅者应立即收到 0x01 config 与最新含 SPS/PPS 关键帧
    q = hub.subscribe()
    assert hub.subscriber_count() == 1
    assert q.qsize() == 2

    cfg_frame = q.get_nowait()
    m_type, m_flags, _ = decode_frame_header(cfg_frame[:FRAME_HEADER_SIZE])
    assert m_type == MSG_CONFIG
    assert m_flags == FLAG_CODEC_CONFIG
    assert json.loads(cfg_frame[FRAME_HEADER_SIZE:].decode("utf-8"))["width"] == 1920

    kf_frame = q.get_nowait()
    v_type, v_flags, _ = decode_frame_header(kf_frame[:FRAME_HEADER_SIZE])
    assert v_type == MSG_VIDEO
    assert v_flags == (FLAG_KEYFRAME | FLAG_CODEC_CONFIG)

    # 队列满（max_queue=3）时继续推 4 帧，应丢弃最旧帧并保留最新 3 帧
    for idx in range(4):
        hub.publish_jpeg(f"frame-{idx}".encode(), pts_us=3000 + idx)
    assert q.qsize() == 3
    payloads = [q.get_nowait()[FRAME_HEADER_SIZE:] for _ in range(3)]
    assert payloads == [b"frame-1", b"frame-2", b"frame-3"]

    assert hub.fps() >= 4.0
    hub.unsubscribe(q)
    assert hub.subscriber_count() == 0

    hub.reset()
    assert hub.fps() == 0.0
    q2 = hub.subscribe()
    assert q2.empty()

    # 验证后续 IDR 不含 SPS/PPS 时仍会拼接缓存的 SPS/PPS 更新关键帧缓存，且 close_subscribers 投递哨兵 None
    sps_pps = b"\x00\x00\x00\x01\x67\x64\x00\x28\x00\x00\x00\x01\x68\xeb\xe3"
    idr1 = b"\x00\x00\x00\x01\x65\x88\x11"
    idr2 = b"\x00\x00\x00\x01\x65\x88\x22"
    hub.publish_video(sps_pps + idr1, pts_us=100, keyframe=True, codec_config=True)
    hub.publish_video(idr2, pts_us=200, keyframe=True, codec_config=False)
    q3 = hub.subscribe()
    cached_kf = q3.get_nowait()
    assert cached_kf is not None
    assert cached_kf[FRAME_HEADER_SIZE:] == sps_pps + idr2
    hub.close_subscribers()
    assert q3.get_nowait() is None
    assert hub.subscriber_count() == 0


# ------------------------------------------------------------------ 6. ExtendDisplayManager
def test_manager_mock_lifecycle_token_touch_and_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_monitor = StubMonitor()
    stub_injector = StubInjector()
    fake_adb = FakeAdb()

    monkeypatch.setattr(display_manager, "_enumerate_monitors", lambda *, mock=False: [stub_monitor])
    monkeypatch.setattr(
        display_manager,
        "_get_virtual_display_status",
        lambda monitors=None, *, mock=False: StubVirtualDisplayStatus(),
    )
    monkeypatch.setattr(
        display_manager,
        "_set_virtual_display_active",
        lambda active, *, mock=False: {"active": bool(active), "changed": False, "method": "stub"},
    )

    settings = Settings(mock=True)
    mgr = ExtendDisplayManager(settings, fake_adb, injector=stub_injector)

    async def _run() -> None:
        overview = await mgr.overview()
        assert overview["ffmpegAvailable"] is True
        assert len(overview["monitors"]) == 1
        assert overview["virtualDisplay"]["hasActiveVirtualMonitor"] is True
        assert overview["session"]["active"] is False

        # 未启动时输入被忽略，open_on_tablet 报错
        assert mgr.handle_input({"type": "pointer", "action": "click", "x": 0.5, "y": 0.5}) == {
            "ok": False,
            "ignored": True,
            "reason": "session_inactive",
        }
        with pytest.raises(ApiError) as exc_info:
            await mgr.open_on_tablet("TAB01")
        assert exc_info.value.code == ErrorCode.BAD_REQUEST

        # 参数范围校验
        with pytest.raises(ApiError):
            await mgr.start_session(DisplaySessionConfig(monitor_id="display-1", fps=5), server_port=8765)
        with pytest.raises(ApiError):
            await mgr.start_session(DisplaySessionConfig(monitor_id="display-1", bit_rate=100), server_port=8765)
        with pytest.raises(ApiError):
            await mgr.start_session(DisplaySessionConfig(monitor_id="display-1", max_width=9999), server_port=8765)
        with pytest.raises(ApiError):
            await mgr.start_session(DisplaySessionConfig(monitor_id="nonexistent"), server_port=8765)

        # 启动 mock 会话
        q = mgr.subscribe()
        session = await mgr.start_session(
            DisplaySessionConfig(
                monitor_id="display-1",
                serial="TAB01",
                fps=60,
                max_width=1920,
                bit_rate=12_000_000,
                touch_enabled=True,
            ),
            server_port=8765,
        )
        assert session["active"] is True
        assert session["reverseActive"] is True
        assert session["outputResolution"] == {"width": 1920, "height": 1200}
        assert session["tabletUrl"].startswith("http://127.0.0.1:8765/tablet?token=")
        token = session["token"]
        assert len(token) >= 16

        # Token 鉴权
        assert mgr.validate_token(token) is True
        assert mgr.validate_token(token + "x") is False
        assert mgr.validate_token(None) is False

        # 拉起平板（mock 直接成功）
        opened = await mgr.open_on_tablet()
        assert opened["serial"] == "TAB01"
        assert opened["url"] == session["tabletUrl"]
        assert opened["launched"] is True
        assert opened["mode"] == "mock"

        # 收到 MSG_CONFIG 与至少一帧 MSG_JPEG
        frame1 = await asyncio.wait_for(q.get(), timeout=1.0)
        assert decode_frame_header(frame1[:FRAME_HEADER_SIZE])[0] == MSG_CONFIG
        frame2 = await asyncio.wait_for(q.get(), timeout=1.0)
        assert decode_frame_header(frame2[:FRAME_HEADER_SIZE])[0] == MSG_JPEG
        assert frame2[FRAME_HEADER_SIZE:].startswith(b"\xff\xd8")  # 合法 JPEG 头

        # 触控注入与运行时开关
        res_ok = mgr.handle_input({"type": "pointer", "action": "click", "x": 0.5, "y": 0.5})
        assert res_ok["ok"] is True
        assert len(stub_injector.events) == 1

        updated = mgr.set_touch_enabled(False)
        assert updated["touchEnabled"] is False
        res_ignored = mgr.handle_input({"type": "pointer", "action": "click", "x": 0.2, "y": 0.2})
        assert res_ignored == {"ok": False, "ignored": True, "reason": "touch_disabled"}
        assert len(stub_injector.events) == 1

        # 停止并清理
        stopped = await mgr.stop_session()
        assert stopped["active"] is False
        assert "token" not in stopped
        assert "tabletUrl" not in stopped
        assert stopped["reverseActive"] is False
        assert mgr.validate_token(token) is False
        mgr.unsubscribe(q)

    asyncio.run(_run())


def test_manager_real_mode_adb_reverse_and_ddagrab_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_monitor = StubMonitor()
    fake_adb = FakeAdb()
    launched_cmds: list[list[str]] = []

    monkeypatch.setattr(display_manager, "_enumerate_monitors", lambda *, mock=False: [stub_monitor])
    monkeypatch.setattr(
        display_manager,
        "_get_virtual_display_status",
        lambda monitors=None, *, mock=False: StubVirtualDisplayStatus(),
    )
    monkeypatch.setattr(
        display_manager,
        "_set_virtual_display_active",
        lambda active, *, mock=False: {"active": bool(active), "changed": False, "method": "stub"},
    )

    async def fake_probe(_path: str | None) -> list[str]:
        return ["h264_nvenc", "libx264"]

    monkeypatch.setattr(display_manager, "probe_encoders", fake_probe)

    sample_h264 = (
        b"\x00\x00\x00\x01\x67\x64\x00\x28\xac"
        b"\x00\x00\x00\x01\x68\xeb\xe3\xcb"
        b"\x00\x00\x00\x01\x65\x88\x11\x22"
        b"\x00\x00\x00\x01\x41\x9a\x33\x44"
    )

    class FakeStream:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)

        async def read(self, _n: int = -1) -> bytes:
            if not self._chunks:
                return b""
            await asyncio.sleep(0.01)
            return self._chunks.pop(0)

        async def readline(self) -> bytes:
            if not self._chunks:
                return b""
            return self._chunks.pop(0)

    class FakeFfmpegProc:
        def __init__(self, *, fail_fast: bool) -> None:
            self._fail_fast = fail_fast
            self.returncode: int | None = 1 if fail_fast else None
            self.stdout = FakeStream([] if fail_fast else [sample_h264])
            self.stderr = FakeStream([b"ddagrab init failed\n"] if fail_fast else [])

        def terminate(self) -> None:
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

    async def fake_subprocess_exec(*cmd: str, **kwargs: Any) -> FakeFfmpegProc:
        del kwargs
        launched_cmds.append(list(cmd))
        # 第 1 次 ddagrab 快速失败无出帧，第 2 次 gdigrab 正常输出 H.264 帧
        return FakeFfmpegProc(fail_fast=(len(launched_cmds) == 1))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess_exec)

    settings = Settings(mock=False)
    mgr = ExtendDisplayManager(
        settings,
        fake_adb,
        injector=StubInjector(),
        ffmpeg_path="C:/fake/ffmpeg.exe",
        prefs_path=tmp_path / "prefs.json",
    )
    mgr._ffmpeg_path = "C:/fake/ffmpeg.exe"

    async def _run() -> None:
        q = mgr.subscribe()
        session = await mgr.start_session(
            DisplaySessionConfig(
                monitor_id="display-1",
                serial="USB123",
                fps=60,
                max_width=1920,
                bit_rate=12_000_000,
                encoder="auto",
                capture_mode="auto",
            ),
            server_port=8765,
        )
        assert session["encoderUsed"] == "h264_nvenc"
        assert session["reverseActive"] is True
        assert fake_adb.calls[0] == (["reverse", "tcp:8765", "tcp:8765"], "USB123")

        # 等待 ddagrab 失败后自动降级到 gdigrab 并收到 H.264 视频帧
        received_types: list[int] = []
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            try:
                frame = await asyncio.wait_for(q.get(), timeout=0.3)
                received_types.append(decode_frame_header(frame[:FRAME_HEADER_SIZE])[0])
                if received_types.count(MSG_VIDEO) >= 2:
                    break
            except asyncio.TimeoutError:
                break

        assert len(launched_cmds) == 2
        assert "-filter_complex" in launched_cmds[0]  # 首次尝试 ddagrab
        assert "gdigrab" in launched_cmds[1]  # 自动降级到 gdigrab
        assert MSG_CONFIG in received_types
        assert received_types.count(MSG_VIDEO) >= 2

        # open_on_tablet 调用 am start
        # 注意：FakeFfmpegProc 推完 sample_h264 后 EOF 退出，为了测试 open_on_tablet 在活跃会话时行为，直接测 stop_session 清理 reverse
        await mgr.stop_session()
        assert (["reverse", "--remove", "tcp:8765"], "USB123") in fake_adb.calls
        mgr.unsubscribe(q)

    asyncio.run(_run())


def test_manager_open_on_tablet_real_adb_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_monitor = StubMonitor()
    fake_adb = FakeAdb()
    fake_apk = tmp_path / "uphone-display-client.apk"
    fake_apk.write_bytes(b"PK\x03\x04fake-apk")
    monkeypatch.setattr(ExtendDisplayManager, "_find_display_apk", staticmethod(lambda: fake_apk))

    monkeypatch.setattr(display_manager, "_enumerate_monitors", lambda *, mock=False: [stub_monitor])
    monkeypatch.setattr(
        display_manager,
        "_get_virtual_display_status",
        lambda monitors=None, *, mock=False: StubVirtualDisplayStatus(),
    )
    monkeypatch.setattr(
        display_manager,
        "_set_virtual_display_active",
        lambda active, *, mock=False: {"active": bool(active), "changed": False, "method": "stub"},
    )

    async def fake_probe(_path: str | None) -> list[str]:
        return ["libx264"]

    monkeypatch.setattr(display_manager, "probe_encoders", fake_probe)

    blocker = asyncio.Event()

    class BlockingStream:
        async def read(self, _n: int = -1) -> bytes:
            await blocker.wait()
            return b""

        async def readline(self) -> bytes:
            await blocker.wait()
            return b""

    class BlockingProc:
        returncode: int | None = None
        stdout = BlockingStream()
        stderr = BlockingStream()

        def terminate(self) -> None:
            self.returncode = 0
            blocker.set()

        def kill(self) -> None:
            self.returncode = -9
            blocker.set()

        async def wait(self) -> int:
            return self.returncode or 0

    async def fake_subprocess_exec(*_cmd: str, **_kwargs: Any) -> BlockingProc:
        return BlockingProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess_exec)

    settings = Settings(mock=False)
    mgr = ExtendDisplayManager(
        settings,
        fake_adb,
        injector=StubInjector(),
        prefs_path=tmp_path / "prefs.json",
    )
    mgr._ffmpeg_path = "C:/fake/ffmpeg.exe"

    async def _run() -> None:
        session = await mgr.start_session(
            DisplaySessionConfig(monitor_id="display-1", serial="PAD999", fps=144),
            server_port=8765,
        )
        assert session["targetFps"] == 144
        # 1) 内置原生全屏 APK 存在时，自动安装并直接唤起 com.uphone.display/.MainActivity（透传 fps=144）
        result = await mgr.open_on_tablet()
        expected_app_url = f"{session['tabletUrl']}&app=1&fps=144"
        assert result == {
            "serial": "PAD999",
            "url": expected_app_url,
            "launched": True,
            "mode": "native_app",
        }
        assert (
            [
                "shell",
                "am",
                "start",
                "-n",
                "com.uphone.display/.MainActivity",
                "-a",
                "android.intent.action.VIEW",
                "-d",
                f"'{expected_app_url}'",
            ],
            "PAD999",
        ) in fake_adb.calls

        # 2) 无内置 APK 且平板未装时，优雅回退系统浏览器（同样带单引号防 & 被 sh 截断）
        monkeypatch.setattr(ExtendDisplayManager, "_find_display_apk", staticmethod(lambda: None))
        fallback = await mgr.open_on_tablet()
        assert fallback == {
            "serial": "PAD999",
            "url": session["tabletUrl"],
            "launched": True,
            "mode": "browser",
        }
        assert (
            ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", f"'{session['tabletUrl']}'"],
            "PAD999",
        ) in fake_adb.calls

        # 3) 切换设备打开时，自动移除原设备 PAD999 的 adb reverse 再为新设备建隧道
        switched = await mgr.open_on_tablet("PAD888")
        assert switched["serial"] == "PAD888"
        assert (["reverse", "--remove", "tcp:8765"], "PAD999") in fake_adb.calls
        assert (["reverse", "tcp:8765", "tcp:8765"], "PAD888") in fake_adb.calls

        await mgr.stop_session()
        assert (["reverse", "--remove", "tcp:8765"], "PAD888") in fake_adb.calls

    asyncio.run(_run())


def test_manager_auto_virtual_display_expand_collapse_and_usb_disconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.device_monitor import EventBus

    primary = StubMonitor(id="display-0", index=0, device_name=r"\\.\DISPLAY1", primary=True, is_virtual=False, x=0)
    virtual = StubMonitor(id="display-1", index=1, device_name=r"\\.\DISPLAY2", primary=False, is_virtual=True, x=2560)
    state = {"virtual_active": False}
    toggle_calls: list[bool] = []

    class DynamicVddStatus:
        @property
        def has_active_virtual_monitor(self) -> bool:
            return state["virtual_active"]

        def to_api(self) -> dict[str, Any]:
            return {
                "adapters": ["Virtual Display Driver"],
                "hasVirtualAdapter": True,
                "hasActiveVirtualMonitor": state["virtual_active"],
                "activeMonitorCount": 2 if state["virtual_active"] else 1,
                "openSourceVddInstalled": True,
                "recommendedAction": "ready",
            }

    def fake_enum(*, mock: bool = False) -> list[StubMonitor]:
        del mock
        return [primary, virtual] if state["virtual_active"] else [primary]

    def fake_set_virtual(active: bool, *, mock: bool = False) -> dict[str, Any]:
        del mock
        toggle_calls.append(bool(active))
        changed = state["virtual_active"] != bool(active)
        state["virtual_active"] = bool(active)
        return {
            "active": state["virtual_active"],
            "changed": changed,
            "activeMonitorCount": 2 if state["virtual_active"] else 1,
            "virtualMonitor": virtual.to_api() if state["virtual_active"] else None,
            "method": "stub",
            "message": "ok",
        }

    monkeypatch.setattr(display_manager, "_enumerate_monitors", fake_enum)
    monkeypatch.setattr(
        display_manager,
        "_get_virtual_display_status",
        lambda monitors=None, *, mock=False: DynamicVddStatus(),
    )
    monkeypatch.setattr(display_manager, "_set_virtual_display_active", fake_set_virtual)

    async def fake_probe(_path: str | None) -> list[str]:
        return ["libx264"]

    monkeypatch.setattr(display_manager, "probe_encoders", fake_probe)

    class BlockingProc:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self._ev = asyncio.Event()
            self.stdout = self
            self.stderr = self

        async def read(self, _n: int = -1) -> bytes:
            await self._ev.wait()
            return b""

        async def readline(self) -> bytes:
            await self._ev.wait()
            return b""

        def terminate(self) -> None:
            self.returncode = 0
            self._ev.set()

        def kill(self) -> None:
            self.returncode = -9
            self._ev.set()

        async def wait(self) -> int:
            return self.returncode or 0

    async def fake_exec(*_cmd: str, **_kwargs: Any) -> BlockingProc:
        return BlockingProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    bus = EventBus()
    fake_adb = FakeAdb()
    mgr = ExtendDisplayManager(
        Settings(mock=False),
        fake_adb,
        injector=StubInjector(),
        bus=bus,
        prefs_path=tmp_path / "prefs.json",
    )
    mgr._ffmpeg_path = "C:/fake/ffmpeg.exe"

    async def _run() -> None:
        await mgr.start()

        # 1) 初始单屏，使用 auto-virtual 启动时自动展开虚拟屏
        session = await mgr.start_session(
            DisplaySessionConfig(monitor_id="auto-virtual", serial="TAB144", fps=144),
            server_port=8765,
        )
        assert state["virtual_active"] is True
        assert toggle_calls == [True]
        assert session["monitor"]["id"] == "display-1"

        # 2) 重启/修改参数不触发中途收起
        await mgr.start_session(
            DisplaySessionConfig(monitor_id="display-1", serial="TAB144", fps=120),
            server_port=8765,
        )
        assert toggle_calls == [True]

        # 3) 模拟拔掉平板 USB 线：自动停流并自动收起虚拟屏
        bus.publish({"type": "device_disconnected", "serial": "TAB144"})
        for _ in range(30):
            if not mgr.status()["active"] and not state["virtual_active"]:
                break
            await asyncio.sleep(0.02)
        assert mgr.status()["active"] is False
        assert state["virtual_active"] is False
        assert toggle_calls == [True, False]

        # 4) 即使没在推流，手动展开后退出应用也会自动收起（防丢鼠标）
        await mgr.set_virtual_display(True)
        assert state["virtual_active"] is True
        await mgr.stop()
        assert state["virtual_active"] is False

        # 5) 若用户显式关闭自动管理，退出时尊重用户状态不强行收起
        mgr.set_auto_manage_virtual_display(False)
        await mgr.set_virtual_display(True)
        await mgr.stop()
        assert state["virtual_active"] is True

    asyncio.run(_run())


def test_manager_auto_start_on_plug_prefs_persistence_and_before_start_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.device_monitor import EventBus

    prefs_file = tmp_path / "display-prefs.json"
    bus = EventBus()
    fake_adb = FakeAdb()
    before_start_calls = 0

    async def on_before_start() -> list[str]:
        nonlocal before_start_calls
        before_start_calls += 1
        return ["PHONE01"]

    # 1) 写入即插即用偏好并确认落盘可被新实例加载
    mgr1 = ExtendDisplayManager(
        Settings(mock=True, port=18765),
        fake_adb,
        injector=StubInjector(),
        prefs_path=prefs_file,
    )
    saved = mgr1.update_auto_start_config(
        enabled=True,
        serial="TAB_PLUG",
        open_tablet=True,
        fps=144,
        max_width=0,
        bit_rate=30_000_000,
    )
    assert saved["enabled"] is True
    assert saved["serial"] == "TAB_PLUG"
    assert saved["fps"] == 144
    assert prefs_file.is_file()

    # 2) 新实例重启加载偏好，收到常用平板上线边沿事件后自动启动副屏并触发暂停后台手机流回调
    mgr2 = ExtendDisplayManager(
        Settings(mock=True, port=18765),
        fake_adb,
        injector=StubInjector(),
        bus=bus,
        on_before_start=on_before_start,
        prefs_path=prefs_file,
    )
    assert mgr2.auto_start_config()["enabled"] is True
    assert mgr2.auto_start_config()["serial"] == "TAB_PLUG"
    assert mgr2.auto_start_config()["fps"] == 144

    async def _run() -> None:
        await mgr2.start()

        # 未授权状态不触发
        bus.publish({"type": "device_connected", "serial": "TAB_PLUG", "device": {"usbState": "unauthorized"}})
        await asyncio.sleep(0.05)
        assert mgr2.status()["active"] is False

        # 其他手机接入不触发
        bus.publish({"type": "device_connected", "serial": "OTHER_PHONE", "device": {"usbState": "device"}})
        await asyncio.sleep(0.05)
        assert mgr2.status()["active"] is False

        # 常用平板授权上线 -> 触发自动启动与 on_before_start
        bus.publish({"type": "device_state_changed", "serial": "TAB_PLUG", "device": {"usbState": "device"}})
        for _ in range(40):
            if mgr2.status()["active"]:
                break
            await asyncio.sleep(0.02)
        assert mgr2.status()["active"] is True
        assert mgr2.status()["serial"] == "TAB_PLUG"
        assert mgr2.status()["targetFps"] == 144
        assert before_start_calls == 1

        # 手动停止后，只要设备未拔线重插，重复收到 device_state_changed 不会反复重启
        await mgr2.stop_session()
        bus.publish({"type": "device_state_changed", "serial": "TAB_PLUG", "device": {"usbState": "device"}})
        await asyncio.sleep(0.06)
        assert mgr2.status()["active"] is False

        # 拔线再重新插入 -> 再次自动启动
        bus.publish({"type": "device_disconnected", "serial": "TAB_PLUG"})
        await asyncio.sleep(0.04)
        bus.publish({"type": "device_connected", "serial": "TAB_PLUG", "device": {"usbState": "device"}})
        for _ in range(40):
            if mgr2.status()["active"]:
                break
            await asyncio.sleep(0.02)
        assert mgr2.status()["active"] is True
        assert before_start_calls == 2

        # 仅观看防误触模式仍允许快捷键事件
        mgr2.set_touch_enabled(False)
        res_shortcut = mgr2.handle_input({"type": "shortcut", "name": "desktop"})
        assert res_shortcut["ok"] is True

        await mgr2.stop()

        # 3) 先插着常用平板再打开软件（start() 时平板已在 monitor 中在线）-> 直接自动开启
        class StubMonitorAlreadyOnline:
            def device_list(self) -> list[dict[str, Any]]:
                return [{"serial": "TAB_PLUG", "usbState": "device"}]

        mgr3 = ExtendDisplayManager(
            Settings(mock=True, port=18765),
            fake_adb,
            injector=StubInjector(),
            bus=bus,
            monitor=StubMonitorAlreadyOnline(),
            prefs_path=prefs_file,
        )
        await mgr3.start()
        for _ in range(40):
            if mgr3.status()["active"]:
                break
            await asyncio.sleep(0.02)
        assert mgr3.status()["active"] is True
        assert mgr3.status()["serial"] == "TAB_PLUG"
        await mgr3.stop()

    asyncio.run(_run())


def test_scrcpy_pause_idle_streams() -> None:
    from app.device_monitor import DeviceMonitor, EventBus
    from app.mock import MockAdb
    from app.scrcpy_manager import ScrcpyManager
    from app.streams import StreamHub

    async def _run() -> None:
        settings = Settings(mock=True)
        adb = MockAdb()
        bus = EventBus()
        monitor = DeviceMonitor(settings, adb, bus)
        streams = StreamHub(monitor)
        mgr = ScrcpyManager(settings, adb, monitor, streams)
        await monitor.start()
        await asyncio.sleep(0.08)

        devices = monitor.device_list()
        assert devices
        serial = devices[0]["serial"]
        await mgr.start_stream(serial)
        assert mgr.status(serial)["active"] is True

        # 有订阅者时 force=False 不会打断观看中的流
        q = streams.subscribe(serial)
        paused_none = await mgr.pause_idle_streams(force=False)
        assert paused_none == []
        assert mgr.status(serial)["active"] is True

        # 切走标签页取消订阅后，pause_idle_streams 立即回收，无需等 20s
        streams.unsubscribe(serial, q)
        paused = await mgr.pause_idle_streams(force=False)
        assert serial in paused
        assert mgr.status(serial)["active"] is False

        await mgr.stop()
        await monitor.stop()

    asyncio.run(_run())


def test_open_on_tablet_auto_upgrades_old_apk_with_signature_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_monitor = StubMonitor()
    fake_apk = tmp_path / "uphone-display-client.apk"
    fake_apk.write_bytes(b"PK\x03\x04new-v130-apk")
    monkeypatch.setattr(ExtendDisplayManager, "_find_display_apk", staticmethod(lambda: fake_apk))
    monkeypatch.setattr(display_manager, "_enumerate_monitors", lambda *, mock=False: [stub_monitor])
    monkeypatch.setattr(
        display_manager,
        "_get_virtual_display_status",
        lambda monitors=None, *, mock=False: StubVirtualDisplayStatus(),
    )
    monkeypatch.setattr(
        display_manager,
        "_set_virtual_display_active",
        lambda active, *, mock=False: {"active": bool(active), "changed": False, "method": "stub"},
    )

    async def fake_probe(_path: str | None) -> list[str]:
        return ["libx264"]

    monkeypatch.setattr(display_manager, "probe_encoders", fake_probe)

    class UpgradeAdb:
        available = True

        def __init__(self) -> None:
            self.calls: list[list[str]] = []
            self.install_attempts = 0

        async def run(self, args: list[str], *, serial: str | None = None, timeout: float | None = None) -> AdbResult:
            del serial, timeout
            self.calls.append(list(args))
            if args[:3] == ["shell", "pm", "path"]:
                return AdbResult(0, b"package:/data/app/com.uphone.display/base.apk\n", b"")
            if args[:3] == ["shell", "dumpsys", "package"]:
                return AdbResult(0, b"    versionCode=3 minSdk=28 targetSdk=35\n", b"")
            if args[:2] == ["install", "-r"]:
                self.install_attempts += 1
                if self.install_attempts == 1:
                    return AdbResult(1, b"", b"Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]")
                return AdbResult(0, b"Success\n", b"")
            return AdbResult(0, b"Success\n", b"")

    class BlockingProc:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self._ev = asyncio.Event()
            self.stdout = self
            self.stderr = self

        async def read(self, _n: int = -1) -> bytes:
            await self._ev.wait()
            return b""

        async def readline(self) -> bytes:
            await self._ev.wait()
            return b""

        def terminate(self) -> None:
            self.returncode = 0
            self._ev.set()

        def kill(self) -> None:
            self.returncode = -9
            self._ev.set()

        async def wait(self) -> int:
            return self.returncode or 0

    async def fake_exec(*_cmd: str, **_kwargs: Any) -> BlockingProc:
        return BlockingProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    adb = UpgradeAdb()
    mgr = ExtendDisplayManager(Settings(mock=False), adb, injector=StubInjector(), prefs_path=tmp_path / "p.json")
    mgr._ffmpeg_path = "C:/fake/ffmpeg.exe"

    async def _run() -> None:
        await mgr.start_session(DisplaySessionConfig(monitor_id="display-1", serial="TAB_OLD", fps=144), server_port=8765)
        res = await mgr.open_on_tablet()
        assert res["mode"] == "native_app"
        assert ["uninstall", "com.uphone.display"] in adb.calls
        assert adb.install_attempts == 2
        await mgr.stop_session()

    asyncio.run(_run())


def test_hevc_codec_string_and_splitter_and_444_cmds() -> None:
    from app.scrcpy_protocol import MSG_HEVC, hevc_codec_string

    # 1) 真实 NVENC hevc_nvenc Main 4:2:0 与 RExt 4:4:4 码流头解析校验
    main_head = bytes.fromhex(
        "0000000140010c01ffff21600000030090000003000003007b970240"
        "0000000142010121600000030090000003000003007ba005020181f1b965d290"
        "000000014401c0f7c0cc90"
    )
    rext_head = bytes.fromhex(
        "0000000140010c01ffff2408000003009e08000003000078970240"
        "000000014201012408000003009e080000030000789000a040303e19cb2e9484"
        "000000014401c0f7c0cc90"
    )
    assert hevc_codec_string(main_head) == "hev1.1.6.H123.90"
    assert hevc_codec_string(rext_head) == "hev1.4.10.H120.9E.8"

    # 2) HEVC AnnexBSplitter：合并 VPS+SPS+PPS+IDR，按首片位切分下一 P 帧
    idr_nal = b"\x00\x00\x00\x01\x26\x01\xaf\x01\x02"  # nal_type=19 (IDR_W_RADL), first_slice=1 (0xaf & 0x80)
    idr_slice2 = b"\x00\x00\x00\x01\x26\x01\x2f\x03\x04"  # 同帧第二片 first_slice=0 (0x2f & 0x80 == 0)
    trail_nal = b"\x00\x00\x00\x01\x02\x01\xd0\x05\x06"  # nal_type=1 (TRAIL_R), first_slice=1 (0xd0 & 0x80)
    splitter = AnnexBSplitter(codec="hevc")
    emitted = splitter.feed(main_head + idr_nal + idr_slice2 + trail_nal)
    assert len(emitted) == 1
    au0, is_key0, has_ps0 = emitted[0]
    assert is_key0 is True and has_ps0 is True
    assert idr_slice2 in au0 and trail_nal not in au0
    tail = splitter.flush()
    assert len(tail) == 1
    au1, is_key1, has_ps1 = tail[0]
    assert is_key1 is False and has_ps1 is False and au1 == trail_nal

    # 3) DisplayHub HEVC 帧使用 MSG_HEVC (0x04) 且为晚加入订阅者缓存 VPS/SPS/PPS
    hub = DisplayHub()
    hub.publish_video(main_head + idr_nal, pts_us=100, keyframe=True, codec_config=True, codec="hevc")
    hub.publish_video(idr_nal, pts_us=200, keyframe=True, codec_config=False, codec="hevc")
    q = hub.subscribe()
    cached = q.get_nowait()
    assert cached is not None
    msg_type, flags, pts = decode_frame_header(cached[:FRAME_HEADER_SIZE])
    assert msg_type == MSG_HEVC
    assert (flags & FLAG_KEYFRAME) != 0 and (flags & FLAG_CODEC_CONFIG) != 0
    assert pts == 200
    assert main_head in cached[FRAME_HEADER_SIZE:]

    # 4) build_ffmpeg_capture_cmd：HEVC 零拷贝 4:2:0 / 4:4:4 + H.264 4:4:4
    mon = StubMonitor(index=1, width=2560, height=1600)
    cmd_hevc_zc = build_ffmpeg_capture_cmd(
        "ffmpeg.exe", mon, fps=144, max_width=0, bit_rate=30_000_000,
        encoder="hevc_nvenc", capture_mode="ddagrab", zero_copy=True, chroma="420",
    )
    assert cmd_hevc_zc[cmd_hevc_zc.index("-c:v") + 1] == "hevc_nvenc"
    assert cmd_hevc_zc[cmd_hevc_zc.index("-profile:v") + 1] == "main"
    assert cmd_hevc_zc[-3:] == ["-f", "hevc", "pipe:1"]

    cmd_hevc_444_zc = build_ffmpeg_capture_cmd(
        "ffmpeg.exe", mon, fps=144, max_width=0, bit_rate=30_000_000,
        encoder="hevc_nvenc", capture_mode="ddagrab", zero_copy=True, chroma="444",
    )
    assert cmd_hevc_444_zc[cmd_hevc_444_zc.index("-rgb_mode") + 1] == "yuv444"
    assert cmd_hevc_444_zc[cmd_hevc_444_zc.index("-profile:v") + 1] == "rext"

    cmd_hevc_444_scale = build_ffmpeg_capture_cmd(
        "ffmpeg.exe", mon, fps=120, max_width=1920, bit_rate=20_000_000,
        encoder="hevc_nvenc", capture_mode="ddagrab", zero_copy=False, chroma="444",
    )
    fc = cmd_hevc_444_scale[cmd_hevc_444_scale.index("-filter_complex") + 1]
    assert "flags=lanczos" in fc and "format=yuv444p" in fc

    cmd_h264_444 = build_ffmpeg_capture_cmd(
        "ffmpeg.exe", mon, fps=120, max_width=0, bit_rate=25_000_000,
        encoder="h264_nvenc", capture_mode="ddagrab", zero_copy=True, chroma="444",
    )
    assert cmd_h264_444[cmd_h264_444.index("-profile:v") + 1] == "high444p"
    assert "format=yuv444p" in cmd_h264_444[cmd_h264_444.index("-filter_complex") + 1]
