# 前后端与设备引擎通信契约（PROTOCOL）

> 本文档为 **DSH（后端）** 与 **Trae（前端）** 对接的唯一真源（Single Source of Truth），任何字段变更需经 Antigravity 协调更新。

## 1. 基础约定

- **后端服务地址**：`http://127.0.0.1:8765`
- **WebSocket 基地址**：`ws://127.0.0.1:8765`
- **REST 响应统一包装格式**（继承 Memorix 项目决策 `#2`）：
```json
{
  "code": 0,
  "data": {},
  "message": "ok"
}
```
- `code = 0` 表示成功；非 `0` 表示业务/设备错误（如 `1001` ADB 未就绪、`1002` 设备未找到、`1003` 设备未授权、`1004` 模拟输入权限受限、`1005` 解锁失败）。

---

## 2. REST API 规范

### 2.1 环境自检
`GET /api/system/health`
```json
{
  "code": 0,
  "data": {
    "adbAvailable": true,
    "adbVersion": "1.0.41",
    "scrcpyServerReady": true,
    "scrcpyVersion": "2.7",
    "deviceCount": 1
  },
  "message": "ok"
}
```

### 2.2 设备列表与实时状态
`GET /api/devices`
```json
{
  "code": 0,
  "data": {
    "devices": [
      {
        "serial": "emulator-5554",
        "usbState": "device",
        "model": "23116PN5BC",
        "brand": "Xiaomi",
        "androidVersion": "14",
        "sdk": 34,
        "resolution": { "width": 1080, "height": 2400 },
        "screen": {
          "isAwake": true,
          "isLocked": true,
          "hasSecureFlag": false,
          "currentActivity": "com.android.systemui/.Keyguard"
        },
        "battery": { "level": 86, "charging": true, "tempC": 31.2 },
        "stream": { "active": true, "fps": 60, "codec": "h264" },
        "capabilities": {
          "touchInject": true,
          "uhidKeyboard": true
        }
      }
    ]
  },
  "message": "ok"
}
```
> `usbState` 枚举：`"device"` | `"unauthorized"` | `"offline"` | `"disconnected"`

### 2.3 单设备诊断（针对黑屏/不能点击问题）
`GET /api/devices/{serial}/diagnose`
返回设备调试权限检查结果与可操作建议（如是否开启“USB调试（安全设置）”、当前是否检测到 `FLAG_SECURE` 安全键盘）。

### 2.4 设备电源与解锁控制
- **唤醒亮屏 / 息屏**：`POST /api/devices/{serial}/power`
  - 请求体：`{ "action": "wake" | "sleep" | "toggle" }`
- **一键上滑呼出密码框**：`POST /api/devices/{serial}/lockscreen/swipe-up`
- **锁屏密码输入解锁进入桌面**：`POST /api/devices/{serial}/unlock`
  - 请求体：
    ```json
    {
      "mode": "pin_or_password",
      "credential": "123456",
      "method": "auto",
      "swipeBeforeInput": true,
      "pressEnter": true
    }
    ```
  - 说明：
    - `mode`: `"pin_or_password"` | `"pattern"`
    - 若 `mode == "pattern"`，传 `"patternNodes": [1, 2, 3, 6, 9]`（1~9 九宫格编号）及可选网格区域，而不传 `credential`。
    - `method`: `"auto"`（优先 UHID，不支持则回退 `scrcpy_text` / `adb_input`）| `"uhid"` | `"scrcpy_text"` | `"adb_input"`
  - 返回：`{ "code": 0, "data": { "unlocked": true, "isLocked": false, "methodUsed": "uhid" }, "message": "解锁成功" }`
  - **严禁**：后端任何日志中打印或存储 `credential`。

### 2.5 系统快捷键与剪贴板、截图
- `POST /api/devices/{serial}/keyevent`：`{ "keycode": 3 }`（3=Home, 4=Back, 187=Recents, 24=VolUp, 25=VolDown, 26=Power, 66=Enter）
- `POST /api/devices/{serial}/clipboard`：`{ "text": "...", "paste": true }`
- `GET /api/devices/{serial}/screenshot`：返回当前设备 PNG 截图或 Base64/文件流（用于无法推流时的兜底诊断）。

---

## 3. WebSocket 通道规范

### 3.1 全局监控事件通道：`ws://127.0.0.1:8765/ws/monitor`
服务端向前端推送 JSON 事件：
- `device_connected` / `device_disconnected` / `device_state_changed`
- `telemetry_update`（每 1~2 秒推送各设备亮屏、锁屏态、前台应用、电量、FPS）
- `alert`（如 `unauthorized` 未授权提醒、`secure_flag_detected` 黑屏告警、`inject_denied` 模拟点击被系统拒绝）

### 3.2 视频流通道：`ws://127.0.0.1:8765/ws/stream/{serial}?maxFps=60&maxSize=1080&bitRate=4000000`
为避免自定义复杂协议导致解析分歧，约定极简**二进制帧封包格式**（Little/Big Endian 明确为 **Big-Endian 大端序**）：

| 偏移 | 长度 | 字段 | 说明 |
|---|---|---|---|
| `0` | 1 byte | `msgType` | `0x01`=视频配置元数据(JSON), `0x02`=H.264帧(含SPS/PPS/IDR/P帧), `0x03`=JPEG降级帧 |
| `1` | 1 byte | `flags` | bit0=1 表示关键帧(KeyFrame/IDR)；bit1=1 表示含 Codec Config(SPS/PPS) |
| `2` | 8 bytes | `ptsUs` | `uint64` 微秒级时间戳（用于前端 WebCodecs `EncodedVideoChunk`） |
| `10` | `N` bytes | `payload` | 若 `msgType=0x01` 为 UTF-8 JSON `{ "width": 1080, "height": 2400, "codec": "avc1.42002a" }`；若 `0x02` 为 Annex-B H.264 NAL 数据 |

### 3.3 控制注入通道：`ws://127.0.0.1:8765/ws/control/{serial}`
前端发送 JSON 指令（或高频移动节流合并后发送）：
- **触摸事件**：
  ```json
  { "type": "touch", "action": "down" | "move" | "up", "x": 0.502, "y": 0.781, "pointerId": 0 }
  ```
  > `x`, `y` 为相对当前视频渲染分辨率的归一化浮点坐标 `[0.0, 1.0]`，后端乘以设备实际物理分辨率，自动处理横竖屏旋转。
- **滚轮事件**：
  ```json
  { "type": "scroll", "x": 0.5, "y": 0.5, "hScroll": 0, "vScroll": -3 }
  ```
- **键盘输入**：
  ```json
  { "type": "key", "action": "down" | "up" | "press", "key": "Enter", "code": "Enter", "text": "" }
  ```
- **文本输入**：
  ```json
  { "type": "text", "value": "123456" }
  ```
- **通道确认回执**（后端返回）：
  `{ "type": "ack" | "error", "code": 0, "message": "..." }`
