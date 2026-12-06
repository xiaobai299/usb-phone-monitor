import { useCallback, useEffect, useRef, useState } from 'react'
import type {
  FormEvent,
  PointerEvent as ReactPointerEvent,
  WheelEvent as ReactWheelEvent,
} from 'react'
import { useDisplayStream } from './useDisplayStream'
import type {
  DisplayResolution,
  DisplayStreamStatus,
  FitMode,
  PointerButton,
  TouchMode,
} from './types'

const LONG_PRESS_MS = 550
const MOVE_CANCEL_PX = 10
const TOOLBAR_AUTO_HIDE_MS = 3500
const WHEEL_SENSITIVITY = 3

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
  const [isFullscreen, setIsFullscreen] = useState(false)
  const [wakeLockDesired, setWakeLockDesired] = useState(false)
  const [wakeLockActive, setWakeLockActive] = useState(false)
  const [toast, setToast] = useState<string | null>(null)
  const [ripple, setRipple] = useState<RippleFeedback | null>(null)

  const stream = useDisplayStream(token || null)

  const gestureRef = useRef<GestureState>(createInitialGestureState())
  const toolbarHideTimerRef = useRef<number | undefined>(undefined)
  const toastTimerRef = useRef<number | undefined>(undefined)
  const rippleTimerRef = useRef<number | undefined>(undefined)
  const wakeLockSentinelRef = useRef<WakeLockSentinelLike | null>(null)

  const wakeLockSupported = getWakeLockApi() !== null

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
    setTouchMode(prev => {
      const next: TouchMode = prev === 'control' ? 'view' : 'control'
      showToast(next === 'control' ? '已切换为触控操控模式' : '已锁定为仅观看模式')
      return next
    })
  }, [scheduleToolbarAutoHide, showToast])

  const toggleFitMode = useCallback(() => {
    scheduleToolbarAutoHide()
    setFitMode(prev => {
      const next: FitMode = prev === 'contain' ? 'cover' : 'contain'
      showToast(next === 'contain' ? '画面比例：等比完整' : '画面比例：铺满屏幕')
      return next
    })
  }, [scheduleToolbarAutoHide, showToast])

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
    stream.renderMode === 'h264'
      ? 'H.264'
      : stream.renderMode === 'jpeg'
        ? 'JPEG'
        : '等待画面'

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

      {/* 顶部居中极细微呼出把手（未展开工具条且不在鉴权页时显示） */}
      {!needsAuthScreen && !toolbarOpen && (
        <button
          type="button"
          aria-label="展开副屏控制条"
          onPointerDown={e => e.stopPropagation()}
          onClick={openToolbar}
          className="fixed left-1/2 top-0 z-30 flex -translate-x-1/2 items-center gap-1.5 rounded-b-xl px-5 pb-2.5 pt-1.5 opacity-60 transition hover:opacity-100 active:opacity-100"
        >
          <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
          <span className="h-1 w-11 rounded-full bg-white/55 shadow-sm" />
        </button>
      )}

      {/* 自动隐藏悬浮控制条（3.5 秒无操作自动收起） */}
      {!needsAuthScreen && toolbarOpen && (
        <div
          onPointerDown={e => {
            e.stopPropagation()
            scheduleToolbarAutoHide()
          }}
          onClick={scheduleToolbarAutoHide}
          className="fixed left-1/2 top-3 z-40 flex max-w-[calc(100dvw-1.5rem)] -translate-x-1/2 flex-wrap items-center justify-center gap-1.5 rounded-2xl border border-white/15 bg-[#070d17]/90 px-3 py-2 text-xs text-slate-200 shadow-2xl shadow-black/70 backdrop-blur-md"
        >
          {/* 实时状态与遥测信息 */}
          <div className="flex items-center gap-2 rounded-xl bg-white/[0.04] px-2.5 py-1">
            <span className={`h-2 w-2 shrink-0 rounded-full ${dotClass}`} />
            <span className="font-medium text-slate-100">{statusLabel}</span>
            <span className="text-white/20">|</span>
            <span className="tabular-nums text-cyan-300">{stream.fps} FPS</span>
            <span className="text-white/20">·</span>
            <span className="tabular-nums text-slate-300">{resolutionLabel}</span>
            <span className="text-white/20">·</span>
            <span className="tabular-nums text-slate-300">{latencyLabel}</span>
            <span className="hidden rounded bg-white/10 px-1.5 py-0.5 text-[10px] font-medium text-slate-300 sm:inline">
              {renderBadge}
            </span>
          </div>

          {/* 全屏与防息屏（仅浏览器模式显示；原生全屏 App 已系统级锁定沉浸与常亮） */}
          {!isNativeAppShell() && (
            <>
              <button
                type="button"
                onClick={() => void toggleFullscreen()}
                className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 font-medium transition ${
                  isFullscreen
                    ? 'border-cyan-400/50 bg-cyan-400/15 text-cyan-100'
                    : 'border-white/10 bg-white/[0.04] text-slate-200 hover:border-cyan-400/40 hover:bg-cyan-400/10'
                }`}
              >
                <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  {isFullscreen ? (
                    <path strokeLinecap="round" strokeLinejoin="round" d="M9 9H5V5m10 4h4V5M9 15H5v4m10-4h4v4" />
                  ) : (
                    <path strokeLinecap="round" strokeLinejoin="round" d="M4 9V4h5m11 5V4h-5M4 15v5h5m11-5v5h-5" />
                  )}
                </svg>
                <span>{isFullscreen ? '退出全屏' : '全屏'}</span>
              </button>

              <button
                type="button"
                onClick={() => void toggleWakeLock()}
                title={wakeLockSupported ? '保持屏幕常亮' : '当前浏览器不支持 WakeLock'}
                className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 font-medium transition ${
                  wakeLockActive
                    ? 'border-emerald-400/50 bg-emerald-400/15 text-emerald-100'
                    : wakeLockSupported
                      ? 'border-white/10 bg-white/[0.04] text-slate-200 hover:border-cyan-400/40 hover:bg-cyan-400/10'
                      : 'border-white/5 bg-white/[0.02] text-slate-500'
                }`}
              >
                <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <circle cx="12" cy="12" r="4" />
                  <path strokeLinecap="round" d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32l1.41-1.41" />
                </svg>
                <span>{wakeLockActive ? '已常亮' : '防息屏'}</span>
              </button>
            </>
          )}

          {/* 触控模式切换 */}
          <button
            type="button"
            onClick={toggleTouchMode}
            className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 font-medium transition ${
              !stream.touchEnabled
                ? 'border-amber-400/40 bg-amber-400/10 text-amber-200'
                : touchMode === 'control'
                  ? 'border-cyan-400/50 bg-cyan-400/15 text-cyan-100'
                  : 'border-white/10 bg-white/[0.04] text-slate-300 hover:border-cyan-400/40'
            }`}
          >
            <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path strokeLinecap="round" strokeLinejoin="round" d="M8 13V5a2 2 0 114 0v5m0 0a2 2 0 114 0v1m0-1a2 2 0 114 0v4a7 7 0 01-7 7h-1a6 6 0 01-5.2-3l-2.3-4a1.8 1.8 0 012.7-2.2L8 13z" />
            </svg>
            <span>
              {!stream.touchEnabled
                ? '电脑端已锁触控'
                : touchMode === 'control'
                  ? '触控操控'
                  : '仅观看'}
            </span>
          </button>

          {/* 画面比例切换 */}
          <button
            type="button"
            onClick={toggleFitMode}
            className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-1.5 font-medium text-slate-200 transition hover:border-cyan-400/40 hover:bg-cyan-400/10"
          >
            <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <rect x="3" y="5" width="18" height="14" rx="2" />
              {fitMode === 'cover' ? (
                <path strokeLinecap="round" d="M7 9l-2 3 2 3m10-6l2 3-2 3" />
              ) : (
                <rect x="7" y="8" width="10" height="8" rx="1" />
              )}
            </svg>
            <span>{fitMode === 'contain' ? '等比完整' : '铺满屏幕'}</span>
          </button>

          {/* 重连按钮 */}
          <button
            type="button"
            onClick={handleReconnect}
            className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-1.5 font-medium text-slate-200 transition hover:border-cyan-400/40 hover:bg-cyan-400/10"
          >
            <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path strokeLinecap="round" strokeLinejoin="round" d="M21 12a9 9 0 11-2.64-6.36M21 3v6h-6" />
            </svg>
            <span>重连</span>
          </button>

          {/* 更换令牌 */}
          <button
            type="button"
            onClick={() => {
              closeToolbar()
              setTokenInput(token)
              setShowTokenModal(true)
            }}
            className="inline-flex items-center rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-1.5 font-medium text-slate-300 transition hover:border-white/25 hover:text-white"
          >
            令牌
          </button>

          {/* 收起按钮 */}
          <button
            type="button"
            aria-label="收起控制条"
            onClick={closeToolbar}
            className="inline-flex items-center justify-center rounded-xl border border-white/10 bg-white/[0.04] p-1.5 text-slate-400 transition hover:border-white/25 hover:text-white"
          >
            <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path strokeLinecap="round" strokeLinejoin="round" d="M18 15l-6-6-6 6" />
            </svg>
          </button>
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
