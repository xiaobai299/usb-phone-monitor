# USB Phone Monitor（USB 手机监控台 & 144Hz 有线扩展副屏）

基于 **Electron + FastAPI + React/WebCodecs + FFmpeg NVENC + 原生 Android 全屏壳** 构建的 Windows 桌面工具，集成了两大核心能力：

1. **Android 手机 USB 实时监控与反控**：基于 `adb` + `scrcpy-server` 的多机低延迟 H.264 投屏、键鼠操控、截屏预览/保存，以及锁屏状态下不黑屏、支持电脑输入密码/九宫格直接解锁进桌面。
2. **144Hz USB 有线扩展副屏（PC → Android 平板）**：纯 USB 有线隧道（`adb reverse`，不走 Wi-Fi），利用 Windows 开源虚拟显示器驱动（Virtual Display Driver）与 **DXGI `ddagrab` GPU 零拷贝直通 NVENC**（实测 2560×1600 @ 144 FPS 下 FFmpeg CPU 占用 < 1%），将 Android 平板变为真 144Hz 独立扩展副屏，并支持平板触控反控电脑鼠标。

---

## 核心特性

### 1. USB 有线扩展副屏（PC → Android 平板）
- **真 144Hz 高刷端到端支持**：支持 30 / 60 / 90 / 120 / 144 FPS，最高 40 Mbps 码率与原画分辨率。
- **H.265 (HEVC) + 4:4:4 清晰模式 + 平板 GPU 文字锐化（CAS）**：支持 `hevc_nvenc` / `hevc_amf` / `hevc_qsv` / `libx265`（同码率文字更锐利）及可选 `4:4:4` 无损色度采样；平板端内置基于 WebGL 的 AMD FidelityFX CAS 对比度自适应文字锐化（关 / 轻度 / 强力三档，零电脑端开销、免重启两端实时秒切）。
- **GPU 零拷贝低功耗管线**：原画分辨率下自动走 `ddagrab-gpu → hevc_nvenc / h264_nvenc` 全 GPU 编码，免去显存拷回与 CPU 色彩转换；不兼容环境自动降级到 `ddagrab` → `gdigrab` → `libx265 / libx264`。
- **极简原生全屏平板端（`com.uphone.display` v1.5.1，~33 KB）**：纯 Android SDK 零第三方依赖编译，桌面端通过 ADB 自动安装/比对升级并自动亮屏唤起；支持系统级 `IMMERSIVE_STICKY` 真全屏（无地址栏、挖孔铺满）、横屏常亮、按电脑目标帧率动态切换平板硬件刷新率（60/90/120/144Hz），内置原生窗口亮度调节、延迟前台初始化 WebView 与 `onRenderProcessGone` 前台退避自愈（解决息屏/厂商后台限制导致的黑屏）。
- **极简苹果浅色 / 自适应石墨深色桌面端 + 融合标题栏**：Windows 端采用无边框融合标题栏与 `52px` 单行磨砂顶栏（支持浅色 / 跟随系统 / 深色三态瞬切），内嵌仿 macOS 空间显示器拓扑图与 4 枚一键画质预设卡。
- **平板隐藏式侧边快捷工具条**：右侧边缘轻点或向左轻划呼出 Apple 磨砂质感快捷面板（5 秒自动隐藏不挡画面），内置电脑实时状态条（`CPU / 内存 / 实时码率 Mbps`），支持一键锁/解锁触控（双向同步）、文字锐化三档瞬切、软键盘中英文打字直达电脑光标、**6 槽位 23 项电脑快捷指令自由定制**、平板亮度滑块、可选迷你 FPS/延迟角标，以及从平板一键断开并收起电脑副屏。
- **即插即用 & 按需自动展开 / 收起虚拟副屏（防丢鼠标，无 UAC 弹窗）**：支持记住常用平板与画质/帧率预设，插上 USB 线零点击自动展开虚拟副屏、开启 144Hz 推流并拉起平板全屏；平时未开应用、停止推流、拔掉平板 USB 线或关闭应用时通过 Windows 原生 `SetDisplayConfig` 精准收起虚拟副屏切回纯单屏（保留其他真实物理外接屏，重启电脑后依然是单屏）。
- **切到副屏自动暂停后台手机推流**：同时连接手机与平板时，切入「有线副屏」页或启动副屏立即暂停后台无观看端的手机 `scrcpy-server`，降低手机发热与 USB 带宽占用，切回「手机监控」秒恢复。
- **精准触控反控电脑**：支持单指点击/拖拽、长按右键、双指滚轮，完美适配多屏负坐标与 Windows Per-Monitor DPI V2 缩放。
- **独立扩展屏一键脚本**：附带 `scripts/install_virtual_display.bat` 与 `scripts/toggle_virtual_display.bat`，配合开源 [Virtual-Display-Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver) 快速安装与初始化 16:10 高刷虚拟副屏。

