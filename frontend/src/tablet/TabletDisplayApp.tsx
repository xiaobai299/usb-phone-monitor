import { useCallback, useEffect, useRef, useState } from 'react'
import type {
  FormEvent,
  PointerEvent as ReactPointerEvent,
  WheelEvent as ReactWheelEvent,
} from 'react'
import { useDisplayStream } from './useDisplayStream'
import type {
  DesktopShortcutName,
  DisplayResolution,
  DisplayStreamStatus,
  FitMode,
  PointerButton,
  SharpenMode,
  TouchMode,
} from './types'

const SHARPEN_ITEMS: ReadonlyArray<{ value: SharpenMode; label: string }> = [
  { value: 'off', label: '关闭' },
  { value: 'mild', label: '轻度' },
  { value: 'strong', label: '强力' },
]

const LONG_PRESS_MS = 550
const MOVE_CANCEL_PX = 10
const TOOLBAR_AUTO_HIDE_MS = 5000
const WHEEL_SENSITIVITY = 3

interface UphoneNativeBridgeLike {
  setBrightness?: (level: number) => void
  getBrightness?: () => number
  exitApp?: () => void
}

function getNativeBridge(): UphoneNativeBridgeLike | null {
  if (typeof window === 'undefined') return null
  const bridge = (window as unknown as { UphoneNative?: UphoneNativeBridgeLike }).UphoneNative
  return bridge && typeof bridge === 'object' ? bridge : null
}

interface ShortcutCatalogItem {
  name: DesktopShortcutName
  label: string
  hint: string
}

const SHORTCUT_CATALOG: ReadonlyArray<ShortcutCatalogItem> = [
  { name: 'desktop', label: '显示桌面', hint: 'Win+D' },
  { name: 'task_view', label: '切换窗口', hint: 'Win+Tab' },
  { name: 'screenshot', label: '区域截图', hint: 'Win+Shift+S' },
  { name: 'copy', label: '复制', hint: 'Ctrl+C' },
  { name: 'paste', label: '粘贴', hint: 'Ctrl+V' },
  { name: 'undo', label: '撤销', hint: 'Ctrl+Z' },
  { name: 'redo', label: '重做', hint: 'Ctrl+Y' },
  { name: 'alt_tab', label: '切应用', hint: 'Alt+Tab' },
  { name: 'select_all', label: '全选', hint: 'Ctrl+A' },
  { name: 'save', label: '保存', hint: 'Ctrl+S' },
  { name: 'find', label: '查找', hint: 'Ctrl+F' },
  { name: 'close_tab', label: '关标签', hint: 'Ctrl+W' },
  { name: 'reopen_tab', label: '恢复标签', hint: 'Ctrl+Shift+T' },
  { name: 'refresh', label: '刷新', hint: 'F5' },
  { name: 'fullscreen', label: '窗口全屏', hint: 'F11' },
  { name: 'media_play', label: '播放暂停', hint: 'Media' },
  { name: 'vol_mute', label: '静音', hint: 'Mute' },
  { name: 'vol_up', label: '音量 +', hint: 'Vol+' },
  { name: 'vol_down', label: '音量 −', hint: 'Vol−' },
  { name: 'lock_pc', label: '锁屏', hint: 'Win+L' },
]

const SHORTCUT_MAP: ReadonlyMap<DesktopShortcutName, ShortcutCatalogItem> = new Map(
  SHORTCUT_CATALOG.map(item => [item.name, item]),
)

const DEFAULT_SHORTCUT_SLOTS: readonly DesktopShortcutName[] = [
  'desktop',
  'task_view',
  'screenshot',
  'copy',
  'paste',
  'undo',
]

const SHORTCUT_STORAGE_KEY = 'uphone.tablet.shortcuts.v1'

function loadCustomShortcutSlots(): DesktopShortcutName[] {
  if (typeof window === 'undefined') return [...DEFAULT_SHORTCUT_SLOTS]
  try {
    const raw = window.localStorage.getItem(SHORTCUT_STORAGE_KEY)
    if (!raw) return [...DEFAULT_SHORTCUT_SLOTS]
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return [...DEFAULT_SHORTCUT_SLOTS]
    const valid = parsed
      .filter((item): item is DesktopShortcutName => typeof item === 'string' && SHORTCUT_MAP.has(item as DesktopShortcutName))
      .slice(0, 6)
    while (valid.length < 6) {
      const fallback = DEFAULT_SHORTCUT_SLOTS[valid.length]
      valid.push(fallback)
    }
    return valid
  } catch {
    return [...DEFAULT_SHORTCUT_SLOTS]
  }
}

function saveCustomShortcutSlots(slots: readonly DesktopShortcutName[]): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(SHORTCUT_STORAGE_KEY, JSON.stringify(slots.slice(0, 6)))
  } catch {
    // 忽略存储限制
  }
}

interface WakeLockSentinelLike {
  readonly released: boolean
  release(): Promise<void>
  addEventListener?: (type: 'release', listener: () => void) => void
}

interface WakeLockApiLike {
  request(type: 'screen'): Promise<WakeLockSentinelLike>
}

function getWakeLockApi(): WakeLockApiLike | null {
  if (typeof navigator === 'undefined') return null
  const candidate = (navigator as unknown as { wakeLock?: WakeLockApiLike }).wakeLock
  return candidate && typeof candidate.request === 'function' ? candidate : null
}

interface MappedPoint {
  x: number
  y: number
  inside: boolean
}

interface RippleFeedback {
  id: number
  x: number
  y: number
  label: string
}

type GesturePhase = 'idle' | 'single' | 'two-finger' | 'cooldown'

interface GestureState {
  phase: GesturePhase
  primaryId: number | null
  primaryPointerType: string
  primaryButton: PointerButton
  startClientX: number
  startClientY: number
  startNormX: number
  startNormY: number
  lastNormX: number
  lastNormY: number
  downSent: boolean
  longPressFired: boolean
  longPressTimer: number | undefined
  lastMidX: number
  lastMidY: number
  pointers: Map<number, { x: number; y: number }>
}

function createInitialGestureState(): GestureState {
  return {
    phase: 'idle',
    primaryId: null,
    primaryPointerType: 'touch',
    primaryButton: 'left',
    startClientX: 0,
    startClientY: 0,
    startNormX: 0,
    startNormY: 0,
    lastNormX: 0,
    lastNormY: 0,
    downSent: false,
    longPressFired: false,
    longPressTimer: undefined,
    lastMidX: 0,
    lastMidY: 0,
    pointers: new Map(),
  }
}

function stripTokenFromUrl(): void {
  if (typeof window === 'undefined') return
  try {
    const url = new URL(window.location.href)
    if (url.searchParams.has('token')) {
      url.searchParams.delete('token')
      window.history.replaceState(null, '', url.toString())
    }
  } catch {
    // 忽略特殊环境 history 限制
  }
}

function readTokenFromUrl(): string {
  if (typeof window === 'undefined') return ''
  const raw = new URLSearchParams(window.location.search).get('token')?.trim() ?? ''
  if (raw) {
    // 读取入内存后立即从地址栏清除明文 token，避免留存在历史记录/截图中
    stripTokenFromUrl()
  }
  return raw
}

function isNativeAppShell(): boolean {
  if (typeof window === 'undefined') return false
  return new URLSearchParams(window.location.search).get('app') === '1'
}

