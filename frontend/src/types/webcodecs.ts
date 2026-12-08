/**
 * WebCodecs 最小类型声明。
 * 避免直接依赖 lib.dom 版本差异（部分 TypeScript 版本尚未内置 WebCodecs 类型）。
 * 运行时通过 globalThis 检测，不支持时自动降级。
 */

export interface WcVideoFrame {
  displayWidth: number
  displayHeight: number
  close(): void
}

export interface WcDecoderConfig {
  codec: string
  codedWidth?: number
  codedHeight?: number
  description?: Uint8Array
  optimizeForLatency?: boolean
  hardwareAcceleration?: 'no-preference' | 'prefer-hardware' | 'prefer-software'
  avc?: { format: 'annexb' | 'avc' }
  hevc?: { format: 'annexb' | 'hevc' }
}

export interface WcChunkInit {
  type: 'key' | 'delta'
  timestamp: number
  data: Uint8Array
}

export interface WcVideoDecoder {
  readonly state: 'unconfigured' | 'configured' | 'closed'
  readonly decodeQueueSize?: number
  configure(config: WcDecoderConfig): void
  decode(chunk: unknown): void
  close(): void
  reset(): void
}

export interface WcVideoDecoderCtor {
  new (init: {
    output: (frame: WcVideoFrame) => void
    error: (error: Error) => void
  }): WcVideoDecoder
  isConfigSupported?: (
    config: WcDecoderConfig,
  ) => Promise<{ supported?: boolean; config?: WcDecoderConfig }>
}

export type WcChunkCtor = new (init: WcChunkInit) => unknown

export function getVideoDecoderCtor(): WcVideoDecoderCtor | null {
  const ctor = (globalThis as unknown as { VideoDecoder?: WcVideoDecoderCtor }).VideoDecoder
  return typeof ctor === 'function' ? ctor : null
}

export function getEncodedVideoChunkCtor(): WcChunkCtor | null {
  const ctor = (globalThis as unknown as { EncodedVideoChunk?: WcChunkCtor }).EncodedVideoChunk
  return typeof ctor === 'function' ? ctor : null
}
