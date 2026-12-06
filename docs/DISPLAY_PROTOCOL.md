# 有线扩展副屏（PC → Android 平板）通信契约与模块边界

本文档定义在 `usb-phone-monitor` 上新增 **「有线副屏（Extend Display）」** 模块的统一接口、帧协议、安全边界与并行开发文件所有权。

---

## 1. 架构与数据流

```text
Windows 目标显示器（优先开源虚拟副屏 \\.\DISPLAY2，也支持主屏 \\.\DISPLAY1）
   │  FFmpeg ddagrab（DXGI 抓屏，gdigrab 兜底）
   │  → 硬件 H.264 编码（h264_nvenc → h264_amf → libx264，超低延迟 Annex-B）
   ▼
FastAPI 后端（127.0.0.1:<port>）
   ├─ adb -s <serial> reverse tcp:<port> tcp:<port>  （纯 USB 隧道，无需 Wi-Fi）
   ├─ WS /ws/display/stream?token=<token>           （复用 10 字节大端头二进制帧）
   ├─ WS /ws/display/input?token=<token>            （平板触控/滚轮 → Windows SendInput）
   └─ POST /api/display/open-tablet                 （adb shell am start 拉起平板浏览器）
   ▼
Android 平板浏览器全屏页（http://127.0.0.1:<port>/tablet?token=<token>）
   ├─ 127.0.0.1 为 Secure Context，直接使用 WebCodecs 硬件 VideoDecoder 解码
   └─ 全屏渲染 + WakeLock 防息屏 + 自动隐藏工具条 + 触控精准反控电脑副屏
```

---

## 2. 并行模块边界与文件所有权

| 模块 | 负责人 | 拥有文件（禁止跨模块修改） |
| --- | --- | --- |
| **任务 A**：Windows 显示器枚举 + 虚拟屏检测 + SendInput 触控注入 | `dsh`（DeepSeek Harness） | `backend/app/display_monitors.py`, `backend/app/display_input.py`, `backend/tests/test_display_monitors.py`, `backend/tests/test_display_input.py` |
| **任务 B**：FFmpeg 低延迟抓屏编码 + 流广播 + ADB Reverse 会话管理 | 子智能体 1 | `backend/app/display_capture.py`, `backend/app/display_manager.py`, `backend/tests/test_display_capture.py` |
| **任务 C**：平板浏览器全屏接收页（`/tablet`） | 子智能体 2 | `frontend/src/tablet/types.ts`, `frontend/src/tablet/useDisplayStream.ts`, `frontend/src/tablet/TabletDisplayApp.tsx` |
| **任务 D**：后端路由挂载 + 电脑端控制台 UI + 联调验收 | 主控 | `backend/app/config.py`, `backend/app/context.py`, `backend/app/display_routes.py`, `backend/app/main.py`, `backend/tests/test_display_api.py`, `frontend/src/main.tsx`, `frontend/src/App.tsx`, `frontend/src/lib/api.ts`, `frontend/src/types/api.ts`, `frontend/src/components/ExtendDisplayPanel.tsx` |

---

## 3. 模块内部 Python 接口契约

### 3.1 `backend/app/display_monitors.py`（任务 A）

```python
@dataclass(slots=True)
class MonitorInfo:
    id: str                 # 稳定 ID，如 "display-0", "display-1"
    index: int              # 0-based 显示器序号（用于 ddagrab output_idx）
    device_name: str        # 如 "\\\\.\\DISPLAY1"
    friendly_name: str      # 可读名称，如 "主显示器" / "Virtual Display"
    adapter_name: str       # 显卡/驱动名
    primary: bool
    is_virtual: bool
    x: int                  # Per-Monitor DPI V2 真实物理像素左上角 X（可为负）
    y: int                  # Per-Monitor DPI V2 真实物理像素左上角 Y（可为负）
    width: int              # 物理宽（像素）
    height: int             # 物理高（像素）
    refresh_hz: int         # 刷新率（Hz）
    scale_percent: int      # DPI 缩放百分比（100 / 125 / 150 / 200）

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
```