function syncTokenToUrl(_nextToken: string): void {
  // 令牌仅保活在内存状态中，绝不写回地址栏
  stripTokenFromUrl()
}

function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value))
}

/**
 * 将屏幕 clientX/clientY 按当前 Canvas 元素矩形与 object-contain / object-cover 渲染区
 * 精确映射为视频帧 [0, 1] 归一化坐标：
 * - contain 模式自动扣除四周黑边偏移；
 * - cover 模式自动计入溢出裁切偏移。
 */
function mapClientToVideoNorm(
  canvas: HTMLCanvasElement | null,
  resolution: DisplayResolution | null,
  fitMode: FitMode,
  clientX: number,
  clientY: number,
): MappedPoint | null {
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  const elemW = rect.width
  const elemH = rect.height
  const videoW = canvas.width || resolution?.width || 0
  const videoH = canvas.height || resolution?.height || 0

  if (elemW <= 0 || elemH <= 0 || videoW <= 0 || videoH <= 0) return null

  const scale =
    fitMode === 'cover'
      ? Math.max(elemW / videoW, elemH / videoH)
      : Math.min(elemW / videoW, elemH / videoH)

  const renderW = videoW * scale
  const renderH = videoH * scale
  const offsetX = (elemW - renderW) / 2
  const offsetY = (elemH - renderH) / 2

  const rawX = (clientX - rect.left - offsetX) / renderW
  const rawY = (clientY - rect.top - offsetY) / renderH
  const inside = rawX >= 0 && rawX <= 1 && rawY >= 0 && rawY <= 1

  return {
    x: clamp01(rawX),
    y: clamp01(rawY),
    inside,
  }
}

function mouseButtonFromEvent(button: number): PointerButton {
  if (button === 2) return 'right'
  if (button === 1) return 'middle'
  return 'left'
}

function getTwoPointerMidpoint(
  pointers: Map<number, { x: number; y: number }>,
): { x: number; y: number } | null {
  const iter = pointers.values()
  const first = iter.next().value
  const second = iter.next().value
  if (!first || !second) return null
  return {
    x: (first.x + second.x) / 2,
    y: (first.y + second.y) / 2,
  }
}

function statusMeta(status: DisplayStreamStatus): {
  label: string
  dotClass: string
} {
  switch (status) {
    case 'live':
      return { label: '实时', dotClass: 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.8)]' }
    case 'connecting':
      return { label: '连接中', dotClass: 'bg-cyan-400 animate-pulse' }
    case 'reconnecting':
      return { label: '重连中', dotClass: 'bg-amber-400 animate-pulse' }
    case 'unauthorized':
      return { label: '未授权', dotClass: 'bg-rose-500' }
    case 'error':
      return { label: '异常', dotClass: 'bg-rose-500' }
    case 'idle':
      return { label: '待机', dotClass: 'bg-slate-400' }
  }
}

