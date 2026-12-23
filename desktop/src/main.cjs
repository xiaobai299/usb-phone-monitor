const { app, BrowserWindow, Menu, Tray, clipboard, dialog, ipcMain, nativeImage, nativeTheme, shell } = require('electron')
const { spawn, execFile } = require('node:child_process')
const crypto = require('node:crypto')
const fs = require('node:fs')
const http = require('node:http')
const net = require('node:net')
const path = require('node:path')

const IS_DEV_UI = process.argv.includes('--dev-ui')
const USE_PACKAGED_BACKEND = app.isPackaged || process.argv.includes('--packaged-backend')

const ROOT_DIR = path.resolve(__dirname, '..', '..')
const DESKTOP_DIR = path.resolve(__dirname, '..')
const ASSETS_DIR = path.join(DESKTOP_DIR, 'assets')

function resolveAsset(filename) {
  const raw = path.join(ASSETS_DIR, filename)
  const unpacked = raw.replace('app.asar', 'app.asar.unpacked')
  if (fs.existsSync(unpacked)) return unpacked
  return raw
}

let mainWindow = null
let tray = null
let backendProc = null
let backendPort = 18765
let shutdownToken = ''
let apiToken = ''
let appUrl = ''
let isQuitting = false
let startGeneration = 0
let splashState = { message: '正在初始化桌面控制台…', error: '' }
const recentBackendLogs = []
const MAX_DESKTOP_LOG_BYTES = 2 * 1024 * 1024
let logWritesSinceRotateCheck = 0

function getLogDir() {
  const dir = path.join(app.getPath('userData'), 'logs')
  fs.mkdirSync(dir, { recursive: true })
  return dir
}

function rotateLogIfNeeded(logPath) {
  try {
    const stat = fs.statSync(logPath)
    if (stat.size >= MAX_DESKTOP_LOG_BYTES) {
      const backupPath = `${logPath}.1`
      try {
        fs.unlinkSync(backupPath)
      } catch {
        // 忽略旧备份不存在
      }
      fs.renameSync(logPath, backupPath)
    }
  } catch {
    // 文件尚不存在或无法读取时跳过
  }
}

function redactLogLine(line) {
  return String(line ?? '')
    .replace(/((?:apiToken|token)=)([^&\s"'<>]+)/gi, '$1***')
    .replace(/(X-(?:Uphone|Shutdown)-Token\s*[:=]\s*)([^\s,;"']+)/gi, '$1***')
}

function appendLog(line) {
  const stamped = `[${new Date().toISOString()}] ${redactLogLine(line)}`
  recentBackendLogs.push(stamped)
  if (recentBackendLogs.length > 60) {
    recentBackendLogs.shift()
  }
  try {
    const logPath = path.join(getLogDir(), 'desktop.log')
    logWritesSinceRotateCheck += 1
    if (logWritesSinceRotateCheck >= 50) {
      logWritesSinceRotateCheck = 0
      rotateLogIfNeeded(logPath)
    }
    fs.appendFileSync(logPath, `${stamped}\n`, 'utf-8')
  } catch {
    // 忽略日志写入错误
  }
}

function pushSplashState(next) {
  splashState = { ...splashState, ...next }
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('splash:status', splashState)
  }
}

function bindPort(port) {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.unref()
    server.once('error', reject)
    server.listen(port, '127.0.0.1', () => {
      const addr = server.address()
      const chosen = typeof addr === 'object' && addr ? addr.port : port
      server.close(() => resolve(chosen))
    })
  })
}

async function pickFreePort(preferred = 18765) {
  try {
    return await bindPort(preferred)
  } catch {
    return await bindPort(0)
  }
}

function httpGetJson(url, timeoutMs = 1000) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, { timeout: timeoutMs }, res => {
      let body = ''
      res.setEncoding('utf-8')
      res.on('data', chunk => {
        body += chunk
      })
      res.on('end', () => {
        if (res.statusCode && res.statusCode >= 200 && res.statusCode < 300) {
          resolve(body)
        } else {
          reject(new Error(`HTTP ${res.statusCode}`))
        }
      })
    })
    req.on('timeout', () => {
      req.destroy(new Error('timeout'))
    })
    req.on('error', reject)
  })
}

