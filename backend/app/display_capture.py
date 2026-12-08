"""FFmpeg 零延迟抓屏编码、硬件编码器探测与 H.264 / H.265 (HEVC) Annex-B 帧切分。

本模块负责将 Windows 目标显示器画面以超低延迟编码为 H.264 或 H.265 (HEVC) Annex-B 字节流
（支持标准 4:2:0 与高清晰 4:4:4 色度采样），并按 Access Unit 边界切分供 WebSocket 广播与
平板 WebCodecs ``VideoDecoder`` 硬件解码。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .adb import hidden_subprocess_kwargs
from .config import _bundle_dirs

logger = logging.getLogger(__name__)

#: H.264 编码器优先级顺序（硬件优先，软件 libx264 兜底）
PREFERRED_H264_ENCODERS: tuple[str, ...] = (
    "h264_nvenc",
    "h264_amf",
    "h264_qsv",
    "libx264",
)

#: H.265 (HEVC) 编码器优先级顺序（硬件优先，软件 libx265 兜底）
PREFERRED_HEVC_ENCODERS: tuple[str, ...] = (
    "hevc_nvenc",
    "hevc_amf",
    "hevc_qsv",
    "libx265",
)

PREFERRED_ALL_ENCODERS: tuple[str, ...] = PREFERRED_H264_ENCODERS + PREFERRED_HEVC_ENCODERS

SUPPORTED_CAPTURE_MODES: frozenset[str] = frozenset({"ddagrab", "gdigrab"})
SUPPORTED_ENCODERS: frozenset[str] = frozenset(PREFERRED_ALL_ENCODERS)
SUPPORTED_VIDEO_CODECS: frozenset[str] = frozenset({"h264", "hevc"})
SUPPORTED_CHROMA_MODES: frozenset[str] = frozenset({"420", "444"})
SUPPORTED_SHARPEN_MODES: frozenset[str] = frozenset({"off", "mild", "strong"})
ENCODERS_SUPPORTING_444: frozenset[str] = frozenset({"h264_nvenc", "hevc_nvenc", "libx264", "libx265"})


def encoder_codec(encoder: str) -> str:
    """根据编码器名称返回视频编码族：``hevc`` 或 ``h264``。"""
    return "hevc" if encoder in PREFERRED_HEVC_ENCODERS else "h264"


def encoder_supports_444(encoder: str) -> bool:
    """返回指定编码器是否支持 8-bit 4:4:4 无色度抽样编码。"""
    return encoder in ENCODERS_SUPPORTING_444

#: 匹配 ``ffmpeg -hide_banner -encoders`` 中的视频编码器行，例如：
#: `` V..... h264_nvenc           NVIDIA NVENC H.264 encoder (codec h264)``
_ENCODER_LINE_RE = re.compile(r"^\s*V\S+\s+(\S+)\b")

#: 进程内按 ffmpeg 可执行文件路径缓存探测到的编码器列表
_ENCODER_CACHE: dict[str, list[str]] = {}


def clear_encoder_cache() -> None:
    """清空进程内编码器探测缓存（供测试或重新探测使用）。"""
    _ENCODER_CACHE.clear()


def find_ffmpeg(explicit: str | None = None) -> str | None:
    """查找 FFmpeg 可执行文件。

    查找顺序：
    1. 显式传入的 ``explicit`` 路径；
    2. 环境变量 ``UPHONE_FFMPEG``；
    3. 打包/项目内置目录 ``tools/ffmpeg(.exe)``、``bin/ffmpeg(.exe)``；
    4. 系统 ``PATH``（``shutil.which("ffmpeg")``）；
    5. Windows WinGet 常见路径（``%LOCALAPPDATA%/Microsoft/WinGet/Packages/Gyan.FFmpeg*/**/bin/ffmpeg.exe``）。
    """
    if explicit:
        raw = explicit.strip()
        if raw:
            explicit_path = Path(raw)
            if explicit_path.is_file():
                return str(explicit_path)
            resolved = shutil.which(raw)
            if resolved:
                return resolved

    env_path = os.environ.get("UPHONE_FFMPEG", "").strip()
    if env_path and Path(env_path).is_file():
        return env_path

    bundled_candidates: list[Path] = []
    for root in _bundle_dirs():
        bundled_candidates.extend(
            [
                root / "tools" / "ffmpeg.exe",
                root / "tools" / "ffmpeg",
                root / "bin" / "ffmpeg.exe",
                root / "bin" / "ffmpeg",
            ]
        )
    for candidate in bundled_candidates:
        if candidate.is_file():
            return str(candidate)

    in_path = shutil.which("ffmpeg")
    if in_path:
        return in_path

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        winget_packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_packages.is_dir():
            winget_matches = sorted(
                winget_packages.glob("Gyan.FFmpeg*/**/bin/ffmpeg.exe"),
                reverse=True,
            )
            for candidate in winget_matches:
                if candidate.is_file():
                    return str(candidate)

    return None


async def probe_encoders(ffmpeg_path: str | None) -> list[str]:
    """调用 ``ffmpeg -hide_banner -encoders`` 并按优先级返回可用 H.264 编码器列表。

    结果按 ``ffmpeg_path`` 在进程内缓存；调用子进程时使用
    :func:`hidden_subprocess_kwargs` 避免 Windows GUI 下闪烁黑框。
    """
    if not ffmpeg_path:
        return []

    cache_key = str(ffmpeg_path)
    cached = _ENCODER_CACHE.get(cache_key)
    if cached is not None:
        return list(cached)

    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_path,
            "-hide_banner",
            "-encoders",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **hidden_subprocess_kwargs(),
        )
    except OSError as exc:
        logger.warning("探测 FFmpeg 编码器失败（无法启动 %s）：%s", ffmpeg_path, exc)
        return []

    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=8.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        logger.warning("探测 FFmpeg 编码器超时：%s", ffmpeg_path)
        return []

    if proc.returncode != 0 and not stdout:
        return []

    text = stdout.decode("utf-8", errors="replace")
    found: set[str] = set()
    for line in text.splitlines():
        match = _ENCODER_LINE_RE.match(line)
        if match:
            found.add(match.group(1))

    result = [enc for enc in PREFERRED_ALL_ENCODERS if enc in found]
    _ENCODER_CACHE[cache_key] = result
    return list(result)


def compute_output_size(src_width: int, src_height: int, max_width: int) -> tuple[int, int]:
    """按最大宽度等比缩放分辨率，并保证输出宽高均为偶数且不小于 64。"""
    src_w = max(64, int(src_width))
    src_h = max(64, int(src_height))
    limit = int(max_width)

    if limit > 0 and src_w > limit:
        scale = limit / src_w
        out_w = int(round(limit))
        out_h = int(round(src_h * scale))
    else:
        out_w = src_w
        out_h = src_h

    # YUV420P 与硬件 H.264 编码器要求宽高为偶数，并限制最小 64 像素
    out_w = max(64, out_w & ~1)
    out_h = max(64, out_h & ~1)
    return out_w, out_h


def build_ffmpeg_capture_cmd(
    ffmpeg_path: str,
    monitor: Any,
    *,
    fps: int,
    max_width: int,
    bit_rate: int,
    encoder: str,
    capture_mode: str,
    zero_copy: bool = False,
    chroma: str = "420",
) -> list[str]:
    """构造低延迟 Windows 屏幕抓取与 H.264 / H.265 (HEVC) Annex-B 编码的 FFmpeg 命令行。"""
    if capture_mode not in SUPPORTED_CAPTURE_MODES:
        raise ValueError(f"不支持的抓屏模式：{capture_mode}")
    if encoder not in SUPPORTED_ENCODERS:
        raise ValueError(f"不支持的视频编码器：{encoder}")
    if chroma not in SUPPORTED_CHROMA_MODES:
        raise ValueError(f"不支持的色彩采样模式：{chroma}")

    use_444 = chroma == "444" and encoder_supports_444(encoder)
    pix_fmt = "yuv444p" if use_444 else "yuv420p"
    scale_flags = "lanczos" if use_444 else "fast_bilinear"

    safe_fps = max(1, int(fps))
    safe_bitrate = max(100_000, int(bit_rate))
    gop = safe_fps * 2
    bufsize = max(safe_bitrate // 2, 500_000)
    out_w, out_h = compute_output_size(monitor.width, monitor.height, max_width)
    needs_scale = out_w != int(monitor.width) or out_h != int(monitor.height)

    cmd: list[str] = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "warning",
        "-fflags",
        "nobuffer",
        "-flags",
        "low_delay",
    ]

    supports_d3d11_zero_copy = (
        encoder == "h264_nvenc" and not use_444
    ) or encoder == "hevc_nvenc"

    if capture_mode == "ddagrab":
        if zero_copy and supports_d3d11_zero_copy and not needs_scale:
            # 原画分辨率直接将 DXGI D3D11 纹理送入 NVENC 编码，免去 hwdownload 与 CPU 色彩转换
            filter_complex = f"ddagrab=output_idx={int(monitor.index)}:framerate={safe_fps}:draw_mouse=1"
        elif needs_scale:
            # 需要缩放或兼容双显卡时，通过 hwdownload 转入主内存再缩放为目标采样格式
            filter_complex = (
                f"ddagrab=output_idx={int(monitor.index)}:framerate={safe_fps}:draw_mouse=1,"
                f"hwdownload,format=bgra,"
                f"scale={out_w}:{out_h}:flags={scale_flags},format={pix_fmt}"
            )
        else:
            # 分辨率一致时跳过无意义的 scale 滤镜，显著降低 CPU 消耗
            filter_complex = (
                f"ddagrab=output_idx={int(monitor.index)}:framerate={safe_fps}:draw_mouse=1,"
                f"hwdownload,format=bgra,format={pix_fmt}"
            )
        cmd += ["-filter_complex", filter_complex]
    else:
        vf_expr = (
            f"scale={out_w}:{out_h}:flags={scale_flags},format={pix_fmt}"
            if needs_scale
            else f"format={pix_fmt}"
        )
        cmd += [
            "-f",
            "gdigrab",
            "-framerate",
            str(safe_fps),
            "-offset_x",
            str(int(monitor.x)),
            "-offset_y",
            str(int(monitor.y)),
            "-video_size",
            f"{int(monitor.width)}x{int(monitor.height)}",
            "-draw_mouse",
            "1",
            "-i",
            "desktop",
            "-vf",
            vf_expr,
        ]

    if encoder == "h264_nvenc":
        cmd += [
            "-c:v",
            "h264_nvenc",
            "-preset",
            "p1",
            "-tune",
            "ull",
            "-rc",
            "cbr",
            "-zerolatency",
            "1",
            "-forced-idr",
            "1",
            *(["-profile:v", "high444p"] if use_444 else []),
            "-g",
            str(gop),
            "-bf",
            "0",
            "-b:v",
            str(safe_bitrate),
            "-maxrate",
            str(safe_bitrate),
            "-bufsize",
            str(bufsize),
            "-f",
            "h264",
            "pipe:1",
        ]
    elif encoder == "hevc_nvenc":
        nvenc_hevc_extra: list[str] = []
        if use_444:
            if capture_mode == "ddagrab" and zero_copy and not needs_scale:
                nvenc_hevc_extra += ["-rgb_mode", "yuv444"]
            nvenc_hevc_extra += ["-profile:v", "rext"]
        else:
            nvenc_hevc_extra += ["-profile:v", "main"]
        cmd += [
            "-c:v",
            "hevc_nvenc",
            "-preset",
            "p1",
            "-tune",
            "ull",
            "-rc",
            "cbr",
            "-zerolatency",
            "1",
            "-forced-idr",
            "1",
            *nvenc_hevc_extra,
            "-g",
            str(gop),
            "-bf",
            "0",
            "-b:v",
            str(safe_bitrate),
            "-maxrate",
            str(safe_bitrate),
            "-bufsize",
            str(bufsize),
            "-f",
            "hevc",
            "pipe:1",
        ]
    elif encoder == "h264_amf":
        cmd += [
            "-c:v",
            "h264_amf",
            "-usage",
            "ultralowlatency",
            "-quality",
            "speed",
            "-rc",
            "cbr",
            "-g",
            str(gop),
            "-bf",
            "0",
            "-b:v",
            str(safe_bitrate),
            "-maxrate",
            str(safe_bitrate),
            "-f",
            "h264",
            "pipe:1",
        ]
    elif encoder == "hevc_amf":
        cmd += [
            "-c:v",
            "hevc_amf",
            "-usage",
            "ultralowlatency",
            "-quality",
            "speed",
            "-rc",
            "cbr",
            "-g",
            str(gop),
            "-b:v",
            str(safe_bitrate),
            "-maxrate",
            str(safe_bitrate),
            "-f",
            "hevc",
            "pipe:1",
        ]
    elif encoder == "h264_qsv":
        cmd += [
            "-c:v",
            "h264_qsv",
            "-preset",
            "veryfast",
            "-low_power",
            "0",
            "-g",
            str(gop),
            "-bf",
            "0",
            "-b:v",
            str(safe_bitrate),
            "-f",
            "h264",
            "pipe:1",
        ]
    elif encoder == "hevc_qsv":
        cmd += [
            "-c:v",
            "hevc_qsv",
            "-preset",
            "veryfast",
            "-low_power",
            "0",
            "-g",
            str(gop),
            "-bf",
            "0",
            "-b:v",
            str(safe_bitrate),
            "-f",
            "hevc",
            "pipe:1",
        ]
    elif encoder == "libx265":
        cmd += [
            "-c:v",
            "libx265",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            *(["-profile:v", "main444-8"] if use_444 else ["-profile:v", "main"]),
            "-x265-params",
            f"repeat-headers=1:keyint={gop}:min-keyint={gop}:bframes=0",
            "-b:v",
            str(safe_bitrate),
            "-maxrate",
            str(safe_bitrate),
            "-bufsize",
            str(bufsize),
            "-f",
            "hevc",
            "pipe:1",
        ]
    else:  # libx264
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            *(["-profile:v", "high444"] if use_444 else []),
            "-x264-params",
            "repeat-headers=1",
            "-g",
            str(gop),
            "-bf",
            "0",
            "-b:v",
            str(safe_bitrate),
            "-maxrate",
            str(safe_bitrate),
            "-bufsize",
            str(bufsize),
            "-f",
            "h264",
            "pipe:1",
        ]

    return cmd


# ------------------------------------------------------------------ Annex-B 解析
_NAL_SLICE = 1
_NAL_DPA = 2
_NAL_DPB = 3
_NAL_DPC = 4
_NAL_IDR = 5
_NAL_SEI = 6
_NAL_SPS = 7
_NAL_PPS = 8
_NAL_AUD = 9

_VCL_TYPES: frozenset[int] = frozenset({_NAL_SLICE, _NAL_DPA, _NAL_DPB, _NAL_DPC, _NAL_IDR})
_NON_VCL_AU_PREFIX_TYPES: frozenset[int] = frozenset({_NAL_SEI, _NAL_SPS, _NAL_PPS, _NAL_AUD, 14, 15})

# HEVC (H.265) NAL 类型常量：nal_type = (byte0 >> 1) & 0x3F
_HEVC_NAL_VPS = 32
_HEVC_NAL_SPS = 33
_HEVC_NAL_PPS = 34
_HEVC_NAL_AUD = 35
_HEVC_NAL_PREFIX_SEI = 39
_HEVC_PARAM_SET_TYPES: frozenset[int] = frozenset({_HEVC_NAL_VPS, _HEVC_NAL_SPS, _HEVC_NAL_PPS})
_HEVC_NON_VCL_AU_PREFIX_TYPES: frozenset[int] = frozenset(
    {_HEVC_NAL_VPS, _HEVC_NAL_SPS, _HEVC_NAL_PPS, _HEVC_NAL_AUD, _HEVC_NAL_PREFIX_SEI}
)
_HEVC_IRAP_TYPES: frozenset[int] = frozenset({16, 17, 18, 19, 20, 21})


def _find_start_codes(buf: bytearray) -> list[tuple[int, int]]:
    """在缓冲区中查找所有 Annex-B 起始码 ``00 00 01`` 与 ``00 00 00 01``。

    返回 ``[(start_offset, code_len), ...]``，按偏移升序排列且互不重叠。
    """
    codes: list[tuple[int, int]] = []
    search_from = 0
    min_start = 0
    buf_len = len(buf)

    while search_from < buf_len:
        idx = buf.find(b"\x00\x00\x01", search_from)
        if idx == -1:
            break
        if idx > min_start and buf[idx - 1] == 0:
            sc_pos = idx - 1
            sc_len = 4
        else:
            sc_pos = idx
            sc_len = 3
        codes.append((sc_pos, sc_len))
        search_from = idx + 3
        min_start = search_from

    return codes


class AnnexBSplitter:
    """增量式 H.264 / H.265 (HEVC) Annex-B Access Unit（AU）切分器。

    特点：
    - 同时支持 H.264（``codec="h264"``）与 H.265/HEVC（``codec="hevc"``）；
    - 同时兼容 3 字节（``00 00 01``）与 4 字节（``00 00 00 01``）起始码；
    - 同一帧的前导参数集/分隔符（H.264: AUD/SPS/PPS/SEI；HEVC: AUD/VPS/SPS/PPS/PREFIX_SEI）
      与紧随其后的 VCL 切片合并为单个 Access Unit；
    - 支持 ``sliced-threads`` 产生的同帧多 slice 合并；
    - 当下一帧起始头刚到达缓冲区时立即吐出上一完整 AU，消除额外 1 帧缓冲延迟。
    """

    def __init__(self, *, codec: str = "h264") -> None:
        self._codec = "hevc" if codec == "hevc" else "h264"
        self._buf = bytearray()
        self._current_nals: list[bytes] = []
        self._has_vcl = False
        self._last_vcl_type = 0
        self._is_keyframe = False
        self._has_sps_pps = False

    def reset(self) -> None:
        """清空内部缓冲与状态。"""
        self._buf.clear()
        self._clear_current()

    def _clear_current(self) -> None:
        self._current_nals.clear()
        self._has_vcl = False
        self._last_vcl_type = 0
        self._is_keyframe = False
        self._has_sps_pps = False

    def _emit_current(self) -> tuple[bytes, bool, bool] | None:
        if not self._current_nals:
            return None
        au = b"".join(self._current_nals)
        result = (au, self._is_keyframe, self._has_sps_pps)
        self._clear_current()
        return result

    def _starts_new_au(self, nal_type: int, first_payload_byte: int | None) -> bool:
        """判断当前新到的 NAL 是否标志着一个新的 Access Unit 起点。"""
        if not self._current_nals:
            return False

        if self._codec == "hevc":
            if nal_type == _HEVC_NAL_AUD:
                return True
            if not self._has_vcl:
                return False
            if nal_type in _HEVC_NON_VCL_AU_PREFIX_TYPES:
                return True
            if nal_type < 32:
                # IRAP 与非 IRAP 切换必定属于不同帧
                if (nal_type in _HEVC_IRAP_TYPES) != (self._last_vcl_type in _HEVC_IRAP_TYPES):
                    return True
                # HEVC slice segment header 首比特为 first_slice_segment_in_pic_flag（位于 2 字节 NAL 头后首字节 MSB）
                if first_payload_byte is None or (first_payload_byte & 0x80) != 0:
                    return True
            return False

        if nal_type == _NAL_AUD:
            return True
        if not self._has_vcl:
            return False
        if nal_type in _NON_VCL_AU_PREFIX_TYPES:
            return True
        if nal_type in (_NAL_SLICE, _NAL_IDR):
            # IDR 与非 IDR 切换必定属于不同帧
            if (nal_type == _NAL_IDR) != (self._last_vcl_type == _NAL_IDR):
                return True
            # H.264 slice header 首个元素为 first_mb_in_slice (ue(v))：
            # 值为 0 时首个比特为 1（即 first_payload_byte & 0x80 != 0），代表新帧首片
            if first_payload_byte is None or (first_payload_byte & 0x80) != 0:
                return True
        return False

    def _parse_nal_header(self, data: bytes | bytearray, sc_len: int) -> tuple[int, int | None] | None:
        if self._codec == "hevc":
            if len(data) <= sc_len + 1:
                return None
            nal_type = (data[sc_len] >> 1) & 0x3F
            first_payload = data[sc_len + 2] if len(data) > sc_len + 2 else None
            return nal_type, first_payload
        if len(data) <= sc_len:
            return None
        nal_type = data[sc_len] & 0x1F
        first_payload = data[sc_len + 1] if len(data) > sc_len + 1 else None
        return nal_type, first_payload

    def _push_nal(self, nal_bytes: bytes, sc_len: int, emitted: list[tuple[bytes, bool, bool]]) -> None:
        parsed = self._parse_nal_header(nal_bytes, sc_len)
        if parsed is None:
            return
        nal_type, first_payload_byte = parsed

        if self._starts_new_au(nal_type, first_payload_byte):
            au = self._emit_current()
            if au is not None:
                emitted.append(au)

        self._current_nals.append(nal_bytes)
        if self._codec == "hevc":
            if nal_type in _HEVC_PARAM_SET_TYPES:
                self._has_sps_pps = True
            if nal_type in _HEVC_IRAP_TYPES:
                self._is_keyframe = True
            if nal_type < 32:
                self._has_vcl = True
                self._last_vcl_type = nal_type
        else:
            if nal_type in (_NAL_SPS, _NAL_PPS):
                self._has_sps_pps = True
            if nal_type == _NAL_IDR:
                self._is_keyframe = True
            if nal_type in _VCL_TYPES:
                self._has_vcl = True
                self._last_vcl_type = nal_type

    def _peek_and_emit(self, sc_len: int, emitted: list[tuple[bytes, bool, bool]]) -> None:
        """窥视缓冲区尾部尚未闭合的 NAL 头，若其开启新 AU 则立刻吐出上一完整 AU。"""
        if not self._current_nals:
            return
        parsed = self._parse_nal_header(self._buf, sc_len)
        if parsed is None:
            return
        nal_type, first_payload_byte = parsed

        if self._codec == "hevc":
            if nal_type < 32 and self._has_vcl:
                if (nal_type in _HEVC_IRAP_TYPES) == (self._last_vcl_type in _HEVC_IRAP_TYPES) and first_payload_byte is None:
                    return
        elif nal_type in (_NAL_SLICE, _NAL_IDR) and self._has_vcl:
            # 需要多看 1 字节判断 first_mb_in_slice（除类型变化外）
            if (nal_type == _NAL_IDR) == (self._last_vcl_type == _NAL_IDR) and first_payload_byte is None:
                return

        if self._starts_new_au(nal_type, first_payload_byte):
            au = self._emit_current()
            if au is not None:
                emitted.append(au)

    def feed(self, chunk: bytes) -> list[tuple[bytes, bool, bool]]:
        """喂入一段 Annex-B 字节流，返回已切分完成的 ``(au_bytes, is_keyframe, has_sps_pps)`` 列表。"""
        if not chunk:
            return []

        self._buf.extend(chunk)
        codes = _find_start_codes(self._buf)
        if not codes:
            # 保留最多 3 字节尾部以防起始码跨 chunk 被拆分
            if len(self._buf) > 3:
                del self._buf[:-3]
            return []

        emitted: list[tuple[bytes, bool, bool]] = []

        if len(codes) >= 2:
            for idx in range(len(codes) - 1):
                sc_pos, sc_len = codes[idx]
                next_pos, _ = codes[idx + 1]
                nal_bytes = bytes(self._buf[sc_pos:next_pos])
                self._push_nal(nal_bytes, sc_len, emitted)

        last_pos, last_sc_len = codes[-1]
        if last_pos > 0:
            del self._buf[:last_pos]

        # 窥视最后一个未闭合 NAL 的头部，尽早吐出已完成的前一帧
        self._peek_and_emit(last_sc_len, emitted)
        return emitted

    def flush(self) -> list[tuple[bytes, bool, bool]]:
        """冲刷缓冲区末尾剩余数据并吐出最后一个完整 AU。"""
        emitted: list[tuple[bytes, bool, bool]] = []
        codes = _find_start_codes(self._buf)
        if codes:
            for idx, (sc_pos, sc_len) in enumerate(codes):
                end_pos = codes[idx + 1][0] if idx + 1 < len(codes) else len(self._buf)
                nal_bytes = bytes(self._buf[sc_pos:end_pos])
                self._push_nal(nal_bytes, sc_len, emitted)
        self._buf.clear()

        au = self._emit_current()
        if au is not None:
            emitted.append(au)
        return emitted
