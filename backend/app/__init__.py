"""USB Phone Monitor 后端应用包。

模块划分：
- ``config``    运行期配置（adb / scrcpy-server 探测、监听地址、推流参数）
- ``adb``       adb 子进程封装（track-devices 长连接、shell、exec-out）
- ``telemetry`` dumpsys 文本解析（亮屏、锁屏、前台应用、FLAG_SECURE、电量）
- ``device_monitor`` 设备状态池 + USB 热插拔守护 + 遥测循环 + 事件广播
- ``scrcpy_protocol`` scrcpy 帧头 / 控制包二进制编解码（10 字节大端帧协议）
- ``scrcpy_manager`` scrcpy-server 推送、端口转发、H.264 拆包与 JPEG 降级
- ``control``   触摸 / 滚轮 / 按键 / 文本注入引擎（UHID → scrcpy → ADB 分层回退）
- ``unlock``    锁屏解锁状态机（唤醒 → 上滑 → 注入密码 → 复检）
- ``routes``    REST + WebSocket 路由
- ``main``      FastAPI 应用装配与 ``python -m app.main`` 入口
"""

__all__ = ["__version__"]

__version__ = "1.4.0"