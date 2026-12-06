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
export type DisplayRenderMode = 'h264' | 'jpeg' | 'none'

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

/** 客户端发送给 /ws/display/input 的消息联合类型 */
export type DisplayInputClientMessage =
  | DisplayPointerMessage
  | DisplayWheelMessage
  | DisplayPingMessage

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
  monitorId?: string
}

/** 服务端 -> 客户端：错误提示 */
export interface DisplayErrorMessage {
  type: 'error'
  code: number
  message: string
}

/** 服务端从 /ws/display/input 推送的消息联合类型 */
export type DisplayInputServerMessage =
  | DisplayPongMessage
  | DisplayAckMessage
  | DisplayStatusMessage
  | DisplayErrorMessage

/** useDisplayStream Hook 返回值契约 */
export interface DisplayStreamApi {
  canvasRef: RefObject<HTMLCanvasElement>
  status: DisplayStreamStatus
  inputConnected: boolean
  fps: number
  targetFps: number | null
  resolution: DisplayResolution | null
  codec: string | null
  monitorId: string | null
  renderMode: DisplayRenderMode
  rttMs: number | null
  touchEnabled: boolean
  error: string | null
  reconnect: () => void
  sendPointer: (
    action: PointerAction,
    x: number,
    y: number,
    button?: PointerButton,
  ) => void
  sendWheel: (x: number, y: number, deltaX: number, deltaY: number) => void
}