function requestGracefulShutdown(port, token) {
  return new Promise(resolve => {
    if (!port || !token) {
      resolve(false)
      return
    }
    const req = http.request(
      {
        hostname: '127.0.0.1',
        port,
        path: '/api/system/shutdown',
        method: 'POST',
        headers: {
          'X-Shutdown-Token': token,
          'Content-Length': '0',
        },
        timeout: 1500,
      },
      res => {
        res.resume()
        resolve(res.statusCode === 200)
      },
    )
    req.on('timeout', () => {
      req.destroy()
      resolve(false)
    })
    req.on('error', () => resolve(false))
    req.end()
  })
}

function resolveRuntimePaths() {
  const stagedDir = path.join(DESKTOP_DIR, 'resources-staged')
  const baseRes = app.isPackaged ? process.resourcesPath : stagedDir

  const backendExe = path.join(baseRes, 'backend', 'uphone-backend.exe')
  const staticDir = USE_PACKAGED_BACKEND
    ? path.join(baseRes, 'static')
    : path.join(ROOT_DIR, 'frontend', 'dist')
  const toolsDir = path.join(baseRes, 'tools')

  const adbCandidate = path.join(toolsDir, 'adb.exe')
  const serverCandidate = path.join(toolsDir, 'scrcpy-server')
  const serverJarCandidate = path.join(toolsDir, 'scrcpy-server.jar')

  return {
    backendExe: USE_PACKAGED_BACKEND ? backendExe : null,
    backendWorkspace: path.join(ROOT_DIR, 'backend'),
    staticDir: !IS_DEV_UI && fs.existsSync(path.join(staticDir, 'index.html')) ? staticDir : '',
    adbPath: fs.existsSync(adbCandidate) ? adbCandidate : '',
    scrcpyServerPath: fs.existsSync(serverCandidate)
      ? serverCandidate
      : fs.existsSync(serverJarCandidate)
        ? serverJarCandidate
        : '',
  }
}

async function waitBackendReady(port, proc, generation, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (generation !== startGeneration) {
      throw new Error('启动已取消')
    }
    if (!proc || proc.exitCode !== null) {
      throw new Error(`后端进程提前退出（exitCode=${proc ? proc.exitCode : 'unknown'}）`)
    }
    try {
      await httpGetJson(`http://127.0.0.1:${port}/api/system/health`, 800)
      return
    } catch {
      await new Promise(r => setTimeout(r, 200))
    }
  }
  throw new Error('等待后端健康检查超时（15 秒）')
}

