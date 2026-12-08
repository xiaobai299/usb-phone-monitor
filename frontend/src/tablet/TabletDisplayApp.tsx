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

const SHARPEN_ORDER: readonly SharpenMode[] = ['off', 'mild', 'strong']
const SHARPEN_LABELS: Record<SharpenMode, string> = {
  off: '锐化：关',
  mild: '锐化：轻度',
  strong: '锐化：强力',
}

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

const SHORTCUT_ITEMS: ReadonlyArray<{ name: DesktopShortcutName; label: string; hint: string }> = [
  { name: 'desktop', label: '显示桌面', hint: 'Win+D' },
  { name: 'task_view', label: '切换窗口', hint: 'Win+Tab' },
  { name: 'screenshot', label: '区域截图', hint: 'Win+Shift+S' },
  { name: 'copy', label: '复制', hint: 'Ctrl+C' },
  { name: 'paste', label: '粘贴', hint: 'Ctrl+V' },
  { name: 'undo', label: '撤销', hint: 'Ctrl+Z' },
]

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

function readTokenFromUrl(): string {
  if (typeof window === 'undefined') return ''
  return new URLSearchParams(window.location.search).get('token')?.trim() ?? ''
}

function isNativeAppShell(): boolean {
  if (typeof window === 'undefined') return false
  return new URLSearchParams(window.location.search).get('app') === '1'
}

