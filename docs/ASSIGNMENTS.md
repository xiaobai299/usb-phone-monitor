# 三方协同任务分工与验收要求（ASSIGNMENTS）

本项目由 **Antigravity**（总架构与联调）、**DSH / deepseek-harness**（后端与控制引擎）、**Trae**（前端监控与操控台）联合开发。

---

## 一、给 DSH（`deepseek-harness`，角色：`backend-engine`）的要求

**负责目录**：`backend/`（请勿修改 `frontend/`）

1. **T1 - 后端基础骨架与环境自检 (`backend/`)**
   - 使用 Python 3.10+ + `FastAPI` + `uvicorn` 搭建服务，监听 `127.0.0.1:8765`。
   - 所有 REST 接口严格返回 `{ "code": int, "data": any, "message": str }` 格式。
   - 实现 `GET /api/system/health` 检测本地 `adb` 与 `scrcpy-server` 可用性；提供 `requirements.txt` 与清晰的运行入口 `python -m app.main`。
   - 提供 CORS 配置（允许本地 Vite 前端 `http://localhost:5173` / `127.0.0.1:5173`）。

2. **T2 - USB 设备监控守护与遥测服务**
   - 基于 `adb track-devices` 实现长连接热插拔监听（支持多台设备并发，插拔 1 秒内感知）。
   - 实现设备遥测采集器（周期采集或事件触发）：型号、品牌、Android 版本、屏幕物理分辨率、亮灭屏 (`isAwake`)、锁屏态 (`isLocked`)、前台窗口/Activity、`hasSecureFlag`、电量与温度。
   - 实现 `GET /api/devices`、`GET /api/devices/{serial}/diagnose` 与全局监控 WebSocket `ws://127.0.0.1:8765/ws/monitor`。

3. **T3 - `scrcpy-server` 生命周期管理与 H.264 流转发**
   - 自动将 `scrcpy-server` 推送到手机 `/data/local/tmp/` 并通过 `adb forward` 建立控制与视频 Socket。
   - 解析 `scrcpy` 帧头与 H.264 Annex-B（提取 SPS/PPS/IDR 关键帧标记），按 `docs/PROTOCOL.md` 第 3.2 节的 **10 字节大端头二进制格式** 推送至 `/ws/stream/{serial}`。
   - 确保锁屏界面能够正常推流（不因锁屏停流），并在断流/设备重连时安全清理子进程与端口映射。

4. **T4 - 电脑操作手机引擎与“锁屏输密码进桌面”核心模块**
   - 实现 WebSocket `/ws/control/{serial}`：支持归一化坐标触摸 (`down/move/up`)、滚轮、按键、`text` 文本注入，转化为 `scrcpy` 控制包（并在支持时启用 `--keyboard=uhid` / UHID 虚拟键盘）。
   - 实现 `POST /api/devices/{serial}/power`、`POST /api/devices/{serial}/lockscreen/swipe-up`、`POST /api/devices/{serial}/unlock`、`POST /api/devices/{serial}/keyevent`、`POST /api/devices/{serial}/clipboard`、`GET /api/devices/{serial}/screenshot`。
   - **解锁关键验收**：当手机处于息屏锁屏状态时，调用唤醒+上滑+密码输入（含 UHID 优先与 ADB 兜底），能真实解锁并检测到 `isLocked` 变为 `false`。**密码不得写入任何日志**。
   - 编写后端单元/集成测试（Mock ADB/Socket + 真机可选测试）。

---

## 二、给 Trae（`trae`，角色：`frontend-console`）的要求

**负责目录**：`frontend/`（请勿修改 `backend/`）

1. **F1 - 前端工程骨架与实时监控状态层**
   - 使用 `React 18` + `TypeScript` + `Vite` + `Tailwind CSS` 创建工程，构建深色专业监控控制台风格界面。
   - 对接 REST 接口（统一处理 `{ code, data, message }`）和 `ws://127.0.0.1:8765/ws/monitor`，实现设备热插拔实时刷新与断线重连。

2. **F2 - 多设备 USB 监控总览墙（Monitor Wall）与设备诊断提示**
   - 左侧/总览区展示所有接入设备卡片：设备名、序列号、连接状态（在线/未授权/离线）、亮灭屏与**锁屏/已解锁徽章**、电量、当前前台应用、FPS。
   - 若设备为 `unauthorized` 或诊断接口返回“模拟点击权限受限 / 检测到 FLAG_SECURE 安全键盘”，展示清晰中文排查引导弹窗/横幅。

3. **F3 - WebCodecs H.264 低延迟投屏播放器**
   - 对接 `/ws/stream/{serial}`，解析 `docs/PROTOCOL.md` 定义的 10 字节大端头二进制帧。
   - 解析 `0x01` 配置帧与 `0x02` H.264 帧（识别 keyframe/SPS+PPS，提取 AvcDecoderConfig 或直接按 Annex-B 送入 `VideoDecoder` 解码并在 `<canvas>` 渲染；若浏览器不支持 WebCodecs 则提示或降级处理 `0x03` JPEG 帧）。
   - 保证容器自适应缩放、保持手机原始宽高比、展示实时 FPS 与连接状态，支持切换画质/帧率参数。

4. **F4 - PC 键鼠反向操作与“锁屏输密码进桌面”专用交互面板**
   - 在 `<canvas>` 上绑定完整的指针事件（鼠标按下/移动/抬起映射为归一化 `0.0~1.0` 坐标，支持滚轮、阻止右键菜单干扰），通过 `/ws/control/{serial}` 实时发送控制指令。
   - 支持电脑键盘直接输入文本/数字/退格/回车操控手机，并提供快捷工具栏（返回、Home、多任务、唤醒、锁屏、截屏、剪贴板发送）。
   - **锁屏解锁专享面板**：当检测到选中设备 `screen.isLocked === true` 时，主控台高亮显示解锁条：
     - 支持“唤醒并上滑呼出密码框”快捷按钮；
     - 支持电脑键盘/密码框（`type="password"`，提交即清空不缓存）输入 PIN/字符密码并一键解锁；
     - 支持可视化 3x3 九宫格图案解锁辅助器（点击/连线生成 `patternNodes` 提交解锁）。

---

## 三、Antigravity（`coordinator`）的职责与联合验收流程

1. 架构与接口契约维护（`docs/`）与 Memorix 任务板统筹。
2. 提供环境检测与锁屏/UHID 专项验证脚本（`scripts/`）。
3. 在 DSH 和 Trae 各自完成自测后，执行端到端联合验收（USB 真机热插拔监控 -> 锁屏画面不黑屏 -> 电脑输入密码进入桌面 -> 鼠标键盘操作手机各类 App）。