async function stopBackend() {
  const proc = backendProc
  const port = backendPort
  const token = shutdownToken
  backendProc = null
  shutdownToken = ''
  apiToken = ''
  if (!proc) return

  if (proc.exitCode === null) {
    appendLog(`请求后端优雅退出 (port=${port}, pid=${proc.pid})`)
    const ack = await requestGracefulShutdown(port, token)
    appendLog(`优雅退出响应: ack=${ack}`)
    const exited = await new Promise(resolve => {
      if (proc.exitCode !== null) {
        resolve(true)
        return
      }
      const timer = setTimeout(() => resolve(false), 3000)
      proc.once('exit', () => {
        clearTimeout(timer)
        resolve(true)
      })
    })
    if (!exited && proc.pid) {
      appendLog(`优雅退出超时，强制清理进程树 pid=${proc.pid}`)
      if (process.platform === 'win32') {
        await new Promise(resolve => {
          execFile('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { windowsHide: true }, () => resolve())
        })
      } else {
        proc.kill('SIGTERM')
      }
    }
  }
}

async function launchBackendAndNavigate() {
  const generation = ++startGeneration
  recentBackendLogs.length = 0
  pushSplashState({ message: '正在准备空闲本地端口并启动设备引擎…', error: '' })

  if (mainWindow && !mainWindow.isDestroyed()) {
    await mainWindow.loadFile(path.join(__dirname, 'splash.html'))
  }

  await stopBackend()
  if (generation !== startGeneration) return

  backendPort = IS_DEV_UI ? 8765 : await pickFreePort(18765)
  shutdownToken = crypto.randomBytes(24).toString('hex')
  apiToken = crypto.randomBytes(24).toString('hex')
  const paths = resolveRuntimePaths()

  const env = {
    ...process.env,
    PYTHONIOENCODING: 'utf-8',
    UPHONE_HOST: '127.0.0.1',
    UPHONE_PORT: String(backendPort),
    UPHONE_SHUTDOWN_TOKEN: shutdownToken,
    UPHONE_API_TOKEN: apiToken,
  }
  if (paths.staticDir) env.UPHONE_STATIC_DIR = paths.staticDir
  if (paths.adbPath) env.UPHONE_ADB = paths.adbPath
  if (paths.scrcpyServerPath) env.UPHONE_SCRCPY_SERVER = paths.scrcpyServerPath

  let cmd = ''
  let args = []
  let cwd = paths.backendWorkspace

  if (paths.backendExe) {
    if (!fs.existsSync(paths.backendExe)) {
      pushSplashState({
        message: '未找到内置后端程序',
        error: `缺少可执行文件：${paths.backendExe}\n请先执行 npm run pack 构建打包资源。`,
      })
      return
    }
    cmd = paths.backendExe
    cwd = path.dirname(paths.backendExe)
  } else {
    cmd = process.env.UPHONE_PYTHON || 'python'
    args = ['run_backend.py']
  }

  appendLog(`启动后端: ${cmd} ${args.join(' ')} (port=${backendPort})`)
  const proc = spawn(cmd, args, {
    cwd,
    env,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  backendProc = proc

  const handleOutput = (tag, chunk) => {
    const lines = chunk.toString('utf-8').split(/\r?\n/)
    for (const line of lines) {
      if (line.trim()) appendLog(`[backend:${tag}] ${line}`)
    }
  }
  proc.stdout?.on('data', chunk => handleOutput('out', chunk))
  proc.stderr?.on('data', chunk => handleOutput('err', chunk))
  proc.on('exit', (code, signal) => {
    appendLog(`后端退出: code=${code}, signal=${signal}`)
  })

  try {
    pushSplashState({ message: `正在连接本地引擎（127.0.0.1:${backendPort}）…`, error: '' })
    await waitBackendReady(backendPort, proc, generation)
    if (generation !== startGeneration || !mainWindow || mainWindow.isDestroyed()) return
    appUrl = IS_DEV_UI ? 'http://127.0.0.1:5173/' : `http://127.0.0.1:${backendPort}/`
    await mainWindow.loadURL(appUrl)
  } catch (err) {
    const tail = recentBackendLogs.slice(-15).join('\n')
    pushSplashState({
      message: '后端引擎启动失败',
      error: `${err instanceof Error ? err.message : String(err)}\n\n${tail}`.trim(),
    })
  }
}

function buildMenu() {
  const template = [
    {
      label: '应用',
      submenu: [
        {
          label: '刷新界面',
          accelerator: 'F5',
          click: () => mainWindow && !mainWindow.isDestroyed() && mainWindow.reload(),
        },
        {
          label: '重启设备引擎',
          click: () => void launchBackendAndNavigate(),
        },
        {
          label: '打开日志目录',
          click: () => void shell.openPath(getLogDir()),
        },
        { type: 'separator' },
        {
          label: '退出',
          accelerator: 'CmdOrCtrl+Q',
          click: () => {
            isQuitting = true
            app.quit()
          },
        },
      ],
    },
    {
      label: '窗口',
      submenu: [
        {
          label: '置顶窗口',
          type: 'checkbox',
          checked: false,
          click: item => {
            if (mainWindow && !mainWindow.isDestroyed()) {
              mainWindow.setAlwaysOnTop(item.checked)
            }
          },
        },
        {
          label: '全屏切换',
          accelerator: 'F11',
          click: () => {
            if (mainWindow && !mainWindow.isDestroyed()) {
              mainWindow.setFullScreen(!mainWindow.isFullScreen())
            }
          },
        },
        {
          label: '开发者工具',
          accelerator: 'F12',
          click: () => {
            if (mainWindow && !mainWindow.isDestroyed()) {
              mainWindow.webContents.toggleDevTools()
            }
          },
        },
      ],
    },
  ]
  Menu.setApplicationMenu(Menu.buildFromTemplate(template))
}

function ensureTray() {
  if (tray) return
  const trayImgPath = resolveAsset('tray-icon.png')
  const icon = fs.existsSync(trayImgPath) ? nativeImage.createFromPath(trayImgPath) : nativeImage.createEmpty()
  tray = new Tray(icon)
  tray.setToolTip('USB 手机监控台')
  tray.setContextMenu(
    Menu.buildFromTemplate([
      {
        label: '显示主窗口',
        click: () => {
          if (mainWindow && !mainWindow.isDestroyed()) {
            if (mainWindow.isMinimized()) mainWindow.restore()
            mainWindow.show()
            mainWindow.focus()
          }
        },
      },
      {
        label: '刷新界面',
        click: () => mainWindow && !mainWindow.isDestroyed() && mainWindow.reload(),
      },
      {
        label: '重启设备引擎',
        click: () => void launchBackendAndNavigate(),
      },
      { type: 'separator' },
      {
        label: '退出应用',
        click: () => {
          isQuitting = true
          app.quit()
        },
      },
    ]),
  )
  tray.on('double-click', () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.show()
      mainWindow.focus()
    }
  })
}

function createWindow() {
  const iconPath = resolveAsset(process.platform === 'win32' ? 'icon.ico' : 'icon.png')
  const isDark = nativeTheme.shouldUseDarkColors
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 1024,
    minHeight: 680,
    title: 'USB 手机监控台',
    backgroundColor: isDark ? '#111214' : '#f5f5f7',
    autoHideMenuBar: true,
    ...(process.platform === 'win32'
      ? {
          titleBarStyle: 'hidden',
          titleBarOverlay: {
            color: '#00000000',
            symbolColor: isDark ? '#f5f5f7' : '#1d1d1f',
            height: 52,
          },
        }
      : {}),
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })

  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  mainWindow.webContents.on('will-navigate', (event, targetUrl) => {
    const allowedPrefixes = [`http://127.0.0.1:${backendPort}/`, 'file://']
    if (IS_DEV_UI) allowedPrefixes.push('http://127.0.0.1:5173/')
    if (!allowedPrefixes.some(prefix => targetUrl.startsWith(prefix))) {
      event.preventDefault()
    }
  })

  mainWindow.on('close', () => {
    appendLog('主窗口收到 close 事件')
  })

  mainWindow.on('closed', () => {
    appendLog('主窗口已关闭 (closed)')
    mainWindow = null
  })
}

