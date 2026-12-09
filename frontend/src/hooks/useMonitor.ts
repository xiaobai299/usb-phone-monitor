import { useCallback, useEffect, useRef, useState } from 'react'
import { api, WS_BASE, wsAuthProtocols } from '../lib/api'
import type { AlertItem, DeviceInfo, HealthInfo, MonitorStatus, UsbState } from '../types/api'

const USB_STATES: UsbState[] = ['device', 'unauthorized', 'offline', 'disconnected']

const ALERT_MESSAGES: Record<string, string> = {
  unauthorized: '设备未授权 USB 调试，请在手机弹窗中点击「允许」',
  secure_flag_detected: '检测到 FLAG_SECURE 安全窗口（安全键盘），投屏画面可能黑屏',
  inject_denied: '模拟点击/输入被系统拒绝，请检查「USB 调试（安全设置）」',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function asString(value: unknown, fallback = ''): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number') return String(value)
  return fallback
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function asBoolean(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function asUsbState(value: unknown, fallback: UsbState): UsbState {
  return USB_STATES.includes(value as UsbState) ? (value as UsbState) : fallback
}

/** 将后端下发的设备快照/增量合并到已有状态，容忍字段缺失 */
function normalizeDevice(raw: Record<string, unknown>, prev?: DeviceInfo): DeviceInfo | null {
  const serial = asString(raw.serial, prev?.serial ?? '')
  if (!serial) return null

  const resolution = isRecord(raw.resolution) ? raw.resolution : {}
  const screen = isRecord(raw.screen) ? raw.screen : {}
  const battery = isRecord(raw.battery) ? raw.battery : {}
  const stream = isRecord(raw.stream) ? raw.stream : {}
  const capabilities = isRecord(raw.capabilities) ? raw.capabilities : {}

  return {
    serial,
    usbState: asUsbState(raw.usbState, prev?.usbState ?? 'offline'),
    model: asString(raw.model, prev?.model ?? '未知机型'),
    brand: asString(raw.brand, prev?.brand ?? ''),
    androidVersion: asString(raw.androidVersion, prev?.androidVersion ?? ''),
    sdk: asNumber(raw.sdk, prev?.sdk ?? 0),
    resolution: {
      width: asNumber(resolution.width, prev?.resolution.width ?? 0),
      height: asNumber(resolution.height, prev?.resolution.height ?? 0),
    },
    screen: {
      isAwake: asBoolean(screen.isAwake, prev?.screen.isAwake ?? false),
      isLocked: asBoolean(screen.isLocked, prev?.screen.isLocked ?? false),
      hasSecureFlag: asBoolean(screen.hasSecureFlag, prev?.screen.hasSecureFlag ?? false),
      currentActivity: asString(screen.currentActivity, prev?.screen.currentActivity ?? ''),
    },
    battery: {
      level: asNumber(battery.level, prev?.battery.level ?? 0),
      charging: asBoolean(battery.charging, prev?.battery.charging ?? false),
      tempC: asNumber(battery.tempC, prev?.battery.tempC ?? 0),
    },
    stream: {
      active: asBoolean(stream.active, prev?.stream.active ?? false),
      fps: asNumber(stream.fps, prev?.stream.fps ?? 0),
      codec: asString(stream.codec, prev?.stream.codec ?? ''),
    },
    capabilities: {
      touchInject: asBoolean(capabilities.touchInject, prev?.capabilities.touchInject ?? true),
      uhidKeyboard: asBoolean(capabilities.uhidKeyboard, prev?.capabilities.uhidKeyboard ?? false),
    },
  }
}

function collectRawDevices(payload: unknown): Record<string, unknown>[] {
  if (Array.isArray(payload)) return payload.filter(isRecord)
  if (!isRecord(payload)) return []
  if (Array.isArray(payload.devices)) return payload.devices.filter(isRecord)
  if (isRecord(payload.device)) return [payload.device]
  if (typeof payload.serial === 'string') return [payload]
  if (isRecord(payload.data)) return collectRawDevices(payload.data)
  return []
}

export interface MonitorApi {
  devices: DeviceInfo[]
  health: HealthInfo | null
  backendOnline: boolean
  monitorStatus: MonitorStatus
  alerts: AlertItem[]
  refresh: (scan?: boolean) => Promise<void>
  dismissAlert: (id: string) => void
}

export function useMonitor(): MonitorApi {
  const [devices, setDevices] = useState<DeviceInfo[]>([])
  const [health, setHealth] = useState<HealthInfo | null>(null)
  const [backendOnline, setBackendOnline] = useState(false)
  const [monitorStatus, setMonitorStatus] = useState<MonitorStatus>('connecting')
  const [alerts, setAlerts] = useState<AlertItem[]>([])
  const alertSeq = useRef(0)

  const applySnapshot = useCallback((list: DeviceInfo[]) => {
    setDevices(prev =>
      list
        .map(item => normalizeDevice(item as unknown as Record<string, unknown>, prev.find(d => d.serial === item.serial)))
        .filter((item): item is DeviceInfo => item !== null),
    )
  }, [])

  const applyPatches = useCallback((rawList: Record<string, unknown>[]) => {
    setDevices(prev => {
      const next = [...prev]
      for (const raw of rawList) {
        const serial = asString(raw.serial, '')
        if (!serial) continue
        const index = next.findIndex(item => item.serial === serial)
        const merged = normalizeDevice(raw, index >= 0 ? next[index] : undefined)
        if (!merged) continue
        if (index >= 0) next[index] = merged
        else next.push(merged)
      }
      return next
    })
  }, [])

  const pushAlert = useCallback((payload: unknown) => {
    const record = isRecord(payload) ? payload : {}
    const levelRaw = asString(record.level, asString(record.severity, ''))
    const level: AlertItem['level'] =
      levelRaw === 'error' || levelRaw === 'critical'
        ? 'error'
        : levelRaw === 'warning' || levelRaw === 'warn'
          ? 'warning'
          : 'info'
    const code = asString(record.code, asString(record.kind, asString(record.type, 'alert')))
    const rawMessage = asString(record.message, asString(record.detail, ''))
    const message = ALERT_MESSAGES[code] ?? (rawMessage || '收到设备告警')
    const serial = asString(record.serial, '')

    alertSeq.current += 1
    const item: AlertItem = {
      id: `${Date.now()}-${alertSeq.current}`,
      level,
      code,
      message,
      serial: serial || undefined,
      at: Date.now(),
    }
    setAlerts(prev => [item, ...prev].slice(0, 50))
  }, [])

  const handleMonitorMessage = useCallback(
    (raw: string) => {
      let parsed: unknown
      try {
        parsed = JSON.parse(raw)
      } catch {
        return
      }
      if (!isRecord(parsed)) return

      const type = asString(parsed.type, asString(parsed.event, ''))
      const payload = parsed.data ?? parsed.payload ?? parsed

      if (type === 'alert' || type === 'device_alert') {
        pushAlert(payload)
        return
      }

      if (type === 'device_disconnected') {
        const record = isRecord(payload) ? payload : {}
        const serial = asString(record.serial, '')
        if (serial) {
          setDevices(prev =>
            prev.map(item =>
              item.serial === serial
                ? {
                    ...item,
                    usbState: 'disconnected',
                    stream: { ...item.stream, active: false, fps: 0 },
                  }
                : item,
            ),
          )
        }
        return
      }

      const rawDevices = collectRawDevices(payload)
      if (rawDevices.length > 0) applyPatches(rawDevices)

      if (isRecord(payload) && Array.isArray(payload.alerts)) {
        payload.alerts.forEach(pushAlert)
      }
    },
    [applyPatches, pushAlert],
  )

  // 全局监控 WebSocket：断线指数退避重连
  useEffect(() => {
    let disposed = false
    let socket: WebSocket | null = null
    let retryTimer: number | undefined
    let attempt = 0

    const connect = () => {
      if (disposed) return
      setMonitorStatus('connecting')
      socket = new WebSocket(`${WS_BASE}/ws/monitor`, wsAuthProtocols())

      socket.onopen = () => {
        if (disposed) return
        attempt = 0
        setMonitorStatus('open')
      }

      socket.onmessage = event => {
        if (typeof event.data === 'string') handleMonitorMessage(event.data)
      }

      socket.onclose = () => {
        if (disposed) return
        setMonitorStatus('closed')
        attempt += 1
        const delay = Math.min(1000 * 2 ** Math.min(attempt, 4), 8000)
        retryTimer = window.setTimeout(connect, delay)
      }

      socket.onerror = () => {
        // onclose 统一处理重连
      }
    }

    connect()

    return () => {
      disposed = true
      if (retryTimer !== undefined) window.clearTimeout(retryTimer)
      socket?.close()
      socket = null
    }
  }, [handleMonitorMessage])

  const loadAll = useCallback(async (scan = false) => {
    try {
      const list = await api.devices(scan)
      setBackendOnline(true)
      applySnapshot(list)
    } catch {
      setBackendOnline(false)
      return
    }
    try {
      setHealth(await api.health())
    } catch {
      // health 失败不影响设备列表展示
    }
  }, [applySnapshot])

  // 首次加载 + 5s 轮询兜底（WebSocket 为主，HTTP 用于校准状态）
  useEffect(() => {
    let cancelled = false
    const run = () => {
      if (!cancelled) void loadAll(false)
    }
    run()
    const timer = window.setInterval(run, 5000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [loadAll])

  const dismissAlert = useCallback((id: string) => {
    setAlerts(prev => prev.filter(item => item.id !== id))
  }, [])

  return {
    devices,
    health,
    backendOnline,
    monitorStatus,
    alerts,
    refresh: loadAll,
    dismissAlert,
  }
}
