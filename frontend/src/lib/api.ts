import type {
  ApiEnvelope,
  DiagnoseResult,
  DeviceInfo,
  DisplayAutoStartConfig,
  DisplayOverview,
  DisplaySessionStatus,
  HealthInfo,
  OpenTabletResult,
  PowerAction,
  StartDisplayPayload,
  UnlockRequest,
  UnlockResult,
  UpdateCheckResult,
  VddConfigResult,
  VirtualDisplayToggleResult,
} from '../types/api'

const isVitePort = typeof window !== 'undefined' && window.location.port === '5173'

export const API_BASE =
  import.meta.env.VITE_API_BASE ||
  (isVitePort
    ? 'http://127.0.0.1:8765'
    : typeof window !== 'undefined' && window.location.origin.startsWith('http')
      ? window.location.origin
      : 'http://127.0.0.1:8765')

export const WS_BASE =
  import.meta.env.VITE_WS_BASE ||
  API_BASE.replace(/^http:/i, 'ws:').replace(/^https:/i, 'wss:')

export const API_ENDPOINT_LABEL = API_BASE.replace(/^https?:\/\//, '')

export function isDesktopEnvironment(): boolean {
  return typeof window !== 'undefined' && Boolean(window.desktopApp?.isDesktop)
}

let cachedDesktopToken: string | null = null

export function getDesktopApiToken(): string {
  if (typeof window === 'undefined') return ''
  if (cachedDesktopToken !== null) return cachedDesktopToken
  try {
    const raw = window.desktopApp?.getApiToken?.() ?? ''
    cachedDesktopToken = typeof raw === 'string' ? raw.trim() : ''
  } catch {
    cachedDesktopToken = ''
  }
  return cachedDesktopToken
}

export function wsAuthProtocols(): string[] | undefined {
  const token = getDesktopApiToken()
  return token ? [`uphone-auth.${token}`] : undefined
}

export class ApiError extends Error {
  readonly code: number

  constructor(code: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.code = code
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  const apiToken = getDesktopApiToken()
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: {
        'Content-Type': 'application/json',
        ...(apiToken ? { 'X-Uphone-Token': apiToken } : {}),
        ...(init?.headers ?? {}),
      },
    })
  } catch {
    throw new ApiError(
      -1,
      isDesktopEnvironment()
        ? `无法连接本地设备引擎（${API_ENDPOINT_LABEL}），请等待重连或在菜单重启设备引擎`
        : `无法连接后端服务（${API_ENDPOINT_LABEL}），请确认后端服务已启动`,
    )
  }

  let envelope: ApiEnvelope<T> | null = null
  try {
    envelope = (await response.json()) as ApiEnvelope<T>
  } catch {
    envelope = null
  }

  if (!envelope) {
    throw new ApiError(response.status, `后端返回了无法解析的响应（HTTP ${response.status}）`)
  }
  if (envelope.code !== 0) {
    throw new ApiError(envelope.code, envelope.message || `接口错误（code=${envelope.code}）`)
  }
  return envelope.data
}

function devicePath(serial: string, suffix: string): string {
  return `/api/devices/${encodeURIComponent(serial)}${suffix}`
}

export const api = {
  health: () => request<HealthInfo>('/api/system/health'),

  checkUpdate: (force = false) =>
    request<UpdateCheckResult>(force ? '/api/system/check-update?force=1' : '/api/system/check-update'),

  devices: async (scan = false): Promise<DeviceInfo[]> => {
    const path = scan ? '/api/devices?scan=1' : '/api/devices'
    const data = await request<{ devices: DeviceInfo[] }>(path)
    return Array.isArray(data.devices) ? data.devices : []
  },

  diagnose: (serial: string) => request<DiagnoseResult>(devicePath(serial, '/diagnose')),

  power: (serial: string, action: PowerAction) =>
    request<unknown>(devicePath(serial, '/power'), {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),

  swipeUp: (serial: string) =>
    request<unknown>(devicePath(serial, '/lockscreen/swipe-up'), { method: 'POST' }),

  unlock: (serial: string, payload: UnlockRequest) =>
    request<UnlockResult>(devicePath(serial, '/unlock'), {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  keyevent: (serial: string, keycode: number) =>
    request<unknown>(devicePath(serial, '/keyevent'), {
      method: 'POST',
      body: JSON.stringify({ keycode }),
    }),

  clipboard: (serial: string, text: string, paste: boolean) =>
    request<unknown>(devicePath(serial, '/clipboard'), {
      method: 'POST',
      body: JSON.stringify({ text, paste }),
    }),

  screenshotUrl: (serial: string) => {
    const token = getDesktopApiToken()
    const base = `${API_BASE}${devicePath(serial, '/screenshot')}`
    return token ? `${base}?apiToken=${encodeURIComponent(token)}` : base
  },

  pauseStreams: (force = false, serial?: string | null) =>
    request<{ paused: string[]; count: number }>('/api/streams/pause', {
      method: 'POST',
      body: JSON.stringify(serial ? { force, serial } : { force }),
    }),

  displayTabletToken: () =>
    request<{ token: string; tabletUrl: string }>('/api/display/tablet-token', {
      method: 'POST',
    }),

  displayMonitors: () => request<DisplayOverview>('/api/display/monitors'),

  displayStart: (payload: StartDisplayPayload) =>
    request<DisplaySessionStatus>('/api/display/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  displayStop: () =>
    request<DisplaySessionStatus>('/api/display/stop', {
      method: 'POST',
    }),

  displayOpenTablet: (serial?: string | null) =>
    request<OpenTabletResult>('/api/display/open-tablet', {
      method: 'POST',
      body: JSON.stringify(serial ? { serial } : {}),
    }),

  displayTouch: (enabled: boolean) =>
    request<DisplaySessionStatus>('/api/display/touch', {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),

  displaySharpen: (sharpen: 'off' | 'mild' | 'strong') =>
    request<DisplaySessionStatus>('/api/display/sharpen', {
      method: 'POST',
      body: JSON.stringify({ sharpen }),
    }),

  displayVirtualToggle: (active: boolean) =>
    request<VirtualDisplayToggleResult>('/api/display/virtual-display', {
      method: 'POST',
      body: JSON.stringify({ active }),
    }),

  displayAutoManage: (enabled: boolean) =>
    request<{ autoManageVirtualDisplay: boolean }>('/api/display/auto-manage', {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),

  displayAutoStart: (payload: Partial<DisplayAutoStartConfig>) =>
    request<DisplayAutoStartConfig>('/api/display/auto-start', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  displayVddConfig: (width: number, height: number, refreshHz: number) =>
    request<VddConfigResult>(
      `/api/display/vdd-config?width=${encodeURIComponent(width)}&height=${encodeURIComponent(height)}&refreshHz=${encodeURIComponent(refreshHz)}`,
    ),
}
