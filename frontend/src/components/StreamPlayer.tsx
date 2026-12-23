import { useEffect, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from 'react'
import type { ControlApi } from '../hooks/useControl'
import { useStreamPlayer } from '../hooks/useStreamPlayer'
import type { StreamStatus } from '../hooks/useStreamPlayer'
import { api } from '../lib/api'
import { clamp01 } from '../lib/format'
import type { DeviceInfo } from '../types/api'

interface StreamPlayerProps {
  device: DeviceInfo
  control: ControlApi
}

const KEY_MAP: Record<string, { key: string; code: string }> = {
  Enter: { key: 'Enter', code: 'Enter' },
  Backspace: { key: 'Backspace', code: 'Backspace' },
  Delete: { key: 'Delete', code: 'Delete' },
  Escape: { key: 'Escape', code: 'Escape' },
  ArrowUp: { key: 'ArrowUp', code: 'ArrowUp' },
  ArrowDown: { key: 'ArrowDown', code: 'ArrowDown' },
  ArrowLeft: { key: 'ArrowLeft', code: 'ArrowLeft' },
  ArrowRight: { key: 'ArrowRight', code: 'ArrowRight' },
}

const STATUS_DOT: Record<StreamStatus, string> = {
  idle: 'bg-[#86868b]',
  connecting: 'bg-amber-500 animate-pulse',
  live: 'bg-[#34c759]',
  reconnecting: 'bg-amber-500 animate-pulse',
}

export function StreamPlayer({ device, control }: StreamPlayerProps) {
  // 默认待机不自动拉流：选完目标设备后由用户主动点击「开始投屏」，避免误推流平板或空闲手机
  const [streamEnabled, setStreamEnabled] = useState(false)
  const [hasStoppedManually, setHasStoppedManually] = useState(false)
  const [maxFps, setMaxFps] = useState(120)
  const [maxSize, setMaxSize] = useState(1600)
  const [bitRate, setBitRate] = useState(8000000)
  const [isFullscreen, setIsFullscreen] = useState(false)

  const stream = useStreamPlayer(device.serial, { enabled: streamEnabled, maxFps, maxSize, bitRate })
  const { canvasRef, status, fps, resolution, renderMode, error, reconnect } = stream

  const containerRef = useRef<HTMLDivElement>(null)
  const activePointers = useRef<Set<number>>(new Set())
  const streamEnabledRef = useRef<boolean>(streamEnabled)
  streamEnabledRef.current = streamEnabled
  const { sendTouch, sendScroll, sendKey, sendText } = control

  // 卸载（切换设备或切走标签）时若正在投屏，立即通知后端强制回收该设备推流
  useEffect(() => {
    const targetSerial = device.serial
    return () => {
      if (streamEnabledRef.current) {
        void api.pauseStreams(true, targetSerial).catch(() => undefined)
      }
    }
  }, [device.serial])

  // 暂停监控时清空画布残影；仅在用户主动停止监控时通知后端强制回收当前设备的 scrcpy 推流
  useEffect(() => {
    if (streamEnabled) return
    activePointers.current.clear()
    const canvas = canvasRef.current
    if (canvas) {
      const ctx = canvas.getContext('2d')
      ctx?.clearRect(0, 0, canvas.width, canvas.height)
    }
  }, [streamEnabled, device.serial, canvasRef])

  const handleToggleStream = () => {
    if (streamEnabled) {
      setStreamEnabled(false)
      setHasStoppedManually(true)
      void api.pauseStreams(true, device.serial).catch(() => undefined)
    } else {
      setHasStoppedManually(false)
      setStreamEnabled(true)
    }
  }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || !streamEnabled) return
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      const rect = canvas.getBoundingClientRect()
      if (rect.width <= 0 || rect.height <= 0) return
      const x = clamp01((event.clientX - rect.left) / rect.width)
      const y = clamp01((event.clientY - rect.top) / rect.height)
      const step = 3
      const vScroll = event.deltaY === 0 ? 0 : event.deltaY > 0 ? -step : step
      const hScroll = event.deltaX === 0 ? 0 : event.deltaX > 0 ? -step : step
      sendScroll(x, y, hScroll, vScroll)
    }
    canvas.addEventListener('wheel', onWheel, { passive: false })
    return () => canvas.removeEventListener('wheel', onWheel)
  }, [canvasRef, sendScroll, streamEnabled])

  useEffect(() => {
    const onChange = () => setIsFullscreen(Boolean(document.fullscreenElement))
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])

  const normalize = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const x = rect.width > 0 ? clamp01((event.clientX - rect.left) / rect.width) : 0
    const y = rect.height > 0 ? clamp01((event.clientY - rect.top) / rect.height) : 0
    return { x, y }
  }

  const handlePointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!streamEnabled) return
    if (event.pointerType === 'mouse' && event.button !== 0) return
    event.preventDefault()
    event.currentTarget.focus()
    event.currentTarget.setPointerCapture(event.pointerId)
    activePointers.current.add(event.pointerId)
    const { x, y } = normalize(event)
    sendTouch('down', x, y, 0)
  }

  const handlePointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!streamEnabled || !activePointers.current.has(event.pointerId)) return
    const { x, y } = normalize(event)
    sendTouch('move', x, y, 0)
  }

  const handlePointerEnd = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!activePointers.current.has(event.pointerId)) return
    activePointers.current.delete(event.pointerId)
    const { x, y } = normalize(event)
    sendTouch('up', x, y, 0)
  }

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLCanvasElement>) => {
    if (!streamEnabled) return
    if (event.ctrlKey || event.metaKey || event.altKey) return
    const mapped = KEY_MAP[event.key]
    if (mapped) {
      event.preventDefault()
      sendKey('press', mapped.key, mapped.code)
      return
    }
    if (event.key.length === 1) {
      event.preventDefault()
      sendText(event.key)
    }
  }

  const toggleFullscreen = () => {
    const container = containerRef.current
    if (!container) return
    if (document.fullscreenElement) {
      void document.exitFullscreen()
    } else {
      void container.requestFullscreen().catch(() => undefined)
    }
  }

  return (
    <section ref={containerRef} className="panel overflow-hidden">
      {/* 顶栏精简为单行：设备名 + 实时指标 + 画质下拉 + 图标按钮 */}
      <div className="flex flex-wrap items-center gap-2 border-b hairline-divider px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${STATUS_DOT[status]}`} />
          <p className="truncate text-[14px] font-semibold tracking-[-0.01em] text-[#1d1d1f] dark:text-[#f5f5f7]">
            {device.brand ? `${device.brand} ` : ''}
            {device.model || '实时画面'}
          </p>
          <span className="font-mono text-[12px] tabular-nums text-[#6e6e73] dark:text-[#a1a1a6]">
            {streamEnabled
              ? `${fps} FPS${resolution ? ` · ${resolution.width}×${resolution.height}` : ''}`
              : hasStoppedManually
                ? '已停止监控'
                : '待机 · 未投屏'}
          </span>
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          <select
            className="rounded-lg border border-black/10 bg-black/[0.03] px-2 py-1 text-[12px] text-[#1d1d1f] focus:border-[#0071e3] focus:outline-none dark:border-white/10 dark:bg-white/[0.06] dark:text-[#f5f5f7]"
            value={maxFps}
            onChange={event => setMaxFps(Number(event.target.value))}
            aria-label="最大帧率"
          >
            <option value={120}>120 FPS</option>
            <option value={90}>90 FPS</option>
            <option value={60}>60 FPS</option>
            <option value={30}>30 FPS</option>
            <option value={15}>15 FPS</option>
          </select>
          <select
            className="rounded-lg border border-black/10 bg-black/[0.03] px-2 py-1 text-[12px] text-[#1d1d1f] focus:border-[#0071e3] focus:outline-none dark:border-white/10 dark:bg-white/[0.06] dark:text-[#f5f5f7]"
            value={maxSize}
            onChange={event => setMaxSize(Number(event.target.value))}
            aria-label="最大分辨率"
          >
            <option value={1080}>1080p</option>
            <option value={1600}>1600p</option>
            <option value={0}>原画</option>
          </select>
          <select
            className="rounded-lg border border-black/10 bg-black/[0.03] px-2 py-1 text-[12px] text-[#1d1d1f] focus:border-[#0071e3] focus:outline-none dark:border-white/10 dark:bg-white/[0.06] dark:text-[#f5f5f7]"
            value={bitRate}
            onChange={event => setBitRate(Number(event.target.value))}
            aria-label="码率"
          >
            <option value={4000000}>4M</option>
            <option value={8000000}>8M</option>
            <option value={12000000}>12M</option>
          </select>

          <button
            type="button"
            className={
              streamEnabled
                ? 'inline-flex items-center gap-1 rounded-lg border border-rose-500/25 bg-rose-500/[0.08] px-2.5 py-1 text-[12px] font-medium text-rose-600 transition-colors hover:bg-rose-500/[0.15] dark:border-rose-400/30 dark:bg-rose-500/15 dark:text-rose-300 dark:hover:bg-rose-500/25'
                : 'inline-flex items-center gap-1 rounded-lg bg-[#0071e3] px-2.5 py-1 text-[12px] font-medium text-white transition-colors hover:bg-[#0077ed] dark:bg-[#0a84ff] dark:hover:bg-[#3196ff]'
            }
            title={streamEnabled ? '停止实时画面监控并释放推流' : '开始当前设备的实时画面投屏'}
            onClick={handleToggleStream}
          >
            {streamEnabled ? '停止监控' : '开始投屏'}
          </button>

          {streamEnabled && (
            <button
              type="button"
              className="btn-subtle px-2 py-1 text-[12px]"
              title="重新连接视频流"
              onClick={reconnect}
            >
              重连
            </button>
          )}
          <button
            type="button"
            className="btn-subtle px-2 py-1 text-[12px]"
            title={isFullscreen ? '退出全屏' : '全屏查看'}
            onClick={toggleFullscreen}
          >
            {isFullscreen ? '退出全屏' : '全屏'}
          </button>
        </div>
      </div>

      {/* 居中沉浸画面舞台 */}
      <div
        className={`relative flex items-center justify-center bg-[#0d0e11] p-3 ${
          isFullscreen ? 'h-[calc(100vh-49px)]' : 'h-[min(70vh,780px)]'
        }`}
      >
        <canvas
          ref={canvasRef}
          width={device.resolution.width || 1080}
          height={device.resolution.height || 2340}
          tabIndex={0}
          className={`max-h-full max-w-full rounded-xl shadow-[0_18px_50px_rgba(0,0,0,0.65)] touch-none select-none outline-none ${
            streamEnabled ? 'cursor-crosshair' : 'cursor-default opacity-25'
          }`}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerEnd}
          onPointerCancel={handlePointerEnd}
          onContextMenu={event => event.preventDefault()}
          onKeyDown={handleKeyDown}
          aria-label="手机实时画面，可点击、拖拽与键盘输入"
        />

        {!streamEnabled ? (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3.5 bg-black/55 px-6 text-center backdrop-blur-[2px]">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-white/10 bg-white/[0.08] text-white/85">
              <svg viewBox="0 0 24 24" fill="none" className="h-6 w-6" stroke="currentColor" strokeWidth="1.7">
                <rect x="7" y="2.5" width="10" height="19" rx="2.2" />
                <path strokeLinecap="round" d="M10.5 5.5h3" />
                <circle cx="12" cy="18.2" r="0.9" fill="currentColor" />
              </svg>
            </div>
            <div className="max-w-sm">
              <p className="text-[15px] font-semibold text-white">
                {device.brand ? `${device.brand} ` : ''}
                {device.model || device.serial}
              </p>
              <p className="mt-1 font-mono text-[11px] text-white/60">
                {device.serial} · 电量 {device.battery.level}% · {device.screen.isLocked ? '已锁定' : '已解锁'}
              </p>
              <p className="mt-2 text-[12px] leading-relaxed text-white/65">
                {hasStoppedManually
                  ? '已停止 USB 视频推流，右侧快捷控制与锁屏解锁仍可正常使用'
                  : '已选中目标设备，点击下方按钮开始实时投屏（不自动占用手机/平板推流）'}
              </p>
            </div>
            <button
              type="button"
              className="btn-primary mt-0.5 px-5 py-2"
              onClick={handleToggleStream}
            >
              开始实时投屏
            </button>
          </div>
        ) : (
          (status !== 'live' || renderMode === 'none') && (
            <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-2.5 bg-black/45 backdrop-blur-[2px]">
              {status !== 'live' && (
                <span className="h-6 w-6 animate-spin rounded-full border-2 border-white/25 border-t-white" />
              )}
              <p className="text-[13px] text-white/85">
                {status === 'live' ? '已连接，等待画面…' : '正在建立 USB 视频流…'}
              </p>
            </div>
          )
        )}

        {streamEnabled && error && (
          <div className="pointer-events-none absolute bottom-3 left-3 right-3 rounded-xl border border-rose-400/30 bg-rose-950/85 px-3 py-2 text-[12px] text-rose-100 backdrop-blur-md">
            {error}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t hairline-divider px-4 py-2 text-[12px] text-[#86868b]">
        <span>
          {streamEnabled
            ? '鼠标单击/拖拽操控 · 滚轮滑动 · 聚焦画面直接键盘输入'
            : '当前处于待机状态，点击「开始投屏」即可建立 USB 实时画面'}
        </span>
        <span className="font-mono text-[11px]">
          {!streamEnabled
            ? hasStoppedManually
              ? '已停止'
              : '待机'
            : renderMode === 'h264'
              ? 'H.264 硬解'
              : renderMode === 'jpeg'
                ? 'JPEG 兜底'
                : '等待流'}
        </span>
      </div>
    </section>
  )
}
