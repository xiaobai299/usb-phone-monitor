"""adb 子进程封装。

关注点：
- 所有命令都走 ``asyncio.create_subprocess_exec``，避免阻塞事件循环；
- ``track-devices`` 返回 adb 私有帧：``4 位十六进制长度 + 负载``，负载为
  ``serial\\tstate\\n``，需要增量解析，不能按行读取；
- 设备掉线 / adb 未安装 / 命令超时都转化为可读的 :class:`AdbError`。
"""

from __future__ import annotations

import asyncio
import logging
import shlex
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from .errors import ApiError, ErrorCode
from .security import redact_secrets

logger = logging.getLogger(__name__)

#: ``adb track-devices`` 的单条记录：serial<TAB>state
TrackEvent = tuple[str, str]


def hidden_subprocess_kwargs() -> dict[str, Any]:
    """隐藏子进程窗口标志，防止无控制台 GUI 进程调用 ``adb`` 时闪烁命令行黑框。"""
    kwargs: dict[str, Any] = {"stdin": asyncio.subprocess.DEVNULL}
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        kwargs["startupinfo"] = startupinfo
    return kwargs


class AdbError(RuntimeError):
    """adb 调用失败（进程非零退出、超时、可执行文件缺失）。"""


@dataclass(slots=True)
class AdbResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace").strip()

    @property
    def err_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace").strip()


class AdbClient:
    """最小可用的异步 adb 客户端。"""

    def __init__(self, adb_path: str | None, *, default_timeout: float = 10.0) -> None:
        self.adb_path = adb_path
        self.default_timeout = default_timeout

    # ------------------------------------------------------------------ 基础
    @property
    def available(self) -> bool:
        return bool(self.adb_path)

    def _require(self) -> str:
        if not self.adb_path:
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, "未检测到 adb，请安装 Android Platform Tools 并加入 PATH")
        return self.adb_path

    def build_cmd(self, args: list[str], serial: str | None = None) -> list[str]:
        cmd = [self._require()]
        if serial:
            cmd += ["-s", serial]
        return cmd + args

    async def run(
        self,
        args: list[str],
        *,
        serial: str | None = None,
        timeout: float | None = None,
    ) -> AdbResult:
        """执行一次 adb 命令，返回原始字节结果（不抛非零退出的异常）。"""
        cmd = self.build_cmd(args, serial)
        limit = timeout if timeout is not None else self.default_timeout
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **hidden_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:  # pragma: no cover - 依赖本机环境
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, f"adb 不可执行：{self.adb_path}") from exc
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=limit)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            safe_cmd = redact_secrets(" ".join(cmd))
            raise AdbError(f"adb 命令超时（{limit}s）：{safe_cmd}") from None
        return AdbResult(proc.returncode or 0, stdout, stderr)

    async def shell(
        self,
        serial: str,
        command: str,
        *,
        timeout: float | None = None,
    ) -> str:
        """在设备上执行 shell 命令，返回 stdout 文本。"""
        result = await self.run(["shell", command], serial=serial, timeout=timeout)
        if result.returncode != 0 and not result.text:
            raise AdbError(result.err_text or f"adb shell 退出码 {result.returncode}")
        return result.text

    async def exec_out(
        self,
        serial: str,
        command: str,
        *,
        timeout: float | None = None,
    ) -> bytes:
        """执行 ``adb exec-out``，用于 screencap 等二进制输出。"""
        result = await self.run(["exec-out", command], serial=serial, timeout=timeout)
        if result.returncode != 0:
            raise AdbError(result.err_text or f"adb exec-out 退出码 {result.returncode}")
        return result.stdout

    # ------------------------------------------------------------------ 设备
    async def version(self) -> str:
        """返回 ``adb version`` 首行（如 ``Android Debug Bridge version 1.0.41``）。"""
        result = await self.run(["version"], timeout=5)
        first = result.text.splitlines()[0] if result.text else ""
        return first.strip()

    async def list_devices(self) -> list[TrackEvent]:
        """``adb devices`` 快照，返回 ``(serial, state)`` 列表。"""
        result = await self.run(["devices"], timeout=8)
        devices: list[TrackEvent] = []
        for line in result.text.splitlines():
            line = line.strip()
            if not line or line.startswith(("List of devices", "* daemon")):
                continue
            parts = line.split()
            if len(parts) >= 2:
                devices.append((parts[0], parts[1]))
        return devices

    async def track_snapshots(self) -> AsyncIterator[list[TrackEvent]]:
        """长连接监听设备热插拔，逐帧产出全量 ``[(serial, state), ...]`` 快照。

        注意：Windows 版 ``adb.exe track-devices`` 输出会将 ``\\n`` 转为 ``\\r\\n``，
        而 4 位十六进制长度仍按 ``\\n`` 统计；这里使用兼容 CRLF 的帧解析器且不在
        Windows IOCP 管道上高频超时取消 ``read()``，避免监听掉线或缓冲区错位。
        """
        cmd = self.build_cmd(["track-devices"])
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **hidden_subprocess_kwargs(),
        )
        buffer = b""
        try:
            assert proc.stdout is not None
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                buffer += chunk
                frames, buffer = parse_track_frames(buffer)
                for frame in frames:
                    yield frame
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()

    async def track_devices(self) -> AsyncIterator[TrackEvent]:
        """兼容接口：把全量快照流展开为逐条 ``(serial, state)`` 事件。"""
        previous: dict[str, str] = {}
        async for snapshot in self.track_snapshots():
            current: dict[str, str] = {}
            for serial, state in snapshot:
                current[serial] = state
                if previous.get(serial) != state:
                    yield serial, state
            for serial in previous:
                if serial not in current:
                    yield serial, "disconnected"
            previous = current


