"""adb track-devices 协议解析测试。"""

from __future__ import annotations

import asyncio
import subprocess
import sys

from app.adb import (
    AdbClient,
    AdbResult,
    hidden_subprocess_kwargs,
    parse_track_frames,
    parse_track_payload,
    quote_shell_arg,
)


def _frame(payload: bytes) -> bytes:
    return f"{len(payload):04x}".encode() + payload


def test_parse_track_payload_single_event() -> None:
    events, rest = parse_track_payload(_frame(b"SER1\tdevice\n"))
    assert events == [("SER1", "device")]
    assert rest == b""


def test_parse_track_payload_multiple_events_in_one_chunk() -> None:
    buffer = _frame(b"SER1\tdevice\n") + _frame(b"SER2\tunauthorized\nSER3\toffline\n")
    events, rest = parse_track_payload(buffer)
    assert events == [("SER1", "device"), ("SER2", "unauthorized"), ("SER3", "offline")]
    assert rest == b""


def test_parse_track_payload_keeps_partial_frame() -> None:
    full = _frame(b"SER1\tdevice\n")
    events, rest = parse_track_payload(full + full[:3])
    assert events == [("SER1", "device")]
    assert rest == full[:3]

    events, rest = parse_track_payload(full + full)
    assert events == [("SER1", "device"), ("SER1", "device")]
    assert rest == b""


def test_parse_track_payload_resets_on_invalid_length() -> None:
    events, rest = parse_track_payload(b"zzzzSER1\tdevice\n")
    assert events == []
    assert rest == b""


def test_parse_track_payload_ignores_broken_lines() -> None:
    events, _rest = parse_track_payload(_frame(b"no-tab-here\n\t\n"))
    assert events == []


def test_quote_shell_arg() -> None:
    assert quote_shell_arg("123456") == "123456"
    assert quote_shell_arg("a b") == "'a b'"
    assert quote_shell_arg("") == "''"
    assert quote_shell_arg("it's") == "'it'\"'\"'s'"


def test_hidden_subprocess_kwargs_passes_create_no_window_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)
    monkeypatch.setattr(subprocess, "SW_HIDE", 0, raising=False)
    if not hasattr(subprocess, "STARTUPINFO"):
        class _DummyStartupInfo:
            dwFlags = 0
            wShowWindow = 0

        monkeypatch.setattr(subprocess, "STARTUPINFO", _DummyStartupInfo, raising=False)

    kwargs = hidden_subprocess_kwargs()
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
    assert kwargs["startupinfo"].wShowWindow == 0

    captured: list[dict] = []

    class _DummyProc:
        returncode = 0

        async def communicate(self):
            return b"Android Debug Bridge version 1.0.41\n", b""

    async def fake_exec(*_args, **kw):
        captured.append(kw)
        return _DummyProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    out = asyncio.run(AdbClient("adb").version())
    assert "1.0.41" in out
    assert captured and captured[0].get("creationflags") == kwargs["creationflags"]
    assert captured[0].get("stdin") == asyncio.subprocess.DEVNULL

    monkeypatch.setattr(sys, "platform", "linux")
    assert hidden_subprocess_kwargs() == {"stdin": asyncio.subprocess.DEVNULL}


def test_parse_track_frames_handles_windows_crlf_and_chunk_splits() -> None:
    # 实测 Windows adb.exe 文本模式把 \n 转成 \r\n，但长度头仍按 \n 计算：
    # "DEV00001\tdevice\n" = 16 字节 (0010)，实际流中是 17 字节 (含 \r\n)
    frame1 = b"0010DEV00001\tdevice\r\n"
    # 多设备同帧："SER1\tdevice\nSER2\tunauthorized\n" = 12 + 18 = 30 字节 (001e)
    frame2 = b"001eSER1\tdevice\r\nSER2\tunauthorized\r\n"
    # 全量断开空帧
    frame3 = b"0000"
    stream = frame1 + frame2 + frame3

    # 故意按包含 \r|\n 拆分的 3 字节步长喂入，验证多设备帧和空帧都不错位
    buf = b""
    all_frames: list[list[tuple[str, str]]] = []
    for i in range(0, len(stream), 3):
        buf += stream[i : i + 3]
        frames, buf = parse_track_frames(buf)
        all_frames.extend(frames)

    assert buf == b""
    assert all_frames == [
        [("DEV00001", "device")],
        [("SER1", "device"), ("SER2", "unauthorized")],
        [],
    ]


def test_list_devices_ignores_daemon_banner_and_collects_multiple(monkeypatch) -> None:
    async def fake_run(self, args, *, serial=None, timeout=None):
        del self, args, serial, timeout
        return AdbResult(
            0,
            (
                "* daemon not running; starting now at tcp:5037\r\n"
                "* daemon started successfully\r\n"
                "List of devices attached\r\n"
                "DEV00001\tdevice\r\n"
                "DEV00002\tunauthorized\r\n"
            ).encode("utf-8"),
            b"",
        )

    monkeypatch.setattr(AdbClient, "run", fake_run)
    devices = asyncio.run(AdbClient("adb").list_devices())
    assert devices == [("DEV00001", "device"), ("DEV00002", "unauthorized")]