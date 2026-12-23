import { useCallback, useEffect, useRef, useState } from 'react'
import {
  annexbToAvcc,
  buildAvcC,
  bytesEqual,
  codecFromHevcSps,
  codecFromSps,
  FLAG_KEYFRAME,
  HEVC_NAL_PPS,
  HEVC_NAL_SPS,
  HEVC_NAL_VPS,
  hevcNalUnitType,
  isHevcIrapNal,
  isHevcVclNal,
  MSG_CONFIG,
  MSG_H264,
  MSG_HEVC,
  MSG_JPEG,
  NAL_IDR,
  NAL_PPS,
  NAL_SPS,
  nalsToAnnexB,
  nalsToAvcc,
  nalUnitType,
  parseBinaryFrame,
  splitAnnexB,
} from '../lib/frames'
import { WS_BASE } from '../lib/api'
import { getEncodedVideoChunkCtor, getVideoDecoderCtor } from '../types/webcodecs'
import type { WcVideoDecoder, WcVideoFrame } from '../types/webcodecs'
import { createFrameRenderer } from './gpuSharpen'
import type { FrameRenderer } from './gpuSharpen'
import type {
  ChromaMode,
  DesktopShortcutName,
  DisplayInputClientMessage,
  DisplayInputServerMessage,
  DisplayRenderMode,
  DisplayResolution,
  DisplayStreamApi,
  DisplayStreamStatus,
  HostTelemetry,
  PointerAction,
  PointerButton,
  SharpenMode,
  VideoCodecMode,
} from './types'

const PING_INTERVAL_MS = 2000
const MOVE_THROTTLE_MS = 12
const WHEEL_THROTTLE_MS = 16
const WS_CLOSE_POLICY_VIOLATION = 1008
const DEFAULT_UNAUTH_MESSAGE =
  '访问令牌无效或已过期，请在电脑端重新获取副屏链接或手动粘贴新令牌'

interface PendingMove {
  x: number
  y: number
  button?: PointerButton
}

interface PendingWheel {
  x: number
  y: number
  deltaX: number
  deltaY: number
}

function clampNorm(value: number): number {
  if (!Number.isFinite(value)) return 0
  const clamped = Math.min(1, Math.max(0, value))
  return Math.round(clamped * 100000) / 100000
}

function extractAuthMessage(raw: string): string | null {
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (typeof parsed.message === 'string' && parsed.message.trim()) {
      return parsed.message.trim()
    }
  } catch {
    // 非 JSON 文本忽略
  }
  return null
}

/**
 * 副屏音视频 + 触控回传双通道 Hook：
 * - 视频流：/ws/display/stream?token=...（10 字节大端头二进制帧，WebCodecs H.264 + JPEG 兜底）
 * - 输入流：/ws/display/input?token=...（触控指针、滚轮、2 秒 RTT 心跳与触控开关同步）
 */