/** Android 平板浏览器全屏副屏接收页（/tablet） */
export function TabletDisplayApp() {
  const [token, setToken] = useState<string>(() => readTokenFromUrl())
  const [tokenInput, setTokenInput] = useState<string>(token)
  const [showTokenModal, setShowTokenModal] = useState(false)

  const [fitMode, setFitMode] = useState<FitMode>('contain')
  const [touchMode, setTouchMode] = useState<TouchMode>('control')
  const [toolbarOpen, setToolbarOpen] = useState(false)
  const [shortcutSlots, setShortcutSlots] = useState<DesktopShortcutName[]>(() =>
    loadCustomShortcutSlots(),
  )
  const [editingShortcuts, setEditingShortcuts] = useState(false)
  const [editingSlotIdx, setEditingSlotIdx] = useState(0)
  const [showMiniHud, setShowMiniHud] = useState(false)
  const [showKeyboardBar, setShowKeyboardBar] = useState(false)
  const [keyboardText, setKeyboardText] = useState('')
  const [brightness, setBrightness] = useState<number>(-1)
  const [confirmDisconnect, setConfirmDisconnect] = useState(false)
  const [isFullscreen, setIsFullscreen] = useState(false)
  const [wakeLockDesired, setWakeLockDesired] = useState(false)
  const [wakeLockActive, setWakeLockActive] = useState(false)
  const [toast, setToast] = useState<string | null>(null)
  const [ripple, setRipple] = useState<RippleFeedback | null>(null)

  const stream = useDisplayStream(token || null)

  const gestureRef = useRef<GestureState>(createInitialGestureState())
  const toolbarHideTimerRef = useRef<number | undefined>(undefined)
  const confirmDisconnectTimerRef = useRef<number | undefined>(undefined)
  const edgeSwipeStartXRef = useRef<number | null>(null)
  const keyboardInputRef = useRef<HTMLInputElement>(null)
  const toastTimerRef = useRef<number | undefined>(undefined)
  const rippleTimerRef = useRef<number | undefined>(undefined)
  const wakeLockSentinelRef = useRef<WakeLockSentinelLike | null>(null)

  const wakeLockSupported = getWakeLockApi() !== null
  const nativeBridge = getNativeBridge()
  const hasNativeBrightness = Boolean(nativeBridge?.setBrightness)

  const showToast = useCallback((message: string) => {
    setToast(message)
    if (toastTimerRef.current !== undefined) {
      window.clearTimeout(toastTimerRef.current)
    }
    toastTimerRef.current = window.setTimeout(() => {
      toastTimerRef.current = undefined
      setToast(null)
    }, 2400)
  }, [])

  const showRipple = useCallback((x: number, y: number, label: string) => {
    setRipple({ id: Date.now(), x, y, label })
    if (rippleTimerRef.current !== undefined) {
      window.clearTimeout(rippleTimerRef.current)
    }
    rippleTimerRef.current = window.setTimeout(() => {
      rippleTimerRef.current = undefined
      setRipple(null)
    }, 480)
  }, [])

  const editingShortcutsRef = useRef(editingShortcuts)
  editingShortcutsRef.current = editingShortcuts

  const scheduleToolbarAutoHide = useCallback(() => {
    if (toolbarHideTimerRef.current !== undefined) {
      window.clearTimeout(toolbarHideTimerRef.current)
      toolbarHideTimerRef.current = undefined
    }
    if (editingShortcutsRef.current) return
    toolbarHideTimerRef.current = window.setTimeout(() => {
      toolbarHideTimerRef.current = undefined
      setToolbarOpen(false)
    }, TOOLBAR_AUTO_HIDE_MS)
  }, [])

  const openToolbar = useCallback(() => {
    setToolbarOpen(true)
    scheduleToolbarAutoHide()
  }, [scheduleToolbarAutoHide])

  const closeToolbar = useCallback(() => {
    if (toolbarHideTimerRef.current !== undefined) {
      window.clearTimeout(toolbarHideTimerRef.current)
      toolbarHideTimerRef.current = undefined
    }
    setToolbarOpen(false)
    setEditingShortcuts(false)
    setConfirmDisconnect(false)
  }, [])

  const handleReplaceShortcutSlot = useCallback(
    (nextName: DesktopShortcutName) => {
      setShortcutSlots(prev => {
        const next = [...prev]
        next[editingSlotIdx] = nextName
        saveCustomShortcutSlots(next)
        return next
      })
      const label = SHORTCUT_MAP.get(nextName)?.label ?? nextName
      showToast(`已将第 ${editingSlotIdx + 1} 格设为「${label}」`)
    },
    [editingSlotIdx, showToast],
  )

  const handleResetShortcuts = useCallback(() => {
    const defaults = [...DEFAULT_SHORTCUT_SLOTS]
    setShortcutSlots(defaults)
    saveCustomShortcutSlots(defaults)
    showToast('已恢复默认 6 个快捷指令')
  }, [showToast])

  const clearLongPressTimer = useCallback(() => {
    const g = gestureRef.current
    if (g.longPressTimer !== undefined) {
      window.clearTimeout(g.longPressTimer)
      g.longPressTimer = undefined
    }
  }, [])

  const resetGesture = useCallback(
    (releaseActiveDown: boolean) => {
      const g = gestureRef.current
      clearLongPressTimer()
      if (releaseActiveDown && g.downSent) {
        stream.sendPointer('up', g.lastNormX, g.lastNormY, g.primaryButton)
      }
      g.phase = 'idle'
      g.primaryId = null
      g.downSent = false
      g.longPressFired = false
      g.pointers.clear()
    },
    [clearLongPressTimer, stream],
  )

  // 全屏状态同步
  useEffect(() => {
    const syncFullscreen = () => {
      setIsFullscreen(Boolean(document.fullscreenElement))
    }
    syncFullscreen()
    document.addEventListener('fullscreenchange', syncFullscreen)
    return () => {
      document.removeEventListener('fullscreenchange', syncFullscreen)
    }
  }, [])

  // 防息屏 WakeLock 管理（切回前台时自动重新申请）
  const acquireWakeLock = useCallback(async (silent = false): Promise<boolean> => {
    const wl = getWakeLockApi()
    if (!wl) {
      setWakeLockActive(false)
      if (!silent) showToast('当前浏览器不支持防息屏（WakeLock）')
      return false
    }
    try {
      if (wakeLockSentinelRef.current && !wakeLockSentinelRef.current.released) {
        setWakeLockActive(true)
        return true
      }
      const sentinel = await wl.request('screen')
      wakeLockSentinelRef.current = sentinel
      setWakeLockActive(true)
      const handleRelease = () => {
        if (wakeLockSentinelRef.current === sentinel) {
          wakeLockSentinelRef.current = null
        }
        setWakeLockActive(false)
      }
      sentinel.addEventListener?.('release', handleRelease)
      return true
    } catch {
      setWakeLockActive(false)
      if (!silent) showToast('防息屏开启失败，请确认页面处于前台且浏览器允许')
      return false
    }
  }, [showToast])

  const releaseWakeLock = useCallback(async () => {
    const sentinel = wakeLockSentinelRef.current
    wakeLockSentinelRef.current = null
    setWakeLockActive(false)
    if (sentinel && !sentinel.released) {
      try {
        await sentinel.release()
      } catch {
        // 忽略释放异常
      }
    }
  }, [])

  useEffect(() => {
    const handleVisibility = () => {
      if (document.visibilityState === 'visible' && wakeLockDesired) {
        void acquireWakeLock(true)
      }
    }
    document.addEventListener('visibilitychange', handleVisibility)
    return () => {
      document.removeEventListener('visibilitychange', handleVisibility)
    }
  }, [wakeLockDesired, acquireWakeLock])

  // 组件卸载清理定时器、手势与 WakeLock
  useEffect(() => {
    return () => {
      if (toolbarHideTimerRef.current !== undefined) {
        window.clearTimeout(toolbarHideTimerRef.current)
      }
      if (confirmDisconnectTimerRef.current !== undefined) {
        window.clearTimeout(confirmDisconnectTimerRef.current)
      }
      if (toastTimerRef.current !== undefined) {
        window.clearTimeout(toastTimerRef.current)
      }
      if (rippleTimerRef.current !== undefined) {
        window.clearTimeout(rippleTimerRef.current)
      }
      const g = gestureRef.current
      if (g.longPressTimer !== undefined) {
        window.clearTimeout(g.longPressTimer)
      }
      void releaseWakeLock()
    }
  }, [releaseWakeLock])

  const canControl =
    touchMode === 'control' && stream.touchEnabled && stream.status === 'live'

  // 当触控被关闭或流断开时，中止残留拖拽
  useEffect(() => {
    if (!canControl) {
      resetGesture(true)
    }
  }, [canControl, resetGesture])

  // 失焦时防止按键卡死
  useEffect(() => {
    const handleBlur = () => resetGesture(true)
    window.addEventListener('blur', handleBlur)
    return () => window.removeEventListener('blur', handleBlur)
  }, [resetGesture])

  const toggleFullscreen = useCallback(async () => {
    scheduleToolbarAutoHide()
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen()
      } else if (typeof document.documentElement.requestFullscreen === 'function') {
        await document.documentElement.requestFullscreen()
      } else {
        showToast('当前浏览器不支持全屏 API')
      }
    } catch {
      showToast('切换全屏失败，请使用浏览器全屏按钮')
    }
  }, [scheduleToolbarAutoHide, showToast])

  const toggleWakeLock = useCallback(async () => {
    scheduleToolbarAutoHide()
    if (wakeLockDesired || wakeLockActive) {
      setWakeLockDesired(false)
      await releaseWakeLock()
      showToast('已关闭防息屏')
      return
    }
    setWakeLockDesired(true)
    const ok = await acquireWakeLock(false)
    if (ok) {
      showToast('已开启屏幕常亮')
    } else {
      setWakeLockDesired(false)
    }
  }, [wakeLockDesired, wakeLockActive, acquireWakeLock, releaseWakeLock, scheduleToolbarAutoHide, showToast])

  const toggleTouchMode = useCallback(() => {
    scheduleToolbarAutoHide()
    if (!stream.touchEnabled) {
      // 若电脑端锁定了触控，尝试从平板双向解锁
      const sent = stream.setRemoteTouchEnabled(true)
      setTouchMode('control')
      showToast(sent ? '已恢复触控操控模式（与电脑端同步）' : '已切换为触控操控模式')
      return
    }
    const next: TouchMode = touchMode === 'control' ? 'view' : 'control'
    setTouchMode(next)
    stream.setRemoteTouchEnabled(next === 'control')
    showToast(next === 'control' ? '已切换为触控操控模式' : '已锁定为仅观看防误触模式')
  }, [scheduleToolbarAutoHide, showToast, stream, touchMode])

  const handleTriggerShortcut = useCallback(
    (name: DesktopShortcutName, label: string) => {
      scheduleToolbarAutoHide()
      const ok = stream.sendShortcut(name)
      showToast(ok ? `已发送：${label}` : '输入通道未连接，暂无法发送快捷键')
    },
    [scheduleToolbarAutoHide, stream, showToast],
  )

  const handleOpenKeyboard = useCallback(() => {
    closeToolbar()
    setShowKeyboardBar(true)
    window.setTimeout(() => {
      keyboardInputRef.current?.focus()
    }, 60)
  }, [closeToolbar])

  const handleKeyboardSubmit = useCallback(
    (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      const payload = keyboardText
      if (!payload) return
      const ok = stream.sendText(payload)
      if (ok) {
        setKeyboardText('')
        showToast('已发送文字到电脑光标位置')
      } else {
        showToast('输入通道未连接，发送失败')
      }
    },
    [keyboardText, stream, showToast],
  )

  const handleBrightnessChange = useCallback(
    (nextLevel: number) => {
      scheduleToolbarAutoHide()
      setBrightness(nextLevel)
      if (nativeBridge?.setBrightness) {
        try {
          nativeBridge.setBrightness(nextLevel)
        } catch {
          // 忽略桥接异常
        }
      }
    },
    [scheduleToolbarAutoHide, nativeBridge],
  )

  const handleDisconnectAndCollapse = useCallback(() => {
    scheduleToolbarAutoHide()
    if (!confirmDisconnect) {
      setConfirmDisconnect(true)
      if (confirmDisconnectTimerRef.current !== undefined) {
        window.clearTimeout(confirmDisconnectTimerRef.current)
      }
      confirmDisconnectTimerRef.current = window.setTimeout(() => {
        confirmDisconnectTimerRef.current = undefined
        setConfirmDisconnect(false)
      }, 3200)
      showToast('再次点击确认断开并收起电脑副屏')
      return
    }
    setConfirmDisconnect(false)
    resetGesture(true)
    closeToolbar()
    setShowKeyboardBar(false)
    const sent = stream.disconnectSession()
    showToast(sent ? '已通知电脑断开副屏并切回单屏' : '已断开当前连接')
    if (nativeBridge?.exitApp) {
      window.setTimeout(() => {
        try {
          nativeBridge.exitApp?.()
        } catch {
          // 忽略
        }
      }, 360)
    }
  }, [
    scheduleToolbarAutoHide,
    confirmDisconnect,
    resetGesture,
    closeToolbar,
    stream,
    showToast,
    nativeBridge,
  ])

  const handleEdgePointerDown = useCallback((event: ReactPointerEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    edgeSwipeStartXRef.current = event.clientX
  }, [])

  const handleEdgePointerMove = useCallback(
    (event: ReactPointerEvent<HTMLButtonElement>) => {
      event.stopPropagation()
      if (edgeSwipeStartXRef.current === null) return
      if (edgeSwipeStartXRef.current - event.clientX >= 22) {
        edgeSwipeStartXRef.current = null
        openToolbar()
      }
    },
    [openToolbar],
  )

  const handleEdgePointerEnd = useCallback((event: ReactPointerEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    edgeSwipeStartXRef.current = null
  }, [])

  const toggleFitMode = useCallback(() => {
    scheduleToolbarAutoHide()
    setFitMode(prev => {
      const next: FitMode = prev === 'contain' ? 'cover' : 'contain'
      showToast(next === 'contain' ? '画面比例：等比完整' : '画面比例：铺满屏幕')
      return next
    })
  }, [scheduleToolbarAutoHide, showToast])

  const selectSharpenMode = useCallback(
    (next: SharpenMode) => {
      scheduleToolbarAutoHide()
      stream.setSharpenMode(next)
      const label =
        next === 'off'
          ? '已关闭文字锐化（原画）'
          : next === 'mild'
            ? '已开启轻度文字锐化（GPU CAS）'
            : '已开启强力文字锐化（GPU CAS）'
      showToast(label)
    },
    [scheduleToolbarAutoHide, stream, showToast],
  )

  const handleReconnect = useCallback(() => {
    scheduleToolbarAutoHide()
    resetGesture(true)
    stream.reconnect()
    showToast('正在重新连接副屏…')
  }, [scheduleToolbarAutoHide, resetGesture, stream, showToast])

  const handleTokenSubmit = useCallback(
    (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      const cleaned = tokenInput.trim()
      if (!cleaned) {
        showToast('请先粘贴电脑端生成的访问令牌')
        return
      }
      syncTokenToUrl(cleaned)
      setShowTokenModal(false)
      if (cleaned === token) {
        stream.reconnect()
      } else {
        setToken(cleaned)
      }
    },
    [tokenInput, token, stream, showToast],
  )

  const handlePointerDown = useCallback(
    (event: ReactPointerEvent<HTMLCanvasElement>) => {
      if (toolbarOpen) {
        closeToolbar()
      }
      if (!canControl) return

      const canvas = stream.canvasRef.current
      const mapped = mapClientToVideoNorm(
        canvas,
        stream.resolution,
        fitMode,
        event.clientX,
        event.clientY,
      )
      if (!mapped) return

      const g = gestureRef.current

      // 鼠标设备（如平板外接蓝牙鼠标）直接映射左右中键
      if (event.pointerType === 'mouse') {
        if (!mapped.inside) return
        try {
          event.currentTarget.setPointerCapture(event.pointerId)
        } catch {
          // 忽略不支持场景
        }
        const button = mouseButtonFromEvent(event.button)
        g.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY })
        g.phase = 'single'
        g.primaryId = event.pointerId
        g.primaryPointerType = 'mouse'
        g.primaryButton = button
        g.startClientX = event.clientX
        g.startClientY = event.clientY
        g.startNormX = mapped.x
        g.startNormY = mapped.y
        g.lastNormX = mapped.x
        g.lastNormY = mapped.y
        g.downSent = true
        g.longPressFired = false
        stream.sendPointer('down', mapped.x, mapped.y, button)
        return
      }

      // 触控 / 手写笔：首指落在黑边外不触发点击
      if (g.pointers.size === 0 && !mapped.inside) {
        return
      }

      try {
        event.currentTarget.setPointerCapture(event.pointerId)
      } catch {
        // 忽略 capture 异常
      }

      g.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY })

      if (g.pointers.size === 1) {
        clearLongPressTimer()
        g.phase = 'single'
        g.primaryId = event.pointerId
        g.primaryPointerType = event.pointerType
        g.primaryButton = 'left'
        g.startClientX = event.clientX
        g.startClientY = event.clientY
        g.startNormX = mapped.x
        g.startNormY = mapped.y
        g.lastNormX = mapped.x
        g.lastNormY = mapped.y
        g.downSent = false
        g.longPressFired = false

        const pressClientX = event.clientX
        const pressClientY = event.clientY
        g.longPressTimer = window.setTimeout(() => {
          g.longPressTimer = undefined
          if (g.phase !== 'single' || g.primaryId !== event.pointerId || g.downSent) {
            return
          }
          g.longPressFired = true
          stream.sendPointer('rightclick', g.lastNormX, g.lastNormY, 'right')
          showRipple(pressClientX, pressClientY, '右键')
          try {
            navigator.vibrate?.(18)
          } catch {
            // 忽略不支持震动
          }
        }, LONG_PRESS_MS)
        return
      }

      // 第二根手指按下：进入双指滚动，取消长按与左键拖拽
      if (g.pointers.size >= 2) {
        clearLongPressTimer()
        if (g.downSent) {
          stream.sendPointer('up', g.lastNormX, g.lastNormY, g.primaryButton)
          g.downSent = false
        }
        g.phase = 'two-finger'
        g.longPressFired = false
        const mid = getTwoPointerMidpoint(g.pointers)
        if (mid) {
          g.lastMidX = mid.x
          g.lastMidY = mid.y
        }
      }
    },
    [toolbarOpen, closeToolbar, canControl, stream, fitMode, clearLongPressTimer, showRipple],
  )

  const handlePointerMove = useCallback(
    (event: ReactPointerEvent<HTMLCanvasElement>) => {
      if (!canControl) return

      const canvas = stream.canvasRef.current
      const mapped = mapClientToVideoNorm(
        canvas,
        stream.resolution,
        fitMode,
        event.clientX,
        event.clientY,
      )
      if (!mapped) return

      const g = gestureRef.current

      // 鼠标悬停移动（未按下时也实时同步光标）
      if (event.pointerType === 'mouse' && g.phase === 'idle') {
        if (mapped.inside) {
          stream.sendPointer('move', mapped.x, mapped.y)
        }
        return
      }

      if (!g.pointers.has(event.pointerId)) return
      g.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY })

      // 双指滑动 -> wheel 滚轮事件
      if (g.phase === 'two-finger' && g.pointers.size >= 2) {
        const mid = getTwoPointerMidpoint(g.pointers)
        if (!mid) return
        const dx = mid.x - g.lastMidX
        const dy = mid.y - g.lastMidY
        g.lastMidX = mid.x
        g.lastMidY = mid.y

        const midMapped = mapClientToVideoNorm(
          canvas,
          stream.resolution,
          fitMode,
          mid.x,
          mid.y,
        )
        if (!midMapped) return
        const deltaX = dx * WHEEL_SENSITIVITY
        const deltaY = dy * WHEEL_SENSITIVITY
        if (Math.abs(deltaX) >= 1 || Math.abs(deltaY) >= 1) {
          stream.sendWheel(midMapped.x, midMapped.y, deltaX, deltaY)
        }
        return
      }

      if (g.phase !== 'single' || g.primaryId !== event.pointerId) return
      if (g.longPressFired) return

      g.lastNormX = mapped.x
      g.lastNormY = mapped.y

      if (g.primaryPointerType === 'mouse') {
        stream.sendPointer('move', mapped.x, mapped.y, g.primaryButton)
        return
      }

      // 触控单指：位移超过阈值后立刻开始左键拖拽（窗口拖动 / 文本选中）
      if (!g.downSent) {
        const dist = Math.hypot(
          event.clientX - g.startClientX,
          event.clientY - g.startClientY,
        )
        if (dist < MOVE_CANCEL_PX) return

        clearLongPressTimer()
        g.downSent = true
        stream.sendPointer('down', g.startNormX, g.startNormY, 'left')
      }

      stream.sendPointer('move', mapped.x, mapped.y, 'left')
    },
    [canControl, stream, fitMode, clearLongPressTimer],
  )

  const handlePointerEnd = useCallback(
    (event: ReactPointerEvent<HTMLCanvasElement>, cancelled: boolean) => {
      const g = gestureRef.current
      if (!g.pointers.has(event.pointerId)) return

      try {
        if (event.currentTarget.hasPointerCapture(event.pointerId)) {
          event.currentTarget.releasePointerCapture(event.pointerId)
        }
      } catch {
        // 忽略释放 capture 异常
      }

      const canvas = stream.canvasRef.current
      const mapped = mapClientToVideoNorm(
        canvas,
        stream.resolution,
        fitMode,
        event.clientX,
        event.clientY,
      )
      const releaseX = mapped ? mapped.x : g.lastNormX
      const releaseY = mapped ? mapped.y : g.lastNormY

      g.pointers.delete(event.pointerId)

      if (g.phase === 'two-finger' || g.phase === 'cooldown') {
        clearLongPressTimer()
        g.phase = g.pointers.size === 0 ? 'idle' : 'cooldown'
        return
      }

      if (g.phase === 'single' && g.primaryId === event.pointerId) {
        clearLongPressTimer()
        if (!cancelled && canControl && !g.longPressFired) {
          if (g.downSent) {
            stream.sendPointer('up', releaseX, releaseY, g.primaryButton)
          } else {
            // 单指轻点：依次发送 down + up
            stream.sendPointer('down', releaseX, releaseY, 'left')
            stream.sendPointer('up', releaseX, releaseY, 'left')
          }
        } else if (cancelled && g.downSent) {
          stream.sendPointer('up', releaseX, releaseY, g.primaryButton)
        }
        g.downSent = false
        g.longPressFired = false
        g.primaryId = null
        g.phase = 'idle'
      }
    },
    [stream, fitMode, clearLongPressTimer, canControl],
  )

  const handleWheel = useCallback(
    (event: ReactWheelEvent<HTMLCanvasElement>) => {
      if (!canControl) return
      const mapped = mapClientToVideoNorm(
        stream.canvasRef.current,
        stream.resolution,
        fitMode,
        event.clientX,
        event.clientY,
      )
      if (!mapped || !mapped.inside) return
      // 硬件鼠标滚轮：浏览器 deltaY > 0 为向下滚，对应 Windows 负 WHEEL_DELTA
      stream.sendWheel(mapped.x, mapped.y, event.deltaX, -event.deltaY)
    },
    [canControl, stream, fitMode],
  )

  const needsAuthScreen =
    !token || stream.status === 'unauthorized' || showTokenModal

  const showConnectingOverlay =
    !needsAuthScreen &&
    (stream.status === 'connecting' ||
      stream.status === 'reconnecting' ||
      stream.status === 'error' ||
      (stream.status === 'live' && stream.renderMode === 'none'))

  const { label: statusLabel, dotClass } = statusMeta(stream.status)
  const resolutionLabel = stream.resolution
    ? `${stream.resolution.width}×${stream.resolution.height}`
    : '--'
  const latencyLabel = stream.rttMs !== null ? `${stream.rttMs} ms` : '-- ms'
  const renderBadge =
    stream.renderMode === 'hevc'
      ? stream.chroma === '444'
        ? 'H.265 4:4:4'
        : 'H.265'
      : stream.renderMode === 'h264'
        ? stream.chroma === '444'
          ? 'H.264 4:4:4'
          : 'H.264'
        : stream.renderMode === 'jpeg'
          ? 'JPEG'
          : '等待画面'

  const browserDimOpacity =
    !hasNativeBrightness && brightness >= 0 ? Math.min(0.75, Math.max(0, 1 - brightness)) : 0
  const effectiveTouchActive = touchMode === 'control' && stream.touchEnabled

  return (
    <div
      className="fixed inset-0 h-[100dvh] w-[100dvw] overflow-hidden bg-black select-none touch-none"
      style={{ WebkitTouchCallout: 'none', WebkitUserSelect: 'none' }}
      onContextMenu={e => e.preventDefault()}
    >
      {/* 全屏视频画布 */}
      <canvas
        ref={stream.canvasRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={e => handlePointerEnd(e, false)}
        onPointerCancel={e => handlePointerEnd(e, true)}
        onWheel={handleWheel}
        className={`block h-full w-full touch-none ${
          fitMode === 'cover' ? 'object-cover' : 'object-contain'
        } ${canControl ? 'cursor-crosshair' : 'cursor-default'}`}
      />

      {/* 浏览器模式下护眼调暗遮罩（原生 App 内使用硬件窗口亮度，不启用此层） */}
      {browserDimOpacity > 0.01 && (
        <div
          className="pointer-events-none fixed inset-0 z-10 bg-black transition-opacity duration-150"
          style={{ opacity: browserDimOpacity }}
        />
      )}

      {/* 可选左上角极简实时状态浮标 */}
      {!needsAuthScreen && showMiniHud && (
        <div className="pointer-events-none fixed left-3.5 top-3.5 z-20 flex items-center gap-2 rounded-full border border-white/15 bg-[#1c1c1e]/80 px-3 py-1 text-[11px] font-medium text-[#f5f5f7] shadow-lg backdrop-blur-xl">
          <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
          <span className="tabular-nums text-[#409cff]">{stream.fps} FPS</span>
          <span className="text-white/25">·</span>
          <span className="tabular-nums text-white/80">{latencyLabel}</span>
          {!effectiveTouchActive && (
            <>
              <span className="text-white/25">·</span>
              <span className="text-amber-300">锁触控</span>
            </>
          )}
        </div>
      )}

      {/* 长按右键视觉反馈涟漪 */}
      {ripple && (
        <div
          key={ripple.id}
          className="pointer-events-none fixed z-30 -translate-x-1/2 -translate-y-1/2"
          style={{ left: ripple.x, top: ripple.y }}
        >
          <div className="flex h-12 w-12 items-center justify-center rounded-full border border-[#409cff]/80 bg-[#0a84ff]/20 animate-ping" />
          <span className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 whitespace-nowrap rounded-full bg-[#1c1c1e]/92 px-2.5 py-0.5 text-[11px] font-medium text-white ring-1 ring-white/20">
            {ripple.label}
          </span>
        </div>
      )}

      {/* 右侧居中隐藏呼出把手 */}
      {!needsAuthScreen && !toolbarOpen && (
        <button
          type="button"
          aria-label="展开侧边快捷工具条"
          onPointerDown={handleEdgePointerDown}
          onPointerMove={handleEdgePointerMove}
          onPointerUp={handleEdgePointerEnd}
          onPointerCancel={handleEdgePointerEnd}
          onClick={openToolbar}
          className="fixed right-0 top-1/2 z-30 flex h-24 w-6 -translate-y-1/2 flex-col items-center justify-center gap-1.5 rounded-l-2xl bg-black/25 pl-1.5 pr-1 opacity-40 backdrop-blur-md transition-opacity duration-150 hover:opacity-95 active:opacity-100"
        >
          <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
          <span className="h-10 w-1 rounded-full bg-white/80" />
        </button>
      )}

      {/* 右侧 Apple 磨砂质感隐藏式悬浮快捷工具条 */}
      {!needsAuthScreen && toolbarOpen && (
        <aside
          aria-label="副屏侧边快捷工具条"
          onPointerDown={e => {
            e.stopPropagation()
            scheduleToolbarAutoHide()
          }}
          onClick={scheduleToolbarAutoHide}
          className="fixed right-3.5 top-1/2 z-40 flex max-h-[calc(100dvh-1.5rem)] w-[280px] -translate-y-1/2 flex-col gap-3 overflow-y-auto rounded-[22px] border border-white/[0.14] bg-[#1c1c1e]/90 p-3.5 text-[12px] text-[#f5f5f7] shadow-[0_24px_64px_rgba(0,0,0,0.65)] backdrop-blur-2xl"
        >
          {/* 顶部状态与收起 */}
          <div className="flex items-center justify-between gap-2 border-b border-white/[0.1] pb-2.5">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className={`h-2 w-2 shrink-0 rounded-full ${dotClass}`} />
                <span className="text-[13px] font-semibold text-white">{statusLabel}</span>
                <span className="rounded-md bg-white/[0.1] px-1.5 py-0.5 text-[10px] font-medium text-[#66b2ff]">
                  {renderBadge}
                </span>
              </div>
              <p className="mt-0.5 font-mono text-[11px] tabular-nums text-[#a1a1a6]">
                {stream.fps} FPS · {resolutionLabel} · {latencyLabel}
              </p>
              {stream.hostTelemetry && (
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 font-mono text-[10px] tabular-nums text-white/75">
                  {stream.hostTelemetry.cpuPercent !== null && (
                    <span className="rounded-md bg-white/[0.07] px-1.5 py-0.5">
                      CPU {Math.round(stream.hostTelemetry.cpuPercent)}%
                    </span>
                  )}
                  {stream.hostTelemetry.memPercent !== null && (
                    <span className="rounded-md bg-white/[0.07] px-1.5 py-0.5">
                      内存 {Math.round(stream.hostTelemetry.memPercent)}%
                    </span>
                  )}
                  <span className="rounded-md bg-white/[0.07] px-1.5 py-0.5 text-[#66b2ff]">
                    {stream.hostTelemetry.bitrateMbps.toFixed(1)} Mbps
                  </span>
                </div>
              )}
            </div>
            <button
              type="button"
              aria-label="收起侧边工具条"
              onClick={closeToolbar}
              className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white/[0.08] text-white/80 transition-colors hover:bg-white/[0.16] hover:text-white"
            >
              <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path strokeLinecap="round" strokeLinejoin="round" d="M9 6l6 6-6 6" />
              </svg>
            </button>
          </div>

          {/* 核心快捷操作：触控锁 + 软键盘 + 画面比例 + FPS 角标 */}
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={toggleTouchMode}
              className={`flex items-center justify-center gap-1.5 rounded-xl px-2.5 py-2 font-medium transition-colors ${
                effectiveTouchActive
                  ? 'bg-[#0a84ff] text-white'
                  : 'bg-amber-500/20 text-amber-200 ring-1 ring-amber-400/35'
              }`}
            >
              <svg className="h-3.5 w-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path strokeLinecap="round" strokeLinejoin="round" d="M8 13V5a2 2 0 114 0v5m0 0a2 2 0 114 0v1m0-1a2 2 0 114 0v4a7 7 0 01-7 7h-1a6 6 0 01-5.2-3l-2.3-4a1.8 1.8 0 012.7-2.2L8 13z" />
              </svg>
              <span>{effectiveTouchActive ? '触控已开' : '已锁防误触'}</span>
            </button>

            <button
              type="button"
              onClick={handleOpenKeyboard}
              className="flex items-center justify-center gap-1.5 rounded-xl bg-white/[0.09] px-2.5 py-2 font-medium text-white transition-colors hover:bg-white/[0.15]"
            >
              <svg className="h-3.5 w-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <rect x="2.5" y="5.5" width="19" height="13" rx="2" />
                <path strokeLinecap="round" d="M6.5 9.5h.01M10 9.5h.01M13.5 9.5h.01M17 9.5h.01M7 14.5h10" />
              </svg>
              <span>软键盘打字</span>
            </button>

            <button
              type="button"
              onClick={toggleFitMode}
              className="flex items-center justify-center rounded-xl bg-white/[0.07] px-2.5 py-1.5 font-medium text-white/90 transition-colors hover:bg-white/[0.13]"
            >
              {fitMode === 'contain' ? '等比完整' : '铺满屏幕'}
            </button>

            <button
              type="button"
              onClick={() => {
                scheduleToolbarAutoHide()
                setShowMiniHud(prev => !prev)
              }}
              className={`flex items-center justify-center rounded-xl px-2.5 py-1.5 font-medium transition-colors ${
                showMiniHud
                  ? 'bg-[#30d158]/22 text-[#30d158] ring-1 ring-[#30d158]/35'
                  : 'bg-white/[0.07] text-white/85 hover:bg-white/[0.13]'
              }`}
            >
              {showMiniHud ? '角标：开' : 'FPS 角标'}
            </button>
          </div>

          {/* 平板 GPU CAS 文字锐化三档分段控件 */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px] text-[#a1a1a6]">
              <span>文字锐化（实时）</span>
              {stream.gpuSharpenReady && <span className="font-mono text-[10px] text-[#66b2ff]">GPU CAS</span>}
            </div>
            <div className="grid grid-cols-3 rounded-xl bg-white/[0.08] p-[3px]">
              {SHARPEN_ITEMS.map(item => {
                const active = stream.sharpen === item.value
                return (
                  <button
                    key={item.value}
                    type="button"
                    onClick={() => selectSharpenMode(item.value)}
                    className={`rounded-[9px] py-1.5 text-[12px] font-medium transition-colors ${
                      active
                        ? 'bg-[#0a84ff] text-white shadow-sm'
                        : 'text-[#a1a1a6] hover:text-white'
                    }`}
                  >
                    {item.label}
                  </button>
                )
              })}
            </div>
          </div>

          {/* 电脑常用快捷键（支持 6 槽位自定义） */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#a1a1a6]">电脑快捷指令</span>
              <div className="flex items-center gap-2">
                {editingShortcuts && (
                  <button
                    type="button"
                    onClick={handleResetShortcuts}
                    className="text-[10px] text-[#a1a1a6] hover:text-white"
                  >
                    恢复默认
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setEditingShortcuts(prev => {
                      const next = !prev
                      editingShortcutsRef.current = next
                      if (next && toolbarHideTimerRef.current !== undefined) {
                        window.clearTimeout(toolbarHideTimerRef.current)
                        toolbarHideTimerRef.current = undefined
                      } else if (!next) {
                        scheduleToolbarAutoHide()
                      }
                      return next
                    })
                  }}
                  className="text-[11px] font-medium text-[#66b2ff] hover:text-white"
                >
                  {editingShortcuts ? '完成' : '自定义'}
                </button>
              </div>
            </div>

            <div className="grid grid-cols-3 gap-1.5">
              {shortcutSlots.map((slotName, idx) => {
                const item = SHORTCUT_MAP.get(slotName) ?? SHORTCUT_CATALOG[idx]
                const isEditingTarget = editingShortcuts && editingSlotIdx === idx
                return (
                  <button
                    key={`${idx}-${item.name}`}
                    type="button"
                    onClick={() => {
                      if (editingShortcuts) {
                        setEditingSlotIdx(idx)
                      } else {
                        handleTriggerShortcut(item.name, item.label)
                      }
                    }}
                    className={`flex flex-col items-center rounded-xl px-1.5 py-1.5 text-center transition-colors active:scale-95 ${
                      isEditingTarget
                        ? 'bg-[#0a84ff] text-white ring-1 ring-[#66b2ff]'
                        : 'bg-white/[0.07] hover:bg-white/[0.14]'
                    }`}
                  >
                    <span className="text-[11px] font-medium text-white">{item.label}</span>
                    <span
                      className={`font-mono text-[9px] ${
                        isEditingTarget ? 'text-white/85' : 'text-[#8e8e93]'
                      }`}
                    >
                      {item.hint}
                    </span>
                  </button>
                )
              })}
            </div>

            {editingShortcuts && (
              <div className="space-y-1.5 rounded-xl border border-white/10 bg-black/30 p-2">
                <p className="text-[10px] text-[#a1a1a6]">
                  点击上方槽位（当前第 {editingSlotIdx + 1} 格），再从下方选择指令替换：
                </p>
                <div className="grid max-h-36 grid-cols-2 gap-1 overflow-y-auto pr-0.5">
                  {SHORTCUT_CATALOG.map(candidate => {
                    const active = shortcutSlots[editingSlotIdx] === candidate.name
                    return (
                      <button
                        key={candidate.name}
                        type="button"
                        onClick={() => handleReplaceShortcutSlot(candidate.name)}
                        className={`flex items-center justify-between gap-1 rounded-lg px-2 py-1 text-left text-[10px] transition-colors ${
                          active
                            ? 'bg-[#0a84ff]/30 text-white ring-1 ring-[#0a84ff]'
                            : 'bg-white/[0.06] text-white/85 hover:bg-white/[0.14]'
                        }`}
                      >
                        <span className="truncate font-medium">{candidate.label}</span>
                        <span className="shrink-0 font-mono text-[9px] text-white/55">
                          {candidate.hint}
                        </span>
                      </button>
                    )
                  })}
                </div>
              </div>
            )}
          </div>

          {/* 平板屏幕亮度调节 */}
          <div className="space-y-1.5 rounded-xl bg-white/[0.06] p-2.5">
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-white/85">
                {hasNativeBrightness ? '平板屏幕亮度' : '画面护眼亮度'}
              </span>
              <div className="flex items-center gap-1.5">
                <span className="font-mono tabular-nums text-[#66b2ff]">
                  {brightness < 0 ? '自动' : `${Math.round(brightness * 100)}%`}
                </span>
                {brightness >= 0 && (
                  <button
                    type="button"
                    onClick={() => handleBrightnessChange(-1)}
                    className="rounded-md bg-white/[0.1] px-1.5 py-0.5 text-[10px] text-white/85 hover:bg-white/[0.18]"
                  >
                    自动
                  </button>
                )}
              </div>
            </div>
            <input
              type="range"
              min={0.15}
              max={1}
              step={0.05}
              value={brightness < 0 ? 1 : brightness}
              onChange={event => handleBrightnessChange(Number(event.target.value))}
              className="w-full accent-[#0a84ff]"
            />
          </div>

          {/* 辅助操作行 */}
          <div className="flex flex-wrap gap-1.5">
            {!isNativeAppShell() && (
              <>
                <button
                  type="button"
                  onClick={() => void toggleFullscreen()}
                  className="flex-1 rounded-xl bg-white/[0.07] px-2 py-1.5 text-[11px] text-white/90 hover:bg-white/[0.14]"
                >
                  {isFullscreen ? '退全屏' : '全屏'}
                </button>
                <button
                  type="button"
                  onClick={() => void toggleWakeLock()}
                  title={wakeLockSupported ? '保持屏幕常亮' : '当前浏览器不支持 WakeLock'}
                  className={`flex-1 rounded-xl px-2 py-1.5 text-[11px] ${
                    wakeLockActive
                      ? 'bg-[#30d158]/22 text-[#30d158]'
                      : 'bg-white/[0.07] text-white/90'
                  }`}
                >
                  {wakeLockActive ? '已常亮' : '防息屏'}
                </button>
              </>
            )}
            <button
              type="button"
              onClick={handleReconnect}
              className="flex-1 rounded-xl bg-white/[0.07] px-2 py-1.5 text-[11px] text-white/90 hover:bg-white/[0.14]"
            >
              重连
            </button>
            <button
              type="button"
              onClick={() => {
                closeToolbar()
                setTokenInput(token)
                setShowTokenModal(true)
              }}
              className="rounded-xl bg-white/[0.07] px-3 py-1.5 text-[11px] text-white/85 hover:bg-white/[0.14]"
            >
              令牌
            </button>
          </div>

          {/* 一键断开并收起电脑虚拟副屏 */}
          <button
            type="button"
            onClick={handleDisconnectAndCollapse}
            className={`w-full rounded-xl px-3 py-2 text-[12px] font-semibold transition-colors ${
              confirmDisconnect
                ? 'bg-[#ff453a] text-white'
                : 'bg-[#ff453a]/18 text-[#ff6961] hover:bg-[#ff453a]/28'
            }`}
          >
            {confirmDisconnect ? '再次点击确认：停止并收起电脑副屏' : '断开并收起电脑副屏'}
          </button>
        </aside>
      )}

      {/* 底部悬浮软键盘输入条 */}
      {!needsAuthScreen && showKeyboardBar && (
        <div
          onPointerDown={e => e.stopPropagation()}
          className="fixed bottom-4 left-1/2 z-40 w-[min(640px,calc(100dvw-1.5rem))] -translate-x-1/2 rounded-2xl border border-white/[0.14] bg-[#1c1c1e]/92 p-2.5 shadow-2xl backdrop-blur-2xl"
        >
          <form onSubmit={handleKeyboardSubmit} className="flex items-center gap-2">
            <input
              ref={keyboardInputRef}
              type="text"
              value={keyboardText}
              onChange={event => setKeyboardText(event.target.value)}
              placeholder="在此输入文字，点发送直达电脑光标处…"
              className="min-w-0 flex-1 select-text rounded-xl border border-white/15 bg-black/35 px-3 py-2 text-[13px] text-white placeholder:text-white/45 focus:border-[#0a84ff] focus:outline-none"
            />
            <button
              type="submit"
              className="shrink-0 rounded-xl bg-[#0a84ff] px-3.5 py-2 text-[12px] font-medium text-white hover:bg-[#3196ff]"
            >
              发送
            </button>
            <button
              type="button"
              onClick={() => handleTriggerShortcut('enter', '回车')}
              className="shrink-0 rounded-xl bg-white/[0.1] px-2.5 py-2 text-[12px] text-white/90 hover:bg-white/[0.16]"
            >
              回车
            </button>
            <button
              type="button"
              onClick={() => handleTriggerShortcut('backspace', '退格')}
              className="shrink-0 rounded-xl bg-white/[0.1] px-2.5 py-2 text-[12px] text-white/90 hover:bg-white/[0.16]"
            >
              退格
            </button>
            <button
              type="button"
              onClick={() => handleTriggerShortcut('esc', 'Esc')}
              className="shrink-0 rounded-xl bg-white/[0.1] px-2.5 py-2 text-[12px] text-white/90 hover:bg-white/[0.16]"
            >
              Esc
            </button>
            <button
              type="button"
              onClick={() => setShowKeyboardBar(false)}
              className="shrink-0 rounded-xl px-2 py-2 text-[12px] text-white/60 hover:text-white"
            >
              关闭
            </button>
          </form>
        </div>
      )}

      {/* 轻量 Toast 提示 */}
      {toast && (
        <div className="pointer-events-none fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full border border-white/15 bg-[#1c1c1e]/92 px-4 py-1.5 text-[12px] font-medium text-white shadow-xl backdrop-blur-xl">
          {toast}
        </div>
      )}

      {/* 连接中 / 重连中 / 等待首帧遮罩 */}
      {showConnectingOverlay && (
        <div
          onPointerDown={e => e.stopPropagation()}
          className="fixed inset-0 z-20 flex items-center justify-center bg-[#111214]/82 p-6 backdrop-blur-md"
        >
          <div className="w-full max-w-sm rounded-[22px] border border-white/[0.12] bg-[#1c1c1e]/95 p-6 text-center shadow-2xl">
            <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-2xl bg-[#0a84ff]/15">
              <div className="h-5 w-5 animate-spin rounded-full border-2 border-[#0a84ff]/30 border-t-[#0a84ff]" />
            </div>
            <h2 className="text-[16px] font-semibold text-white">
              {stream.status === 'reconnecting'
                ? '连接已断开，正在重连…'
                : stream.status === 'error'
                  ? '副屏连接发生异常'
                  : stream.status === 'live'
                    ? '通道已就绪，等待首帧画面…'
                    : '正在连接电脑扩展副屏…'}
            </h2>
            <p className="mt-2 text-[13px] leading-relaxed text-[#a1a1a6]">
              {stream.error ||
                '请保持 USB 数据线稳定，确认电脑端「有线副屏」处于运行状态。'}
            </p>
            <div className="mt-5 flex items-center justify-center gap-2.5">
              <button
                type="button"
                onClick={handleReconnect}
                className="rounded-xl bg-[#0a84ff] px-4 py-2 text-[13px] font-medium text-white hover:bg-[#3196ff]"
              >
                立即重连
              </button>
              <button
                type="button"
                onClick={() => {
                  setTokenInput(token)
                  setShowTokenModal(true)
                }}
                className="rounded-xl bg-white/[0.1] px-4 py-2 text-[13px] font-medium text-white/90 hover:bg-white/[0.16]"
              >
                更换令牌
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 缺少令牌 / 鉴权失败 / 手动换令牌引导页 */}
      {needsAuthScreen && (
        <div
          onPointerDown={e => e.stopPropagation()}
          className="fixed inset-0 z-50 flex items-center justify-center bg-[#111214]/95 p-5 backdrop-blur-xl"
        >
          <div className="w-full max-w-md rounded-[22px] border border-white/[0.12] bg-[#1c1c1e] p-6 shadow-2xl">
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-[#0a84ff] text-white">
                  <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                    <rect x="2" y="4" width="20" height="14" rx="2" />
                    <path strokeLinecap="round" d="M8 21h8m-4-3v3" />
                  </svg>
                </div>
                <div>
                  <h1 className="text-[16px] font-semibold text-white">有线扩展副屏</h1>
                  <p className="text-[12px] text-[#a1a1a6]">USB 低延迟硬件解码 · 触控反控</p>
                </div>
              </div>
              <span
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                  stream.status === 'unauthorized'
                    ? 'bg-[#ff453a]/20 text-[#ff6961]'
                    : 'bg-[#0a84ff]/20 text-[#66b2ff]'
                }`}
              >
                {stream.status === 'unauthorized' ? '鉴权失败' : '等待令牌'}
              </span>
            </div>

            {stream.status === 'unauthorized' && (
              <div className="mt-4 rounded-xl bg-[#ff453a]/15 px-3.5 py-2.5 text-[12px] leading-relaxed text-[#ff8a80]">
                {stream.error ||
                  '访问令牌无效或会话已重启，请在电脑端重新点击「在平板打开」或粘贴最新令牌。'}
              </div>
            )}

            <form onSubmit={handleTokenSubmit} className="mt-4 space-y-3">
              <label className="block">
                <span className="mb-1.5 block text-[12px] font-medium text-[#a1a1a6]">副屏访问令牌</span>
                <input
                  type="text"
                  value={tokenInput}
                  onChange={e => setTokenInput(e.target.value)}
                  placeholder="粘贴电脑端生成的 token，或通过电脑端一键拉起"
                  autoComplete="off"
                  autoCorrect="off"
                  autoCapitalize="off"
                  spellCheck={false}
                  className="w-full select-text rounded-xl border border-white/15 bg-black/35 px-3 py-2.5 font-mono text-[13px] text-white placeholder:text-white/40 focus:border-[#0a84ff] focus:outline-none"
                />
              </label>

              <div className="flex items-center gap-2.5 pt-1">
                <button
                  type="submit"
                  className="flex-1 rounded-xl bg-[#0a84ff] py-2.5 text-[13px] font-medium text-white hover:bg-[#3196ff]"
                >
                  连接副屏
                </button>
                {showTokenModal && token && stream.status !== 'unauthorized' && (
                  <button
                    type="button"
                    onClick={() => setShowTokenModal(false)}
                    className="rounded-xl bg-white/[0.1] px-4 py-2.5 text-[13px] font-medium text-white/90 hover:bg-white/[0.16]"
                  >
                    返回
                  </button>
                )}
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  )
}

export default TabletDisplayApp
