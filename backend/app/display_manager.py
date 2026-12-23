"""有线扩展副屏流广播中心（DisplayHub）与会话管理器（ExtendDisplayManager）。

职责边界：
- :class:`DisplayHub`：管理 ``/ws/display/stream`` 订阅者队列、复用 10 字节大端头二进制帧，
  缓存最新 ``0x01`` 配置帧与最新含 SPS/PPS 关键帧，并维护最近 1 秒实时 FPS；
- :class:`ExtendDisplayManager`：管理单个有线副屏会话的完整生命周期，包括参数校验、
  FFmpeg 抓屏与 ``ddagrab → gdigrab`` 自动降级、``adb reverse`` USB 隧道建立与清理、
  ``am start`` 拉起平板浏览器、Token 安全鉴权与触控事件转发。
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import secrets
import shlex
import sys
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .adb import hidden_subprocess_kwargs
from .config import Settings, _bundle_dirs
from .display_capture import (
    PREFERRED_H264_ENCODERS,
    PREFERRED_HEVC_ENCODERS,
    SUPPORTED_CAPTURE_MODES,
    SUPPORTED_CHROMA_MODES,
    SUPPORTED_ENCODERS,
    SUPPORTED_SHARPEN_MODES,
    SUPPORTED_VIDEO_CODECS,
    AnnexBSplitter,
    build_ffmpeg_capture_cmd,
    compute_output_size,
    encoder_codec,
    encoder_supports_444,
    find_ffmpeg,
    probe_encoders,
)
from .errors import ApiError, ErrorCode
from .mock import _1PX_JPEG
from .scrcpy_protocol import (
    FLAG_CODEC_CONFIG,
    FLAG_KEYFRAME,
    MSG_CONFIG,
    MSG_HEVC,
    MSG_JPEG,
    MSG_VIDEO,
    avc_codec_string,
    encode_frame,
    hevc_codec_string,
)
from .system_info import HostTelemetrySampler

logger = logging.getLogger(__name__)

_DDAGRAB_FALLBACK_WINDOW_SEC = 2.5
_MIN_FPS = 15
_MAX_FPS = 240
_MIN_BITRATE = 1_000_000
_MAX_BITRATE = 50_000_000
_MIN_MAX_WIDTH = 0
_MAX_MAX_WIDTH = 7680
AUTO_VIRTUAL_MONITOR_ID = "auto-virtual"
_VIRTUAL_MOUNT_TIMEOUT_SEC = 3.5
_VIRTUAL_MOUNT_POLL_SEC = 0.2
_BUNDLED_DISPLAY_APK_VERSION_CODE = 7
_APK_VERSION_CODE_RE = re.compile(r"\bversionCode=(\d+)\b")


@dataclass(slots=True)
class DisplaySessionConfig:
    """有线扩展副屏启动配置。"""

    monitor_id: str
    serial: str | None = None
    fps: int = 60
    max_width: int = 1920
    bit_rate: int = 12_000_000
    encoder: str = "auto"
    capture_mode: str = "auto"
    touch_enabled: bool = True
    auto_manage_virtual: bool | None = None
    video_codec: str = "h264"
    chroma: str = "420"
    sharpen: str = "off"


def _extract_sps_pps_nals(annexb_payload: bytes, *, codec: str = "h264") -> bytes:
    """从 H.264 / HEVC Annex-B 载荷中提取参数集 NAL 单元（保留起始码）。

    - H.264: SPS(7) / PPS(8)
    - HEVC:  VPS(32) / SPS(33) / PPS(34)
    """
    data = annexb_payload or b""
    starts: list[tuple[int, int]] = []
    pos = 0
    min_start = 0
    total = len(data)
    while pos < total:
        idx = data.find(b"\x00\x00\x01", pos)
        if idx == -1:
            break
        if idx > min_start and data[idx - 1] == 0:
            starts.append((idx - 1, 4))
        else:
            starts.append((idx, 3))
        pos = idx + 3
        min_start = pos

    is_hevc = codec == "hevc"
    parts: list[bytes] = []
    for i, (sc_pos, sc_len) in enumerate(starts):
        end_pos = starts[i + 1][0] if i + 1 < len(starts) else total
        if sc_pos + sc_len < end_pos:
            if is_hevc:
                nal_type = (data[sc_pos + sc_len] >> 1) & 0x3F
                if nal_type in (32, 33, 34):
                    parts.append(data[sc_pos:end_pos])
            else:
                nal_type = data[sc_pos + sc_len] & 0x1F
                if nal_type in (7, 8):
                    parts.append(data[sc_pos:end_pos])
    return b"".join(parts)


class DisplayHub:
    """单会话副屏二进制帧广播中心。

    - 复用 :func:`app.scrcpy_protocol.encode_frame` 的 10 字节大端头帧协议；
    - 缓存最新 ``0x01`` 配置帧与最新含 SPS/PPS 的关键帧，新订阅者接入立即下发；
    - 队列满时丢弃最旧帧，避免慢客户端反压抓屏编码管道；
    - 统计最近 1 秒视频帧数作为实时 FPS。
    """

    def __init__(self, *, max_queue: int = 24) -> None:
        self.max_queue = max(2, int(max_queue))
        self._subscribers: set[asyncio.Queue[bytes | None]] = set()
        self._config_frame: bytes | None = None
        self._keyframe_frame: bytes | None = None
        self._sps_pps_nals: bytes | None = None
        self._frame_times: deque[float] = deque(maxlen=512)
        self._byte_events: deque[tuple[float, int]] = deque(maxlen=512)

    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def has_subscribers(self) -> bool:
        return bool(self._subscribers)

    def fps(self) -> float:
        now = time.monotonic()
        while self._frame_times and now - self._frame_times[0] > 1.0:
            self._frame_times.popleft()
        return float(len(self._frame_times))

    def bitrate_mbps(self) -> float:
        now = time.monotonic()
        while self._byte_events and now - self._byte_events[0][0] > 1.0:
            self._byte_events.popleft()
        total_bytes = sum(size for _, size in self._byte_events)
        return round((total_bytes * 8.0) / 1_000_000.0, 2)

    def subscribe(self) -> asyncio.Queue[bytes | None]:
        queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=self.max_queue)
        self._subscribers.add(queue)
        if self._config_frame is not None:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(self._config_frame)
        if self._keyframe_frame is not None:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(self._keyframe_frame)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[bytes | None]) -> None:
        self._subscribers.discard(queue)

    def close_subscribers(self) -> None:
        """向所有在线订阅者投递结束哨兵 ``None`` 并清空订阅表。"""
        for queue in list(self._subscribers):
            while queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
        self._subscribers.clear()

    def _broadcast(self, data: bytes) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(data)

    def _tick(self, frame_bytes: int = 0) -> None:
        now = time.monotonic()
        self._frame_times.append(now)
        while self._frame_times and now - self._frame_times[0] > 1.0:
            self._frame_times.popleft()
        if frame_bytes > 0:
            self._byte_events.append((now, frame_bytes))
            while self._byte_events and now - self._byte_events[0][0] > 1.0:
                self._byte_events.popleft()

    def publish_config(self, config_payload: dict[str, Any], *, pts_us: int = 0) -> bytes:
        raw = json.dumps(config_payload, separators=(",", ":")).encode("utf-8")
        frame = encode_frame(MSG_CONFIG, FLAG_CODEC_CONFIG, pts_us, raw)
        self._config_frame = frame
        self._broadcast(frame)
        return frame

    def publish_video(
        self,
        payload: bytes,
        *,
        pts_us: int,
        keyframe: bool,
        codec_config: bool,
        codec: str = "h264",
    ) -> bytes:
        msg_type = MSG_HEVC if codec == "hevc" else MSG_VIDEO
        flags = 0
        if keyframe:
            flags |= FLAG_KEYFRAME
        if codec_config:
            flags |= FLAG_CODEC_CONFIG
            extracted = _extract_sps_pps_nals(payload, codec=codec)
            if extracted:
                self._sps_pps_nals = extracted
        frame = encode_frame(msg_type, flags, pts_us, payload)
        if keyframe and codec_config:
            self._keyframe_frame = frame
        elif keyframe and self._sps_pps_nals:
            # 编码器后续 IDR 未重复参数集时，为晚加入/重连订阅者补齐最新完整关键帧
            self._keyframe_frame = encode_frame(
                msg_type,
                FLAG_KEYFRAME | FLAG_CODEC_CONFIG,
                pts_us,
                self._sps_pps_nals + payload,
            )
        elif codec_config and self._keyframe_frame is None:
            self._keyframe_frame = frame
        self._broadcast(frame)
        self._tick(len(frame))
        return frame

    def publish_jpeg(self, jpeg_bytes: bytes, *, pts_us: int) -> bytes:
        frame = encode_frame(MSG_JPEG, FLAG_KEYFRAME, pts_us, jpeg_bytes)
        self._broadcast(frame)
        self._tick(len(frame))
        return frame

    def reset(self) -> None:
        self._config_frame = None
        self._keyframe_frame = None
        self._sps_pps_nals = None
        self._frame_times.clear()
        self._byte_events.clear()


# ------------------------------------------------------------------ 延迟安全导入
def _enumerate_monitors(*, mock: bool = False) -> list[Any]:
    from .display_monitors import enumerate_monitors

    return enumerate_monitors(mock=mock)


def _get_virtual_display_status(monitors: list[Any] | None = None, *, mock: bool = False) -> Any:
    from .display_monitors import get_virtual_display_status

    return get_virtual_display_status(monitors, mock=mock)


def _set_virtual_display_active(active: bool, *, mock: bool = False) -> dict[str, Any]:
    from .display_monitors import set_virtual_display_active

    return set_virtual_display_active(active, mock=mock)


def _default_display_prefs_path() -> Path:
    """返回有线副屏用户偏好文件的默认落盘路径（位于用户应用数据目录，不污染代码仓库）。"""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "USB Phone Monitor" / "display-prefs.json"
    return Path.home() / ".config" / "usb-phone-monitor" / "display-prefs.json"


def _build_default_injector(*, dry_run: bool = False) -> Any:
    from .display_input import DesktopInputInjector

    return DesktopInputInjector(dry_run=dry_run)


# ------------------------------------------------------------------ Mock 副屏渲染
def _render_mock_display_jpeg(
    width: int,
    height: int,
    *,
    monitor_id: str,
    friendly_name: str,
    frame_index: int,
    touch_enabled: bool,
) -> bytes:
    """使用 Pillow 生成清晰的动态虚拟扩展副屏 JPEG 帧（无 Pillow 时兜底 1px JPEG）。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:  # pragma: no cover
        return _1PX_JPEG

    render_w = max(64, min(int(width), 1280))
    render_h = max(64, int(round(render_w * (max(64, int(height)) / max(64, int(width))))))
    render_w = max(64, render_w & ~1)
    render_h = max(64, render_h & ~1)

    image = Image.new("RGB", (render_w, render_h), (12, 20, 38))
    draw = ImageDraw.Draw(image)

    # 轻量级背景网格，避免逐行绘制占用 CPU
    step = max(32, render_w // 16)
    grid_color = (22, 38, 66)
    for x in range(0, render_w, step):
        draw.line([(x, 0), (x, render_h)], fill=grid_color, width=1)
    for y in range(0, render_h, step):
        draw.line([(0, y), (render_w, y)], fill=grid_color, width=1)

    # 边框高亮
    draw.rectangle([4, 4, render_w - 5, render_h - 5], outline=(56, 189, 248), width=2)

    # 动态扫描指示条，便于肉眼确认画面持续刷新
    bar_left = int(render_w * 0.08)
    bar_right = int(render_w * 0.92)
    bar_top = int(render_h * 0.68)
    bar_bottom = int(render_h * 0.71)
    draw.rectangle([bar_left, bar_top, bar_right, bar_bottom], fill=(30, 41, 59), outline=(71, 85, 105))
    bar_span = max(1, bar_right - bar_left)
    cursor_w = max(24, bar_span // 8)
    offset = (frame_index * max(8, bar_span // 30)) % max(1, bar_span - cursor_w)
    draw.rectangle(
        [bar_left + offset, bar_top + 2, bar_left + offset + cursor_w, bar_bottom - 2],
        fill=(56, 189, 248),
    )

    def _font(size: int) -> Any:
        for candidate in ("consola.ttf", "arial.ttf", "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(candidate, size)
            except Exception:
                continue
        return ImageFont.load_default()

    font_title = _font(max(18, render_w // 26))
    font_sub = _font(max(13, render_w // 44))

    margin_x = int(render_w * 0.08)
    draw.text((margin_x, int(render_h * 0.24)), "EXTEND DISPLAY · VIRTUAL MONITOR", font=font_title, fill=(241, 245, 249))
    draw.text(
        (margin_x, int(render_h * 0.36)),
        f"{friendly_name} ({monitor_id})  |  {width}x{height}",
        font=font_sub,
        fill=(125, 211, 252),
    )
    draw.text(
        (margin_x, int(render_h * 0.45)),
        f"TIME: {time.strftime('%Y-%m-%d %H:%M:%S')}  |  FRAME #{frame_index}",
        font=font_sub,
        fill=(203, 213, 225),
    )
    draw.text(
        (margin_x, int(render_h * 0.54)),
        f"TOUCH CONTROL: {'ENABLED' if touch_enabled else 'DISABLED'}",
        font=font_sub,
        fill=(134, 239, 172) if touch_enabled else (252, 165, 165),
    )

    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=75)
    return buffer.getvalue()


# ------------------------------------------------------------------ 会话管理器
class ExtendDisplayManager:
    """有线扩展副屏会话管理器（FFmpeg 抓屏 + ADB Reverse + 流广播 + 触控转发）。"""

    def __init__(
        self,
        settings: Settings,
        adb: Any,
        *,
        injector: Any | None = None,
        ffmpeg_path: str | None = None,
        bus: Any | None = None,
        monitor: Any | None = None,
        on_before_start: Callable[[], Awaitable[Any]] | None = None,
        prefs_path: Path | None = None,
    ) -> None:
        self.settings = settings
        self.adb = adb
        self._bus = bus
        self._device_monitor = monitor
        self._on_before_start = on_before_start
        self._prefs_path: Path | None = (
            prefs_path
            if prefs_path is not None
            else (None if settings.mock else _default_display_prefs_path())
        )
        self._ffmpeg_explicit = ffmpeg_path
        self._ffmpeg_path: str | None = find_ffmpeg(ffmpeg_path)
        self._hub = DisplayHub()
        self._telemetry = HostTelemetrySampler()
        self._lock = asyncio.Lock()

        if injector is not None:
            self._injector: Any | None = injector
        else:
            try:
                self._injector = _build_default_injector(dry_run=bool(settings.mock))
            except Exception:
                # 允许并行模块尚未就绪时延迟加载
                self._injector = None

        # 运行期会话状态
        self._active: bool = False
        self._session_id: str = ""
        self._token: str = ""
        self._tablet_url: str = ""
        self._monitor: Any | None = None
        self._serial: str | None = None
        self._reverse_active: bool = False
        self._reverse_port: int | None = None
        self._server_port: int = int(settings.port)
        self._target_fps: int = 60
        self._output_width: int = 0
        self._output_height: int = 0
        self._bit_rate: int = 12_000_000
        self._encoder_requested: str = "auto"
        self._encoder_used: str = ""
        self._capture_mode_requested: str = "auto"
        self._capture_used: str = ""
        self._video_codec_requested: str = "h264"
        self._video_codec_used: str = "h264"
        self._chroma_requested: str = "420"
        self._chroma_used: str = "420"
        self._sharpen: str = "off"
        self._touch_enabled: bool = True
        self._last_error: str = ""
        self._codec_string: str = "avc1.42001E"
        self._auto_manage_virtual_display: bool = True
        self._virtual_display_auto_activated: bool = False

        # 插上常用平板自动开启副屏（即插即用）持久化偏好
        self._auto_start_on_plug: bool = False
        self._auto_start_serial: str = ""
        self._auto_start_open_tablet: bool = True
        self._auto_start_fps: int = 120
        self._auto_start_max_width: int = 0
        self._auto_start_bit_rate: int = 20_000_000
        self._auto_start_encoder: str = "auto"
        self._auto_start_capture_mode: str = "auto"
        self._auto_start_video_codec: str = "h264"
        self._auto_start_chroma: str = "420"
        self._auto_start_sharpen: str = "off"
        self._auto_start_touch_enabled: bool = True

        self._known_online_serials: set[str] = set()
        self._auto_start_task: asyncio.Task[None] | None = None

        self._stop_event: asyncio.Event = asyncio.Event()
        self._capture_task: asyncio.Task[None] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._device_watch_task: asyncio.Task[None] | None = None
        self._bus_queue: asyncio.Queue[dict[str, Any]] | None = None

        self._load_prefs()

    # ---------------------------------------------------------------- 偏好持久化
    def _load_prefs(self) -> None:
        if self._prefs_path is None or not self._prefs_path.is_file():
            return
        try:
            raw = json.loads(self._prefs_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            if "autoManageVirtualDisplay" in raw:
                self._auto_manage_virtual_display = bool(raw["autoManageVirtualDisplay"])
            if "autoStartOnPlug" in raw:
                self._auto_start_on_plug = bool(raw["autoStartOnPlug"])
            if isinstance(raw.get("autoStartSerial"), str):
                self._auto_start_serial = raw["autoStartSerial"].strip()
            if "autoStartOpenTablet" in raw:
                self._auto_start_open_tablet = bool(raw["autoStartOpenTablet"])
            if isinstance(raw.get("fps"), int) and _MIN_FPS <= raw["fps"] <= _MAX_FPS:
                self._auto_start_fps = raw["fps"]
            if isinstance(raw.get("maxWidth"), int) and _MIN_MAX_WIDTH <= raw["maxWidth"] <= _MAX_MAX_WIDTH:
                self._auto_start_max_width = raw["maxWidth"]
            if isinstance(raw.get("bitRate"), int) and _MIN_BITRATE <= raw["bitRate"] <= _MAX_BITRATE:
                self._auto_start_bit_rate = raw["bitRate"]
            if isinstance(raw.get("encoder"), str) and (
                raw["encoder"] == "auto" or raw["encoder"] in SUPPORTED_ENCODERS
            ):
                self._auto_start_encoder = raw["encoder"]
            if isinstance(raw.get("captureMode"), str) and (
                raw["captureMode"] == "auto" or raw["captureMode"] in SUPPORTED_CAPTURE_MODES
            ):
                self._auto_start_capture_mode = raw["captureMode"]
            if isinstance(raw.get("videoCodec"), str) and raw["videoCodec"] in SUPPORTED_VIDEO_CODECS:
                self._auto_start_video_codec = raw["videoCodec"]
            if isinstance(raw.get("chroma"), str) and raw["chroma"] in SUPPORTED_CHROMA_MODES:
                self._auto_start_chroma = raw["chroma"]
            if isinstance(raw.get("sharpen"), str) and raw["sharpen"] in SUPPORTED_SHARPEN_MODES:
                self._auto_start_sharpen = raw["sharpen"]
                self._sharpen = raw["sharpen"]
            if "touchEnabled" in raw:
                self._auto_start_touch_enabled = bool(raw["touchEnabled"])
        except Exception as exc:
            logger.debug("读取有线副屏偏好文件失败（已使用默认值）：%s", exc)

    def _save_prefs(self) -> None:
        if self._prefs_path is None:
            return
        payload = {
            "autoManageVirtualDisplay": self._auto_manage_virtual_display,
            "autoStartOnPlug": self._auto_start_on_plug,
            "autoStartSerial": self._auto_start_serial,
            "autoStartOpenTablet": self._auto_start_open_tablet,
            "fps": self._auto_start_fps,
            "maxWidth": self._auto_start_max_width,
            "bitRate": self._auto_start_bit_rate,
            "encoder": self._auto_start_encoder,
            "captureMode": self._auto_start_capture_mode,
            "videoCodec": self._auto_start_video_codec,
            "chroma": self._auto_start_chroma,
            "sharpen": self._auto_start_sharpen,
            "touchEnabled": self._auto_start_touch_enabled,
        }
        try:
            self._prefs_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._prefs_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(self._prefs_path)
        except Exception as exc:
            logger.debug("保存有线副屏偏好文件失败：%s", exc)

    def auto_start_config(self) -> dict[str, Any]:
        return {
            "enabled": self._auto_start_on_plug,
            "serial": self._auto_start_serial,
            "openTablet": self._auto_start_open_tablet,
            "fps": self._auto_start_fps,
            "maxWidth": self._auto_start_max_width,
            "bitRate": self._auto_start_bit_rate,
            "encoder": self._auto_start_encoder,
            "captureMode": self._auto_start_capture_mode,
            "videoCodec": self._auto_start_video_codec,
            "chroma": self._auto_start_chroma,
            "sharpen": self._auto_start_sharpen,
            "touchEnabled": self._auto_start_touch_enabled,
        }

    def update_auto_start_config(
        self,
        *,
        enabled: bool | None = None,
        serial: str | None = None,
        open_tablet: bool | None = None,
        fps: int | None = None,
        max_width: int | None = None,
        bit_rate: int | None = None,
        encoder: str | None = None,
        capture_mode: str | None = None,
        video_codec: str | None = None,
        chroma: str | None = None,
        sharpen: str | None = None,
        touch_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """更新「插上常用平板自动开启有线副屏」配置并落盘保存。"""
        if fps is not None:
            if not (_MIN_FPS <= int(fps) <= _MAX_FPS):
                raise ApiError(ErrorCode.BAD_REQUEST, f"fps 必须在 {_MIN_FPS}..{_MAX_FPS} 之间")
            self._auto_start_fps = int(fps)
        if max_width is not None:
            if not (_MIN_MAX_WIDTH <= int(max_width) <= _MAX_MAX_WIDTH):
                raise ApiError(ErrorCode.BAD_REQUEST, f"maxWidth 必须在 {_MIN_MAX_WIDTH}..{_MAX_MAX_WIDTH} 之间")
            self._auto_start_max_width = int(max_width)
        if bit_rate is not None:
            if not (_MIN_BITRATE <= int(bit_rate) <= _MAX_BITRATE):
                raise ApiError(ErrorCode.BAD_REQUEST, f"bitRate 必须在 {_MIN_BITRATE}..{_MAX_BITRATE} 之间")
            self._auto_start_bit_rate = int(bit_rate)
        if encoder is not None:
            if encoder != "auto" and encoder not in SUPPORTED_ENCODERS:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的编码器：{encoder}")
            self._auto_start_encoder = encoder
        if capture_mode is not None:
            if capture_mode != "auto" and capture_mode not in SUPPORTED_CAPTURE_MODES:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的抓屏模式：{capture_mode}")
            self._auto_start_capture_mode = capture_mode
        if video_codec is not None:
            if video_codec not in SUPPORTED_VIDEO_CODECS:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的视频编码格式：{video_codec}")
            self._auto_start_video_codec = video_codec
        if chroma is not None:
            if chroma not in SUPPORTED_CHROMA_MODES:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的色彩采样模式：{chroma}")
            self._auto_start_chroma = chroma
        if sharpen is not None:
            if sharpen not in SUPPORTED_SHARPEN_MODES:
                raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的文字锐化档位：{sharpen}")
            self._auto_start_sharpen = sharpen
        if touch_enabled is not None:
            self._auto_start_touch_enabled = bool(touch_enabled)
        if open_tablet is not None:
            self._auto_start_open_tablet = bool(open_tablet)
        if serial is not None:
            self._auto_start_serial = serial.strip()
        if enabled is not None:
            self._auto_start_on_plug = bool(enabled)
        self._save_prefs()
        return self.auto_start_config()

    # ---------------------------------------------------------------- 生命周期
    async def start(self) -> None:
        """应用启动钩子：预探测 FFmpeg、可用编码器，并监听平板热插拔事件。"""
        if not self._ffmpeg_path:
            self._ffmpeg_path = find_ffmpeg(self._ffmpeg_explicit)
        if self._ffmpeg_path and not self.settings.mock:
            with contextlib.suppress(Exception):
                await probe_encoders(self._ffmpeg_path)
        if self._bus is not None and self._device_watch_task is None:
            self._bus_queue = self._bus.subscribe()
            self._device_watch_task = asyncio.create_task(
                self._watch_device_events(),
                name="display-device-watch",
            )
        # 同步启动时已在线的设备；若常用副屏平板已经插着且已开启即插即用，延迟等待 HTTP 就绪后自动开启
        if self._device_monitor is not None:
            with contextlib.suppress(Exception):
                for item in self._device_monitor.device_list():
                    if isinstance(item, dict) and item.get("usbState") == "device" and item.get("serial"):
                        serial = str(item["serial"]).strip()
                        self._known_online_serials.add(serial)
        if (
            self._auto_start_on_plug
            and self._auto_start_serial
            and self._auto_start_serial in self._known_online_serials
            and not self._active
            and (self._auto_start_task is None or self._auto_start_task.done())
        ):
            self._auto_start_task = asyncio.create_task(
                self._trigger_auto_start_for_device(self._auto_start_serial, startup_delay=1.2),
                name=f"display-autostart-{self._auto_start_serial}",
            )

    async def stop(self) -> None:
        """应用退出钩子：停止抓屏、清理 ADB 隧道，并按需自动收起虚拟副屏。"""
        if self._auto_start_task is not None:
            self._auto_start_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._auto_start_task
            self._auto_start_task = None
        if self._device_watch_task is not None:
            self._device_watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._device_watch_task
            self._device_watch_task = None
        if self._bus is not None and self._bus_queue is not None:
            with contextlib.suppress(Exception):
                self._bus.unsubscribe(self._bus_queue)
            self._bus_queue = None

        await self.stop_session()

        # 应用退出时若开启了自动管理且虚拟副屏仍挂在扩展模式，自动收起切回单屏防丢鼠标
        if self._auto_manage_virtual_display and not self.settings.mock:
            await self._collapse_virtual_display_if_active(reason="应用退出")

    async def _watch_device_events(self) -> None:
        """监听 USB 设备热插拔事件：
        - 绑定平板拔线 → 自动停流并收起虚拟副屏；
        - 常用平板新插入并授权就绪 → 按需自动展开虚拟副屏、开启推流并拉起平板全屏。
        """
        queue = self._bus_queue
        if queue is None:
            return
        try:
            while True:
                event = await queue.get()
                if not isinstance(event, dict):
                    continue
                ev_type = str(event.get("type") or "")
                serial = str(event.get("serial") or "").strip()
                if not serial:
                    continue

                if ev_type == "device_disconnected":
                    self._known_online_serials.discard(serial)
                    if self._active and self._serial == serial:
                        logger.info("检测到有线副屏绑定的设备 %s 已断开 USB，自动停止会话并按需收起虚拟副屏", serial)
                        with contextlib.suppress(Exception):
                            await self.stop_session()
                    continue

                if ev_type in {"device_connected", "device_state_changed"}:
                    device_obj = event.get("device") if isinstance(event.get("device"), dict) else {}
                    usb_state = str(device_obj.get("usbState") or "")
                    if usb_state != "device":
                        self._known_online_serials.discard(serial)
                        continue
                    already_online = serial in self._known_online_serials
                    self._known_online_serials.add(serial)
                    if (
                        not already_online
                        and self._auto_start_on_plug
                        and self._auto_start_serial
                        and serial == self._auto_start_serial
                        and not self._active
                    ):
                        if self._auto_start_task is None or self._auto_start_task.done():
                            self._auto_start_task = asyncio.create_task(
                                self._trigger_auto_start_for_device(serial),
                                name=f"display-autostart-{serial}",
                            )
        except asyncio.CancelledError:
            raise

    async def _trigger_auto_start_for_device(self, serial: str, *, startup_delay: float = 0.6) -> None:
        """延迟防抖后自动为常用平板展开虚拟副屏、推流并唤起全屏端。"""
        try:
            if not self.settings.mock and startup_delay > 0:
                await asyncio.sleep(startup_delay)
            if (
                not self._auto_start_on_plug
                or serial != self._auto_start_serial
                or serial not in self._known_online_serials
                or self._active
            ):
                return

            monitors = _enumerate_monitors(mock=bool(self.settings.mock))
            vdd_status = _get_virtual_display_status(monitors, mock=bool(self.settings.mock))
            active_virt = next((m for m in monitors if getattr(m, "is_virtual", False)), None)
            if active_virt is not None:
                target_monitor_id = active_virt.id
            elif getattr(vdd_status, "has_virtual_adapter", False):
                target_monitor_id = AUTO_VIRTUAL_MONITOR_ID
            elif monitors:
                target_monitor_id = monitors[0].id
            else:
                logger.warning("插线自动开启副屏中止：未检测到任何显示器")
                return

            logger.info(
                "检测到常用副屏平板 %s 已插入，自动开启有线副屏（monitor=%s, fps=%s）",
                serial,
                target_monitor_id,
                self._auto_start_fps,
            )
            cfg = DisplaySessionConfig(
                monitor_id=target_monitor_id,
                serial=serial,
                fps=self._auto_start_fps,
                max_width=self._auto_start_max_width,
                bit_rate=self._auto_start_bit_rate,
                encoder=self._auto_start_encoder,
                capture_mode=self._auto_start_capture_mode,
                touch_enabled=self._auto_start_touch_enabled,
                auto_manage_virtual=self._auto_manage_virtual_display,
                video_codec=self._auto_start_video_codec,
                chroma=self._auto_start_chroma,
                sharpen=self._auto_start_sharpen,
            )
            await self.start_session(cfg, server_port=self._server_port or int(self.settings.port))
            if self._auto_start_open_tablet:
                with contextlib.suppress(Exception):
                    await self.open_on_tablet(serial)
            if self._bus is not None:
                self._bus.publish(
                    {
                        "type": "alert",
                        "level": "info",
                        "code": "display_auto_started",
                        "serial": serial,
                        "message": f"检测到常用平板 {serial} 接入，已自动开启有线扩展副屏。",
                        "ts": int(time.time() * 1000),
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("插线自动开启副屏失败（%s）：%s", serial, exc)
            self._last_error = f"插线自动开启副屏失败：{exc}"

    async def _collapse_virtual_display_if_active(self, *, reason: str) -> bool:
        """若当前存在活动虚拟副屏，则无弹窗收起并切回物理屏。"""
        try:
            status = _get_virtual_display_status(mock=bool(self.settings.mock))
            if not getattr(status, "has_active_virtual_monitor", False):
                return False
            res = await asyncio.to_thread(_set_virtual_display_active, False, mock=bool(self.settings.mock))
            logger.info("已自动收起虚拟副屏（原因：%s，方式：%s）", reason, res.get("method", "unknown"))
            return bool(res.get("changed"))
        except Exception as exc:
            logger.warning("自动收起虚拟副屏失败（原因：%s）：%s", reason, exc)
            return False

    async def _wait_for_virtual_monitor(self, timeout_sec: float = _VIRTUAL_MOUNT_TIMEOUT_SEC) -> Any | None:
        """等待 Windows 完成虚拟显示器挂载并返回对应的 MonitorInfo。"""
        deadline = time.monotonic() + max(0.2, float(timeout_sec))
        while True:
            monitors = _enumerate_monitors(mock=bool(self.settings.mock))
            virt = next((m for m in monitors if getattr(m, "is_virtual", False)), None)
            if virt is not None and int(getattr(virt, "width", 0)) >= 640 and int(getattr(virt, "height", 0)) >= 480:
                return virt
            if self.settings.mock or time.monotonic() >= deadline:
                return virt
            await asyncio.sleep(_VIRTUAL_MOUNT_POLL_SEC)

    def set_auto_manage_virtual_display(self, enabled: bool) -> dict[str, Any]:
        """更新「按需自动展开/收起虚拟副屏」偏好并落盘保存。"""
        self._auto_manage_virtual_display = bool(enabled)
        self._save_prefs()
        return {"autoManageVirtualDisplay": self._auto_manage_virtual_display}

    async def set_virtual_display(self, active: bool) -> dict[str, Any]:
        """手动无弹窗展开或收起虚拟副屏。"""
        want_active = bool(active)
        async with self._lock:
            if not want_active and self._active and self._monitor is not None and getattr(self._monitor, "is_virtual", False):
                await self._stop_session_locked(collapse_virtual=False)

            result = await asyncio.to_thread(
                _set_virtual_display_active,
                want_active,
                mock=bool(self.settings.mock),
            )
            if want_active:
                virt = await self._wait_for_virtual_monitor(timeout_sec=2.5)
                if virt is not None:
                    result["active"] = True
                    result["virtualMonitor"] = virt.to_api()
                self._virtual_display_auto_activated = False
            else:
                self._virtual_display_auto_activated = False

        overview = await self.overview()
        result["activeMonitorCount"] = len(overview["monitors"])
        return {"result": result, "overview": overview}

    # ---------------------------------------------------------------- 概览与状态
    def _resolve_ffmpeg(self) -> str | None:
        if self._ffmpeg_path:
            return self._ffmpeg_path
        self._ffmpeg_path = find_ffmpeg(self._ffmpeg_explicit)
        return self._ffmpeg_path

    async def overview(self) -> dict[str, Any]:
        """返回显示器列表、虚拟屏状态、可用编码器、FFmpeg 状态与当前会话快照。"""
        monitors = _enumerate_monitors(mock=bool(self.settings.mock))
        vdd_status = _get_virtual_display_status(monitors, mock=bool(self.settings.mock))
        ffmpeg_path = self._resolve_ffmpeg()

        if self.settings.mock:
            encoders = await probe_encoders(ffmpeg_path) if ffmpeg_path else []
            if not encoders:
                encoders = ["libx264"]
            ffmpeg_available = True
        else:
            encoders = await probe_encoders(ffmpeg_path) if ffmpeg_path else []
            ffmpeg_available = bool(ffmpeg_path)

        return {
            "monitors": [m.to_api() for m in monitors],
            "virtualDisplay": vdd_status.to_api(),
            "encoders": encoders,
            "ffmpegAvailable": ffmpeg_available,
            "autoManageVirtualDisplay": self._auto_manage_virtual_display,
            "autoStart": self.auto_start_config(),
            "session": self.status(),
        }

    def status(self, *, include_secret: bool = False) -> dict[str, Any]:
        """返回副屏会话状态；默认不回传明文 ``token`` / ``tabletUrl``，防无鉴权读取。"""
        payload: dict[str, Any] = {
            "active": self._active,
            "sessionId": self._session_id,
            "monitor": self._monitor.to_api() if self._monitor is not None else None,
            "serial": self._serial,
            "reverseActive": self._reverse_active,
            "fps": round(self._hub.fps(), 1) if self._active else 0.0,
            "targetFps": self._target_fps,
            "outputResolution": {"width": self._output_width, "height": self._output_height},
            "bitRate": self._bit_rate,
            "encoder": self._encoder_requested,
            "encoderUsed": self._encoder_used,
            "captureMode": self._capture_mode_requested,
            "captureUsed": self._capture_used,
            "videoCodec": self._video_codec_requested,
            "videoCodecUsed": self._video_codec_used,
            "chroma": self._chroma_requested,
            "chromaUsed": self._chroma_used,
            "sharpen": self._sharpen,
            "touchEnabled": self._touch_enabled,
            "clients": self._hub.subscriber_count(),
            "lastError": self._last_error,
        }
        if include_secret:
            payload["token"] = self._token
            payload["tabletUrl"] = self._tablet_url
        return payload

    def tablet_access_credentials(self) -> dict[str, str]:
        """仅限主控端经鉴权 POST 请求按需获取当前会话的平板连接链接与令牌。"""
        if not self._active or not self._token:
            raise ApiError(ErrorCode.BAD_REQUEST, "当前没有运行中的有线副屏会话")
        return {
            "token": self._token,
            "tabletUrl": self._tablet_url,
        }

    def telemetry_snapshot(self) -> dict[str, Any]:
        """采集宿主机轻量 CPU / 内存占用与当前副屏实时码率（供平板状态条展示）。"""
        host = self._telemetry.sample()
        return {
            **host,
            "fps": round(self._hub.fps(), 1) if self._active else 0.0,
            "bitrateMbps": self._hub.bitrate_mbps() if self._active else 0.0,
            "encoder": self._encoder_used,
            "videoCodec": self._video_codec_used,
            "chroma": self._chroma_used,
        }

    # ---------------------------------------------------------------- 参数校验
    @staticmethod
    def _validate_config(config: DisplaySessionConfig, server_port: int) -> None:
        if not config.monitor_id or not str(config.monitor_id).strip():
            raise ApiError(ErrorCode.BAD_REQUEST, "monitorId 不能为空")
        if not (_MIN_FPS <= int(config.fps) <= _MAX_FPS):
            raise ApiError(ErrorCode.BAD_REQUEST, f"fps 必须在 {_MIN_FPS}..{_MAX_FPS} 之间")
        if not (_MIN_BITRATE <= int(config.bit_rate) <= _MAX_BITRATE):
            raise ApiError(ErrorCode.BAD_REQUEST, f"bitRate 必须在 {_MIN_BITRATE}..{_MAX_BITRATE} 之间")
        if not (_MIN_MAX_WIDTH <= int(config.max_width) <= _MAX_MAX_WIDTH):
            raise ApiError(ErrorCode.BAD_REQUEST, f"maxWidth 必须在 {_MIN_MAX_WIDTH}..{_MAX_MAX_WIDTH} 之间")
        if config.encoder != "auto" and config.encoder not in SUPPORTED_ENCODERS:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的编码器：{config.encoder}")
        if config.capture_mode != "auto" and config.capture_mode not in SUPPORTED_CAPTURE_MODES:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的抓屏模式：{config.capture_mode}")
        if config.video_codec not in SUPPORTED_VIDEO_CODECS:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的视频编码格式：{config.video_codec}")
        if config.chroma not in SUPPORTED_CHROMA_MODES:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的色彩采样模式：{config.chroma}")
        if config.sharpen not in SUPPORTED_SHARPEN_MODES:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的文字锐化档位：{config.sharpen}")
        if not (1 <= int(server_port) <= 65535):
            raise ApiError(ErrorCode.BAD_REQUEST, f"非法服务端口：{server_port}")

    # ---------------------------------------------------------------- 会话启停
    async def start_session(self, config: DisplaySessionConfig, *, server_port: int) -> dict[str, Any]:
        """启动新的有线扩展副屏会话（会自动关闭旧会话，并在需要时自动展开虚拟副屏）。"""
        self._validate_config(config, server_port)

        async with self._lock:
            self._server_port = int(server_port)
            if config.auto_manage_virtual is not None:
                self._auto_manage_virtual_display = bool(config.auto_manage_virtual)

            # 启动有线副屏前顺手暂停无观看端的后台手机 scrcpy 推流，释放 USB 带宽并降低手机发热
            if self._on_before_start is not None:
                with contextlib.suppress(Exception):
                    await self._on_before_start()

            # 重启/更新参数时不收起虚拟副屏，避免屏幕来回闪烁
            await self._stop_session_locked(collapse_virtual=False)

            activated_virtual_now = False
            reverse_setup_serial: str | None = None
            reverse_setup_port: int | None = None

            try:
                monitors = _enumerate_monitors(mock=bool(self.settings.mock))
                target_monitor: Any | None = None
                if config.monitor_id == AUTO_VIRTUAL_MONITOR_ID:
                    target_monitor = next((m for m in monitors if getattr(m, "is_virtual", False)), None)
                    if target_monitor is None:
                        res = await asyncio.to_thread(
                            _set_virtual_display_active,
                            True,
                            mock=bool(self.settings.mock),
                        )
                        if res.get("changed"):
                            activated_virtual_now = True
                            self._virtual_display_auto_activated = True
                        target_monitor = await self._wait_for_virtual_monitor()
                        if target_monitor is None:
                            raise ApiError(
                                ErrorCode.INTERNAL,
                                "已尝试展开虚拟扩展副屏，但未能在 3.5 秒内检测到虚拟显示器，请检查虚拟显示驱动状态",
                            )
                else:
                    target_monitor = next((m for m in monitors if m.id == config.monitor_id), None)

                if target_monitor is None:
                    raise ApiError(ErrorCode.BAD_REQUEST, f"未找到目标显示器：{config.monitor_id}")

                out_w, out_h = compute_output_size(target_monitor.width, target_monitor.height, config.max_width)
                session_id = uuid.uuid4().hex[:12]
                token = secrets.token_urlsafe(18)
                tablet_url = f"http://127.0.0.1:{int(server_port)}/tablet?token={token}"
                serial = config.serial.strip() if config.serial else None

                ffmpeg_path: str | None = None
                encoder_used = "mock-jpeg"
                video_codec_used = config.video_codec
                chroma_used = config.chroma
                available_encoders: list[str] = []
                if not self.settings.mock:
                    ffmpeg_path = self._resolve_ffmpeg()
                    if not ffmpeg_path:
                        raise ApiError(
                            ErrorCode.STREAM_UNAVAILABLE,
                            "未检测到 FFmpeg，请安装 FFmpeg 或通过环境变量 UPHONE_FFMPEG 指定路径",
                        )
                    available_encoders = await probe_encoders(ffmpeg_path)
                    if config.encoder == "auto":
                        preferred_family = (
                            PREFERRED_HEVC_ENCODERS if config.video_codec == "hevc" else PREFERRED_H264_ENCODERS
                        )
                        matched = [enc for enc in preferred_family if enc in available_encoders]
                        if matched:
                            encoder_used = matched[0]
                        elif config.video_codec == "hevc":
                            # 若当前 FFmpeg 无任何 HEVC 编码器，自动回退到 H.264
                            h264_matched = [enc for enc in PREFERRED_H264_ENCODERS if enc in available_encoders]
                            encoder_used = h264_matched[0] if h264_matched else "libx264"
                        else:
                            encoder_used = available_encoders[0] if available_encoders else "libx264"
                    else:
                        encoder_used = config.encoder
                    video_codec_used = encoder_codec(encoder_used)
                    chroma_used = "444" if (config.chroma == "444" and encoder_supports_444(encoder_used)) else "420"

                reverse_active = False
                reverse_port: int | None = int(server_port)
                if serial:
                    if self.settings.mock:
                        reverse_active = True
                    else:
                        await self._setup_adb_reverse(serial, int(server_port))
                        reverse_active = True
                        reverse_setup_serial = serial
                        reverse_setup_port = int(server_port)

                # 写入新会话状态
                self._hub.reset()
                self._stop_event = asyncio.Event()
                self._active = True
                self._session_id = session_id
                self._token = token
                self._tablet_url = tablet_url
                self._monitor = target_monitor
                self._serial = serial
                self._reverse_active = reverse_active
                self._reverse_port = reverse_port
                self._target_fps = int(config.fps)
                self._output_width = out_w
                self._output_height = out_h
                self._bit_rate = int(config.bit_rate)
                self._encoder_requested = config.encoder
                self._encoder_used = encoder_used
                self._capture_mode_requested = config.capture_mode
                self._capture_used = "mock" if self.settings.mock else (
                    "ddagrab" if config.capture_mode == "auto" else config.capture_mode
                )
                self._video_codec_requested = config.video_codec
                self._video_codec_used = video_codec_used
                self._chroma_requested = config.chroma
                self._chroma_used = chroma_used
                self._sharpen = config.sharpen
                self._touch_enabled = bool(config.touch_enabled)
                self._last_error = ""
                self._codec_string = "hev1.1.6.L120.90" if video_codec_used == "hevc" else "avc1.42001E"

                self._publish_current_config()

                # 顺便把最新参数同步到即插即用预设，确保下次插线沿用相同画质与帧率
                self._auto_start_fps = int(config.fps)
                self._auto_start_max_width = int(config.max_width)
                self._auto_start_bit_rate = int(config.bit_rate)
                self._auto_start_encoder = config.encoder
                self._auto_start_capture_mode = config.capture_mode
                self._auto_start_video_codec = config.video_codec
                self._auto_start_chroma = config.chroma
                self._auto_start_sharpen = config.sharpen
                self._auto_start_touch_enabled = bool(config.touch_enabled)
                self._save_prefs()

                if self.settings.mock:
                    self._capture_task = asyncio.create_task(
                        self._mock_capture_loop(target_monitor, out_w, out_h),
                        name=f"display-mock-{session_id}",
                    )
                else:
                    assert ffmpeg_path is not None
                    modes = ["ddagrab", "gdigrab"] if config.capture_mode == "auto" else [config.capture_mode]
                    can_zero_copy = (
                        (
                            (encoder_used == "h264_nvenc" and chroma_used == "420")
                            or encoder_used == "hevc_nvenc"
                        )
                        and out_w == int(target_monitor.width)
                        and out_h == int(target_monitor.height)
                    )
                    attempts: list[tuple[str, str, bool]] = []
                    for mode in modes:
                        if mode == "ddagrab" and can_zero_copy:
                            attempts.append(("ddagrab", encoder_used, True))
                        attempts.append((mode, encoder_used, False))
                    sw_fallback = "libx265" if video_codec_used == "hevc" else "libx264"
                    if config.encoder == "auto" and encoder_used != sw_fallback and sw_fallback in available_encoders:
                        attempts.append((modes[-1], sw_fallback, False))
                    self._capture_task = asyncio.create_task(
                        self._ffmpeg_capture_loop(
                            ffmpeg_path=ffmpeg_path,
                            monitor=target_monitor,
                            fps=int(config.fps),
                            max_width=int(config.max_width),
                            bit_rate=int(config.bit_rate),
                            chroma=chroma_used,
                            attempts=attempts,
                        ),
                        name=f"display-ffmpeg-{session_id}",
                    )

                return self.status(include_secret=True)
            except BaseException:
                if reverse_setup_serial and reverse_setup_port is not None and not self.settings.mock:
                    with contextlib.suppress(Exception):
                        await self._remove_adb_reverse(reverse_setup_serial, reverse_setup_port)
                if activated_virtual_now:
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(
                            _set_virtual_display_active,
                            False,
                            mock=bool(self.settings.mock),
                        )
                    self._virtual_display_auto_activated = False
                raise

    async def stop_session(self, *, collapse_virtual: bool | None = None) -> dict[str, Any]:
        """停止当前副屏会话，终止 FFmpeg 进程、移除 ADB 隧道，并按需收起虚拟副屏。"""
        async with self._lock:
            await self._stop_session_locked(collapse_virtual=collapse_virtual)
            return self.status()

    async def _stop_session_locked(self, *, collapse_virtual: bool | None = None) -> None:
        was_active = self._active
        used_virtual = bool(self._monitor is not None and getattr(self._monitor, "is_virtual", False))
        auto_activated = self._virtual_display_auto_activated
        self._stop_event.set()

        proc = self._process
        self._process = None
        if proc is not None and proc.returncode is None:
            await self._terminate_process(proc)

        task = self._capture_task
        self._capture_task = None
        if task is not None:
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

        if self._reverse_active and self._reverse_port is not None and self._serial and not self.settings.mock:
            await self._remove_adb_reverse(self._serial, self._reverse_port)

        if was_active:
            self._hub.close_subscribers()

        self._active = False
        self._session_id = ""
        self._token = ""
        self._tablet_url = ""
        self._monitor = None
        self._serial = None
        self._reverse_active = False
        self._reverse_port = None
        self._output_width = 0
        self._output_height = 0
        self._encoder_used = ""
        self._capture_used = ""
        self._video_codec_used = "h264"
        self._chroma_used = "420"
        self._last_error = ""
        self._codec_string = "avc1.42001E"
        self._hub.reset()

        should_collapse = False
        if collapse_virtual is True:
            should_collapse = True
        elif collapse_virtual is None and self._auto_manage_virtual_display:
            if self.settings.mock:
                should_collapse = auto_activated
            else:
                should_collapse = used_virtual or auto_activated

        if should_collapse:
            self._virtual_display_auto_activated = False
            await self._collapse_virtual_display_if_active(reason="副屏会话已停止")

    # ---------------------------------------------------------------- ADB 辅助
    async def _setup_adb_reverse(self, serial: str, port: int) -> None:
        if self.adb is None or not getattr(self.adb, "available", True):
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, "ADB 不可用，无法建立 USB 反向隧道")
        try:
            res = await self.adb.run(["reverse", f"tcp:{port}", f"tcp:{port}"], serial=serial)
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, f"建立 ADB Reverse 失败：{exc}") from exc

        if res.returncode != 0:
            detail = res.err_text or res.text or f"退出码 {res.returncode}"
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, f"建立 ADB Reverse 失败：{detail}")

    async def _remove_adb_reverse(self, serial: str, port: int) -> None:
        if self.adb is None or not getattr(self.adb, "available", True):
            return
        try:
            await self.adb.run(["reverse", "--remove", f"tcp:{port}"], serial=serial)
        except Exception as exc:
            logger.warning("移除 ADB Reverse tcp:%s（%s）失败：%s", port, serial, exc)

    @staticmethod
    def _find_display_apk() -> Path | None:
        for root in _bundle_dirs():
            for rel in ("tools/uphone-display-client.apk", "bin/uphone-display-client.apk"):
                candidate = root / rel
                if candidate.is_file() and candidate.stat().st_size > 0:
                    return candidate
        return None

    async def open_on_tablet(self, serial: str | None = None) -> dict[str, Any]:
        """在 Android 平板上打开副屏全屏页面（优先自动安装并唤起极简原生全屏端，失败则回退系统浏览器）。"""
        if not self._active or not self._tablet_url:
            raise ApiError(ErrorCode.BAD_REQUEST, "当前没有运行中的副屏会话")

        target_serial = (serial or self._serial or "").strip()
        if not target_serial:
            raise ApiError(ErrorCode.BAD_REQUEST, "未指定目标设备 serial")

        if self.settings.mock:
            return {"serial": target_serial, "url": self._tablet_url, "launched": True, "mode": "mock"}

        if self.adb is None or not getattr(self.adb, "available", True):
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, "ADB 不可用，无法拉起平板端")

        # 若此前未对目标设备建立过 reverse，清理旧设备隧道并为目标设备补建
        if (not self._reverse_active or self._serial != target_serial) and self._reverse_port is not None:
            if self._reverse_active and self._serial and self._serial != target_serial:
                await self._remove_adb_reverse(self._serial, self._reverse_port)
            await self._setup_adb_reverse(target_serial, self._reverse_port)
            self._serial = target_serial
            self._reverse_active = True

        # 优先使用极简系统级沉浸全屏客户端 com.uphone.display
        app_pkg = "com.uphone.display"
        app_component = f"{app_pkg}/.MainActivity"
        sep = "&" if "?" in self._tablet_url else "?"
        app_url = f"{self._tablet_url}{sep}app=1&fps={int(self._target_fps)}"
        quoted_app_url = shlex.quote(app_url)
        quoted_tablet_url = shlex.quote(self._tablet_url)

        app_installed = False
        installed_version_code = 0
        with contextlib.suppress(Exception):
            pm_res = await self.adb.run(["shell", "pm", "path", app_pkg], serial=target_serial, timeout=8.0)
            app_installed = pm_res.returncode == 0 and "package:" in pm_res.text

        apk = self._find_display_apk()
        if app_installed and apk is not None:
            with contextlib.suppress(Exception):
                dump_res = await self.adb.run(
                    ["shell", "dumpsys", "package", app_pkg],
                    serial=target_serial,
                    timeout=8.0,
                )
                if dump_res.returncode == 0:
                    match = _APK_VERSION_CODE_RE.search(dump_res.text)
                    if match:
                        installed_version_code = int(match.group(1))

        needs_upgrade = (
            app_installed
            and apk is not None
            and installed_version_code > 0
            and installed_version_code < _BUNDLED_DISPLAY_APK_VERSION_CODE
        )
        if (not app_installed or needs_upgrade) and apk is not None:
            action_label = "自动升级" if needs_upgrade else "自动安装"
            logger.info(
                "平板 %s %s内置全屏端 %s（当前 versionCode=%s -> 目标 %s）：%s",
                target_serial,
                action_label,
                app_pkg,
                installed_version_code,
                _BUNDLED_DISPLAY_APK_VERSION_CODE,
                apk,
            )
            with contextlib.suppress(Exception):
                inst = await self.adb.run(["install", "-r", str(apk)], serial=target_serial, timeout=30.0)
                if inst.returncode == 0:
                    app_installed = True
                elif needs_upgrade and "INCOMPATIBLE" in (inst.err_text + inst.text).upper():
                    logger.info("检测到旧版 %s 签名不一致，卸载后重新安装新版", app_pkg)
                    await self.adb.run(["uninstall", app_pkg], serial=target_serial, timeout=15.0)
                    reinst = await self.adb.run(["install", "-r", str(apk)], serial=target_serial, timeout=30.0)
                    app_installed = reinst.returncode == 0

        # 拉起前先唤醒平板并尝试划掉无密码锁屏，防止息屏状态下拉起 WebView 被系统后台拦截渲染进程
        with contextlib.suppress(Exception):
            await self.adb.run(["shell", "input", "keyevent", "224"], serial=target_serial, timeout=5.0)
            await self.adb.run(["shell", "wm", "dismiss-keyguard"], serial=target_serial, timeout=5.0)
            await asyncio.sleep(0.25)

        if app_installed:
            try:
                res = await self.adb.run(
                    [
                        "shell",
                        "am",
                        "start",
                        "-n",
                        app_component,
                        "-a",
                        "android.intent.action.VIEW",
                        "-d",
                        quoted_app_url,
                    ],
                    serial=target_serial,
                    timeout=10.0,
                )
                if res.returncode == 0 and "Error:" not in res.text and "Exception" not in res.err_text:
                    return {"serial": target_serial, "url": app_url, "launched": True, "mode": "native_app"}
                logger.warning("唤起原生全屏端失败，将回退浏览器：%s", res.err_text or res.text)
            except Exception as exc:
                logger.warning("唤起原生全屏端异常，将回退浏览器：%s", exc)

        try:
            res = await self.adb.run(
                ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", quoted_tablet_url],
                serial=target_serial,
            )
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, f"拉起平板浏览器失败：{exc}") from exc

        if res.returncode != 0:
            detail = res.err_text or res.text or f"退出码 {res.returncode}"
            raise ApiError(ErrorCode.ADB_UNAVAILABLE, f"拉起平板浏览器失败：{detail}")

        return {"serial": target_serial, "url": self._tablet_url, "launched": True, "mode": "browser"}

    # ---------------------------------------------------------------- 触控、锐化与鉴权
    def set_touch_enabled(self, enabled: bool) -> dict[str, Any]:
        """运行时切换平板触控反控开关。"""
        self._touch_enabled = bool(enabled)
        if self._active and self._monitor is not None:
            self._publish_current_config()
        return self.status()

    def set_sharpen(self, sharpen: str) -> dict[str, Any]:
        """运行时实时切换平板端 GPU 文字锐化档位（无需重启推流）。"""
        if sharpen not in SUPPORTED_SHARPEN_MODES:
            raise ApiError(ErrorCode.BAD_REQUEST, f"不支持的文字锐化档位：{sharpen}")
        self._sharpen = sharpen
        self._auto_start_sharpen = sharpen
        self._save_prefs()
        if self._active and self._monitor is not None:
            self._publish_current_config()
        return self.status()

    def validate_token(self, token: str | None) -> bool:
        """使用常量时间比较校验 WebSocket 令牌。"""
        if not self._active or not self._token or not token:
            return False
        return secrets.compare_digest(self._token, str(token))

    def handle_input(self, event: dict[str, Any]) -> dict[str, Any]:
        """转发平板触控/滚轮/快捷键/文本事件到目标显示器。"""
        if not self._active or self._monitor is None:
            return {"ok": False, "ignored": True, "reason": "session_inactive"}
        ev_type = str(event.get("type", "")).lower() if isinstance(event, dict) else ""
        # 「仅观看防误触」模式拦截画布指针与滚轮，但放行侧边工具条主动点击的快捷键与文本输入
        if not self._touch_enabled and ev_type not in {"shortcut", "text"}:
            return {"ok": False, "ignored": True, "reason": "touch_disabled"}

        if self._injector is None:
            try:
                self._injector = _build_default_injector(dry_run=bool(self.settings.mock))
            except Exception as exc:
                raise ApiError(ErrorCode.INTERNAL, f"触控注入模块未就绪：{exc}") from exc

        return self._injector.inject_event(self._monitor, event)

    # ---------------------------------------------------------------- 流订阅
    @property
    def session_stop_event(self) -> asyncio.Event:
        return self._stop_event

    def subscribe(self) -> asyncio.Queue[bytes | None]:
        return self._hub.subscribe()

    def unsubscribe(self, queue: asyncio.Queue[bytes | None]) -> None:
        self._hub.unsubscribe(queue)

    # ---------------------------------------------------------------- 内部采集循环
    def _publish_current_config(self) -> None:
        if self._monitor is None:
            return
        self._hub.publish_config(
            {
                "width": self._output_width,
                "height": self._output_height,
                "codec": self._codec_string,
                "videoCodec": self._video_codec_used,
                "chroma": self._chroma_used,
                "sharpen": self._sharpen,
                "monitorId": self._monitor.id,
                "fps": self._target_fps,
                "touchEnabled": self._touch_enabled,
            }
        )

    async def _mock_capture_loop(self, monitor: Any, out_w: int, out_h: int) -> None:
        """Mock 模式渲染循环：每 ~100ms 推送一帧动态虚拟副屏 JPEG。"""
        frame_index = 0
        start_ns = time.monotonic_ns()
        try:
            while not self._stop_event.is_set():
                jpeg = _render_mock_display_jpeg(
                    out_w,
                    out_h,
                    monitor_id=monitor.id,
                    friendly_name=getattr(monitor, "friendly_name", monitor.id),
                    frame_index=frame_index,
                    touch_enabled=self._touch_enabled,
                )
                pts_us = (time.monotonic_ns() - start_ns) // 1000
                self._hub.publish_jpeg(jpeg, pts_us=pts_us)
                frame_index += 1
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - 防御性捕获
            logger.exception("Mock 副屏渲染循环异常：%s", exc)
            self._last_error = str(exc)

    async def _ffmpeg_capture_loop(
        self,
        *,
        ffmpeg_path: str,
        monitor: Any,
        fps: int,
        max_width: int,
        bit_rate: int,
        attempts: list[tuple[str, str, bool]],
        chroma: str = "420",
    ) -> None:
        """FFmpeg 抓屏与 Annex-B 推流循环，支持 ddagrab 零拷贝 → hwdownload → gdigrab 自动降级。"""
        start_ns = time.monotonic_ns()

        for attempt_idx, (capture_mode, encoder, zero_copy) in enumerate(attempts):
            if self._stop_event.is_set():
                return

            active_codec = encoder_codec(encoder)
            active_chroma = "444" if (chroma == "444" and encoder_supports_444(encoder)) else "420"
            self._encoder_used = encoder
            self._video_codec_used = active_codec
            self._chroma_used = active_chroma
            self._capture_used = "ddagrab-gpu" if (capture_mode == "ddagrab" and zero_copy) else capture_mode
            cmd = build_ffmpeg_capture_cmd(
                ffmpeg_path,
                monitor,
                fps=fps,
                max_width=max_width,
                bit_rate=bit_rate,
                encoder=encoder,
                capture_mode=capture_mode,
                zero_copy=zero_copy,
                chroma=active_chroma,
            )
            logger.info(
                "启动扩展副屏采集（%s / %s / %s / %s）：%s",
                self._capture_used,
                encoder,
                active_codec,
                active_chroma,
                " ".join(cmd),
            )

            attempt_start = time.monotonic()
            frames_emitted = 0
            stderr_tail: deque[str] = deque(maxlen=12)

            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **hidden_subprocess_kwargs(),
                )
            except OSError as exc:
                self._last_error = f"启动 FFmpeg 失败：{exc}"
                logger.error(self._last_error)
                self._active = False
                return

            self._process = proc
            splitter = AnnexBSplitter(codec=active_codec)

            async def _drain_stderr() -> None:
                assert proc.stderr is not None
                while True:
                    line = await proc.stderr.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", errors="replace").strip()
                    if text:
                        stderr_tail.append(text)
                        logger.debug("ffmpeg[%s]: %s", capture_mode, text)

            stderr_task = asyncio.create_task(_drain_stderr())
            try:
                assert proc.stdout is not None
                while not self._stop_event.is_set():
                    chunk = await proc.stdout.read(65536)
                    if not chunk:
                        break
                    for au_bytes, is_keyframe, has_sps_pps in splitter.feed(chunk):
                        self._emit_video_au(
                            au_bytes,
                            is_keyframe=is_keyframe,
                            has_sps_pps=has_sps_pps,
                            start_ns=start_ns,
                        )
                        frames_emitted += 1

                if not self._stop_event.is_set():
                    for au_bytes, is_keyframe, has_sps_pps in splitter.flush():
                        self._emit_video_au(
                            au_bytes,
                            is_keyframe=is_keyframe,
                            has_sps_pps=has_sps_pps,
                            start_ns=start_ns,
                        )
                        frames_emitted += 1
            except asyncio.CancelledError:
                await self._terminate_process(proc)
                stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await stderr_task
                raise
            finally:
                if proc.returncode is None:
                    await self._terminate_process(proc)
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await stderr_task
                if self._process is proc:
                    self._process = None

            if self._stop_event.is_set():
                return

            elapsed = time.monotonic() - attempt_start
            exit_code = proc.returncode if proc.returncode is not None else -1
            err_summary = " | ".join(stderr_tail) if stderr_tail else f"FFmpeg 异常退出（退出码 {exit_code}）"

            can_fallback = (
                attempt_idx + 1 < len(attempts)
                and frames_emitted == 0
                and elapsed <= _DDAGRAB_FALLBACK_WINDOW_SEC
            )
            if can_fallback:
                next_mode, next_enc, next_zc = attempts[attempt_idx + 1]
                next_label = "ddagrab-gpu" if (next_mode == "ddagrab" and next_zc) else next_mode
                logger.warning(
                    "抓屏模式 %s/%s 在 %.2fs 内异常退出且未出帧（%s），自动降级到 %s/%s 重试",
                    self._capture_used,
                    encoder,
                    elapsed,
                    err_summary,
                    next_label,
                    next_enc,
                )
                continue

            self._last_error = self._format_capture_error(err_summary)
            logger.error("副屏抓屏会话终止（%s/%s）：%s", self._capture_used, encoder, err_summary)
            self._active = False
            self._hub.close_subscribers()
            return

    @staticmethod
    def _format_capture_error(raw: str) -> str:
        low = (raw or "").lower()
        if "access denied" in low or "error 5" in low or "operation not permitted" in low:
            return (
                "Windows 拒绝了抓屏访问（常见原因：电脑当前处于锁屏/息屏、UAC 授权桌面，"
                "或安全软件拦截截屏）；请先保持电脑桌面已解锁再重试。"
            )
        return raw

    def _emit_video_au(
        self,
        au_bytes: bytes,
        *,
        is_keyframe: bool,
        has_sps_pps: bool,
        start_ns: int,
    ) -> None:
        codec = self._video_codec_used or "h264"
        if has_sps_pps:
            detected = (
                hevc_codec_string(au_bytes, default=self._codec_string)
                if codec == "hevc"
                else avc_codec_string(au_bytes, default=self._codec_string)
            )
            if detected != self._codec_string:
                self._codec_string = detected
                self._publish_current_config()
        pts_us = (time.monotonic_ns() - start_ns) // 1000
        self._hub.publish_video(
            au_bytes,
            pts_us=pts_us,
            keyframe=is_keyframe,
            codec_config=has_sps_pps,
            codec=codec,
        )

    @staticmethod
    async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.5)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
