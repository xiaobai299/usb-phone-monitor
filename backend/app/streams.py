"""推流帧广播中心。

每个观看端（``/ws/stream/{serial}``）持有自己的有界队列：
- 新客户端接入时立即补发最近一次 ``0x01`` 配置帧，避免等待下一个关键帧；
- 队列满时丢弃最旧帧（慢客户端不会拖住设备读取循环）；
- 统计最近 1 秒内的视频帧数作为实时 FPS，并回写设备状态池。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque

from .device_monitor import DeviceMonitor
from .scrcpy_protocol import (
    FLAG_CODEC_CONFIG,
    FLAG_KEYFRAME,
    MSG_CONFIG,
    MSG_JPEG,
    MSG_VIDEO,
    VideoConfig,
    encode_frame,
)

logger = logging.getLogger(__name__)


class StreamHub:
    """按 ``serial`` 维度的二进制帧广播器。"""

    def __init__(self, monitor: DeviceMonitor, *, max_queue: int = 256) -> None:
        self.monitor = monitor
        self.max_queue = max_queue
        self._subscribers: dict[str, set[asyncio.Queue[bytes]]] = {}
        self._configs: dict[str, bytes] = {}
        self._codec_configs: dict[str, bytes] = {}
        self._frame_times: dict[str, deque[float]] = {}
        self._last_publish: dict[str, float] = {}

    # ---------------------------------------------------------------- 订阅
    def subscriber_count(self, serial: str) -> int:
        return len(self._subscribers.get(serial, ()))

    def has_subscribers(self, serial: str) -> bool:
        return self.subscriber_count(serial) > 0

    def subscribe(self, serial: str) -> asyncio.Queue[bytes]:
        queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=self.max_queue)
        self._subscribers.setdefault(serial, set()).add(queue)
        config = self._configs.get(serial)
        if config is not None:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(config)
        codec_config = self._codec_configs.get(serial)
        if codec_config is not None:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(codec_config)
        logger.debug("推流订阅 %s，当前观看端 %s", serial, self.subscriber_count(serial))
        return queue

    def unsubscribe(self, serial: str, queue: asyncio.Queue[bytes]) -> None:
        subscribers = self._subscribers.get(serial)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(serial, None)
        logger.debug("推流退订 %s，剩余观看端 %s", serial, self.subscriber_count(serial))

    def _broadcast(self, serial: str, data: bytes) -> None:
        for queue in list(self._subscribers.get(serial, ())):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(data)

    # ---------------------------------------------------------------- 发布
    def publish_config(self, serial: str, config: VideoConfig, pts_us: int = 0) -> None:
        frame = encode_frame(MSG_CONFIG, FLAG_CODEC_CONFIG, pts_us, config.to_payload())
        self._configs[serial] = frame
        self._broadcast(serial, frame)

    def publish_video(
        self,
        serial: str,
        payload: bytes,
        *,
        pts_us: int,
        keyframe: bool,
        codec_config: bool,
        config: VideoConfig | None = None,
    ) -> None:
        flags = 0
        if keyframe:
            flags |= FLAG_KEYFRAME
        if codec_config:
            flags |= FLAG_CODEC_CONFIG
        if config is not None and codec_config:
            # 携带 SPS/PPS 的包同时刷新前端配置（Annex-B 形式）
            self._configs.setdefault(serial, encode_frame(MSG_CONFIG, FLAG_CODEC_CONFIG, pts_us, config.to_payload()))
        frame = encode_frame(MSG_VIDEO, flags, pts_us, payload)
        if codec_config:
            self._codec_configs[serial] = frame
        self._broadcast(serial, frame)
        self._tick(serial)

    def publish_jpeg(self, serial: str, jpeg: bytes, pts_us: int) -> None:
        self._broadcast(serial, encode_frame(MSG_JPEG, FLAG_KEYFRAME, pts_us, jpeg))
        self._tick(serial)

    def _tick(self, serial: str) -> None:
        now = time.monotonic()
        times = self._frame_times.setdefault(serial, deque(maxlen=256))
        times.append(now)
        while times and now - times[0] > 1.0:
            times.popleft()
        self._last_publish[serial] = now
        self.monitor.set_stream_state(serial, active=True, fps=float(len(times)), codec="h264")

    def mark_inactive(self, serial: str) -> None:
        self._configs.pop(serial, None)
        self._codec_configs.pop(serial, None)
        self._frame_times.pop(serial, None)
        self.monitor.set_stream_state(serial, active=False, fps=0.0, codec="h264")

    def dormant_serials(self, timeout: float = 3.0) -> list[str]:
        """返回已超时无帧的 serial（供上层停止 scrcpy 会话）。"""
        now = time.monotonic()
        return [serial for serial, ts in self._last_publish.items() if now - ts > timeout]