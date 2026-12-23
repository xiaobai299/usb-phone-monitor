import type { RefObject } from 'react'

/** 副屏视频流连接状态 */
export type DisplayStreamStatus =
  | 'idle'
  | 'connecting'
  | 'live'
  | 'reconnecting'
  | 'unauthorized'
  | 'error'

/** 当前实际渲染管线类型 */
export type DisplayRenderMode = 'h264' | 'hevc' | 'jpeg' | 'none'

/** 视频编码格式 */
export type VideoCodecMode = 'h264' | 'hevc'

/** 色彩采样模式 */
export type ChromaMode = '420' | '444'

/** 平板端 GPU 文字锐化档位 */
export type SharpenMode = 'off' | 'mild' | 'strong'

/** 画面拟合模式：contain（等比完整）或 cover（铺满裁切） */
export type FitMode = 'contain' | 'cover'

/** 平板本地触控模式：control（触控操控）或 view（仅观看防误触） */
export type TouchMode = 'control' | 'view'

/** 视频分辨率 */
export interface DisplayResolution {
  width: number
  height: number
}

/** MSG_CONFIG (0x01) 二进制帧 UTF-8 JSON 载荷 */
export interface DisplayConfigFrame {
  width: number
  height: number
  codec: string
  videoCodec?: VideoCodecMode
  chroma?: ChromaMode
  sharpen?: SharpenMode
  monitorId: string
  fps: number
  touchEnabled: boolean
}

/** 指针动作枚举（与 DISPLAY_PROTOCOL.md 5.2 节对齐） */
export type PointerAction =
  | 'move'
  | 'down'
  | 'up'
  | 'click'
  | 'dblclick'
  | 'rightclick'

/** 鼠标按键类型 */
export type PointerButton = 'left' | 'right' | 'middle'

/** 客户端 -> 服务端：指针事件 */
export interface DisplayPointerMessage {
  type: 'pointer'
  action: PointerAction
  x: number
  y: number
  button?: PointerButton
}

/** 客户端 -> 服务端：滚轮事件 */
export interface DisplayWheelMessage {
  type: 'wheel'
  x: number
  y: number
  deltaX: number
  deltaY: number
}

/** 客户端 -> 服务端：心跳测延迟 */
export interface DisplayPingMessage {
  type: 'ping'
  ts: number
}

/** 电脑快捷组合键白名单 */
export type DesktopShortcutName =
  | 'desktop'
  | 'task_view'
  | 'screenshot'
  | 'copy'
  | 'paste'
  | 'undo'
  | 'redo'
  | 'select_all'
  | 'save'
  | 'find'
  | 'alt_tab'
  | 'close_tab'
  | 'reopen_tab'
  | 'refresh'
  | 'fullscreen'
  | 'media_play'
  | 'vol_mute'
  | 'vol_up'
  | 'vol_down'
  | 'lock_pc'
  | 'esc'
  | 'enter'
  | 'backspace'

/** 客户端 -> 服务端：触发电脑快捷按键 */
export interface DisplayShortcutMessage {
  type: 'shortcut'
  name: DesktopShortcutName
}

/** 客户端 -> 服务端：向电脑光标处输入中英文文本 */
export interface DisplayTextMessage {
  type: 'text'
  value: string
}

/** 客户端 -> 服务端：双向同步触控反控开关 */
export interface DisplaySetTouchMessage {
  type: 'set_touch'
  enabled: boolean
}

/** 客户端 -> 服务端：双向同步文字锐化档位 */
export interface DisplaySetSharpenMessage {
  type: 'set_sharpen'
  sharpen: SharpenMode
}

/** 客户端 -> 服务端：请求宿主机轻量遥测（CPU/内存/实时码率） */
export interface DisplayGetTelemetryMessage {
  type: 'get_telemetry'
}

/** 客户端 -> 服务端：从平板一键停止副屏会话并收起电脑虚拟副屏 */
export interface DisplayDisconnectSessionMessage {
  type: 'disconnect_session'
}

/** 客户端发送给 /ws/display/input 的消息联合类型 */
export type DisplayInputClientMessage =
  | DisplayPointerMessage
  | DisplayWheelMessage
  | DisplayPingMessage
  | DisplayGetTelemetryMessage
  | DisplayShortcutMessage
  | DisplayTextMessage
  | DisplaySetTouchMessage
  | DisplaySetSharpenMessage
  | DisplayDisconnectSessionMessage

/** 宿主机实时状态遥测 */
export interface HostTelemetry {
  cpuPercent: number | null
  memPercent: number | null
  memUsedGb: number | null
  memTotalGb: number | null
  fps: number
  bitrateMbps: number
  encoder?: string
  videoCodec?: string
  chroma?: string
}

/** 服务端 -> 客户端：宿主机实时遥测快照 */
export interface DisplayTelemetryMessage extends HostTelemetry {
  type: 'telemetry'
}

/** 服务端 -> 客户端：心跳回执 */
export interface DisplayPongMessage {
  type: 'pong'
  ts: number
}

/** 服务端 -> 客户端：输入确认 */
export interface DisplayAckMessage {
  type: 'ack'
  ok: boolean
}

/** 服务端 -> 客户端：副屏触控开关与显示器状态同步 */
export interface DisplayStatusMessage {
  type: 'status'
  touchEnabled: boolean
  sharpen?: SharpenMode
  monitorId?: string
}

/** 服务端 -> 客户端：错误提示 */
export interface DisplayErrorMessage {
  type: 'error'
  code: number
  message: string
}

export interface DisplaySessionStoppingMessage {
  type: 'session_stopping'
  ok?: boolean
}

/** 服务端从 /ws/display/input 推送的消息联合类型 */
export type DisplayInputServerMessage =
  | DisplayPongMessage
  | DisplayAckMessage
  | DisplayStatusMessage
  | DisplayTelemetryMessage
  | DisplayErrorMessage
  | DisplaySessionStoppingMessage

/** useDisplayStream Hook 返回值契约 */
export interface DisplayStreamApi {
  canvasRef: RefObject<HTMLCanvasElement>
  status: DisplayStreamStatus
  inputConnected: boolean
  fps: number
  targetFps: number | null
  resolution: DisplayResolution | null
  codec: string | null
  videoCodec: VideoCodecMode
  chroma: ChromaMode
  sharpen: SharpenMode
  gpuSharpenReady: boolean
  monitorId: string | null
  renderMode: DisplayRenderMode
  rttMs: number | null
  hostTelemetry: HostTelemetry | null
  touchEnabled: boolean
  error: string | null
  reconnect: () => void
  setSharpenMode: (mode: SharpenMode) => void
  sendPointer: (
    action: PointerAction,
    x: number,
    y: number,
    button?: PointerButton,
  ) => void
  sendWheel: (x: number, y: number, deltaX: number, deltaY: number) => void
  sendShortcut: (name: DesktopShortcutName) => boolean
  sendText: (value: string) => boolean
  setRemoteTouchEnabled: (enabled: boolean) => boolean
  disconnectSession: () => boolean
}