def parse_track_frames(buffer: bytes) -> tuple[list[list[TrackEvent]], bytes]:
    """解析 ``adb track-devices`` 字节流为帧列表 ``(frames, remaining)``。

    支持：
    - 标准二进制格式（``\\n`` 结尾，字节数严格等于 4 位 hex 长度）；
    - Windows ``adb.exe`` 文本模式（``\\r\\n`` 结尾导致实际字节数多出换行次数）；
    - 空快照帧 ``0000``（代表当前无设备接入）。
    """
    frames: list[list[TrackEvent]] = []
    while True:
        while buffer.startswith((b"\r", b"\n")):
            buffer = buffer[1:]
        if len(buffer) < 4:
            break
        try:
            length = int(buffer[:4], 16)
        except ValueError:
            return frames, b""
        if length < 0:
            return frames, b""
        if length == 0:
            frames.append([])
            buffer = buffer[4:]
            continue

        pos = 4
        logical = 0
        incomplete = False
        buf_len = len(buffer)
        while logical < length:
            if pos >= buf_len:
                incomplete = True
                break
            if buffer[pos : pos + 1] == b"\r":
                if pos + 1 >= buf_len:
                    # 可能是被分块拆开的 \r\n，等待下一个字节再定界
                    incomplete = True
                    break
                if buffer[pos + 1 : pos + 2] == b"\n":
                    pos += 2
                    logical += 1
                    continue
            pos += 1
            logical += 1

        if incomplete:
            break

        payload = buffer[4:pos].decode("utf-8", errors="replace")
        buffer = buffer[pos:]
        events: list[TrackEvent] = []
        for raw_line in payload.splitlines():
            parts = raw_line.split("\t")
            if len(parts) >= 2 and parts[0]:
                events.append((parts[0], parts[1].strip()))
        frames.append(events)
    return frames, buffer


def parse_track_payload(buffer: bytes) -> tuple[list[TrackEvent], bytes]:
    """解析 adb track-devices 流式缓冲，返回 ``(展平事件列表, 剩余缓冲)``。"""
    frames, rest = parse_track_frames(buffer)
    events: list[TrackEvent] = []
    for frame in frames:
        events.extend(frame)
    return events, rest


def quote_shell_arg(value: str) -> str:
    """供 ``adb shell input text`` 使用：转义为单参数安全形式。"""
    return shlex.quote(value) if value else "''"