function isAppOriginEvent(event) {
  const frameUrl = event?.senderFrame?.url || event?.sender?.getURL?.() || ''
  if (!frameUrl) return false
  const allowedPrefixes = [`http://127.0.0.1:${backendPort}/`]
  if (IS_DEV_UI) allowedPrefixes.push('http://127.0.0.1:5173/')
  return allowedPrefixes.some(prefix => frameUrl.startsWith(prefix))
}

function normalizePngBuffer(raw) {
  if (!raw) throw new Error('缺少截屏数据')
  let buf
  if (Buffer.isBuffer(raw)) {
    buf = raw
  } else if (raw instanceof ArrayBuffer) {
    buf = Buffer.from(raw)
  } else if (ArrayBuffer.isView(raw)) {
    buf = Buffer.from(raw.buffer, raw.byteOffset, raw.byteLength)
  } else {
    throw new Error('截屏数据格式无效')
  }
  if (buf.length === 0 || buf.length > 32 * 1024 * 1024) {
    throw new Error('截屏大小超出允许范围')
  }
  const pngSig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
  if (buf.length < 8 || !buf.subarray(0, 8).equals(pngSig)) {
    throw new Error('仅支持有效的 PNG 图片数据')
  }
  return buf
}

function sanitizePngFilename(rawName) {
  const base = path.basename(String(rawName || 'screenshot.png')).replace(/[\\/:*?"<>|\x00-\x1f]/g, '_')
  const cleaned = base.trim() || 'screenshot.png'
  return cleaned.toLowerCase().endsWith('.png') ? cleaned : `${cleaned}.png`
}

ipcMain.handle('splash:get-state', () => splashState)
ipcMain.handle('splash:retry', async () => {
  await launchBackendAndNavigate()
})
ipcMain.on('desktop:get-api-token-sync', event => {
  event.returnValue = isAppOriginEvent(event) ? apiToken : ''
})
ipcMain.handle('desktop:open-logs', async () => {
  await shell.openPath(getLogDir())
})
ipcMain.handle('desktop:open-release-url', async (event, rawUrl) => {
  if (!isAppOriginEvent(event)) {
    throw new Error('未授权的链接请求')
  }
  const target = typeof rawUrl === 'string' ? rawUrl.trim() : ''
  const allowedPrefix = 'https://github.com/xiaobai299/usb-phone-monitor/releases/'
  if (!target.startsWith(allowedPrefix)) {
    throw new Error('仅允许打开官方 GitHub Releases 页面')
  }
  await shell.openExternal(target)
  return { opened: true }
})
ipcMain.handle('desktop:save-png', async (event, payload) => {
  if (!isAppOriginEvent(event)) {
    throw new Error('未授权的保存请求')
  }
  const buffer = normalizePngBuffer(payload?.bytes)
  const safeName = sanitizePngFilename(payload?.defaultName)
  const targetWindow = BrowserWindow.fromWebContents(event.sender) || mainWindow
  let defaultDir = ''
  try {
    defaultDir = app.getPath('pictures')
  } catch {
    defaultDir = ''
  }
  if (!defaultDir) {
    try {
      defaultDir = app.getPath('downloads')
    } catch {
      defaultDir = DESKTOP_DIR
    }
  }
  const result = await dialog.showSaveDialog(targetWindow || undefined, {
    title: '保存手机截屏',
    defaultPath: path.join(defaultDir, safeName),
    filters: [{ name: 'PNG 图片', extensions: ['png'] }],
  })
  if (result.canceled || !result.filePath) {
    return { saved: false, canceled: true }
  }
  await fs.promises.writeFile(result.filePath, buffer)
  return { saved: true, canceled: false, path: result.filePath }
})
ipcMain.handle('desktop:copy-png', (event, rawBytes) => {
  if (!isAppOriginEvent(event)) {
    throw new Error('未授权的剪贴板请求')
  }
  const buffer = normalizePngBuffer(rawBytes)
  const image = nativeImage.createFromBuffer(buffer)
  if (image.isEmpty()) {
    throw new Error('无法解析 PNG 图片')
  }
  clipboard.writeImage(image)
  return { copied: true }
})
ipcMain.handle('desktop:restart-backend', async event => {
  if (!isAppOriginEvent(event)) {
    throw new Error('未授权的重启请求')
  }
  await launchBackendAndNavigate()
  return { restarting: true }
})
ipcMain.handle('desktop:set-theme', (event, theme) => {
  if (!isAppOriginEvent(event)) return
  const isDark = theme === 'dark'
  if (mainWindow && !mainWindow.isDestroyed()) {
    try {
      mainWindow.setBackgroundColor(isDark ? '#111214' : '#f5f5f7')
      if (process.platform === 'win32' && typeof mainWindow.setTitleBarOverlay === 'function') {
        mainWindow.setTitleBarOverlay({
          color: '#00000000',
          symbolColor: isDark ? '#f5f5f7' : '#1d1d1f',
          height: 52,
        })
      }
    } catch {
      // 忽略不支持动态标题栏的环境
    }
  }
})

const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.show()
      mainWindow.focus()
    }
  })

  app.whenReady().then(async () => {
    buildMenu()
    createWindow()
    ensureTray()
    await launchBackendAndNavigate()
  })

  app.on('window-all-closed', () => {
    appendLog('触发 window-all-closed，准备退出应用')
    isQuitting = true
    app.quit()
  })

  let cleanupDone = false
  app.on('before-quit', event => {
    if (cleanupDone) return
    appendLog('触发 before-quit，开始回收后端')
    event.preventDefault()
    isQuitting = true
    void stopBackend().finally(() => {
      cleanupDone = true
      if (tray) {
        tray.destroy()
        tray = null
      }
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.destroy()
      }
      appendLog('清理完成，调用 app.exit(0)')
      app.exit(0)
    })
  })
}
