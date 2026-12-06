# USB Phone Monitor · Backend

USB 手机群控台的后端：FastAPI 提供 REST + WebSocket，基于 `adb` 做设备监控与输入注入，
基于 `scrcpy-server` 把设备屏幕以 H.264 实时推到浏览器，并提供锁屏唤醒 / 上滑 / 密码解锁能力。

> 只监听 `127.0.0.1`，仅供本机前端使用。锁屏口令只在本请求栈内短暂存在，不落盘、不进日志、不进返回值。

## 目录结构

```
backend/
├── app/
│   ├── main.py             # FastAPI 应用工厂 / 异常处理 / CORS / 启动入口
│   ├── routes.py           # REST + 三个 WebSocket 端点
│   ├── context.py          # 依赖装配（AppContext）与 health
│   ├── config.py           # Settings（UPHONE_* 环境变量）
│   ├── adb.py              # adb 子进程封装、devices/track-devices 解析
│   ├── device_monitor.py   # 设备热插拔、遥测轮询、事件总线
│   ├── telemetry.py        # 一次 shell 采集 + dumpsys 纯函数解析
│   ├── scrcpy_protocol.py  # scrcpy server 协议 + 前端 10 字节帧协议 + 控制消息
│   ├── scrcpy_manager.py   # scrcpy-server 启动、H.264 拆包、JPEG 降级、空闲回收
│   ├── streams.py          # 推流订阅者广播（asyncio.Queue）
│   ├── control.py          # touch/scroll/key/text 注入（scrcpy → UHID → adb input）
│   ├── unlock.py           # 唤醒 + 上滑 + 口令/图案解锁状态机
│   ├── diagnose.py         # 设备诊断检查项
│   ├── mock.py             # MockAdb + 假设备（无真机自测）
│   └── errors.py           # 业务错误码与统一响应
├── bin/                    # 放置 scrcpy-server（可选）
├── tests/                  # pytest（Mock 模式，无真机）
├── requirements.txt
└── README.md
```

## 环境要求

- Python 3.11+（开发验证于 3.14）
- Android Platform Tools（`adb`）在 PATH 中，或设置 `UPHONE_ADB` 指向可执行文件
- 设备已开启「USB 调试」；如需注入锁屏密码，部分国产 ROM 还需开启「USB 调试（安全设置）」

## 安装与启动

```bash
cd backend
python -m pip install -r requirements.txt
python -m app.main
# 或
uvicorn app.main:app --host 127.0.0.1 --port 8765
```

启动后：<http://127.0.0.1:8765/api/system/health>

### 无真机体验（Mock 模式）

```bash
UPHONE_MOCK=1 python -m app.main
```

内置两台假设备：

| serial | 型号 | 状态 |
| --- | --- | --- |
| `MOCK0001` | Pixel 8 Pro | 亮屏 + 锁屏，密码 `123456` |
| `MOCK0002` | Xiaomi 14 Ultra | 亮屏 + 已解锁 |

Mock 模式同样会推送 `/ws/stream/{serial}`（JPEG 帧，约 10fps），可直接联调前端。

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `UPHONE_HOST` | `127.0.0.1` | 监听地址（建议保持回环） |
| `UPHONE_PORT` | `8765` | 监听端口 |
| `UPHONE_ADB` | 自动探测 | `adb` 可执行文件路径 |
| `UPHONE_SCRCPY_SERVER` | `backend/bin/scrcpy-server` | scrcpy-server 文件路径 |
| `UPHONE_SCRCPY_VERSION` | `2.7` 或从 server 内探测 | scrcpy-server 版本号 |
| `UPHONE_MOCK` | `0` | `1` 启用 Mock 设备 |
| `UPHONE_TELEMETRY_INTERVAL` | `1.5` | 遥测轮询间隔（秒） |
| `UPHONE_MAX_FPS` | `60` | 推流帧率上限 |
| `UPHONE_MAX_SIZE` | `1080` | 推流长边上限 |
| `UPHONE_BIT_RATE` | `4000000` | 推流码率（bps） |
| `UPHONE_JPEG_FALLBACK` | `1` | scrcpy 不可用时降级为截图推流 |
| `UPHONE_JPEG_FPS` | `2` | 降级模式帧率 |
| `UPHONE_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | 允许的前端来源（逗号分隔） |
| `UPHONE_LOG_LEVEL` | `INFO` | 日志级别 |

## scrcpy-server

后端不依赖桌面版 scrcpy，只需要官方 release 中的 `scrcpy-server` 文件：

1. 从 <https://github.com/Genymobile/scrcpy/releases> 下载与 `UPHONE_SCRCPY_VERSION` 对应的版本；
2. 重命名为 `scrcpy-server` 放入 `backend/bin/`（或设置 `UPHONE_SCRCPY_SERVER`）；
3. 重启后端。`/api/system/health` 的 `scrcpyServerReady` 会变为 `true`。

启动流程为 `tunnel_forward=true`：`adb push` → `adb forward tcp:... localabstract:scrcpy` →
`app_process` 启动 server → 依次建立「视频 / 控制」两条 socket。
缺少 server 或启动失败时，若开启降级，会自动改用 `adb exec-out screencap` 推 JPEG，前端仍可看到画面。

## REST API

统一响应 `{ "code": 0, "data": ..., "message": "ok" }`；错误码见 `app/errors.py`
（1001 adb 不可用 / 1002 设备不存在 / 1003 未授权 / 1004 注入被系统拒绝 / 1005 解锁失败 /
1006 推流不可用 / 1007 scrcpy 不可用 / 1400 参数错误 / 1500 内部错误）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/system/health` | 服务与 adb/scrcpy 状态 |
| GET | `/api/devices` | 设备列表（含 screen/battery/stream/capabilities） |
| GET | `/api/devices/{serial}` | 单台设备 |
| GET | `/api/devices/{serial}/diagnose?probe=true` | 诊断检查项与建议 |
| POST | `/api/devices/{serial}/power` | `{"action":"wake"\|"sleep"\|"toggle"}` |
| POST | `/api/devices/{serial}/lockscreen/swipe-up` | 上滑展开密码键盘 |
| POST | `/api/devices/{serial}/unlock` | `{mode, credential, patternNodes, method, swipeBeforeInput, pressEnter}` |
| POST | `/api/devices/{serial}/keyevent` | `{"keycode":224}` |
| POST | `/api/devices/{serial}/clipboard` | `{"text":"...","paste":true}` |
| GET | `/api/devices/{serial}/screenshot` | PNG；`?format=json` 返回 Base64 |

