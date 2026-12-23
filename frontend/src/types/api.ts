/** 后端统一响应与领域模型类型（遵循 docs/PROTOCOL.md） */

export interface ApiEnvelope<T> {
  code: number
  data: T
  message: string
}

export type UsbState = 'device' | 'unauthorized' | 'offline' | 'disconnected'

export interface Resolution {
  width: number
  height: number
}

export interface ScreenState {
  isAwake: boolean
  isLocked: boolean
  hasSecureFlag: boolean
  currentActivity: string
}

export interface BatteryState {
  level: number
  charging: boolean
  tempC: number
}

export interface StreamInfo {
  active: boolean
  fps: number
  codec: string
}

export interface DeviceCapabilities {
  touchInject: boolean
  uhidKeyboard: boolean
}

export interface DeviceInfo {
  serial: string
  usbState: UsbState
  model: string
  brand: string
  androidVersion: string
  sdk: number
  resolution: Resolution
  screen: ScreenState
  battery: BatteryState
  stream: StreamInfo
  capabilities: DeviceCapabilities
}

export interface HealthInfo {
  version?: string
  adbAvailable: boolean
  adbVersion: string
  scrcpyServerReady: boolean
  scrcpyVersion: string
  deviceCount: number
}

export interface UpdateCheckResult {
  currentVersion: string
  latestVersion: string
  tagName: string
  hasUpdate: boolean
  releaseUrl: string
  releaseName: string
  publishedAt: string
  checkedAt: number
  error: string
}

export type PowerAction = 'wake' | 'sleep' | 'toggle'

export type UnlockMode = 'pin_or_password' | 'pattern'

export type UnlockMethod = 'auto' | 'uhid' | 'scrcpy_text' | 'adb_input'

export interface UnlockRequest {
  mode: UnlockMode
  credential?: string
  patternNodes?: number[]
  method?: UnlockMethod
  swipeBeforeInput?: boolean
  pressEnter?: boolean
}

export interface UnlockResult {
  unlocked: boolean
  isLocked: boolean
  methodUsed: string
}

export interface DiagnoseFinding {
  level?: string
  title?: string
  message?: string
  detail?: string
  suggestion?: string
}

export interface DiagnoseCheck {
  id?: string
  name?: string
  label?: string
  status?: 'ok' | 'warn' | 'error'
  detail?: string
  recommendation?: string
  ok?: boolean
  passed?: boolean
  message?: string
}

export interface DiagnoseSummary {
  ok: number
  warn: number
  error: number
}

export interface DiagnoseResult {
  serial?: string
  generatedAt?: number
  summary?: DiagnoseSummary
  adbAuthorized?: boolean
  touchInject?: boolean
  uhidKeyboard?: boolean
  hasSecureFlag?: boolean
  secureKeyboardDetected?: boolean
  currentActivity?: string
  findings?: DiagnoseFinding[]
  suggestions?: string[]
  recommendations?: string[]
  checks?: DiagnoseCheck[]
  [key: string]: unknown
}

export interface AlertItem {
  id: string
  level: 'info' | 'warning' | 'error'
  code: string
  message: string
  serial?: string
  at: number
}

export type MonitorStatus = 'connecting' | 'open' | 'closed'

export interface DisplayMonitorBounds {
  x: number
  y: number
  width: number
  height: number
}

export interface DisplayMonitorInfo {
  id: string
  index: number
  deviceName: string
  friendlyName: string
  adapterName: string
  primary: boolean
  isVirtual: boolean
  bounds: DisplayMonitorBounds
  refreshHz: number
  scalePercent: number
}

export interface VirtualDisplayAdapter {
  name: string
  status: string
  instanceId?: string
  provider: string
}

export interface VirtualDisplayStatus {
  adapters: Array<string | VirtualDisplayAdapter>
  hasVirtualAdapter: boolean
  hasActiveVirtualMonitor: boolean
  activeMonitorCount: number
  openSourceVddInstalled: boolean
  recommendedAction: string
}

export interface DisplaySessionStatus {
  active: boolean
  sessionId: string
  token?: string
  tabletUrl?: string
  monitor: DisplayMonitorInfo | null
  serial: string | null
  reverseActive: boolean
  fps: number
  targetFps: number
  outputResolution: Resolution
  bitRate: number
  encoder: string
  encoderUsed: string
  captureMode: string
  captureUsed: string
  videoCodec?: 'h264' | 'hevc'
  videoCodecUsed?: 'h264' | 'hevc'
  chroma?: '420' | '444'
  chromaUsed?: '420' | '444'
  sharpen?: 'off' | 'mild' | 'strong'
  touchEnabled: boolean
  clients: number
  lastError: string
}

export interface DisplayAutoStartConfig {
  enabled: boolean
  serial: string
  openTablet: boolean
  fps: number
  maxWidth: number
  bitRate: number
  encoder: string
  captureMode: string
  videoCodec?: 'h264' | 'hevc'
  chroma?: '420' | '444'
  sharpen?: 'off' | 'mild' | 'strong'
  touchEnabled: boolean
}

export interface DisplayOverview {
  monitors: DisplayMonitorInfo[]
  virtualDisplay: VirtualDisplayStatus
  encoders: string[]
  ffmpegAvailable: boolean
  autoManageVirtualDisplay?: boolean
  autoStart?: DisplayAutoStartConfig
  session: DisplaySessionStatus
}

export interface VirtualDisplayToggleResult {
  result: {
    active: boolean
    changed: boolean
    activeMonitorCount: number
    virtualMonitor: DisplayMonitorInfo | null
    method: string
    message: string
  }
  overview: DisplayOverview
}

export interface StartDisplayPayload {
  monitorId: string
  serial?: string | null
  fps?: number
  maxWidth?: number
  bitRate?: number
  encoder?: string
  captureMode?: string
  videoCodec?: 'h264' | 'hevc'
  chroma?: '420' | '444'
  sharpen?: 'off' | 'mild' | 'strong'
  touchEnabled?: boolean
  autoManageVirtual?: boolean
}

export interface OpenTabletResult {
  serial: string
  url: string
  launched: boolean
  mode?: 'native_app' | 'browser' | 'mock'
}

export interface VddConfigResult {
  width: number
  height: number
  refreshHz: number
  xmlSnippet: string
  guideSteps: string[]
}
