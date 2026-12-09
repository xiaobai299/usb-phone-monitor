"""scrcpy-server 生命周期管理与 H.264 推流。

启动流程（``tunnel_forward=true``，与 scrcpy 桌面端一致）：

1. ``adb push scrcpy-server /data/local/tmp/scrcpy-server.jar``；
2. 选一个空闲本机端口，``adb forward tcp:<port> localabstract:scrcpy``；
3. ``adb shell CLASSPATH=... app_process / com.genymobile.scrcpy.Server <ver> ...``；
4. 依次连接两次 ``127.0.0.1:<port>``：第一个是视频 socket，第二个是控制 socket；
5. 视频 socket 前导为 ``1 字节占位 + 64 字节设备名 + 12 字节 codec meta``，
   之后是 ``12 字节 frame meta + Annex-B 负载``；
6. 拆包后按 10 字节大端头封装并广播到 ``/ws/stream/{serial}``。

当 scrcpy 不可用（未安装 server / 启动失败）且开启 ``UPHONE_JPEG_FALLBACK`` 时，
自动降级为 ``adb exec-out screencap`` 周期截图并按 ``0x03`` JPEG 帧推送，
保证前端至少能看到画面。锁屏期间 scrcpy 不断流（服务端不感知锁屏状态）。
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import socket
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .adb import AdbClient, AdbError, hidden_subprocess_kwargs
from .config import Settings
from .device_monitor import DeviceMonitor
from .errors import ApiError, ErrorCode
from .scrcpy_protocol import (
    CODEC_ID_H264,
    CODEC_META_SIZE,
    FRAME_META_SIZE,
    V4_CODEC_META_SIZE,
    ControlMessage,
    VideoConfig,
    avc_codec_string,
    codec_name,
    decode_codec_meta,
    decode_frame_meta,
    decode_v4_codec_id,
    decode_v4_packet_header,
    scrcpy_major_version,
)
from .streams import StreamHub

logger = logging.getLogger(__name__)

REMOTE_SERVER_PATH = "/data/local/tmp/scrcpy-server.jar"
#: scrcpy 服务器启动后最多等待多久建立 socket
CONNECT_TIMEOUT = 12.0
#: 没有观看端时保留会话的宽限期（秒）
IDLE_GRACE = 20.0
#: 单帧上限，防止异常流导致内存占用失控
MAX_FRAME_SIZE = 16 * 1024 * 1024


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class ScrcpySession:
    """一台设备上的一次 scrcpy-server 进程与两条 socket。"""

    serial: str
    process: asyncio.subprocess.Process
    video_reader: asyncio.StreamReader
    video_writer: asyncio.StreamWriter
    control_reader: asyncio.StreamReader
    control_writer: asyncio.StreamWriter
    tcp_port: int
    scid: int
    max_fps: int = 60
    max_size: int = 1600
    bit_rate: int = 8_000_000
    started_at: float = field(default_factory=time.time)
    video_width: int = 0
    video_height: int = 0
    codec_id: int = CODEC_ID_H264
    codec_string: str = "avc1.42001E"
    uhid_keyboard: bool = False
    control_available: bool = True
    closed: bool = False
    _cleaned_up: bool = False
    reader_task: asyncio.Task | None = None
    control_task: asyncio.Task | None = None
    stdout_task: asyncio.Task | None = None
    stderr_task: asyncio.Task | None = None
    last_frame_at: float = 0.0
    frames: int = 0

    def send_control(self, payload: bytes) -> None:
        """向控制 socket 写入一条消息（非阻塞，受 asyncio 写缓冲背压控制）。"""
        if self.closed or self.control_writer.is_closing():
            raise ApiError(ErrorCode.STREAM_UNAVAILABLE, "scrcpy 控制通道已关闭")
        self.control_writer.write(payload)

    async def close(self) -> None:
        self.closed = True
        current = asyncio.current_task()
        for task in (self.reader_task, self.control_task, self.stdout_task, self.stderr_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
        for writer in (self.control_writer, self.video_writer):
            with contextlib.suppress(Exception):
                writer.close()
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.process.wait(), timeout=3.0)


class ScrcpyManager:
    """scrcpy 会话管理 + 推流编排。"""

    def __init__(self, settings: Settings, adb: AdbClient, monitor: DeviceMonitor, streams: StreamHub) -> None:
        self.settings = settings
        self.adb = adb
        self.monitor = monitor
        self.streams = streams
        self.sessions: dict[str, ScrcpySession] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._jpeg_tasks: dict[str, asyncio.Task] = {}
        self._idle_tasks: dict[str, asyncio.Task] = {}
        self._housekeeping: asyncio.Task | None = None
        self._running = False
        self._mock_tasks: dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._housekeeping = asyncio.create_task(self._housekeeping_loop())

    async def stop(self) -> None:
        self._running = False
        if self._housekeeping is not None:
            self._housekeeping.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._housekeeping
            self._housekeeping = None
        for serial in list(self.sessions):
            await self.stop_session(serial)
        for serial in list(self._jpeg_tasks):
            await self.stop_stream(serial)
        for serial in list(self._mock_tasks):
            await self.stop_stream(serial)

    # ------------------------------------------------------------------ 查询
    def get_session(self, serial: str) -> ScrcpySession | None:
        session = self.sessions.get(serial)
        if session is not None and not session.closed:
            return session
        return None

    def status(self, serial: str) -> dict[str, Any]:
        session = self.get_session(serial)
        return {
            "active": session is not None or serial in self._jpeg_tasks or serial in self._mock_tasks,
            "mode": "scrcpy" if session else "jpeg" if serial in self._jpeg_tasks else "mock" if serial in self._mock_tasks else "none",
            "fps": self.monitor.get(serial).stream_fps if self.monitor.get(serial) else 0.0,
        }

    # ------------------------------------------------------------------ 启动推流
    async def start_stream(
        self,
        serial: str,
        *,
        max_fps: int | None = None,
        max_size: int | None = None,
        bit_rate: int | None = None,
    ) -> str:
        """确保该设备有一条按目标参数运行的推流通道，返回 ``scrcpy`` / ``jpeg`` / ``mock``。"""
        device = self.monitor.require_device(serial)
        if self.settings.mock:
            self._start_mock(serial, device.width or 540, device.height or 1170)
            return "mock"
        eff_fps = self.settings.max_fps if max_fps is None else max(1, min(120, int(max_fps)))
        eff_size = self.settings.max_size if max_size is None else max(0, int(max_size))
        eff_bitrate = self.settings.bit_rate if bit_rate is None else max(100_000, int(bit_rate))
        desired = (eff_fps, eff_size, eff_bitrate)

        lock = self._start_locks.setdefault(serial, asyncio.Lock())
        async with lock:
            idle_task = self._idle_tasks.pop(serial, None)
            if idle_task is not None:
                idle_task.cancel()
            session = self.get_session(serial)
            if session is not None:
                if (session.max_fps, session.max_size, session.bit_rate) == desired:
                    return "scrcpy"
                logger.info(
                    "重新配置 scrcpy 推流（%s）：(%s, %s, %s) -> %s",
                    serial,
                    session.max_fps,
                    session.max_size,
                    session.bit_rate,
                    desired,
                )
                await self.stop_session(serial)
            try:
                await self._start_scrcpy(
                    serial,
                    max_fps=eff_fps,
                    max_size=eff_size,
                    bit_rate=eff_bitrate,
                )
                stale_jpeg = self._jpeg_tasks.pop(serial, None)
                if stale_jpeg is not None:
                    stale_jpeg.cancel()
                return "scrcpy"
            except (ApiError, AdbError, OSError, asyncio.TimeoutError) as exc:
                logger.warning("scrcpy 启动失败（%s）：%s", serial, exc)
                if self.settings.jpeg_fallback:
                    self._start_jpeg(serial)
                    return "jpeg"
                raise ApiError(ErrorCode.STREAM_UNAVAILABLE, f"视频流不可用：{exc}") from exc

    async def stop_stream(self, serial: str) -> None:
        await self.stop_session(serial)
        task = self._jpeg_tasks.pop(serial, None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        mock_task = self._mock_tasks.pop(serial, None)
        if mock_task is not None:
            mock_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await mock_task
        self.streams.mark_inactive(serial)

    # ------------------------------------------------------------------ scrcpy
    async def _push_server(self, serial: str) -> None:
        server = self.settings.scrcpy_server_path
        if server is None or not server.is_file():
            raise ApiError(ErrorCode.SCRCPY_UNAVAILABLE, "未找到 scrcpy-server 文件，请放入 backend/bin/ 或安装 scrcpy")
        result = await self.adb.run(["push", str(server), REMOTE_SERVER_PATH], serial=serial, timeout=30.0)
        if result.returncode != 0:
            raise ApiError(ErrorCode.SCRCPY_UNAVAILABLE, f"推送 scrcpy-server 失败：{result.err_text}")
        # 部分设备 /data/local/tmp 权限异常，补齐可读权限（best-effort）
        with contextlib.suppress(AdbError, OSError):
            await self.adb.shell(serial, f"chmod 644 {REMOTE_SERVER_PATH}")

    def _server_command(
        self,
        serial: str,
        *,
        max_fps: int | None = None,
        max_size: int | None = None,
        bit_rate: int | None = None,
    ) -> tuple[list[str], int]:
        eff_fps = self.settings.max_fps if max_fps is None else max_fps
        eff_size = self.settings.max_size if max_size is None else max_size
        eff_bitrate = self.settings.bit_rate if bit_rate is None else bit_rate
        scid = (uuid.uuid4().int & 0x7FFFFFFF) or 1
        major = scrcpy_major_version(self.settings.scrcpy_version)
        meta_opt = "send_stream_meta=true" if major >= 4 else "send_codec_meta=true"
        options = [
            f"scid={scid:08x}",
            "log_level=info",
            "video=true",
            "audio=false",
            "control=true",
            "tunnel_forward=true",
            "send_frame_meta=true",
            "send_dummy_byte=true",
            "send_device_meta=true",
            meta_opt,
            f"max_size={eff_size}",
            f"max_fps={eff_fps}",
            f"video_bit_rate={eff_bitrate}",
            "video_codec_options=i-frame-interval=2",
            "power_on=false",
            "cleanup=true",
            "video_codec=h264",
        ]
        shell_line = (
            f"CLASSPATH={REMOTE_SERVER_PATH} app_process / com.genymobile.scrcpy.Server "
            f"{self.settings.scrcpy_version} " + " ".join(options)
        )
        cmd = [self.adb.adb_path or "adb", "-s", serial, "shell", shell_line]
        return cmd, scid

    async def _start_scrcpy(
        self,
        serial: str,
        *,
        max_fps: int | None = None,
        max_size: int | None = None,
        bit_rate: int | None = None,
    ) -> ScrcpySession:
        assert self.adb.adb_path is not None or self.settings.mock is False
        eff_fps = self.settings.max_fps if max_fps is None else max_fps
        eff_size = self.settings.max_size if max_size is None else max_size
        eff_bitrate = self.settings.bit_rate if bit_rate is None else bit_rate
        await self._push_server(serial)
        port = _pick_free_port()
        cmd, scid = self._server_command(
            serial, max_fps=eff_fps, max_size=eff_size, bit_rate=eff_bitrate
        )
        remote_socket = f"localabstract:scrcpy_{scid:08x}"
        forward = await self.adb.run(
            ["forward", f"tcp:{port}", remote_socket], serial=serial, timeout=10.0
        )
        if forward.returncode != 0:
            raise ApiError(ErrorCode.STREAM_UNAVAILABLE, f"adb forward 失败：{forward.err_text}")
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **hidden_subprocess_kwargs(),
            )
        except OSError as exc:
            await self.adb.run(["forward", "--remove", f"tcp:{port}"], serial=serial)
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, f"无法启动 scrcpy-server：{exc}") from exc

        try:
            video_reader, video_writer, control_reader, control_writer, dummy_byte = await self._connect_sockets(
                port, process
            )
            session = ScrcpySession(
                serial=serial,
                process=process,
                video_reader=video_reader,
                video_writer=video_writer,
                control_reader=control_reader,
                control_writer=control_writer,
                tcp_port=port,
                scid=scid,
                max_fps=eff_fps,
                max_size=eff_size,
                bit_rate=eff_bitrate,
                uhid_keyboard=False,
            )
            width, height, codec_id, codec_string, _ = await self._read_video_preamble(
                session, dummy_byte
            )
            session.video_width = width
            session.video_height = height
            session.codec_id = codec_id
            session.codec_string = codec_string
            session.uhid_keyboard = self._init_uhid_keyboard(session)
            self.sessions[serial] = session
            session.reader_task = asyncio.create_task(self._read_video_loop(session))
            session.control_task = asyncio.create_task(self._drain_control(session))
            session.stdout_task = asyncio.create_task(self._drain_pipe(session.process.stdout, session.serial, "out"))
            session.stderr_task = asyncio.create_task(self._drain_pipe(session.process.stderr, session.serial, "err"))
            self.monitor.set_capabilities(serial, touch_inject=True, uhid_keyboard=session.uhid_keyboard)
            self.monitor.set_stream_state(serial, active=True, fps=0.0, codec=codec_name(codec_id))
            self.streams.publish_config(
                serial, VideoConfig(width=width, height=height, codec="h264", codec_string=codec_string)
            )
            logger.info(
                "scrcpy 已启动：%s（%sx%s, %s, max_fps=%s, max_size=%s, bitrate=%s, port=%s）",
                serial,
                width,
                height,
                codec_name(codec_id),
                eff_fps,
                eff_size,
                eff_bitrate,
                port,
            )
            return session
        except Exception as exc:
            with contextlib.suppress(Exception):
                process.kill()
            await self.adb.run(["forward", "--remove", f"tcp:{port}"], serial=serial)
            reason = ""
            if process.stderr is not None:
                with contextlib.suppress(Exception):
                    reason = (await asyncio.wait_for(process.stderr.read(), timeout=1.0)).decode(
                        "utf-8", errors="replace"
                    )[:500]
            logger.warning("scrcpy 启动失败（%s）：%s %s", serial, exc, reason)
            raise ApiError(ErrorCode.STREAM_UNAVAILABLE, f"scrcpy 启动失败：{exc} {reason}".strip()) from exc

    async def _connect_sockets(
        self, port: int, process: asyncio.subprocess.Process | None = None
    ) -> tuple[
        asyncio.StreamReader,
        asyncio.StreamWriter,
        asyncio.StreamReader,
        asyncio.StreamWriter,
        bytes,
    ]:
        """等待 scrcpy-server 监听并连接第 1 个视频 socket（读出首字节占位验证）和第 2 个控制 socket。"""
        deadline = time.monotonic() + CONNECT_TIMEOUT
        video_reader: asyncio.StreamReader | None = None
        video_writer: asyncio.StreamWriter | None = None
        last_error: Exception | None = None
        dummy = b""
        while time.monotonic() < deadline:
            if process is not None and process.returncode is not None:
                raise ApiError(ErrorCode.STREAM_UNAVAILABLE, f"scrcpy-server 提前退出（rc={process.returncode}）")
            try:
                if video_reader is None:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", port), timeout=2.0
                    )
                    try:
                        # adb forward 会在手机侧监听前先接受 TCP 并立即 EOF，必须读到首字节才算握手成功
                        dummy = await asyncio.wait_for(reader.readexactly(1), timeout=2.0)
                    except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as exc:
                        last_error = exc
                        writer.close()
                        await asyncio.sleep(0.15)
                        continue
                    video_reader = reader
                    video_writer = writer
                    continue
                control_reader, control_writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", port), timeout=2.0
                )
                assert video_writer is not None
                return video_reader, video_writer, control_reader, control_writer, dummy
            except (asyncio.TimeoutError, OSError) as exc:
                last_error = exc
                await asyncio.sleep(0.15)
        if video_writer is not None:
            with contextlib.suppress(Exception):
                video_writer.close()
        raise ApiError(ErrorCode.STREAM_UNAVAILABLE, f"连接 scrcpy socket 超时：{last_error}")

    async def _read_video_preamble(
        self, session: ScrcpySession, dummy: bytes = b"\x00"
    ) -> tuple[int, int, int, str, int]:
        """读取设备名与 codec meta，兼容 scrcpy 2.x/3.x 与 4.x 会话包格式。"""
        reader = session.video_reader
        stash = b"" if dummy == b"\x00" else dummy
        name_len = 64 - len(stash)
        name = stash + await asyncio.wait_for(reader.readexactly(name_len), timeout=8.0)
        del name

        major = scrcpy_major_version(self.settings.scrcpy_version)
        if major >= 4:
            codec_id = decode_v4_codec_id(
                await asyncio.wait_for(reader.readexactly(V4_CODEC_META_SIZE), timeout=8.0)
            )
            kind, width, height, _, _ = decode_v4_packet_header(
                await asyncio.wait_for(reader.readexactly(FRAME_META_SIZE), timeout=8.0)
            )
            if kind != "session":
                raise ApiError(ErrorCode.STREAM_UNAVAILABLE, "scrcpy 4.x 未按预期发送初始会话尺寸包")
        else:
            meta = await asyncio.wait_for(reader.readexactly(CODEC_META_SIZE), timeout=8.0)
            codec_id, width, height = decode_codec_meta(meta)

        if not (0 < width <= 16384 and 0 < height <= 16384):
            raise ApiError(ErrorCode.STREAM_UNAVAILABLE, "scrcpy 视频参数异常（codec meta 解析失败）")
        return width, height, codec_id, avc_codec_string(b""), self.settings.bit_rate

    async def _read_video_loop(self, session: ScrcpySession) -> None:
        reader = session.video_reader
        major = scrcpy_major_version(self.settings.scrcpy_version)
        config = VideoConfig(
            width=session.video_width,
            height=session.video_height,
            codec="h264",
            codec_string=session.codec_string,
        )
        try:
            while True:
                meta = await reader.readexactly(FRAME_META_SIZE)
                if major >= 4:
                    kind, val1, val2, is_config, is_keyframe = decode_v4_packet_header(meta)
                    if kind == "session":
                        # 屏幕旋转或分屏调整时收到新会话分辨率
                        session.video_width = val1
                        session.video_height = val2
                        config.width = val1
                        config.height = val2
                        self.streams.publish_config(session.serial, config)
                        continue
                    pts_us, size = val1, val2
                else:
                    pts_us, is_config, is_keyframe, size = decode_frame_meta(meta)
                if size <= 0 or size > MAX_FRAME_SIZE:
                    logger.warning("丢弃异常帧（serial=%s, size=%s）", session.serial, size)
                    continue
                payload = await reader.readexactly(size)
                session.frames += 1
                session.last_frame_at = time.monotonic()
                if is_config:
                    codec_string = avc_codec_string(payload, default=config.codec_string)
                    config.codec_string = codec_string
                    session.codec_string = codec_string
                    self.streams.publish_config(session.serial, config, pts_us)
                self.streams.publish_video(
                    session.serial,
                    payload,
                    pts_us=pts_us,
                    keyframe=is_keyframe or is_config,
                    codec_config=is_config,
                    config=config,
                )
        except asyncio.CancelledError:
            pass
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            logger.info("视频流连接关闭（%s, frames=%s）：%s", session.serial, session.frames, type(exc).__name__)
        except Exception as exc:  # pragma: no cover - 守护读循环
            logger.warning("视频读循环异常（%s）：%s", session.serial, exc)
        finally:
            await self._on_session_lost(session)

    async def _drain_control(self, session: ScrcpySession) -> None:
        """持续读取设备侧回传的控制通道数据（如剪贴板/UHID ACK），防止缓冲区阻塞或引用失效。"""
        try:
            while True:
                data = await session.control_reader.read(4096)
                if not data:
                    break
        except (asyncio.CancelledError, OSError):
            return

    async def _drain_pipe(
        self, stream: asyncio.StreamReader | None, serial: str, tag: str
    ) -> None:
        if stream is None:
            return
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    if "[server] ERROR" in text or "Exception" in text:
                        logger.warning("scrcpy[%s:%s]: %s", serial, tag, text)
                    else:
                        logger.debug("scrcpy[%s:%s]: %s", serial, tag, text)
        except (asyncio.CancelledError, Exception):
            return

    async def _on_session_lost(self, session: ScrcpySession) -> None:
        serial = session.serial
        intentional = session.closed
        if self.sessions.get(serial) is session:
            self.sessions.pop(serial, None)
        await self._cleanup_session(session)
        # 若已被新会话取代，保留新会话状态与配置缓存，避免并发收尾覆盖
        if self.sessions.get(serial) is not None:
            return
        self.monitor.set_capabilities(serial, touch_inject=False, uhid_keyboard=False)
        self.streams.mark_inactive(serial)
        if not intentional and self.streams.has_subscribers(serial) and self.settings.jpeg_fallback:
            logger.info("scrcpy 中断，切换 JPEG 兜底：%s", serial)
            self._start_jpeg(serial)
        else:
            self.monitor.set_stream_state(serial, active=False, fps=0.0, codec="h264")

    def _init_uhid_keyboard(self, session: ScrcpySession) -> bool:
        """向 scrcpy 控制通道注册虚拟 UHID 物理键盘（Android 9+ 支持）。"""
        device = self.monitor.get(session.serial)
        if device is not None and device.sdk and device.sdk < 28:
            return False
        major = scrcpy_major_version(self.settings.scrcpy_version)
        try:
            session.send_control(
                ControlMessage.uhid_create(
                    1,
                    name="uphone-kbd",
                    include_usb_ids=(major >= 3),
                )
            )
            return True
        except (ApiError, OSError) as exc:
            logger.debug("注册 UHID 键盘失败（%s）：%s", session.serial, exc)
            return False

    async def _cleanup_session(self, session: ScrcpySession) -> None:
        if session._cleaned_up:
            return
        session._cleaned_up = True
        await session.close()
        with contextlib.suppress(Exception):
            await self.adb.run(["forward", "--remove", f"tcp:{session.tcp_port}"], serial=session.serial, timeout=5.0)

    async def stop_session(self, serial: str) -> None:
        session = self.sessions.pop(serial, None)
        if session is None:
            return
        await self._cleanup_session(session)
        current = asyncio.current_task()
        if session.reader_task is not None and session.reader_task is not current:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(session.reader_task, timeout=2.0)
        if self.sessions.get(serial) is None:
            self.streams.mark_inactive(serial)

    # ------------------------------------------------------------------ JPEG 兜底
    def _start_jpeg(self, serial: str) -> None:
        if serial in self._jpeg_tasks:
            return
        self._jpeg_tasks[serial] = asyncio.create_task(self._jpeg_loop(serial))
        self.monitor.set_stream_state(serial, active=True, fps=self.settings.jpeg_fps, codec="jpeg")

    async def _jpeg_loop(self, serial: str) -> None:
        interval = 1.0 / max(0.2, self.settings.jpeg_fps)
        try:
            while True:
                if self.streams.subscriber_count(serial) == 0:
                    await asyncio.sleep(interval)
                    continue
                started = time.monotonic()
                try:
                    png = await self.adb.exec_out(serial, "screencap -p", timeout=10.0)
                    jpeg = _png_to_jpeg(png)
                    if jpeg:
                        self.streams.publish_jpeg(serial, jpeg, int(time.time() * 1_000_000))
                except (AdbError, OSError) as exc:
                    logger.debug("JPEG 兜底截图失败（%s）：%s", serial, exc)
                elapsed = time.monotonic() - started
                await asyncio.sleep(max(0.05, interval - elapsed))
        except asyncio.CancelledError:
            return

    # ------------------------------------------------------------------ Mock
    def _start_mock(self, serial: str, width: int, height: int) -> None:
        if serial in self._mock_tasks:
            return
        self._mock_tasks[serial] = asyncio.create_task(self._mock_loop(serial, width, height))

    async def _mock_loop(self, serial: str, width: int, height: int) -> None:
        from .mock import render_mock_jpeg

        cfg = VideoConfig(width=width, height=height, codec="h264", codec_string="avc1.42001E")
        self.streams.publish_config(serial, cfg)
        interval = 1.0 / 10.0
        frame = 0
        try:
            while True:
                jpeg = render_mock_jpeg(width, height, frame)
                if jpeg:
                    self.streams.publish_jpeg(serial, jpeg, int(time.time() * 1_000_000))
                frame += 1
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return

    # ------------------------------------------------------------------ 空闲回收
    async def pause_idle_streams(self, *, force: bool = False, serial: str | None = None) -> list[str]:
        """立即暂停无观看端（或 force=True 时全部/指定设备）的手机推流，降低发热与 USB 带宽占用。"""
        all_candidates = sorted(
            set(self.sessions) | set(self._jpeg_tasks) | set(self._mock_tasks) | set(self._idle_tasks)
        )
        candidates = [s for s in all_candidates if s == serial] if serial else all_candidates
        paused: list[str] = []
        for target in candidates:
            if not force and self.streams.subscriber_count(target) > 0:
                continue
            idle_task = self._idle_tasks.pop(target, None)
            if idle_task is not None and not idle_task.done():
                idle_task.cancel()
            has_active = (
                target in self.sessions
                or target in self._jpeg_tasks
                or target in self._mock_tasks
            )
            if has_active:
                await self.stop_stream(target)
                paused.append(target)
        if paused:
            logger.info("已立即暂停后台手机推流：%s", ", ".join(paused))
        return paused

    def schedule_idle_stop(self, serial: str, grace: float = IDLE_GRACE) -> None:
        """最后一个观看端离开后延迟回收会话，避免频繁重启。"""
        existing = self._idle_tasks.pop(serial, None)
        if existing is not None:
            existing.cancel()

        async def _reap() -> None:
            try:
                await asyncio.sleep(grace)
                if self.streams.subscriber_count(serial) == 0:
                    logger.info("推流空闲回收：%s", serial)
                    await self.stop_stream(serial)
            except asyncio.CancelledError:
                return
            finally:
                self._idle_tasks.pop(serial, None)

        self._idle_tasks[serial] = asyncio.create_task(_reap())

    async def _housekeeping_loop(self) -> None:
        while self._running:
            try:
                for serial, session in list(self.sessions.items()):
                    device = self.monitor.get(serial)
                    if device is None or device.usb_state != "device":
                        logger.info("设备已离线，停止推流：%s", serial)
                        await self.stop_session(serial)
                        continue
                    if session.closed and self.sessions.get(serial) is session:
                        self.sessions.pop(serial, None)
                for serial in list(self._jpeg_tasks):
                    device = self.monitor.get(serial)
                    if device is None or device.usb_state != "device":
                        await self.stop_stream(serial)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover
                logger.debug("推流巡检异常：%s", exc)
            await asyncio.sleep(2.0)


def _png_to_jpeg(png: bytes, quality: int = 70) -> bytes | None:
    """把 screencap 的 PNG 转成 JPEG；缺少 Pillow 时原样返回 PNG（浏览器可嗅探）。"""
    if not png.startswith(b"\x89PNG"):
        return None
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(png)) as image:
            rgb = image.convert("RGB")
            buffer = io.BytesIO()
            rgb.save(buffer, format="JPEG", quality=quality)
            return buffer.getvalue()
    except Exception:
        return png