必须导出的函数与类型：
- `MonitorInfo`
- `VirtualDisplayStatus`（带 `to_api() -> dict[str, Any]`，字段：`adapters`, `hasVirtualAdapter`, `hasActiveVirtualMonitor`, `activeMonitorCount`, `openSourceVddInstalled`, `recommendedAction`）
- `ensure_dpi_aware() -> bool`
- `classify_virtual_adapter(name: str) -> tuple[bool, str]`
- `enumerate_monitors(*, mock: bool = False) -> list[MonitorInfo]`
  - `mock=True` 返回 2 块模拟屏：`display-0`（主屏 `2560x1600@120Hz`, `0,0`, `is_virtual=False`）与 `display-1`（虚拟扩展副屏 `2560x1600@120Hz`, `2560,0`, `is_virtual=True`）。
- `get_virtual_display_status(monitors: list[MonitorInfo] | None = None, *, mock: bool = False) -> VirtualDisplayStatus`
- `build_vdd_resolution_snippet(width: int, height: int, refresh_hz: int = 60) -> str`

### 3.2 `backend/app/display_input.py`（任务 A）

必须导出的函数与类型：
- `map_norm_to_monitor_px(monitor: MonitorInfo, x_norm: float, y_norm: float) -> tuple[int, int]`
- `px_to_virtual_desktop_abs(px: int, py: int, *, v_left: int, v_top: int, v_width: int, v_height: int) -> tuple[int, int]`
- `class DesktopInputInjector`:
  - `__init__(self, *, dry_run: bool = False)`
  - `inject_event(self, monitor: MonitorInfo, event: dict[str, Any]) -> dict[str, Any]`
    - 支持 `type="pointer"`：`action` ∈ `{"move", "down", "up", "click", "dblclick", "rightclick"}`，`x`, `y` ∈ `[0.0, 1.0]`，`button` ∈ `{"left", "right", "middle"}`（默认 `"left"`）。
    - 支持 `type="wheel"`：`x`, `y` ∈ `[0.0, 1.0]`，`deltaX`（默认 0）, `deltaY`（默认 0）。
    - 返回 `{"ok": True, "type": ..., "px": px, "py": py, "dryRun": self.dry_run}`。
    - 非法参数抛 `ApiError(ErrorCode.BAD_REQUEST, ...)`。

### 3.3 `backend/app/display_capture.py` & `backend/app/display_manager.py`（任务 B）

- `display_capture.py` 必须导出：
  - `find_ffmpeg(explicit: str | None = None) -> str | None`
  - `async def probe_encoders(ffmpeg_path: str | None) -> list[str]`
  - `compute_output_size(src_width: int, src_height: int, max_width: int) -> tuple[int, int]`（等比缩放且宽高均为偶数 >= 64）
  - `build_ffmpeg_capture_cmd(ffmpeg_path: str, monitor: MonitorInfo, *, fps: int, max_width: int, bit_rate: int, encoder: str, capture_mode: str) -> list[str]`
  - `class AnnexBSplitter`:
    - `feed(self, chunk: bytes) -> list[tuple[bytes, bool, bool]]`（返回 `(access_unit_bytes, is_keyframe, has_sps_pps)`）
    - `flush(self) -> list[tuple[bytes, bool, bool]]`
- `display_manager.py` 必须导出：
  - `DisplaySessionConfig`（dataclass：`monitor_id: str`, `serial: str | None = None`, `fps: int = 60`, `max_width: int = 1920`, `bit_rate: int = 12_000_000`, `encoder: str = "auto"`, `capture_mode: str = "auto"`, `touch_enabled: bool = True`）
  - `DisplayHub`（复用 `scrcpy_protocol.encode_frame` 的 `MSG_CONFIG=0x01`, `MSG_VIDEO=0x02`, `MSG_JPEG=0x03`, `FLAG_KEYFRAME=0x01`, `FLAG_CODEC_CONFIG=0x02`）
  - `ExtendDisplayManager`:
    - `__init__(self, settings: Settings, adb: Any, *, injector: DesktopInputInjector | None = None, ffmpeg_path: str | None = None)`
    - `async def start(self) -> None` / `async def stop(self) -> None`
    - `async def overview(self) -> dict[str, Any]`（返回 `monitors`, `virtualDisplay`, `encoders`, `ffmpegAvailable`, `session`）
    - `async def start_session(self, config: DisplaySessionConfig, *, server_port: int) -> dict[str, Any]`
    - `async def stop_session(self) -> dict[str, Any]`
    - `async def open_on_tablet(self, serial: str | None = None) -> dict[str, Any]`
    - `def set_touch_enabled(self, enabled: bool) -> dict[str, Any]`
    - `def validate_token(self, token: str | None) -> bool`
    - `def handle_input(self, event: dict[str, Any]) -> dict[str, Any]`
    - `def subscribe(self) -> asyncio.Queue[bytes]` / `def unsubscribe(self, queue: asyncio.Queue[bytes]) -> None`
    - `def status(self) -> dict[str, Any]`