export function useDisplayStream(token: string | null): DisplayStreamApi {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [status, setStatus] = useState<DisplayStreamStatus>('idle')
  const [inputConnected, setInputConnected] = useState(false)
  const [fps, setFps] = useState(0)
  const [targetFps, setTargetFps] = useState<number | null>(null)
  const [resolution, setResolution] = useState<DisplayResolution | null>(null)
  const [codec, setCodec] = useState<string | null>(null)
  const [videoCodec, setVideoCodec] = useState<VideoCodecMode>('h264')
  const [chroma, setChroma] = useState<ChromaMode>('420')
  const [sharpen, setSharpen] = useState<SharpenMode>('off')
  const [gpuSharpenReady, setGpuSharpenReady] = useState(false)
  const [monitorId, setMonitorId] = useState<string | null>(null)
  const [renderMode, setRenderMode] = useState<DisplayRenderMode>('none')
  const [rttMs, setRttMs] = useState<number | null>(null)
  const [hostTelemetry, setHostTelemetry] = useState<HostTelemetry | null>(null)
  const [touchEnabled, setTouchEnabled] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [reconnectToken, setReconnectToken] = useState(0)

  const sharpenRef = useRef<SharpenMode>('off')
  const rendererRef = useRef<FrameRenderer | null>(null)
  const rendererCanvasRef = useRef<HTMLCanvasElement | null>(null)

  const inputSocketRef = useRef<WebSocket | null>(null)
  const moveTimerRef = useRef<number | undefined>(undefined)
  const lastMoveSentAtRef = useRef(0)
  const pendingMoveRef = useRef<PendingMove | null>(null)

  const wheelTimerRef = useRef<number | undefined>(undefined)
  const lastWheelSentAtRef = useRef(0)
  const pendingWheelRef = useRef<PendingWheel | null>(null)

  const sendRawInput = useCallback((message: DisplayInputClientMessage): boolean => {
    const ws = inputSocketRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    try {
      ws.send(JSON.stringify(message))
      return true
    } catch {
      return false
    }
  }, [])

  const clearPendingInput = useCallback(() => {
    if (moveTimerRef.current !== undefined) {
      window.clearTimeout(moveTimerRef.current)
      moveTimerRef.current = undefined
    }
    pendingMoveRef.current = null

    if (wheelTimerRef.current !== undefined) {
      window.clearTimeout(wheelTimerRef.current)
      wheelTimerRef.current = undefined
    }
    pendingWheelRef.current = null
  }, [])

  const sendPointer = useCallback(
    (action: PointerAction, x: number, y: number, button?: PointerButton) => {
      const nx = clampNorm(x)
      const ny = clampNorm(y)

      if (action === 'move') {
        const now = performance.now()
        const elapsed = now - lastMoveSentAtRef.current
        if (elapsed >= MOVE_THROTTLE_MS && moveTimerRef.current === undefined) {
          lastMoveSentAtRef.current = now
          sendRawInput({
            type: 'pointer',
            action: 'move',
            x: nx,
            y: ny,
            ...(button ? { button } : {}),
          })
          return
        }

        pendingMoveRef.current = { x: nx, y: ny, button }
        if (moveTimerRef.current === undefined) {
          const wait = Math.max(0, MOVE_THROTTLE_MS - elapsed)
          moveTimerRef.current = window.setTimeout(() => {
            moveTimerRef.current = undefined
            const queued = pendingMoveRef.current
            pendingMoveRef.current = null
            if (!queued) return
            lastMoveSentAtRef.current = performance.now()
            sendRawInput({
              type: 'pointer',
              action: 'move',
              x: queued.x,
              y: queued.y,
              ...(queued.button ? { button: queued.button } : {}),
            })
          }, wait)
        }
        return
      }

      // 非 move 事件（down / up / click / dblclick / rightclick）立即发出，并丢弃未发出的旧 move，防止乱序
      if (moveTimerRef.current !== undefined) {
        window.clearTimeout(moveTimerRef.current)
        moveTimerRef.current = undefined
      }
      pendingMoveRef.current = null

      sendRawInput({
        type: 'pointer',
        action,
        x: nx,
        y: ny,
        ...(button ? { button } : {}),
      })
    },
    [sendRawInput],
  )

  const sendWheel = useCallback(
    (x: number, y: number, deltaX: number, deltaY: number) => {
      if (!Number.isFinite(deltaX) || !Number.isFinite(deltaY)) return
      if (deltaX === 0 && deltaY === 0) return

      const nx = clampNorm(x)
      const ny = clampNorm(y)
      const now = performance.now()
      const elapsed = now - lastWheelSentAtRef.current

      if (elapsed >= WHEEL_THROTTLE_MS && wheelTimerRef.current === undefined) {
        lastWheelSentAtRef.current = now
        sendRawInput({
          type: 'wheel',
          x: nx,
          y: ny,
          deltaX: Math.round(deltaX),
          deltaY: Math.round(deltaY),
        })
        return
      }

      const prev = pendingWheelRef.current
      pendingWheelRef.current = {
        x: nx,
        y: ny,
        deltaX: (prev?.deltaX ?? 0) + deltaX,
        deltaY: (prev?.deltaY ?? 0) + deltaY,
      }

      if (wheelTimerRef.current === undefined) {
        const wait = Math.max(0, WHEEL_THROTTLE_MS - elapsed)
        wheelTimerRef.current = window.setTimeout(() => {
          wheelTimerRef.current = undefined
          const queued = pendingWheelRef.current
          pendingWheelRef.current = null
          if (!queued) return
          const dx = Math.round(queued.deltaX)
          const dy = Math.round(queued.deltaY)
          if (dx === 0 && dy === 0) return
          lastWheelSentAtRef.current = performance.now()
          sendRawInput({
            type: 'wheel',
            x: queued.x,
            y: queued.y,
            deltaX: dx,
            deltaY: dy,
          })
        }, wait)
      }
    },
    [sendRawInput],
  )

  const sendShortcut = useCallback(
    (name: DesktopShortcutName): boolean => sendRawInput({ type: 'shortcut', name }),
    [sendRawInput],
  )

  const sendText = useCallback(
    (value: string): boolean => {
      if (!value) return false
      return sendRawInput({ type: 'text', value })
    },
    [sendRawInput],
  )

  const setRemoteTouchEnabled = useCallback(
    (enabled: boolean): boolean => sendRawInput({ type: 'set_touch', enabled }),
    [sendRawInput],
  )

  const disconnectSession = useCallback(
    (): boolean => sendRawInput({ type: 'disconnect_session' }),
    [sendRawInput],
  )

  const setSharpenMode = useCallback(
    (mode: SharpenMode) => {
      sharpenRef.current = mode
      setSharpen(mode)
      sendRawInput({ type: 'set_sharpen', sharpen: mode })
    },
    [sendRawInput],
  )

  const reconnect = useCallback(() => {
    setReconnectToken(prev => prev + 1)
  }, [])

  // 组件卸载时释放 WebGL GPU 锐化上下文
  useEffect(() => {
    return () => {
      rendererRef.current?.dispose()
      rendererRef.current = null
      rendererCanvasRef.current = null
    }
  }, [])

  const normalizedToken = token?.trim() ?? ''

  useEffect(() => {
    if (!normalizedToken) {
      clearPendingInput()
      inputSocketRef.current = null
      setStatus('idle')
      setInputConnected(false)
      setFps(0)
      setTargetFps(null)
      setResolution(null)
      setCodec(null)
      setMonitorId(null)
      setRenderMode('none')
      setRttMs(null)
      setError(null)
      return
    }

    let disposed = false
    let unauthorized = false
    let authErrorMessage: string | null = null

    let streamSocket: WebSocket | null = null
    let inputSocket: WebSocket | null = null
    let streamRetryTimer: number | undefined
    let inputRetryTimer: number | undefined
    let pingTimer: number | undefined
    let fpsTimer: number | undefined

    let streamAttempt = 0
    let inputAttempt = 0
    let frameCount = 0
    let fpsWindowStart = performance.now()
    let latestJpegSeq = 0
    let currentRenderMode: DisplayRenderMode = 'none'

    let decoderCtor = getVideoDecoderCtor()
    let chunkCtor = getEncodedVideoChunkCtor()
    let decoder: WcVideoDecoder | null = null
    let decoderKind: VideoCodecMode | null = null
    let configured = false
    let configuredWidth = 0
    let configuredHeight = 0
    let description: Uint8Array | null = null
    let lastSps: Uint8Array | null = null
    let lastPps: Uint8Array | null = null
    let lastHevcVps: Uint8Array | null = null
    let lastHevcSps: Uint8Array | null = null
    let lastHevcPps: Uint8Array | null = null
    let codecString: string | null = null
    let activeVideoCodec: VideoCodecMode = 'h264'
    let activeChroma: ChromaMode = '420'
    let videoWidth = 0
    let videoHeight = 0
    let sawKeyframe = false

    const ensureRenderer = (canvas: HTMLCanvasElement): FrameRenderer => {
      if (rendererRef.current && rendererCanvasRef.current === canvas) {
        return rendererRef.current
      }
      rendererRef.current?.dispose()
      const created = createFrameRenderer(canvas)
      rendererRef.current = created
      rendererCanvasRef.current = canvas
      setGpuSharpenReady(created.isGpu)
      return created
    }

    const encodedToken = encodeURIComponent(normalizedToken)
    const streamUrl = `${WS_BASE}/ws/display/stream?token=${encodedToken}`
    const inputUrl = `${WS_BASE}/ws/display/input?token=${encodedToken}`

    const resetDecoder = () => {
      configured = false
      configuredWidth = 0
      configuredHeight = 0
      decoderKind = null
      description = null
      lastSps = null
      lastPps = null
      lastHevcVps = null
      lastHevcSps = null
      lastHevcPps = null
      sawKeyframe = false
      if (decoder) {
        try {
          if (decoder.state !== 'closed') {
            decoder.close()
          }
        } catch {
          // 忽略已关闭解码器异常
        }
        decoder = null
      }
    }

    const markUnsupported = () => {
      decoderCtor = null
      chunkCtor = null
      resetDecoder()
      setError('当前浏览器不支持 WebCodecs 硬件解码，等待服务端 JPEG 兜底帧')
    }

    const closeSocketQuietly = (ws: WebSocket | null) => {
      if (!ws) return
      ws.onopen = null
      ws.onmessage = null
      ws.onclose = null
      ws.onerror = null
      try {
        if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
          ws.close()
        }
      } catch {
        // 忽略关闭异常
      }
    }

    const handleUnauthorized = (reason?: string | null) => {
      if (disposed || unauthorized) return
      unauthorized = true
      if (streamRetryTimer !== undefined) {
        window.clearTimeout(streamRetryTimer)
        streamRetryTimer = undefined
      }
      if (inputRetryTimer !== undefined) {
        window.clearTimeout(inputRetryTimer)
        inputRetryTimer = undefined
      }
      if (pingTimer !== undefined) {
        window.clearInterval(pingTimer)
        pingTimer = undefined
      }
      clearPendingInput()
      closeSocketQuietly(streamSocket)
      streamSocket = null
      closeSocketQuietly(inputSocket)
      inputSocket = null
      inputSocketRef.current = null
      resetDecoder()
      setInputConnected(false)
      setRttMs(null)
      setFps(0)
      setRenderMode('none')
      setStatus('unauthorized')
      setError(reason || authErrorMessage || DEFAULT_UNAUTH_MESSAGE)
    }

    const drawVideoFrame = (frame: WcVideoFrame) => {
      if (disposed) {
        frame.close()
        return
      }
      const canvas = canvasRef.current
      if (!canvas) {
        frame.close()
        return
      }
      if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
        setResolution({ width: frame.displayWidth, height: frame.displayHeight })
      }
      const renderer = ensureRenderer(canvas)
      renderer.draw(
        frame as unknown as CanvasImageSource,
        frame.displayWidth,
        frame.displayHeight,
        sharpenRef.current,
      )
      frame.close()
      frameCount += 1
      const mode: DisplayRenderMode = activeVideoCodec === 'hevc' ? 'hevc' : 'h264'
      currentRenderMode = mode
      setRenderMode(mode)
      setError(null)
    }

    const formatDecodeError = (rawMessage: string): string => {
      const lower = rawMessage.toLowerCase()
      if (activeChroma === '444' && (lower.includes('support') || lower.includes('config') || lower.includes('codec'))) {
        return `当前平板硬件解码暂不支持 4:4:4 模式（${rawMessage}）；请在电脑端将色彩采样切回 4:2:0，并搭配 H.265 + 文字锐化以获得 144Hz 清晰画质`
      }
      if (activeVideoCodec === 'hevc' && (lower.includes('support') || lower.includes('config'))) {
        return `当前浏览器/WebView 暂不支持该 HEVC 配置（${rawMessage}）；可在电脑端切回 H.264 编码重试`
      }
      return `视频解码异常，正在自动恢复：${rawMessage}`
    }

    const ensureDecoder = (kind: VideoCodecMode): WcVideoDecoder | null => {
      if (!decoderCtor || !chunkCtor) return null
      if (decoder && decoder.state !== 'closed' && decoderKind === kind) return decoder
      resetDecoder()
      try {
        decoder = new decoderCtor({
          output: frame => drawVideoFrame(frame),
          error: err => {
            if (disposed) return
            setError(formatDecodeError(err.message))
            resetDecoder()
          },
        })
        decoderKind = kind
        return decoder
      } catch (err) {
        setError(
          `无法初始化 WebCodecs 解码器：${err instanceof Error ? err.message : String(err)}`,
        )
        markUnsupported()
        return null
      }
    }

    const handleConfigFrame = (payload: Uint8Array) => {
      try {
        const text = new TextDecoder().decode(payload)
        const config = JSON.parse(text) as Record<string, unknown>
        const nextWidth = typeof config.width === 'number' && config.width > 0 ? config.width : 0
        const nextHeight =
          typeof config.height === 'number' && config.height > 0 ? config.height : 0
        const nextCodec = typeof config.codec === 'string' && config.codec ? config.codec : ''
        const nextVideoCodec: VideoCodecMode =
          config.videoCodec === 'hevc' || nextCodec.startsWith('hev1') || nextCodec.startsWith('hvc1')
            ? 'hevc'
            : 'h264'
        const nextChroma: ChromaMode = config.chroma === '444' ? '444' : '420'
        const nextSharpen: SharpenMode | null =
          config.sharpen === 'off' || config.sharpen === 'mild' || config.sharpen === 'strong'
            ? config.sharpen
            : null
        const nextMonitorId =
          typeof config.monitorId === 'string' && config.monitorId ? config.monitorId : null
        const nextFps = typeof config.fps === 'number' && config.fps > 0 ? config.fps : null

        if (nextVideoCodec !== activeVideoCodec) {
          activeVideoCodec = nextVideoCodec
          codecString = null
          resetDecoder()
        }
        setVideoCodec(nextVideoCodec)

        activeChroma = nextChroma
        setChroma(nextChroma)

        if (nextSharpen !== null) {
          sharpenRef.current = nextSharpen
          setSharpen(nextSharpen)
        }

        if (nextWidth > 0 && nextHeight > 0) {
          const sizeChanged =
            videoWidth > 0 &&
            videoHeight > 0 &&
            (videoWidth !== nextWidth || videoHeight !== nextHeight)
          videoWidth = nextWidth
          videoHeight = nextHeight
          setResolution({ width: nextWidth, height: nextHeight })

          const canvas = canvasRef.current
          if (canvas && (canvas.width === 0 || canvas.height === 0)) {
            canvas.width = nextWidth
            canvas.height = nextHeight
          }
          if (sizeChanged && configured) {
            // 分辨率动态变更：等待后续参数集 + 关键帧重新配置解码器
            configured = false
            sawKeyframe = false
          }
        }

        if (nextCodec) {
          codecString = codecString ?? nextCodec
          setCodec(nextCodec)
        }
        if (nextMonitorId !== null) {
          setMonitorId(nextMonitorId)
        }
        if (nextFps !== null) {
          setTargetFps(nextFps)
        }
        if (typeof config.touchEnabled === 'boolean') {
          setTouchEnabled(config.touchEnabled)
        }
      } catch {
        // 忽略格式异常的配置帧
      }
    }

    const handleH264Frame = (payload: Uint8Array, flags: number, ptsUs: number) => {
      activeVideoCodec = 'h264'
      if (!decoderCtor || !chunkCtor) {
        if (currentRenderMode === 'none') {
          setError('当前浏览器不支持 WebCodecs 硬件解码，请使用 Chrome/Edge 或切换兼容模式')
        }
        return
      }

      const nals = splitAnnexB(payload)
      const sliceNals: Uint8Array[] = []
      let hasIdr = false
      let hasSlice = false

      for (const nal of nals) {
        const type = nalUnitType(nal)
        if (type === NAL_SPS) {
          lastSps = nal.slice()
        } else if (type === NAL_PPS) {
          lastPps = nal.slice()
        } else {
          sliceNals.push(nal)
          if (type === NAL_IDR) {
            hasIdr = true
            hasSlice = true
          } else if (type >= 1 && type <= 5) {
            hasSlice = true
          }
        }
      }

      const activeChunkCtor = chunkCtor
      const activeDecoder = ensureDecoder('h264')
      if (!activeDecoder || !activeChunkCtor) return

      if (lastSps && lastPps) {
        const nextDescription = buildAvcC(lastSps, lastPps)
        const nextCodec = codecFromSps(lastSps)
        const dimensionChanged =
          videoWidth > 0 &&
          videoHeight > 0 &&
          (configuredWidth !== videoWidth || configuredHeight !== videoHeight)
        const changed =
          !bytesEqual(description, nextDescription) ||
          codecString !== nextCodec ||
          dimensionChanged

        if (!configured || changed) {
          description = nextDescription
          codecString = nextCodec
          try {
            activeDecoder.configure({
              codec: nextCodec,
              codedWidth: videoWidth || undefined,
              codedHeight: videoHeight || undefined,
              optimizeForLatency: true,
              description: nextDescription,
              avc: { format: 'avc' },
            })
            configured = true
            configuredWidth = videoWidth
            configuredHeight = videoHeight
            sawKeyframe = false
            setCodec(nextCodec)
          } catch (err) {
            setError(
              formatDecodeError(err instanceof Error ? err.message : String(err)),
            )
            resetDecoder()
            return
          }
        }
      } else if (!configured && hasSlice) {
        if (!codecString) return
        try {
          activeDecoder.configure({
            codec: codecString,
            codedWidth: videoWidth || undefined,
            codedHeight: videoHeight || undefined,
            optimizeForLatency: true,
            avc: { format: 'annexb' },
          })
          configured = true
          configuredWidth = videoWidth
          configuredHeight = videoHeight
          sawKeyframe = false
        } catch (err) {
          setError(
            formatDecodeError(err instanceof Error ? err.message : String(err)),
          )
          resetDecoder()
          return
        }
      }

      // 纯 SPS/PPS 配置包不含切片数据，绝不送入 VideoDecoder.decode()
      if (!hasSlice || !configured) return

      const isKey = (flags & FLAG_KEYFRAME) !== 0 || hasIdr
      const queueSize = activeDecoder.decodeQueueSize ?? 0
      if (!isKey && queueSize > 3) {
        // 解码队列背压保护：丢弃积压 delta 帧并等待下一关键帧，防止高刷延迟越滚越大
        sawKeyframe = false
        return
      }
      if (isKey) sawKeyframe = true
      if (!sawKeyframe) return

      try {
        const data = description
          ? sliceNals.length > 0
            ? nalsToAvcc(sliceNals)
            : annexbToAvcc(payload)
          : payload
        activeDecoder.decode(
          new activeChunkCtor({
            type: isKey ? 'key' : 'delta',
            timestamp: ptsUs,
            data,
          }),
        )
      } catch (err) {
        setError(formatDecodeError(err instanceof Error ? err.message : String(err)))
        resetDecoder()
      }
    }

    const handleHevcFrame = (payload: Uint8Array, flags: number, ptsUs: number) => {
      activeVideoCodec = 'hevc'
      if (!decoderCtor || !chunkCtor) {
        if (currentRenderMode === 'none') {
          setError('当前浏览器不支持 WebCodecs 硬件解码，请使用 Chrome/Edge 或切回 H.264 兼容模式')
        }
        return
      }

      const nals = splitAnnexB(payload)
      let hasVpsInFrame = false
      let hasSpsInFrame = false
      let hasPpsInFrame = false
      let hasIrap = false
      let hasSlice = false

      for (const nal of nals) {
        const type = hevcNalUnitType(nal)
        if (type === HEVC_NAL_VPS) {
          lastHevcVps = nal.slice()
          hasVpsInFrame = true
        } else if (type === HEVC_NAL_SPS) {
          lastHevcSps = nal.slice()
          hasSpsInFrame = true
        } else if (type === HEVC_NAL_PPS) {
          lastHevcPps = nal.slice()
          hasPpsInFrame = true
        } else if (isHevcVclNal(type)) {
          hasSlice = true
          if (isHevcIrapNal(type)) {
            hasIrap = true
          }
        }
      }

      const activeChunkCtor = chunkCtor
      const activeDecoder = ensureDecoder('hevc')
      if (!activeDecoder || !activeChunkCtor) return

      const nextCodec = lastHevcSps
        ? codecFromHevcSps(lastHevcSps, codecString || 'hev1.1.6.L120.90')
        : codecString || 'hev1.1.6.L120.90'
      const dimensionChanged =
        videoWidth > 0 &&
        videoHeight > 0 &&
        (configuredWidth !== videoWidth || configuredHeight !== videoHeight)

      if (!configured || codecString !== nextCodec || dimensionChanged) {
        if (!lastHevcSps && !codecString) return
        codecString = nextCodec
        try {
          activeDecoder.configure({
            codec: nextCodec,
            codedWidth: videoWidth || undefined,
            codedHeight: videoHeight || undefined,
            optimizeForLatency: true,
            hevc: { format: 'annexb' },
          })
          configured = true
          configuredWidth = videoWidth
          configuredHeight = videoHeight
          sawKeyframe = false
          setCodec(nextCodec)
        } catch (err) {
          setError(formatDecodeError(err instanceof Error ? err.message : String(err)))
          resetDecoder()
          return
        }
      }

      if (!hasSlice || !configured) return

      const isKey = (flags & FLAG_KEYFRAME) !== 0 || hasIrap
      const queueSize = activeDecoder.decodeQueueSize ?? 0
      if (!isKey && queueSize > 3) {
        sawKeyframe = false
        return
      }
      if (isKey) sawKeyframe = true
      if (!sawKeyframe) return

      try {
        let data = payload
        // HEVC Annex-B 关键帧若缺失 VPS/SPS/PPS，自动从缓存前置补齐
        if (isKey && (!hasVpsInFrame || !hasSpsInFrame || !hasPpsInFrame)) {
          const prefix: Uint8Array[] = []
          if (!hasVpsInFrame && lastHevcVps) prefix.push(lastHevcVps)
          if (!hasSpsInFrame && lastHevcSps) prefix.push(lastHevcSps)
          if (!hasPpsInFrame && lastHevcPps) prefix.push(lastHevcPps)
          if (prefix.length > 0) {
            const prefixBytes = nalsToAnnexB(prefix)
            const merged = new Uint8Array(prefixBytes.length + payload.length)
            merged.set(prefixBytes, 0)
            merged.set(payload, prefixBytes.length)
            data = merged
          }
        }
        activeDecoder.decode(
          new activeChunkCtor({
            type: isKey ? 'key' : 'delta',
            timestamp: ptsUs,
            data,
          }),
        )
      } catch (err) {
        setError(formatDecodeError(err instanceof Error ? err.message : String(err)))
        resetDecoder()
      }
    }

    const handleJpegFrame = (payload: Uint8Array) => {
      const seq = latestJpegSeq + 1
      latestJpegSeq = seq
      const blob = new Blob([payload], { type: 'image/jpeg' })
      createImageBitmap(blob)
        .then(bitmap => {
          if (disposed || seq < latestJpegSeq) {
            bitmap.close()
            return
          }
          const canvas = canvasRef.current
          if (!canvas) {
            bitmap.close()
            return
          }
          if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
            setResolution({ width: bitmap.width, height: bitmap.height })
          }
          const renderer = ensureRenderer(canvas)
          renderer.draw(bitmap, bitmap.width, bitmap.height, sharpenRef.current)
          bitmap.close()
          frameCount += 1
          currentRenderMode = 'jpeg'
          setRenderMode('jpeg')
          setError(null)
        })
        .catch(() => {
          // 忽略单帧损坏的 JPEG
        })
    }

    const handleBinaryBuffer = (buffer: ArrayBuffer) => {
      if (disposed || unauthorized) return
      const frame = parseBinaryFrame(buffer)
      if (!frame) return
      if (frame.msgType === MSG_CONFIG) {
        handleConfigFrame(frame.payload)
      } else if (frame.msgType === MSG_H264) {
        handleH264Frame(frame.payload, frame.flags, frame.ptsUs)
      } else if (frame.msgType === MSG_HEVC) {
        handleHevcFrame(frame.payload, frame.flags, frame.ptsUs)
      } else if (frame.msgType === MSG_JPEG) {
        handleJpegFrame(frame.payload)
      }
    }

    const connectStream = () => {
      if (disposed || unauthorized) return
      if (streamAttempt > 0) setStatus('reconnecting')

      let ws: WebSocket
      try {
        ws = new WebSocket(streamUrl)
      } catch (err) {
        setStatus('error')
        setError(
          `创建副屏视频流连接失败：${err instanceof Error ? err.message : String(err)}`,
        )
        return
      }

      streamSocket = ws
      ws.binaryType = 'arraybuffer'

      ws.onopen = () => {
        if (disposed || unauthorized) return
        streamAttempt = 0
        setStatus('live')
        setError(null)
      }

      ws.onmessage = event => {
        if (disposed || unauthorized) return
        if (event.data instanceof ArrayBuffer) {
          handleBinaryBuffer(event.data)
          return
        }
        if (event.data instanceof Blob) {
          event.data.arrayBuffer().then(handleBinaryBuffer).catch(() => undefined)
          return
        }
        if (typeof event.data === 'string') {
          const message = extractAuthMessage(event.data)
          if (message) {
            authErrorMessage = message
          }
        }
      }

      ws.onclose = event => {
        if (disposed || unauthorized) return
        if (event.code === WS_CLOSE_POLICY_VIOLATION) {
          handleUnauthorized(event.reason.trim() || authErrorMessage)
          return
        }
        if (event.code === 1000 && event.reason === 'session_stopped') {
          handleUnauthorized('电脑端已停止当前副屏会话，重新启动后点击「一键在平板打开」即可恢复')
          return
        }
        setStatus('reconnecting')
        resetDecoder()
        streamAttempt += 1
        const delay = Math.min(800 * 2 ** Math.min(streamAttempt, 4), 5000)
        streamRetryTimer = window.setTimeout(connectStream, delay)
      }

      ws.onerror = () => {
        // 由 onclose 统一处理重连或鉴权拒绝
      }
    }

    const sendPing = (ws: WebSocket) => {
      if (ws.readyState !== WebSocket.OPEN) return
      const payload: DisplayInputClientMessage = { type: 'ping', ts: Date.now() }
      const telemetryReq: DisplayInputClientMessage = { type: 'get_telemetry' }
      try {
        ws.send(JSON.stringify(payload))
        ws.send(JSON.stringify(telemetryReq))
      } catch {
        // 忽略瞬时发送失败
      }
    }

    const handleInputMessage = (raw: string) => {
      let msg: DisplayInputServerMessage
      try {
        msg = JSON.parse(raw) as DisplayInputServerMessage
      } catch {
        return
      }

      if (msg.type === 'pong' && typeof msg.ts === 'number') {
        const latency = Math.max(0, Math.round(Date.now() - msg.ts))
        setRttMs(latency)
        return
      }

      if (msg.type === 'telemetry') {
        setHostTelemetry({
          cpuPercent: typeof msg.cpuPercent === 'number' ? msg.cpuPercent : null,
          memPercent: typeof msg.memPercent === 'number' ? msg.memPercent : null,
          memUsedGb: typeof msg.memUsedGb === 'number' ? msg.memUsedGb : null,
          memTotalGb: typeof msg.memTotalGb === 'number' ? msg.memTotalGb : null,
          fps: typeof msg.fps === 'number' ? msg.fps : 0,
          bitrateMbps: typeof msg.bitrateMbps === 'number' ? msg.bitrateMbps : 0,
          encoder: typeof msg.encoder === 'string' ? msg.encoder : undefined,
          videoCodec: typeof msg.videoCodec === 'string' ? msg.videoCodec : undefined,
          chroma: typeof msg.chroma === 'string' ? msg.chroma : undefined,
        })
        return
      }

      if (msg.type === 'status') {
        if (typeof msg.touchEnabled === 'boolean') {
          setTouchEnabled(msg.touchEnabled)
        }
        if (msg.sharpen === 'off' || msg.sharpen === 'mild' || msg.sharpen === 'strong') {
          sharpenRef.current = msg.sharpen
          setSharpen(msg.sharpen)
        }
        if (typeof msg.monitorId === 'string' && msg.monitorId) {
          setMonitorId(msg.monitorId)
        }
        return
      }

      if (msg.type === 'error' && typeof msg.message === 'string' && msg.message.trim()) {
        if (msg.code === 1400) {
          authErrorMessage = msg.message.trim()
        }
      }
    }

    const connectInput = () => {
      if (disposed || unauthorized) return

      let ws: WebSocket
      try {
        ws = new WebSocket(inputUrl)
      } catch {
        return
      }

      inputSocket = ws
      inputSocketRef.current = ws

      ws.onopen = () => {
        if (disposed || unauthorized) return
        inputAttempt = 0
        setInputConnected(true)
        sendPing(ws)
        if (pingTimer !== undefined) window.clearInterval(pingTimer)
        pingTimer = window.setInterval(() => sendPing(ws), PING_INTERVAL_MS)
      }

      ws.onmessage = event => {
        if (disposed || unauthorized) return
        if (typeof event.data === 'string') {
          handleInputMessage(event.data)
        }
      }

      ws.onclose = event => {
        if (pingTimer !== undefined) {
          window.clearInterval(pingTimer)
          pingTimer = undefined
        }
        clearPendingInput()
        if (inputSocketRef.current === ws) {
          inputSocketRef.current = null
        }
        if (disposed || unauthorized) return
        setInputConnected(false)
        setRttMs(null)
        setHostTelemetry(null)

        if (event.code === WS_CLOSE_POLICY_VIOLATION) {
          handleUnauthorized(event.reason.trim() || authErrorMessage)
          return
        }
        if (event.code === 1000 && event.reason === 'session_stopped') {
          handleUnauthorized('电脑端已停止当前副屏会话，重新启动后点击「一键在平板打开」即可恢复')
          return
        }

        inputAttempt += 1
        const delay = Math.min(1000 * 2 ** Math.min(inputAttempt, 4), 5000)
        inputRetryTimer = window.setTimeout(connectInput, delay)
      }

      ws.onerror = () => {
        // 由 onclose 统一处理
      }
    }

    setStatus('connecting')
    setInputConnected(false)
    setError(null)
    setFps(0)
    setRttMs(null)
    setHostTelemetry(null)
    setRenderMode('none')

    connectStream()
    connectInput()

    fpsTimer = window.setInterval(() => {
      const now = performance.now()
      const elapsed = Math.max(now - fpsWindowStart, 1)
      setFps(Math.round((frameCount * 1000) / elapsed))
      frameCount = 0
      fpsWindowStart = now
    }, 1000)

    return () => {
      disposed = true
      if (streamRetryTimer !== undefined) window.clearTimeout(streamRetryTimer)
      if (inputRetryTimer !== undefined) window.clearTimeout(inputRetryTimer)
      if (pingTimer !== undefined) window.clearInterval(pingTimer)
      if (fpsTimer !== undefined) window.clearInterval(fpsTimer)
      clearPendingInput()
      closeSocketQuietly(streamSocket)
      closeSocketQuietly(inputSocket)
      streamSocket = null
      inputSocket = null
      inputSocketRef.current = null
      resetDecoder()
    }
  }, [normalizedToken, reconnectToken, clearPendingInput])

  return {
    canvasRef,
    status,
    inputConnected,
    fps,
    targetFps,
    resolution,
    codec,
    videoCodec,
    chroma,
    sharpen,
    gpuSharpenReady,
    monitorId,
    renderMode,
    rttMs,
    hostTelemetry,
    touchEnabled,
    error,
    reconnect,
    setSharpenMode,
    sendPointer,
    sendWheel,
    sendShortcut,
    sendText,
    setRemoteTouchEnabled,
    disconnectSession,
  }
}