### 2. Android 手机 USB 监控与锁屏解锁
- **毫秒级热插拔监控**：基于 `adb track-devices` 并发监控多台 Android 设备，实时展示电量、温度、亮灭屏、锁屏态、前台应用与帧率。
- **WebCodecs H.264 硬件解码 & 选设备后手动投屏**：低延迟 10 字节大端头二进制流协议，支持带背压保护的 WebCodecs 渲染与 JPEG 兜底；进入监控页与切换设备默认待机不盲推，点击「开始投屏 / 停止监控」按需启停并即时释放后台 `scrcpy` 推流，记住上次工作区并支持顶栏应用内检查更新。
- **锁屏解锁 & 桌面反控**：支持唤醒、上滑、PIN/字符密码（支持 UHID 虚拟物理键盘优先与 ADB 回退，密码绝不落盘或进日志）与 3×3 九宫格解锁；支持桌面端应用内截屏预览、一键复制到剪贴板与原生保存对话框。

---

## 直接下载使用（Windows x64）

前往本仓库的 **[Releases](../../releases)** 页面下载最新 `v1.5.2` 成品：
- **`USB-Phone-Monitor-Setup-1.5.2.exe`**：标准 Windows 安装程序；
- **`USB-Phone-Monitor-Portable-1.5.2-win-x64.zip`**：免安装绿色版（内含桌面端、虚拟屏一键脚本、144Hz 配置模板、独立备份 APK 与 `使用说明.txt`）；
- **`uphone-display-client-v1.5.1.apk`**：平板原生全屏端独立备份（桌面端已内置，首次启动或检测到旧版时会自动推送安装/升级）。

### 有线扩展副屏快速上手
1. 安装 FFmpeg（例如 `winget install Gyan.FFmpeg`），程序会自动探测路径。
2. 如需**独立扩展屏**（而非仅镜像主屏），安装开源虚拟显示器驱动：
   ```powershell
   winget install --id VirtualDrivers.Virtual-Display-Driver -e
   ```
   按需修改 `docs/vdd_settings.tb710fu.xml` 中的 `<friendlyname>` 为本机显卡名称，再双击运行 `scripts/install_virtual_display.bat` 并到 Windows **「设置 → 系统 → 显示 → 高级显示器」** 将虚拟屏刷新率切到 `120Hz` 或 `144Hz`。
3. 用 USB 数据线连接已开启 **USB 调试** 的 Android 平板，打开 `USB Phone Monitor.exe` → **「有线副屏」** → 选中虚拟显示器、帧率与码率 → 点击 **「启动有线副屏」** 即可。

---

## 项目结构

```text
usb-phone-monitor/
├── backend/          # Python FastAPI 后端（ADB/scrcpy 监控、FFmpeg 抓屏、SendInput 注入）
├── frontend/         # React 18 + TypeScript + Vite + Tailwind（桌面控制台与 /tablet 平板接收端）
├── desktop/          # Electron 桌面壳与 PyInstaller / NSIS 打包脚本
├── android-client/   # 零 Gradle 纯 Android SDK 极简沉浸全屏端源码（com.uphone.display）
├── scripts/          # Windows 虚拟显示器一键安装/开关脚本与辅助工具
└── docs/             # 架构设计、协议契约与虚拟显示器配置模板
```

---

## 本地开发与构建

### 1. 启动后端（支持无真机 Mock 模式）
```powershell
cd backend
pip install -r requirements.txt
# 真机模式
python -m app.main
# 无真机 Mock 演示模式
$env:UPHONE_MOCK="1"; python -m app.main
```

### 2. 运行后端单元测试
```powershell
cd backend
python -m pytest -q
```

### 3. 启动前端开发服务器
```powershell
cd frontend
npm install
npm run dev
```

### 4. 编译安卓全屏端 APK（可选，需 JDK 11+）
```powershell
python android-client/build_apk.py
```

### 5. 打包 Windows 桌面版（`.exe` + NSIS 安装程序）
```powershell
python desktop/scripts/stage_assets.py
cd desktop
npm install
npx electron-builder --win dir nsis
```

---

## 安全与隐私说明
- 所有本地服务仅绑定 `127.0.0.1`，平板端通过 `adb reverse` USB 隧道访问，不暴露局域网或公网端口。
- 每次副屏会话生成独立高熵随机 `token` 并使用常量时间校验；停止会话时立即关闭视频与触控 WebSocket 并清理 USB 反向隧道。
- Electron 窗口开启 `contextIsolation: true`、`nodeIntegration: false`、`sandbox: true`，IPC 严格校验请求来源。
- 锁屏密码仅在内存中瞬时传递，绝不写入日志或持久化存储。

## License
本项目基于 [MIT License](LICENSE) 开源。
