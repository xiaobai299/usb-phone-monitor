# 系统架构与关键技术方案（ARCHITECTURE）

## 1. 总体技术栈

- **通信链路**：PC 端通过 USB（ADB）直连 Android 手机；后端仅监听本机回环地址 `127.0.0.1:8765`，避免局域网暴露手机控制权。
- **后端引擎 (`backend/`)**：Python 3.10+ + `FastAPI` + `uvicorn` + `asyncio` + `websockets`（直接调度 `adb` 与 `scrcpy-server` 二进制流，轻量且跨平台）。
- **前端控制台 (`frontend/`)**：`React 18` + `TypeScript` + `Vite` + `Tailwind CSS`，使用浏览器原生 `WebCodecs VideoDecoder` + `HTML5 Canvas` 解码渲染 H.264 流。
- **外部依赖（运行期本地自带）**：`adb` (Android Platform Tools) 与 `scrcpy-server`（支持自动检测本机 PATH 或内置目录 `backend/bin/`）。

## 2. 架构分层

```text
+-----------------------------------------------------------------------+
|                       Web 前端控制台 (Trae)                           |
|  [多机监控墙]  [WebCodecs H.264 Canvas]  [锁屏输密码面板]  [遥测日志]  |
+-------------------+-----------------------------+---------------------+
                    | REST HTTP (127.0.0.1:8765)  | WebSocket (WS)
                    | 统一 { code, data, message } | /ws/monitor, /stream, /control
+-------------------v-----------------------------v---------------------+
|                    本地 FastAPI 后端服务 (DSH)                         |
|  [DeviceMonitor: adb track-devices + dumpsys 遥测]                    |
|  [ScrcpyManager: server 生命周期 + H.264 拆包广播]                    |
|  [ControlEngine: 触摸/按键/文本/UHID 注入 + 锁屏解锁状态机]           |
|  [DiagnoseService: ADB/安全键盘/模拟点击权限诊断]                      |
+-----------------------------------+-----------------------------------+
                                    | USB (ADB forward / socket)
+-----------------------------------v-----------------------------------+
|                        Android 目标手机（1~N 台）                       |
|       scrcpy-server (UID 2000 shell) + SurfaceControl + Input/UHID     |
+-----------------------------------------------------------------------+
```

## 3. 核心难点攻关：锁屏正常显示 + 输入密码进桌面

在实战中，普通投屏/控制工具在锁屏界面常遇到三大失败原因，本架构必须从设计上全部覆盖：

### 难点 A：锁屏界面投屏黑屏（`FLAG_SECURE` / 安全键盘）
1. **原因**：部分手机在锁屏密码输入界面（特别是国产 ROM 的“安全键盘”）会给窗口打上 `FLAG_SECURE`，导致 `screencap` 或部分截屏方案直接黑屏。
2. **应对策略**：
   - 主通道采用 `scrcpy-server` 视频流，不依赖低帧率且易被拦截的 `adb screencap`。
   - **自检与提示**：后端通过 `dumpsys window` 检测当前焦点窗口是否含 `FLAG_SECURE` 或处于 `Keyguard`；若检测到黑屏/安全键盘特征（常见于 MIUI/HyperOS/ColorOS/OriginOS），前端界面立即弹出明确指引（引导关闭系统设置中的“安全键盘”）。
   - **盲输兜底**：即使特定系统/Android 15+ 强限制安全窗口画面，仍提供独立的「电脑输入密码并提交解锁」面板，确保依然可以解锁进桌面。

### 难点 B：能看到锁屏，但电脑点击/输入密码无效
1. **原因**：小米（MIUI/HyperOS）、OPPO（ColorOS）、vivo（OriginOS）等默认开启“USB 调试（安全设置）”拦截，允许看画面但禁止 `INJECT_EVENTS` 模拟点击和 `adb input text`。
2. **双通道解锁策略**：
   - **通道 1（标准控制通道）**：`scrcpy` 控制协议注入触摸与文本（适用于开启了完整 USB 调试权限的设备）。
   - **通道 2（UHID 物理键盘模拟通道 — 高兼容性重点）**：通过 `scrcpy` 的 **UHID (`--keyboard=uhid`)** 在内核 `/dev/uhid` 注册一个虚拟 USB/蓝牙外接实体键盘。系统将该输入视为物理外设键盘，可绕过部分 ROM 对软键盘/模拟点击的限制，在锁屏界面直接键入密码并发送 `Enter` 键进入桌面！
   - **解锁标准流水线（State Machine）**：
     1. 查询 `dumpsys power` 与 `dumpsys window` 判断屏幕亮灭与锁屏状态（`isAwake`, `isLocked`）。
     2. 若息屏，发送 `KEYCODE_WAKEUP (224)` 唤醒（避免用 `POWER` 键导致原本亮屏被误按熄灭）。
     3. 若停留在锁屏封面（尚未弹出密码键盘），执行一次从底部向上的归一化滑动 `(0.5, 0.85) -> (0.5, 0.25)`。
     4. 延迟 300~500ms 后注入密码（数字/字符通过 UHID 或 `INJECT_TEXT` + `KEYCODE_ENTER`；九宫格图案通过连续触摸轨迹注入）。
     5. 复检 `isLocked`，返回最新设备状态给前端。

## 4. 安全与隐私边界

- **密码不落盘**：密码字段仅在内存中临时转发注入，严禁写入日志文件、Memorix 记忆或 SQLite/本地配置文件；前端输入框默认 `type="password"`，提交后立即清空。
- **仅本机绑定**：后端默认只绑定 `127.0.0.1`，不对外网或局域网开放控制端口。
- **审计脱敏**：操作日志仅记录“执行解锁操作（成功/失败）”，绝不记录明文密码内容。
