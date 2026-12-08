"""scrcpy 二进制协议：帧封装、视频流拆包、控制指令编码。

本项目对前端只暴露 ``docs/PROTOCOL.md`` 3.2 节约定的 10 字节大端头帧：

===========  ========  ==========================================
偏移          长度      含义
===========  ========  ==========================================
0             1         msgType：0x01 配置(JSON) / 0x02 H.264 / 0x03 JPEG
1             1         flags：bit0 关键帧，bit1 含 SPS/PPS
2             8         ptsUs（uint64，微秒）
10            N         payload
===========  ========  ==========================================

对设备一侧则实现 scrcpy-server 2.x 的流格式与控制器消息：

- 视频 socket 首个包头为 12 字节 codec meta：``codec_id(u32) width(u32) height(u32)``；
- 之后每个视频包为 12 字节 frame meta：``pts_flags(u64) size(u32)``，
  ``bit63`` 表示 codec config（SPS/PPS），``bit62`` 表示关键帧；
- 控制 socket 为定长/变长二进制消息，见 :class:`ControlMessage`。

备注：控制消息的类型编号遵循 scrcpy 2.x（UHID 相关为 12/13/14）。所有编码
函数都是纯函数，便于在无设备环境下做字节级单元测试。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# ---------------------------------------------------------------- 前端帧类型
MSG_CONFIG = 0x01
MSG_VIDEO = 0x02
MSG_JPEG = 0x03
MSG_HEVC = 0x04

FLAG_KEYFRAME = 0x01
FLAG_CODEC_CONFIG = 0x02

FRAME_HEADER_SIZE = 10
FRAME_HEADER_FMT = ">BBQ"

# ---------------------------------------------------------------- scrcpy 流
CODEC_META_SIZE = 12
FRAME_META_SIZE = 12
PACKET_FLAG_CONFIG = 1 << 63
PACKET_FLAG_KEYFRAME = 1 << 62
PTS_MASK = (1 << 62) - 1

# scrcpy 4.x 流协议：4 字节 codec_id + 12 字节会话包/媒体包头
V4_CODEC_META_SIZE = 4
V4_PACKET_FLAG_SESSION = 1 << 63
V4_PACKET_FLAG_CONFIG = 1 << 62
V4_PACKET_FLAG_KEYFRAME = 1 << 61
V4_PTS_MASK = (1 << 61) - 1

#: scrcpy 的 codec id 为四字符码：``h264`` / ``h265`` / ``av1``
CODEC_ID_H264 = 0x68323634
CODEC_ID_H265 = 0x68323635
CODEC_ID_AV1 = 0x00617631
CODEC_ID_JPEG = 0x006a7067


def encode_frame(msg_type: int, flags: int, pts_us: int, payload: bytes) -> bytes:
    """按 10 字节大端头封装一帧。"""
    if msg_type not in (MSG_CONFIG, MSG_VIDEO, MSG_JPEG, MSG_HEVC):
        raise ValueError(f"非法 msgType: {msg_type}")
    return struct.pack(FRAME_HEADER_FMT, msg_type & 0xFF, flags & 0xFF, pts_us & 0xFFFFFFFFFFFFFFFF) + payload


def decode_frame_header(header: bytes) -> tuple[int, int, int]:
    """解析 10 字节大端头，返回 ``(msgType, flags, ptsUs)``。"""
    if len(header) != FRAME_HEADER_SIZE:
        raise ValueError("帧头长度必须为 10 字节")
    return struct.unpack(FRAME_HEADER_FMT, header)


def decode_codec_meta(data: bytes) -> tuple[int, int, int]:
    """解析 scrcpy 视频 codec meta：``(codec_id, width, height)``。"""
    if len(data) != CODEC_META_SIZE:
        raise ValueError("codec meta 长度必须为 12 字节")
    return struct.unpack(">III", data)


def decode_frame_meta(data: bytes) -> tuple[int, bool, bool, int]:
    """解析 scrcpy 2.x/3.x frame meta，返回 ``(pts_us, is_config, is_keyframe, size)``。"""
    if len(data) != FRAME_META_SIZE:
        raise ValueError("frame meta 长度必须为 12 字节")
    pts_flags, size = struct.unpack(">QI", data)
    is_config = bool(pts_flags & PACKET_FLAG_CONFIG)
    is_keyframe = bool(pts_flags & PACKET_FLAG_KEYFRAME)
    pts_us = pts_flags & PTS_MASK
    return pts_us, is_config, is_keyframe, size


def decode_v4_codec_id(data: bytes) -> int:
    """解析 scrcpy 4.x 视频流前导的 4 字节 codec_id。"""
    if len(data) != V4_CODEC_META_SIZE:
        raise ValueError("v4 codec_id 长度必须为 4 字节")
    return int(struct.unpack(">I", data)[0])


def decode_v4_packet_header(data: bytes) -> tuple[str, int, int, bool, bool]:
    """解析 scrcpy 4.x 12 字节包头。

    返回值格式：
    - 会话元数据包（含初始尺寸或旋转后新尺寸）：``("session", width, height, False, False)``
    - 媒体帧包：``("frame", pts_us, size, is_config, is_keyframe)``
    """
    if len(data) != FRAME_META_SIZE:
        raise ValueError("v4 packet header 长度必须为 12 字节")
    pts_flags, tail = struct.unpack(">QI", data)
    if pts_flags & V4_PACKET_FLAG_SESSION:
        _, width, height = struct.unpack(">III", data)
        return "session", width, height, False, False
    is_config = bool(pts_flags & V4_PACKET_FLAG_CONFIG)
    is_keyframe = bool(pts_flags & V4_PACKET_FLAG_KEYFRAME)
    pts_us = 0 if is_config else (pts_flags & V4_PTS_MASK)
    return "frame", pts_us, tail, is_config, is_keyframe


def codec_name(codec_id: int) -> str:
    """把 scrcpy codec id 映射为前端可读的 codec 名。"""
    return {
        CODEC_ID_H264: "h264",
        CODEC_ID_H265: "h265",
        CODEC_ID_AV1: "av1",
        CODEC_ID_JPEG: "jpeg",
    }.get(codec_id, "unknown")


# ---------------------------------------------------------------- SPS 解析
def avc_codec_string(annexb_payload: bytes, default: str = "avc1.42001E") -> str:
    """从 Annex-B 的 SPS（NAL type 7）中提取 ``avc1.PPCCLL`` 形式的 codec 串。

    供前端构造 ``VideoDecoderConfig.codec``；解析失败时返回默认值。
    """
    data = annexb_payload or b""
    start = data.find(b"\x00\x00\x01")
    while start != -1:
        nal_start = start + 3
        if nal_start < len(data):
            header = data[nal_start]
            nal_type = header & 0x1F
            if nal_type == 7 and nal_start + 3 < len(data):
                profile = data[nal_start + 1]
                constraints = data[nal_start + 2]
                level = data[nal_start + 3]
                return f"avc1.{profile:02X}{constraints:02X}{level:02X}"
        start = data.find(b"\x00\x00\x01", nal_start)
    return default


def _strip_emulation_prevention(data: bytes, limit: int = 24) -> bytes:
    """去除 Annex-B RBSP 中的防竞争字节 ``00 00 03``（仅解析前 ``limit`` 字节即可覆盖 SPS 头部）。"""
    out = bytearray()
    i = 0
    total = len(data)
    while i < total and len(out) < limit:
        if i + 2 < total and data[i] == 0 and data[i + 1] == 0 and data[i + 2] == 3:
            out.append(0)
            out.append(0)
            i += 3
            continue
        out.append(data[i])
        i += 1
    return bytes(out)


def _reverse_u32_bits(value: int) -> int:
    rev = 0
    for bit in range(32):
        if (value >> bit) & 1:
            rev |= 1 << (31 - bit)
    return rev


def hevc_codec_string(annexb_payload: bytes, default: str = "hev1.1.6.L120.90") -> str:
    """从 HEVC Annex-B 的 SPS（NAL type 33）提取 RFC 6381 ``hev1.*`` codec 串。"""
    data = annexb_payload or b""
    start = data.find(b"\x00\x00\x01")
    while start != -1:
        nal_start = start + 3
        if nal_start + 2 < len(data):
            nal_type = (data[nal_start] >> 1) & 0x3F
            if nal_type == 33:
                next_sc = data.find(b"\x00\x00\x01", nal_start + 2)
                nal_end = next_sc if next_sc != -1 else len(data)
                if nal_end > nal_start + 2 and data[nal_end - 1] == 0:
                    nal_end -= 1
                rbsp = _strip_emulation_prevention(data[nal_start + 2 : nal_end], limit=16)
                # rbsp[0]: vps_id(4) + max_sub_layers_minus1(3) + temporal_id_nesting_flag(1)
                # rbsp[1..12]: profile_tier_level(12 字节)
                if len(rbsp) >= 13:
                    p0 = rbsp[1]
                    profile_space = (p0 >> 6) & 0x03
                    tier_flag = (p0 >> 5) & 0x01
                    profile_idc = p0 & 0x1F
                    space_str = ("", "A", "B", "C")[profile_space]
                    compat_raw = int.from_bytes(rbsp[2:6], "big")
                    compat_rev = _reverse_u32_bits(compat_raw)
                    tier_char = "H" if tier_flag else "L"
                    level_idc = rbsp[12]
                    constraints = list(rbsp[6:12])
                    while len(constraints) > 1 and constraints[-1] == 0:
                        constraints.pop()
                    constraint_str = ".".join(f"{b:X}" for b in constraints)
                    return f"hev1.{space_str}{profile_idc}.{compat_rev:X}.{tier_char}{level_idc}.{constraint_str}"
        start = data.find(b"\x00\x00\x01", nal_start)
    return default


# ---------------------------------------------------------------- 控制协议
#: 触摸动作（与 scrcpy 的 MotionEvent action 对齐）
ACTION_DOWN = 0
ACTION_UP = 1
ACTION_MOVE = 2
ACTION_CANCEL = 3

#: 按键动作
KEY_ACTION_DOWN = 0
KEY_ACTION_UP = 1

#: 屏幕电源模式
SCREEN_POWER_OFF = 0
SCREEN_POWER_NORMAL = 1

#: 控制消息类型（scrcpy 2.x）
TYPE_INJECT_KEYCODE = 0
TYPE_INJECT_TEXT = 1
TYPE_INJECT_TOUCH_EVENT = 2
TYPE_INJECT_SCROLL_EVENT = 3
TYPE_BACK_OR_SCREEN_ON = 4
TYPE_EXPAND_NOTIFICATION_PANEL = 5
TYPE_EXPAND_SETTINGS_PANEL = 6
TYPE_COLLAPSE_PANELS = 7
TYPE_GET_CLIPBOARD = 8
TYPE_SET_CLIPBOARD = 9
TYPE_SET_SCREEN_POWER_MODE = 10
TYPE_ROTATE_DEVICE = 11
TYPE_UHID_CREATE = 12
TYPE_UHID_INPUT = 13
TYPE_UHID_DESTROY = 14

#: Android KeyEvent 常量
KEYCODE_HOME = 3
KEYCODE_BACK = 4
KEYCODE_CALL = 5
KEYCODE_ENDCALL = 6
KEYCODE_0 = 7
KEYCODE_9 = 16
KEYCODE_A = 29
KEYCODE_Z = 54
KEYCODE_TAB = 61
KEYCODE_SPACE = 62
KEYCODE_ENTER = 66
KEYCODE_DEL = 67
KEYCODE_MENU = 82
KEYCODE_ESCAPE = 111
KEYCODE_MOVE_HOME = 122
KEYCODE_MOVE_END = 123
KEYCODE_APP_SWITCH = 187
KEYCODE_SLEEP = 223
KEYCODE_WAKEUP = 224
KEYCODE_VOLUME_UP = 24
KEYCODE_VOLUME_DOWN = 25
KEYCODE_POWER = 26
KEYCODE_PASTE = 279

KEYCODE_BY_NAME: dict[str, int] = {
    "home": KEYCODE_HOME,
    "back": KEYCODE_BACK,
    "recents": KEYCODE_APP_SWITCH,
    "app_switch": KEYCODE_APP_SWITCH,
    "power": KEYCODE_POWER,
    "wakeup": KEYCODE_WAKEUP,
    "sleep": KEYCODE_SLEEP,
    "enter": KEYCODE_ENTER,
    "return": KEYCODE_ENTER,
    "del": KEYCODE_DEL,
    "backspace": KEYCODE_DEL,
    "delete": KEYCODE_DEL,
    "tab": KEYCODE_TAB,
    "space": KEYCODE_SPACE,
    "escape": KEYCODE_ESCAPE,
    "menu": KEYCODE_MENU,
    "volume_up": KEYCODE_VOLUME_UP,
    "volume_down": KEYCODE_VOLUME_DOWN,
    "paste": KEYCODE_PASTE,
    "move_home": KEYCODE_MOVE_HOME,
    "move_end": KEYCODE_MOVE_END,
}

#: USB HID Usage ID（Keyboard/Keypad page 0x07）
HID_USAGE_BY_CHAR: dict[str, int] = {
    # 数字 1..9、0
    "1": 0x1E, "2": 0x1F, "3": 0x20, "4": 0x21, "5": 0x22,
    "6": 0x23, "7": 0x24, "8": 0x25, "9": 0x26, "0": 0x27,
    "\n": 0x28, "\r": 0x28,
    "\x1b": 0x29, "\b": 0x2A, "\t": 0x2B, " ": 0x2C,
    "-": 0x2D, "=": 0x2E, "[": 0x2F, "]": 0x30, "\\": 0x31,
    ";": 0x33, "'": 0x34, "`": 0x35, ",": 0x36, ".": 0x37, "/": 0x38,
}
HID_SHIFTED: dict[str, int] = {
    "!": 0x1E, "@": 0x1F, "#": 0x20, "$": 0x21, "%": 0x22,
    "^": 0x23, "&": 0x24, "*": 0x25, "(": 0x26, ")": 0x27,
    "_": 0x2D, "+": 0x2E, "{": 0x2F, "}": 0x30, "|": 0x31,
    ":": 0x33, '"': 0x34, "~": 0x35, "<": 0x36, ">": 0x37, "?": 0x38,
}
for _offset, _char in enumerate("abcdefghijklmnopqrstuvwxyz"):
    HID_USAGE_BY_CHAR[_char] = 0x04 + _offset
    HID_SHIFTED[_char.upper()] = 0x04 + _offset

HID_MOD_SHIFT = 0x02


def hid_report_for_char(char: str) -> bytes | None:
    """把单个字符编码为 8 字节 HID 键盘报告（无修饰键 / Shift）。"""
    modifier = 0
    usage = HID_USAGE_BY_CHAR.get(char)
    if usage is None:
        usage = HID_SHIFTED.get(char)
        if usage is not None:
            modifier = HID_MOD_SHIFT
    if usage is None:
        return None
    return bytes([modifier, 0, usage, 0, 0, 0, 0, 0])


def hid_report_for_keycode(keycode: int) -> bytes | None:
    """把 Android KeyEvent 常量映射为 HID 报告（仅覆盖常用键）。"""
    if KEYCODE_0 <= keycode <= KEYCODE_9:
        usage = 0x27 if keycode == KEYCODE_0 else (0x1E + (keycode - 0x07 - 1))
        return bytes([0, 0, usage, 0, 0, 0, 0, 0])
    if KEYCODE_A <= keycode <= KEYCODE_Z:
        return bytes([0, 0, 0x04 + (keycode - KEYCODE_A), 0, 0, 0, 0, 0])
    mapping = {
        KEYCODE_ENTER: 0x28,
        KEYCODE_DEL: 0x2A,
        KEYCODE_TAB: 0x2B,
        KEYCODE_SPACE: 0x2C,
        KEYCODE_ESCAPE: 0x29,
    }
    usage = mapping.get(keycode)
    if usage is None:
        return None
    return bytes([0, 0, usage, 0, 0, 0, 0, 0])


def keycode_from_name(name: str) -> int | None:
    """把 ``"Enter"`` / ``"KeyA"`` / ``"Digit1"`` / ``"F5"`` 等名称映射为 KeyEvent。"""
    if not name:
        return None
    key = name.strip()
    lowered = key.lower()
    if lowered in KEYCODE_BY_NAME:
        return KEYCODE_BY_NAME[lowered]
    if key.startswith("Key") and len(key) == 4:
        return KEYCODE_A + (ord(key[3].upper()) - ord("A"))
    if key.startswith("Digit") and len(key) == 6 and key[5].isdigit():
        return KEYCODE_0 + int(key[5])
    if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12:
        return 131 + int(key[1:]) - 1  # KEYCODE_F1 = 131
    if len(key) == 1:
        return android_keycode_for_char(key)
    return None


def android_keycode_for_char(char: str) -> int | None:
    """单字符 → Android KeyEvent（数字、字母、常用符号）。"""
    if len(char) != 1:
        return None
    if "0" <= char <= "9":
        return KEYCODE_0 + int(char)
    if "a" <= char <= "z":
        return KEYCODE_A + (ord(char) - ord("a"))
    if "A" <= char <= "Z":
        return KEYCODE_A + (ord(char) - ord("A"))
    special = {
        "\n": KEYCODE_ENTER,
        "\r": KEYCODE_ENTER,
        "\t": KEYCODE_TAB,
        " ": KEYCODE_SPACE,
        "\b": KEYCODE_DEL,
        ",": 55,
        ".": 56,
        "-": 69,
        "=": 70,
        "[": 71,
        "]": 72,
        "\\": 73,
        ";": 74,
        "'": 75,
        "/": 76,
        "@": 77,
        "+": 81,
        "#": 18,
        "*": 17,
    }
    return special.get(char)


#: 标准 USB HID Boot Keyboard Report Descriptor（45 字节，8 字节输入报告）
DEFAULT_KEYBOARD_REPORT_DESC = bytes([
    0x05, 0x01,  # Usage Page (Generic Desktop)
    0x09, 0x06,  # Usage (Keyboard)
    0xA1, 0x01,  # Collection (Application)
    0x05, 0x07,  #   Usage Page (Key Codes)
    0x19, 0xE0,  #   Usage Minimum (224)
    0x29, 0xE7,  #   Usage Maximum (231)
    0x15, 0x00,  #   Logical Minimum (0)
    0x25, 0x01,  #   Logical Maximum (1)
    0x75, 0x01,  #   Report Size (1)
    0x95, 0x08,  #   Report Count (8)
    0x81, 0x02,  #   Input (Data, Variable, Absolute) - Modifier byte
    0x95, 0x01,  #   Report Count (1)
    0x75, 0x08,  #   Report Size (8)
    0x81, 0x01,  #   Input (Constant) - Reserved byte
    0x95, 0x06,  #   Report Count (6)
    0x75, 0x08,  #   Report Size (8)
    0x15, 0x00,  #   Logical Minimum (0)
    0x25, 0x65,  #   Logical Maximum (101)
    0x05, 0x07,  #   Usage Page (Key Codes)
    0x19, 0x00,  #   Usage Minimum (0)
    0x29, 0x65,  #   Usage Maximum (101)
    0x81, 0x00,  #   Input (Data, Array) - Key arrays
    0xC0,        # End Collection
])


def scrcpy_major_version(version: str) -> int:
    """解析 scrcpy 主版本号（用于区分 2.x 与 3.x 控制消息差异）。"""
    head = (version or "").strip().split(".", 1)[0]
    return int(head) if head.isdigit() else 2


class ControlMessage:
    """scrcpy 控制消息编码器（全部为大端序）。"""

    @staticmethod
    def inject_keycode(action: int, keycode: int, repeat: int = 0, meta_state: int = 0) -> bytes:
        return struct.pack(
            ">BBiii",
            TYPE_INJECT_KEYCODE,
            action & 0xFF,
            int(keycode),
            int(repeat),
            int(meta_state),
        )

    @staticmethod
    def inject_text(text: str) -> bytes:
        payload = text.encode("utf-8")
        return struct.pack(">BI", TYPE_INJECT_TEXT, len(payload)) + payload

    @staticmethod
    def inject_touch(
        action: int,
        pointer_id: int,
        x: int,
        y: int,
        screen_width: int,
        screen_height: int,
        pressure: int = 0xFFFF,
        action_button: int = 0,
        buttons: int = 0,
    ) -> bytes:
        # 32 字节：type(1) action(1) pointerId(8) x(4) y(4) w(2) h(2) pressure(2)
        #           actionButton(4) buttons(4)
        return struct.pack(
            ">BBqiiHHHii",
            TYPE_INJECT_TOUCH_EVENT,
            action & 0xFF,
            int(pointer_id),
            int(x),
            int(y),
            int(screen_width) & 0xFFFF,
            int(screen_height) & 0xFFFF,
            int(pressure) & 0xFFFF,
            int(action_button),
            int(buttons),
        )

    @staticmethod
    def inject_scroll(
        x: int,
        y: int,
        screen_width: int,
        screen_height: int,
        hscroll: int = 0,
        vscroll: int = 0,
        buttons: int = 0,
    ) -> bytes:
        # 21 字节：type(1) x(4) y(4) w(2) h(2) hscroll(2) vscroll(2) buttons(4)
        return struct.pack(
            ">BiiHHhhi",
            TYPE_INJECT_SCROLL_EVENT,
            int(x),
            int(y),
            int(screen_width) & 0xFFFF,
            int(screen_height) & 0xFFFF,
            int(hscroll),
            int(vscroll),
            int(buttons),
        )

    @staticmethod
    def back_or_screen_on(action: int = KEY_ACTION_DOWN) -> bytes:
        return struct.pack(">BB", TYPE_BACK_OR_SCREEN_ON, action & 0xFF)

    @staticmethod
    def expand_notification_panel() -> bytes:
        return bytes([TYPE_EXPAND_NOTIFICATION_PANEL])

    @staticmethod
    def collapse_panels() -> bytes:
        return bytes([TYPE_COLLAPSE_PANELS])

    @staticmethod
    def get_clipboard(copy_key: int = 0) -> bytes:
        return struct.pack(">BB", TYPE_GET_CLIPBOARD, copy_key & 0xFF)

    @staticmethod
    def set_clipboard(text: str, sequence: int = 0, paste: bool = False) -> bytes:
        payload = text.encode("utf-8")
        return struct.pack(">BQ?I", TYPE_SET_CLIPBOARD, int(sequence), bool(paste), len(payload)) + payload

    @staticmethod
    def screen_power_mode(mode: int) -> bytes:
        return struct.pack(">BB", TYPE_SET_SCREEN_POWER_MODE, mode & 0xFF)

    @staticmethod
    def rotate_device() -> bytes:
        return bytes([TYPE_ROTATE_DEVICE])

    @staticmethod
    def uhid_create(
        uhid_id: int,
        vendor_id: int = 0,
        product_id: int = 0,
        name: str = "uphone-kbd",
        report_desc: bytes = DEFAULT_KEYBOARD_REPORT_DESC,
        *,
        include_usb_ids: bool = False,
    ) -> bytes:
        """构造 UHID 设备创建包（兼容 scrcpy 2.4~2.7 与 3.0+ 两种线格式）。"""
        name_bytes = name.encode("utf-8")[:255]
        desc = report_desc or DEFAULT_KEYBOARD_REPORT_DESC
        if include_usb_ids:
            header = struct.pack(
                ">BHHHB",
                TYPE_UHID_CREATE,
                int(uhid_id),
                int(vendor_id),
                int(product_id),
                len(name_bytes),
            )
        else:
            header = struct.pack(">BHB", TYPE_UHID_CREATE, int(uhid_id), len(name_bytes))
        return header + name_bytes + struct.pack(">H", len(desc)) + desc

    @staticmethod
    def uhid_input(uhid_id: int, data: bytes) -> bytes:
        return struct.pack(">BHH", TYPE_UHID_INPUT, int(uhid_id), len(data)) + data

    @staticmethod
    def uhid_destroy(uhid_id: int) -> bytes:
        return struct.pack(">BH", TYPE_UHID_DESTROY, int(uhid_id))


@dataclass(slots=True)
class VideoConfig:
    """一次推流的视频参数。"""

    width: int
    height: int
    codec: str = "h264"
    codec_string: str = "avc1.42001E"

    def to_payload(self) -> bytes:
        import json

        return json.dumps(
            {"width": self.width, "height": self.height, "codec": self.codec_string},
            separators=(",", ":"),
        ).encode("utf-8")