function syncTokenToUrl(nextToken: string): void {
  if (typeof window === 'undefined') return
  try {
    const url = new URL(window.location.href)
    if (nextToken) {
      url.searchParams.set('token', nextToken)
    } else {
      url.searchParams.delete('token')
    }
    window.history.replaceState(null, '', url.toString())
  } catch {
    // 忽略特殊环境 history 限制
  }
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
  const [tokenInput, setTokenInput] = useState<string>(() => readTokenFromUrl())
  const [showTokenModal, setShowTokenModal] = useState(false)

  const [fitMode, setFitMode] = useState<FitMode>('contain')
  const [touchMode, setTouchMode] = useState<TouchMode>('control')
  const [toolbarOpen, setToolbarOpen] = useState(false)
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

  const scheduleToolbarAutoHide = useCallback(() => {
    if (toolbarHideTimerRef.current !== undefined) {
      window.clearTimeout(toolbarHideTimerRef.current)
    }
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
    setConfirmDisconnect(false)
  }, [])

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

  const cycleSharpenMode = useCallback(() => {
    scheduleToolbarAutoHide()
    const idx = SHARPEN_ORDER.indexOf(stream.sharpen)
    const next = SHARPEN_ORDER[(idx + 1) % SHARPEN_ORDER.length]
    stream.setSharpenMode(next)
    const label =
      next === 'off'
        ? '已关闭文字锐化（原画输出）'
        : next === 'mild'
          ? '已开启轻度文字锐化（GPU CAS）'
          : '已开启强力文字锐化（GPU CAS）'
    showToast(label)
  }, [scheduleToolbarAutoHide, stream, showToast])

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
        <div className="pointer-events-none fixed left-3 top-3 z-20 flex items-center gap-1.5 rounded-full border border-white/10 bg-[#070d17]/75 px-2.5 py-1 text-[10px] font-medium text-slate-200 backdrop-blur-md">
          <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
          <span className="tabular-nums text-cyan-300">{stream.fps} FPS</span>
          <span className="text-white/20">·</span>
          <span className="tabular-nums text-slate-300">{latencyLabel}</span>
          {!effectiveTouchActive && (
            <>
              <span className="text-white/20">·</span>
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
          <div className="flex h-12 w-12 items-center justify-center rounded-full border border-cyan-300/80 bg-cyan-400/20 text-[11px] font-medium text-cyan-100 shadow-[0_0_18px_rgba(34,211,238,0.45)] animate-ping" />
          <span className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 whitespace-nowrap rounded-full bg-[#070d17]/90 px-2 py-0.5 text-[10px] font-medium text-cyan-200 ring-1 ring-cyan-400/40">
            {ripple.label}
          </span>
        </div>
      )}

      {/* 右侧居中隐藏呼出把手（轻点或向左轻划展开快捷工具条，低透明度不遮挡画面） */}
      {!needsAuthScreen && !toolbarOpen && (
        <button
          type="button"
          aria-label="展开侧边快捷工具条"
          onPointerDown={handleEdgePointerDown}
          onPointerMove={handleEdgePointerMove}
          onPointerUp={handleEdgePointerEnd}
          onPointerCancel={handleEdgePointerEnd}
          onClick={openToolbar}
          className="fixed right-0 top-1/2 z-30 flex h-24 w-6 -translate-y-1/2 flex-col items-center justify-center gap-1.5 rounded-l-2xl bg-black/20 pl-1.5 pr-1 opacity-35 transition hover:bg-black/45 hover:opacity-95 active:opacity-100"
        >
          <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
          <span className="h-10 w-1 rounded-full bg-white/75 shadow-sm" />
        </button>
      )}

      {/* 右侧玻璃拟态隐藏式悬浮快捷工具条 */}
      {!needsAuthScreen && toolbarOpen && (
        <aside
          aria-label="副屏侧边快捷工具条"
          onPointerDown={e => {
            e.stopPropagation()
            scheduleToolbarAutoHide()
          }}
          onClick={scheduleToolbarAutoHide}
          className="fixed right-3 top-1/2 z-40 flex max-h-[calc(100dvh-1.5rem)] w-[272px] -translate-y-1/2 flex-col gap-2.5 overflow-y-auto rounded-2xl border border-white/15 bg-[#070d17]/92 p-3 text-xs text-slate-200 shadow-2xl shadow-black/75 backdrop-blur-xl"
        >
          {/* 顶部状态与收起 */}
          <div className="flex items-center justify-between gap-2 border-b border-white/10 pb-2">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <span className={`h-2 w-2 shrink-0 rounded-full ${dotClass}`} />
                <span className="font-semibold text-slate-100">{statusLabel}</span>
                <span className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] text-cyan-200">
                  {renderBadge}
                </span>
              </div>
              <p className="mt-0.5 font-mono text-[10px] text-slate-400 tabular-nums">
                {stream.fps} FPS · {resolutionLabel} · {latencyLabel}
              </p>
            </div>
            <button
              type="button"
              aria-label="收起侧边工具条"
              onClick={closeToolbar}
              className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-white/10 bg-white/[0.04] text-slate-300 transition hover:border-white/25 hover:text-white"
            >
              <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path strokeLinecap="round" strokeLinejoin="round" d="M9 6l6 6-6 6" />
              </svg>
            </button>
          </div>

          {/* 核心快捷操作：触控锁 + 软键盘 + 文字锐化 + 画面比例 + FPS 角标 */}
          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              onClick={toggleTouchMode}
              className={`flex items-center justify-center gap-1.5 rounded-xl border px-2.5 py-2 font-medium transition ${
                effectiveTouchActive
                  ? 'border-cyan-400/50 bg-cyan-400/15 text-cyan-100'
                  : 'border-amber-400/45 bg-amber-400/15 text-amber-100'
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
              className="flex items-center justify-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.05] px-2.5 py-2 font-medium text-slate-100 transition hover:border-cyan-400/45 hover:bg-cyan-400/10"
            >
              <svg className="h-3.5 w-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <rect x="2.5" y="5.5" width="19" height="13" rx="2" />
                <path strokeLinecap="round" d="M6.5 9.5h.01M10 9.5h.01M13.5 9.5h.01M17 9.5h.01M7 14.5h10" />
              </svg>
              <span>软键盘打字</span>
            </button>

            <button
              type="button"
              onClick={cycleSharpenMode}
              title={
                stream.gpuSharpenReady
                  ? '实时切换平板 GPU CAS 文字锐化（免重启）'
                  : '当前环境未启用 WebGL，锐化选项已同步记录'
              }
              className={`col-span-2 flex items-center justify-center gap-1.5 rounded-xl border px-2.5 py-2 font-medium transition ${
                stream.sharpen !== 'off'
                  ? 'border-cyan-400/50 bg-cyan-400/15 text-cyan-100'
                  : 'border-white/10 bg-white/[0.04] text-slate-200 hover:border-cyan-400/40'
              }`}
            >
              <span>文字清晰 · {SHARPEN_LABELS[stream.sharpen]}</span>
              {stream.gpuSharpenReady && (
                <span className="rounded bg-white/10 px-1 py-0.5 font-mono text-[9px] text-cyan-200">
                  GPU CAS
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={toggleFitMode}
              className="flex items-center justify-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-2 font-medium text-slate-200 transition hover:border-cyan-400/40"
            >
              <span>{fitMode === 'contain' ? '等比完整' : '铺满屏幕'}</span>
            </button>

            <button
              type="button"
              onClick={() => {
                scheduleToolbarAutoHide()
                setShowMiniHud(prev => !prev)
              }}
              className={`flex items-center justify-center gap-1.5 rounded-xl border px-2.5 py-2 font-medium transition ${
                showMiniHud
                  ? 'border-emerald-400/45 bg-emerald-400/15 text-emerald-100'
                  : 'border-white/10 bg-white/[0.04] text-slate-300 hover:border-cyan-400/40'
              }`}
            >
              <span>{showMiniHud ? '角标：开' : 'FPS 角标'}</span>
            </button>
          </div>

          {/* 电脑常用快捷键 */}
          <div className="space-y-1.5 rounded-xl border border-white/10 bg-white/[0.03] p-2">
            <div className="flex items-center justify-between text-[10px] text-slate-400">
              <span>电脑快捷指令</span>
              <span className="font-mono">SendInput</span>
            </div>
            <div className="grid grid-cols-3 gap-1.5">
              {SHORTCUT_ITEMS.map(item => (
                <button
                  key={item.name}
                  type="button"
                  onClick={() => handleTriggerShortcut(item.name, item.label)}
                  className="flex flex-col items-center rounded-lg border border-white/10 bg-white/[0.04] px-1.5 py-1.5 text-center transition hover:border-cyan-400/45 hover:bg-cyan-400/10 active:scale-95"
                >
                  <span className="text-[11px] font-medium text-slate-100">{item.label}</span>
                  <span className="font-mono text-[9px] text-slate-500">{item.hint}</span>
                </button>
              ))}
            </div>
          </div>

          {/* 平板屏幕亮度调节 */}
          <div className="space-y-1.5 rounded-xl border border-white/10 bg-white/[0.03] p-2.5">
            <div className="flex items-center justify-between text-[10px]">
              <span className="text-slate-300">
                {hasNativeBrightness ? '平板屏幕亮度' : '画面护眼亮度'}
              </span>
              <div className="flex items-center gap-1.5">
                <span className="font-mono text-cyan-300">
                  {brightness < 0 ? '自动' : `${Math.round(brightness * 100)}%`}
                </span>
                {brightness >= 0 && (
                  <button
                    type="button"
                    onClick={() => handleBrightnessChange(-1)}
                    className="rounded border border-white/15 px-1.5 py-0.5 text-[9px] text-slate-300 hover:border-cyan-400/40"
                  >
                    恢复自动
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
              className="w-full accent-cyan-400"
            />
          </div>

          {/* 浏览器专属全屏/常亮 + 重连与令牌 */}
          <div className="flex flex-wrap gap-1.5">
            {!isNativeAppShell() && (
              <>
                <button
                  type="button"
                  onClick={() => void toggleFullscreen()}
                  className="flex-1 rounded-xl border border-white/10 bg-white/[0.04] px-2 py-1.5 text-[11px] text-slate-200 hover:border-cyan-400/40"
                >
                  {isFullscreen ? '退全屏' : '全屏'}
                </button>
                <button
                  type="button"
                  onClick={() => void toggleWakeLock()}
                  title={wakeLockSupported ? '保持屏幕常亮' : '当前浏览器不支持 WakeLock'}
                  className={`flex-1 rounded-xl border px-2 py-1.5 text-[11px] ${
                    wakeLockActive
                      ? 'border-emerald-400/45 bg-emerald-400/15 text-emerald-100'
                      : 'border-white/10 bg-white/[0.04] text-slate-200'
                  }`}
                >
                  {wakeLockActive ? '已常亮' : '防息屏'}
                </button>
              </>
            )}
            <button
              type="button"
              onClick={handleReconnect}
              className="flex-1 rounded-xl border border-white/10 bg-white/[0.04] px-2 py-1.5 text-[11px] text-slate-200 hover:border-cyan-400/40"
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
              className="rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-1.5 text-[11px] text-slate-300 hover:border-white/25"
            >
              令牌
            </button>
          </div>

          {/* 一键断开并收起电脑虚拟副屏 */}
          <button
            type="button"
            onClick={handleDisconnectAndCollapse}
            className={`w-full rounded-xl border px-3 py-2 text-xs font-semibold transition ${
              confirmDisconnect
                ? 'border-rose-400 bg-rose-500/30 text-rose-50 shadow-lg shadow-rose-950/40'
                : 'border-rose-400/35 bg-rose-500/15 text-rose-200 hover:border-rose-400/60 hover:bg-rose-500/25'
            }`}
          >
            {confirmDisconnect ? '再次点击确认：停止并收起电脑副屏' : '断开并收起电脑副屏'}
          </button>
        </aside>
      )}

      {/* 底部悬浮软键盘输入条（将平板系统输入法文字实时发往电脑光标处） */}
      {!needsAuthScreen && showKeyboardBar && (
        <div
          onPointerDown={e => e.stopPropagation()}
          className="fixed bottom-3 left-1/2 z-40 w-[min(640px,calc(100dvw-1.5rem))] -translate-x-1/2 rounded-2xl border border-cyan-400/30 bg-[#070d17]/95 p-2.5 shadow-2xl shadow-black/80 backdrop-blur-xl"
        >
          <form onSubmit={handleKeyboardSubmit} className="flex items-center gap-2">
            <input
              ref={keyboardInputRef}
              type="text"
              value={keyboardText}
              onChange={event => setKeyboardText(event.target.value)}
              placeholder="在此用平板输入法打字，点发送直接输入到电脑光标处…"
              className="field min-w-0 flex-1 select-text py-2 text-xs"
            />
            <button type="submit" className="btn-primary shrink-0 px-3.5 py-2 text-xs">
              发送
            </button>
            <button
              type="button"
              onClick={() => handleTriggerShortcut('enter', '回车')}
              className="btn shrink-0 px-2.5 py-2 text-[11px]"
            >
              回车
            </button>
            <button
              type="button"
              onClick={() => handleTriggerShortcut('backspace', '退格')}
              className="btn shrink-0 px-2.5 py-2 text-[11px]"
            >
              退格
            </button>
            <button
              type="button"
              onClick={() => handleTriggerShortcut('esc', 'Esc')}
              className="btn shrink-0 px-2.5 py-2 text-[11px]"
            >
              Esc
            </button>
            <button
              type="button"
              onClick={() => setShowKeyboardBar(false)}
              className="btn shrink-0 px-2.5 py-2 text-[11px] text-slate-400"
            >
              关闭
            </button>
          </form>
        </div>
      )}

      {/* 轻量 Toast 提示 */}
      {toast && (
        <div className="pointer-events-none fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full border border-white/15 bg-[#070d17]/90 px-4 py-1.5 text-xs font-medium text-slate-100 shadow-lg backdrop-blur-md">
          {toast}
        </div>
      )}

      {/* 连接中 / 重连中 / 等待首帧遮罩 */}
      {showConnectingOverlay && (
        <div
          onPointerDown={e => e.stopPropagation()}
          className="fixed inset-0 z-20 flex items-center justify-center bg-[#070b12]/80 p-6 backdrop-blur-sm"
        >
          <div className="w-full max-w-sm rounded-2xl border border-white/10 bg-[#0b1421]/95 p-6 text-center shadow-2xl">
            <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-cyan-400/30 bg-cyan-400/10">
              <div className="h-5 w-5 animate-spin rounded-full border-2 border-cyan-300/30 border-t-cyan-300" />
            </div>
            <h2 className="text-base font-semibold text-slate-100">
              {stream.status === 'reconnecting'
                ? '连接已断开，正在自动重连…'
                : stream.status === 'error'
                  ? '副屏连接发生异常'
                  : stream.status === 'live'
                    ? '通道已就绪，等待电脑首帧画面…'
                    : '正在连接电脑扩展副屏…'}
            </h2>
            <p className="mt-2 text-xs leading-relaxed text-slate-400">
              {stream.error ||
                '请保持 USB 数据线连接稳定，确认电脑端「有线扩展副屏」会话处于运行状态。'}
            </p>
            <div className="mt-5 flex items-center justify-center gap-2.5">
              <button
                type="button"
                onClick={handleReconnect}
                className="btn-primary px-4 py-2 text-xs"
              >
                立即重连
              </button>
              <button
                type="button"
                onClick={() => {
                  setTokenInput(token)
                  setShowTokenModal(true)
                }}
                className="btn px-4 py-2 text-xs"
              >
                更换令牌
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 缺少令牌 / 鉴权失败（1008）/ 手动换令牌引导页 */}
      {needsAuthScreen && (
        <div
          onPointerDown={e => e.stopPropagation()}
          className="fixed inset-0 z-50 flex items-center justify-center bg-[#070b12]/95 p-5 backdrop-blur-md"
        >
          <div className="w-full max-w-md rounded-2xl border border-white/10 bg-[#0b1421] p-6 shadow-2xl shadow-black/60">
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-cyan-400/30 bg-cyan-400/10 text-cyan-300">
                  <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                    <rect x="2" y="4" width="20" height="14" rx="2" />
                    <path strokeLinecap="round" d="M8 21h8m-4-3v3" />
                  </svg>
                </div>
                <div>
                  <h1 className="text-base font-semibold text-slate-100">
                    有线扩展副屏 · 平板接收端
                  </h1>
                  <p className="text-[11px] text-slate-400">
                    USB 低延迟硬件解码 · 精准触控反控
                  </p>
                </div>
              </div>
              <span
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                  stream.status === 'unauthorized'
                    ? 'border border-rose-500/40 bg-rose-500/15 text-rose-200'
                    : 'border border-cyan-400/30 bg-cyan-400/10 text-cyan-200'
                }`}
              >
                {stream.status === 'unauthorized' ? '鉴权失败' : '等待令牌'}
              </span>
            </div>

            {stream.status === 'unauthorized' && (
              <div className="mt-4 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs leading-relaxed text-rose-200">
                {stream.error ||
                  '访问令牌无效或会话已重启，请在电脑端重新点击「在平板打开」或复制最新令牌。'}
              </div>
            )}

            <form onSubmit={handleTokenSubmit} className="mt-4 space-y-3">
              <label className="block">
                <span className="mb-1.5 block text-xs font-medium text-slate-300">
                  副屏访问令牌（Token）
                </span>
                <input
                  type="text"
                  value={tokenInput}
                  onChange={e => setTokenInput(e.target.value)}
                  placeholder="粘贴电脑端显示的 token，或通过电脑端一键拉起"
                  autoComplete="off"
                  autoCorrect="off"
                  autoCapitalize="off"
                  spellCheck={false}
                  className="field select-text font-mono text-xs"
                />
              </label>

              <div className="flex items-center gap-2.5 pt-1">
                <button
                  type="submit"
                  className="btn-primary flex-1 py-2.5 text-xs"
                >
                  连接副屏
                </button>
                {showTokenModal && token && stream.status !== 'unauthorized' && (
                  <button
                    type="button"
                    onClick={() => setShowTokenModal(false)}
                    className="btn px-4 py-2.5 text-xs"
                  >
                    返回画面
                  </button>
                )}
              </div>
            </form>

            <div className="mt-5 rounded-xl border border-white/5 bg-white/[0.02] p-3.5 text-[11px] leading-relaxed text-slate-400">
              <p className="font-medium text-slate-300">快速连接步骤：</p>
              <ol className="mt-1.5 list-decimal space-y-1 pl-4">
                <li>用 USB 数据线连接 Android 平板并开启 USB 调试；</li>
                <li>在电脑端启动「有线扩展副屏」并点击「在平板打开」；</li>
                <li>如需手动连接，复制电脑端显示的访问令牌粘贴到上方即可。</li>
              </ol>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export default TabletDisplayApp
