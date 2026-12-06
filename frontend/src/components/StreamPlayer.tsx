import { useEffect, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from 'react'
import type { ControlApi } from '../hooks/useControl'
import { useStreamPlayer } from '../hooks/useStreamPlayer'
import type { StreamStatus } from '../hooks/useStreamPlayer'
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

const STATUS_LABEL: Record<StreamStatus, string> = {
  idle: '未连接',
  connecting: '连接中',
  live: '实时',
  reconnecting: '重连中',
}

const STATUS_DOT: Record<StreamStatus, string> = {
  idle: 'bg-slate-500',
  connecting: 'bg-amber-400 animate-pulse',
  live: 'bg-emerald-400 animate-pulse',
  reconnecting: 'bg-amber-400 animate-pulse',
}

export function StreamPlayer({ device, control }: StreamPlayerProps) {
  const [maxFps, setMaxFps] = useState(120)
  const [maxSize, setMaxSize] = useState(1600)
  const [bitRate, setBitRate] = useState(8000000)
  const [isFullscreen, setIsFullscreen] = useState(false)

  const stream = useStreamPlayer(device.serial, { enabled: true, maxFps, maxSize, bitRate })
  const { canvasRef, status, fps, resolution, codec, renderMode, error, reconnect } = stream

  const containerRef = useRef<HTMLDivElement>(null)
  const activePointers = useRef<Set<number>>(new Set())
  const { sendTouch, sendScroll, sendKey, sendText } = control

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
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
  }, [canvasRef, sendScroll])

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
    if (event.pointerType === 'mouse' && event.button !== 0) return
    event.preventDefault()
    event.currentTarget.focus()
    event.currentTarget.setPointerCapture(event.pointerId)
    activePointers.current.add(event.pointerId)
    const { x, y } = normalize(event)
    sendTouch('down', x, y, 0)
  }

  const handlePointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!activePointers.current.has(event.pointerId)) return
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

  const modeLabel = renderMode === 'h264' ? 'WebCodecs H.264' : renderMode === 'jpeg' ? 'JPEG 降级' : '等待画面'

  return (
    <section ref={containerRef} className="panel overflow-hidden">
      <div className="flex flex-wrap items-center gap-2 border-b border-white/5 px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className={`inline-block h-2 w-2 rounded-full ${STATUS_DOT[status]}`} />
          <p className="truncate text-xs font-semibold text-slate-200">
            {device.brand ? `${device.brand} ` : ''}
            {device.model || '设备实时画面'}
          </p>
          <span className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">
            {device.serial}
          </span>
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-1.5 text-[10px] text-slate-500">
          <span className="rounded border border-white/10 bg-white/[0.03] px-1.5 py-0.5">{STATUS_LABEL[status]}</span>
          <span className="rounded border border-white/10 bg-white/[0.03] px-1.5 py-0.5 font-mono text-cyan-300">
            {fps} FPS
          </span>
          <span className="rounded border border-white/10 bg-white/[0.03] px-1.5 py-0.5 font-mono">
            {resolution ? `${resolution.width}×${resolution.height}` : '—'}
          </span>
          <span className="hidden rounded border border-white/10 bg-white/[0.03] px-1.5 py-0.5 sm:inline">
            {modeLabel}
          </span>
          <span className="hidden rounded border border-white/10 bg-white/[0.03] px-1.5 py-0.5 font-mono md:inline">
            {codec ?? '—'}
          </span>

          <select
            className="rounded-md border border-white/10 bg-[#070d16] px-1.5 py-0.5 text-[10px] text-slate-300 focus:border-cyan-400/50 focus:outline-none"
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
            className="rounded-md border border-white/10 bg-[#070d16] px-1.5 py-0.5 text-[10px] text-slate-300 focus:border-cyan-400/50 focus:outline-none"
            value={maxSize}
            onChange={event => setMaxSize(Number(event.target.value))}
            aria-label="最大分辨率"
          >
            <option value={1080}>流畅 1080</option>
            <option value={1600}>高清 1600</option>
            <option value={0}>原画</option>
          </select>
          <select
            className="rounded-md border border-white/10 bg-[#070d16] px-1.5 py-0.5 text-[10px] text-slate-300 focus:border-cyan-400/50 focus:outline-none"
            value={bitRate}
            onChange={event => setBitRate(Number(event.target.value))}
            aria-label="码率"
          >
            <option value={4000000}>4 Mbps</option>
            <option value={8000000}>8 Mbps</option>
            <option value={12000000}>12 Mbps</option>
          </select>

          <button type="button" className="btn px-2 py-0.5 text-[10px]" onClick={reconnect}>
            重连
          </button>
          <button type="button" className="btn px-2 py-0.5 text-[10px]" onClick={toggleFullscreen}>
            {isFullscreen ? '退出全屏' : '全屏'}
          </button>
        </div>
      </div>

      <div
        className={`relative flex items-center justify-center bg-[#04070c] ${
          isFullscreen ? 'h-[calc(100vh-45px)]' : 'h-[min(64vh,760px)]'
        }`}
      >
        <canvas
          ref={canvasRef}
          width={device.resolution.width || 1080}
          height={device.resolution.height || 2340}
          tabIndex={0}
          className="max-h-full max-w-full cursor-crosshair touch-none select-none outline-none"
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerEnd}
          onPointerCancel={handlePointerEnd}
          onContextMenu={event => event.preventDefault()}
          onKeyDown={handleKeyDown}
          aria-label="手机实时画面，可点击、拖拽与键盘输入"
        />

        {(status !== 'live' || renderMode === 'none') && (
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-2 bg-black/50">
            {status !== 'live' && (
              <span className="h-6 w-6 animate-spin rounded-full border-2 border-cyan-400/30 border-t-cyan-300" />
            )}
            <p className="text-xs text-slate-400">
              {status === 'live' ? '已连接，等待视频帧…' : '正在建立视频流连接…'}
            </p>
            {status === 'reconnecting' && <p className="text-[10px] text-slate-600">连接中断，正在自动重连</p>}
          </div>
        )}

        {error && (
          <div className="pointer-events-none absolute bottom-2 left-2 right-2 rounded-md border border-rose-400/30 bg-rose-500/15 px-2 py-1 text-[11px] text-rose-200">
            {error}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-white/5 px-3 py-2 text-[10px] text-slate-600">
        <span>鼠标：单击 / 拖拽操控手机，滚轮上下滑动</span>
        <span>键盘：聚焦画面后可直接输入，Enter / 退格 / 方向键可用</span>
      </div>
    </section>
  )
}
