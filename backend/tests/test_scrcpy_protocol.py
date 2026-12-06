"""scrcpy 协议与前端帧协议编解码测试。"""

from __future__ import annotations

import struct

import pytest

from app.scrcpy_protocol import (
    CODEC_ID_H264,
    FLAG_CODEC_CONFIG,
    FLAG_KEYFRAME,
    FRAME_HEADER_SIZE,
    MSG_CONFIG,
    MSG_JPEG,
    MSG_VIDEO,
    PACKET_FLAG_CONFIG,
    PACKET_FLAG_KEYFRAME,
    V4_CODEC_META_SIZE,
    V4_PACKET_FLAG_CONFIG,
    V4_PACKET_FLAG_KEYFRAME,
    ControlMessage,
    VideoConfig,
    android_keycode_for_char,
    avc_codec_string,
    decode_codec_meta,
    decode_frame_header,
    decode_frame_meta,
    decode_v4_codec_id,
    decode_v4_packet_header,
    encode_frame,
    hid_report_for_char,
    keycode_from_name,
)


def test_encode_frame_header_is_big_endian_10_bytes() -> None:
    frame = encode_frame(MSG_VIDEO, FLAG_KEYFRAME | FLAG_CODEC_CONFIG, 12345, b"\x00\x00\x00\x01\x65")
    assert frame[:1] == b"\x02"
    assert frame[1:2] == b"\x03"
    assert len(frame) == FRAME_HEADER_SIZE + 5
    msg_type, flags, pts = decode_frame_header(frame[:FRAME_HEADER_SIZE])
    assert (msg_type, flags, pts) == (MSG_VIDEO, FLAG_KEYFRAME | FLAG_CODEC_CONFIG, 12345)
    assert frame[2:10] == struct.pack(">Q", 12345)


def test_encode_frame_rejects_unknown_type() -> None:
    with pytest.raises(ValueError):
        encode_frame(0x09, 0, 0, b"")
    with pytest.raises(ValueError):
        decode_frame_header(b"\x01\x00")


def test_decode_codec_meta() -> None:
    meta = struct.pack(">III", CODEC_ID_H264, 1080, 2400)
    assert decode_codec_meta(meta) == (CODEC_ID_H264, 1080, 2400)
    with pytest.raises(ValueError):
        decode_codec_meta(meta[:8])


def test_decode_frame_meta_flags_and_pts_mask() -> None:
    pts_flags = PACKET_FLAG_CONFIG | PACKET_FLAG_KEYFRAME | 987654
    pts, is_config, is_keyframe, size = decode_frame_meta(struct.pack(">QI", pts_flags, 2048))
    assert (pts, is_config, is_keyframe, size) == (987654, True, True, 2048)

    pts, is_config, is_keyframe, size = decode_frame_meta(struct.pack(">QI", 10, 30))
    assert (pts, is_config, is_keyframe, size) == (10, False, False, 30)


def test_decode_v4_codec_and_headers() -> None:
    codec_bytes = struct.pack(">I", CODEC_ID_H264)
    assert len(codec_bytes) == V4_CODEC_META_SIZE
    assert decode_v4_codec_id(codec_bytes) == CODEC_ID_H264

    session_pkt = struct.pack(">III", 0x80000000, 486, 1080)
    assert decode_v4_packet_header(session_pkt) == ("session", 486, 1080, False, False)

    cfg_pkt = struct.pack(">QI", V4_PACKET_FLAG_CONFIG, 44)
    assert decode_v4_packet_header(cfg_pkt) == ("frame", 0, 44, True, False)

    key_pkt = struct.pack(">QI", V4_PACKET_FLAG_KEYFRAME | 987654, 4096)
    assert decode_v4_packet_header(key_pkt) == ("frame", 987654, 4096, False, True)


def test_avc_codec_string_from_sps() -> None:
    sps = b"\x00\x00\x00\x01\x67\x42\x00\x1e\xd9\x00\x50"
    assert avc_codec_string(sps) == "avc1.42001E"
    assert avc_codec_string(b"\x00\x00\x01\x68\xce\x3c\x80") == "avc1.42001E"
    # 没有 SPS 时回退默认值
    assert avc_codec_string(b"") == "avc1.42001E"
    assert avc_codec_string(b"garbage") == "avc1.42001E"


