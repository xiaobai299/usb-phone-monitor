import type { UsbState } from '../types/api'

export const USB_STATE_LABEL: Record<UsbState, string> = {
  device: '在线',
  unauthorized: '未授权',
  offline: '离线',
  disconnected: '已断开',
}

export function usbStateBadgeClass(state: UsbState): string {
  switch (state) {
    case 'device':
      return 'border-emerald-400/30 bg-emerald-400/10 text-emerald-300'
    case 'unauthorized':
      return 'border-rose-400/30 bg-rose-400/10 text-rose-300'
    case 'offline':
      return 'border-slate-400/20 bg-slate-400/10 text-slate-300'
    case 'disconnected':
      return 'border-slate-500/20 bg-slate-500/10 text-slate-400'
  }
}

export function formatTime(timestamp: number): string {
  return new Date(timestamp).toLocaleTimeString('zh-CN', { hour12: false })
}

export function shortActivity(activity: string): string {
  if (!activity) return '未知'
  const trimmed = activity.trim()
  const match = trimmed.match(/^([\w.$]+)\/([\w.$]+)$/)
  if (match) {
    const pkg = match[1]
    const cls = match[2]
    return cls.startsWith('.') ? `${pkg}${cls}` : cls
  }
  return trimmed
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  if (typeof error === 'string' && error.length > 0) return error
  return '未知错误'
}

export function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value))
}

export function roundCoord(value: number): number {
  return Math.round(value * 10000) / 10000
}
