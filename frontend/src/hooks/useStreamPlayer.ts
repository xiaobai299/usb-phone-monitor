import { useCallback, useEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import {
  annexbToAvcc,
  buildAvcC,
  bytesEqual,
  codecFromSps,
  FLAG_KEYFRAME,
  MSG_CONFIG,
  MSG_H264,
  MSG_JPEG,
  NAL_IDR,
  NAL_PPS,
  NAL_SPS,
  nalsToAvcc,
  nalUnitType,
  parseBinaryFrame,
  splitAnnexB,
} from '../lib/frames'
import { getEncodedVideoChunkCtor, getVideoDecoderCtor } from '../types/webcodecs'
import type { WcVideoDecoder, WcVideoFrame } from '../types/webcodecs'
import { WS_BASE, wsAuthProtocols } from '../lib/api'

const MAX_RECONNECT_ATTEMPTS = 25

export type StreamStatus = 'idle' | 'connecting' | 'live' | 'reconnecting'

export type RenderMode = 'h264' | 'jpeg' | 'none'

export interface StreamOptions {
  enabled: boolean
  maxFps: number
  maxSize: number
  bitRate: number
}

export interface StreamApi {
  canvasRef: RefObject<HTMLCanvasElement>
  status: StreamStatus
  fps: number
  resolution: { width: number; height: number } | null
  codec: string | null
  renderMode: RenderMode
  error: string | null
  reconnect: () => void
}

/** /ws/stream/{serial}：解析 10 字节大端头帧，WebCodecs 解码到 Canvas，支持 JPEG 降级与断流重连 */
export function useStreamPlayer(serial: string | null, options: StreamOptions): StreamApi {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [status, setStatus] = useState<StreamStatus>('idle')
  const [fps, setFps] = useState(0)
  const [resolution, setResolution] = useState<{ width: number; height: number } | null>(null)
  const [codec, setCodec] = useState<string | null>(null)
  const [renderMode, setRenderMode] = useState<RenderMode>('none')
  const [error, setError] = useState<string | null>(null)
  const [reconnectToken, setReconnectToken] = useState(0)

  const reconnect = useCallback(() => setReconnectToken(token => token + 1), [])

  const { enabled, maxFps, maxSize, bitRate } = options

  useEffect(() => {
    if (!serial || !enabled) {
      setStatus('idle')
      setRenderMode('none')
      return
    }

    let disposed = false
    let socket: WebSocket | null = null
    let retryTimer: number | undefined
    let fpsTimer: number | undefined
    let attempt = 0
    let frameCount = 0
    let fpsWindowStart = performance.now()

    let decoderCtor = getVideoDecoderCtor()
    let chunkCtor = getEncodedVideoChunkCtor()
    let decoder: WcVideoDecoder | null = null
    let configured = false
    let description: Uint8Array | null = null
    let lastSps: Uint8Array | null = null
    let lastPps: Uint8Array | null = null
    let codecString: string | null = null
    let videoWidth = 0
    let videoHeight = 0
    let sawKeyframe = false

    const markUnsupported = () => {
      decoderCtor = null
      chunkCtor = null
      setRenderMode('jpeg')
      setError('当前浏览器不支持 WebCodecs，已降级为 JPEG 帧（帧率较低）')
    }

    const resetDecoder = () => {
      configured = false
      description = null
      lastSps = null
      lastPps = null
      sawKeyframe = false
      if (decoder) {
        try {
          decoder.close()
        } catch {
          // 已关闭
        }
        decoder = null
      }
    }

    const drawFrame = (frame: WcVideoFrame) => {
      const canvas = canvasRef.current
      if (!canvas) {
        frame.close()
        return
      }
      if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
        canvas.width = frame.displayWidth
        canvas.height = frame.displayHeight
        setResolution({ width: frame.displayWidth, height: frame.displayHeight })
      }
      const context = canvas.getContext('2d')
      context?.drawImage(frame as unknown as CanvasImageSource, 0, 0)
      frame.close()
      frameCount += 1
      setRenderMode('h264')
    }

    const ensureDecoder = (): WcVideoDecoder | null => {
      if (!decoderCtor || !chunkCtor) return null
      if (decoder) return decoder
      try {
        decoder = new decoderCtor({
          output: frame => drawFrame(frame),
          error: err => {
            setError(`解码器错误：${err.message}`)
            resetDecoder()
          },
        })
        return decoder
      } catch (err) {
        setError(`无法创建视频解码器：${err instanceof Error ? err.message : String(err)}`)
        markUnsupported()
        return null
      }
    }

    const handleConfig = (payload: Uint8Array) => {
      try {
        const text = new TextDecoder().decode(payload)
        const config = JSON.parse(text) as Record<string, unknown>
        const width = typeof config.width === 'number' ? config.width : 0
        const height = typeof config.height === 'number' ? config.height : 0
        const configCodec = typeof config.codec === 'string' ? config.codec : ''

        if (width > 0 && height > 0) {
          videoWidth = width
          videoHeight = height
          setResolution({ width, height })
          const canvas = canvasRef.current
          if (canvas && (canvas.width === 0 || canvas.height === 0)) {
            canvas.width = width
            canvas.height = height
          }
        }
        if (configCodec) {
          codecString = codecString ?? configCodec
          setCodec(configCodec)
        }
      } catch {
        // 忽略非法配置帧
      }
    }

    const handleH264 = (payload: Uint8Array, flags: number, ptsUs: number) => {
      if (!chunkCtor) return

      const nals = splitAnnexB(payload)
      const sliceNals: Uint8Array[] = []
      let hasIdr = false
      let hasSlice = false
      for (const nal of nals) {
        const type = nalUnitType(nal)
        if (type === NAL_SPS) {
          lastSps = nal
        } else if (type === NAL_PPS) {
          lastPps = nal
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
      const activeDecoder = ensureDecoder()
      if (!activeDecoder || !activeChunkCtor) return

      if (lastSps && lastPps) {
        const nextDescription = buildAvcC(lastSps, lastPps)
        const nextCodec = codecFromSps(lastSps)
        const changed = !bytesEqual(description, nextDescription) || codecString !== nextCodec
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
            setCodec(nextCodec)
          } catch (err) {
            setError(`配置解码器失败：${err instanceof Error ? err.message : String(err)}`)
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
        } catch (err) {
          setError(`配置解码器失败：${err instanceof Error ? err.message : String(err)}`)
          resetDecoder()
          return
        }
      }

      // 纯 SPS/PPS 配置包不包含视频切片 NAL，不能送入 VideoDecoder.decode()
      if (!hasSlice || !configured) return

      const isKey = (flags & FLAG_KEYFRAME) !== 0 || hasIdr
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
        setError(`视频帧送入解码器失败：${err instanceof Error ? err.message : String(err)}`)
        resetDecoder()
      }
    }

    const handleJpeg = (payload: Uint8Array) => {
      const blob = new Blob([payload], { type: 'image/jpeg' })
      createImageBitmap(blob)
        .then(bitmap => {
          if (disposed) {
            bitmap.close()
            return
          }
          const canvas = canvasRef.current
          if (!canvas) {
            bitmap.close()
            return
          }
          if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
            canvas.width = bitmap.width
            canvas.height = bitmap.height
            setResolution({ width: bitmap.width, height: bitmap.height })
          }
          canvas.getContext('2d')?.drawImage(bitmap, 0, 0)
          bitmap.close()
          frameCount += 1
          setRenderMode('jpeg')
        })
        .catch(() => {
          // 单帧损坏可忽略
        })
    }

    const handleBuffer = (buffer: ArrayBuffer) => {
      const frame = parseBinaryFrame(buffer)
      if (!frame) return
      if (frame.msgType === MSG_CONFIG) handleConfig(frame.payload)
      else if (frame.msgType === MSG_H264) handleH264(frame.payload, frame.flags, frame.ptsUs)
      else if (frame.msgType === MSG_JPEG) handleJpeg(frame.payload)
    }

    const handleMessage = (event: MessageEvent) => {
      if (event.data instanceof ArrayBuffer) {
        handleBuffer(event.data)
        return
      }
      if (event.data instanceof Blob) {
        event.data.arrayBuffer().then(handleBuffer).catch(() => undefined)
      }
    }

    const url = `${WS_BASE}/ws/stream/${encodeURIComponent(serial)}?maxFps=${maxFps}&maxSize=${maxSize}&bitRate=${bitRate}`

    const connect = () => {
      if (disposed) return
      if (attempt > 0) setStatus('reconnecting')
      socket = new WebSocket(url, wsAuthProtocols())
      socket.binaryType = 'arraybuffer'
      socket.onopen = () => {
        if (disposed) return
        attempt = 0
        setStatus('live')
      }
      socket.onmessage = handleMessage
      socket.onclose = () => {
        if (disposed) return
        resetDecoder()
        attempt += 1
        if (attempt > MAX_RECONNECT_ATTEMPTS) {
          setStatus('idle')
          setError('视频流多次重连失败，请点击右上角「重连」手动重试')
          return
        }
        setStatus('reconnecting')
        const delay = Math.min(800 * 2 ** Math.min(attempt, 4), 6000)
        retryTimer = window.setTimeout(connect, delay)
      }
      socket.onerror = () => {
        // onclose 统一处理
      }
    }

    setStatus('connecting')
    setError(null)
    setFps(0)
    setRenderMode('none')
    connect()

    fpsTimer = window.setInterval(() => {
      const now = performance.now()
      const elapsed = Math.max(now - fpsWindowStart, 1)
      setFps(Math.round((frameCount * 1000) / elapsed))
      frameCount = 0
      fpsWindowStart = now
    }, 1000)

    return () => {
      disposed = true
      if (retryTimer !== undefined) window.clearTimeout(retryTimer)
      if (fpsTimer !== undefined) window.clearInterval(fpsTimer)
      socket?.close()
      socket = null
      resetDecoder()
      setFps(0)
      setResolution(null)
      setCodec(null)
      setRenderMode('none')
      setError(null)
      setStatus('idle')
    }
  }, [serial, enabled, maxFps, maxSize, bitRate, reconnectToken, canvasRef])

  return { canvasRef, status, fps, resolution, codec, renderMode, error, reconnect }
}