`/unlock` 成功返回 `{unlocked, isLocked, methodUsed}`；密码校验未通过时 HTTP 仍为 200，
但 `code=1005` 且 `data` 为同一结构，前端据此提示重试或改用其他注入通道。

## WebSocket

- `/ws/monitor`：连接后先收到 `{"type":"snapshot","devices":[...]}`，随后是
  `device_connected` / `device_disconnected` / `device_state_changed` / `telemetry_update` / `alert`。
- `/ws/stream/{serial}?maxFps=60&maxSize=1080&bitRate=4000000`：二进制帧，
  **10 字节大端头**：`msgType(1) | flags(1) | ptsUs(8)`，payload 为 JSON 配置（0x01）
  或 Annex-B H.264（0x02）或 JPEG（0x03）。`flags` bit0 关键帧、bit1 编解码配置帧。
  `maxSize` / `bitRate` 是连接参数，实际以推流启动时的设置为准（重启流后生效）。
- `/ws/control/{serial}`：发送 `touch` / `scroll` / `key` / `text`，每条消息返回
  `{"type":"ack","code":0}` 或 `{"type":"error","code":...,"message":...}`。

## 解锁通道选择

`method` 为 `auto` 时按以下顺序决策：

1. 存在 scrcpy 会话且 `keyboard=uhid` → **UHID 虚拟键盘**（对国产 ROM 的 `INJECT_EVENTS`
   限制最稳，等价于真实 USB 键盘输入）；
2. 存在 scrcpy 会话 → **scrcpy 文本注入**；
3. 都不可用 → **ADB `input`**（受系统「USB 调试（安全设置）」限制，
   被拒时会收到 `alert: inject_denied`，同时接口返回 1004）。

图案解锁通过 scrcpy 控制通道在 3x3 点阵上做连续手势；点阵坐标按屏幕中心区域估算，
不同 ROM 的锁屏布局可能有偏差，PIN/密码是首选方式。

## 测试

```bash
cd backend
python -m pytest
```

全部用例运行在 Mock 模式，不依赖真机与 scrcpy-server：

- `test_telemetry.py`：dumpsys 文本解析（分辨率/亮屏/锁屏/电量/前台 Activity）；
- `test_scrcpy_protocol.py`：10 字节帧头、codec/frame meta、AVC codec string、控制消息、HID 报文；
- `test_adb.py`：`track-devices` 分包/粘包解析与 shell 转义；
- `test_unlock.py`：正确/错误密码、已解锁跳过、参数校验、图案节点校验、日志不含口令；
- `test_api.py`：REST 全量端点 + `/ws/monitor`、`/ws/stream`、`/ws/control` 端到端。

## 已知限制与排错

- **注入被拒**：设置里打开「USB 调试（安全设置）」或改用 UHID 通道；诊断接口会给出建议。
- **没有画面**：确认 `scrcpyServerReady=true`；查看后端日志中 `scrcpy[...]` 的 stderr；
  首次启动需要几秒推送 server。
- **`maxSize` / `bitRate` 修改无效**：它们在推流启动时确定，需断开后重连（空闲 20s 会自动回收）。
- **锁屏期间画面**：scrcpy 不受锁屏影响，仍持续推流（这是"查看锁屏"能力的前提）。
- **Mock 模式不校验真实密码策略**：仅识别 `123456`。