def test_video_config_payload_roundtrip() -> None:
    import json

    cfg = VideoConfig(width=1080, height=2400, codec="h264", codec_string="avc1.640028")
    payload = json.loads(cfg.to_payload())
    assert payload == {"width": 1080, "height": 2400, "codec": "avc1.640028"}


def test_control_messages_have_expected_type_byte() -> None:
    assert ControlMessage.inject_keycode(0, 66)[0] == 0
    assert ControlMessage.inject_text("123456")[0] == 1
    touch = ControlMessage.inject_touch(2, 1, 100, 200, 1080, 2400, 0xFFFFFFFF, 1, 0)
    assert touch[0] == 2
    assert len(touch) == 32
    scroll = ControlMessage.inject_scroll(3, 10, 20, 1080, 2400, 0, 0)
    assert scroll[0] == 3
    assert len(scroll) == 21
    assert ControlMessage.set_clipboard("hi")[0] == 9
    assert ControlMessage.back_or_screen_on(0) == b"\x04\x00"
    assert ControlMessage.get_clipboard(1) == b"\x08\x01"
    assert ControlMessage.screen_power_mode(1)[0] == 10
    assert ControlMessage.rotate_device()[0] == 11
    uhid_v2 = ControlMessage.uhid_create(1, name="uphone")
    assert uhid_v2[0] == 12
    assert struct.unpack(">HB", uhid_v2[1:4]) == (1, len(b"uphone"))
    uhid_v3 = ControlMessage.uhid_create(1, 0x1234, 0x5678, "uphone", include_usb_ids=True)
    assert struct.unpack(">HHHB", uhid_v3[1:8]) == (1, 0x1234, 0x5678, len(b"uphone"))
    assert ControlMessage.uhid_input(1, b"\x00" * 8)[0] == 13
    assert ControlMessage.uhid_destroy(1)[0] == 14


def test_inject_text_payload_is_length_prefixed_utf8() -> None:
    payload = ControlMessage.inject_text("a中")
    assert payload[0] == 1
    length = struct.unpack(">I", payload[1:5])[0]
    assert length == len("a中".encode("utf-8"))
    assert payload[5:].decode("utf-8") == "a中"


def test_set_clipboard_short_and_long_format() -> None:
    short = ControlMessage.set_clipboard("abc", sequence=42, paste=True)
    assert short[0] == 9
    seq, paste, length = struct.unpack(">Q?I", short[1:14])
    assert (seq, paste, length) == (42, True, 3)
    assert short[14:] == b"abc"
    long_text = "x" * 300
    long_msg = ControlMessage.set_clipboard(long_text)
    seq2, paste2, text_len = struct.unpack(">Q?I", long_msg[1:14])
    assert (seq2, paste2, text_len) == (0, False, 300)


def test_hid_reports() -> None:
    assert hid_report_for_char("a") == bytes([0, 0, 0x04, 0, 0, 0, 0, 0])
    shifted = hid_report_for_char("A")
    assert shifted is not None and shifted[0] == 0x02 and shifted[2] == 0x04
    assert hid_report_for_char("5") == bytes([0, 0, 0x22, 0, 0, 0, 0, 0])
    assert hid_report_for_char("\n") == bytes([0, 0, 0x28, 0, 0, 0, 0, 0])
    assert hid_report_for_char("中") is None


def test_keycode_mapping() -> None:
    assert keycode_from_name("enter") == 66
    assert keycode_from_name("ENTER") == 66
    assert keycode_from_name("wakeup") == 224
    assert keycode_from_name("not-a-key") is None
    assert android_keycode_for_char("0") == 7
    assert android_keycode_for_char("9") == 16
    assert android_keycode_for_char("a") == 29
    assert android_keycode_for_char("z") == 54
    assert android_keycode_for_char("中") is None