---

## 4. HTTP REST API 契约（统一 `{ code, data, message }`）

1. `GET /api/display/monitors`
   返回 `overview()`：
   ```json
   {
     "monitors": [ ... ],
     "virtualDisplay": {
       "adapters": [],
       "hasVirtualAdapter": true,
       "hasActiveVirtualMonitor": false,
       "activeMonitorCount": 1,
       "openSourceVddInstalled": false,
       "recommendedAction": "..."
     },
     "encoders": ["h264_nvenc", "h264_amf", "libx264"],
     "ffmpegAvailable": true,
     "session": {
       "active": false,
       "sessionId": "",
       "token": "",
       "tabletUrl": "",
       "monitor": null,
       "serial": null,
       "reverseActive": false,
       "fps": 0.0,
       "targetFps": 60,
       "outputResolution": {"width": 0, "height": 0},
       "bitRate": 12000000,
       "encoder": "auto",
       "encoderUsed": "",
       "captureMode": "auto",
       "captureUsed": "",
       "touchEnabled": true,
       "clients": 0,
       "lastError": ""
     }
   }
   ```
2. `POST /api/display/start`
   请求体：
   ```json
   {
     "monitorId": "display-1",
     "serial": "DEV00001",
     "fps": 60,
     "maxWidth": 1920,
     "bitRate": 12000000,
     "encoder": "auto",
     "captureMode": "auto",
     "touchEnabled": true
   }
   ```
   返回：`session` 对象（含 `tabletUrl` 和 `token`）。
3. `POST /api/display/stop`
   返回：停止后的 `session` 对象。
4. `POST /api/display/open-tablet`
   请求体：`{ "serial": "可选，不传则使用当前会话绑定的 serial" }`
   返回：`{ "serial": "...", "url": "...", "launched": true }`
5. `POST /api/display/touch`
   请求体：`{ "enabled": true }`
   返回：更新后的 `session` 对象。
6. `GET /api/display/vdd-config?width=2560&height=1600&refreshHz=120`
   返回：`{ "width": 2560, "height": 1600, "refreshHz": 120, "xmlSnippet": "...", "guideSteps": [...] }`

---

## 5. WebSocket 契约

### 5.1 视频流 `WS /ws/display/stream?token=<token>`
- 鉴权失败返回 JSON `{ "code": 1400, "data": {}, "message": "无效的副屏访问令牌" }` 并以 `code=1008` 关闭。
- 复用现有 10 字节大端头二进制帧（与 `frontend/src/lib/frames.ts` 完全兼容）：
  - `0x01`（`MSG_CONFIG`）：UTF-8 JSON `{ "width": 1920, "height": 1200, "codec": "avc1.42001E", "monitorId": "display-1", "fps": 60, "touchEnabled": true }`
  - `0x02`（`MSG_VIDEO`）：Annex-B H.264 Access Unit，`flags` bit0 关键帧，bit1 含 SPS/PPS
  - `0x03`（`MSG_JPEG`）：JPEG 兜底/Mock 帧

### 5.2 触控回传 `WS /ws/display/input?token=<token>`
- 鉴权方式同上。
- 客户端发送 JSON：
  - 指针：`{ "type": "pointer", "action": "move"|"down"|"up"|"click"|"dblclick"|"rightclick", "x": 0.5, "y": 0.5, "button": "left" }`
  - 滚轮：`{ "type": "wheel", "x": 0.5, "y": 0.5, "deltaX": 0, "deltaY": -120 }`
  - 心跳：`{ "type": "ping", "ts": 1730000000000 }`
- 服务端回执：
  - `{ "type": "pong", "ts": 1730000000000 }`
  - `{ "type": "ack", "ok": true }`
  - `{ "type": "status", "touchEnabled": true, "monitorId": "display-1" }`
  - `{ "type": "error", "code": 1400, "message": "..." }`
