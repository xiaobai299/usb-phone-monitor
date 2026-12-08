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
      return 'bg-[#34c759]/12 text-[#1d7a36] dark:bg-[#30d158]/18 dark:text-[#30d158]'
    case 'unauthorized':
      return 'bg-rose-500/12 text-rose-700 dark:bg-rose-500/20 dark:text-rose-300'
    case 'offline':
      return 'bg-black/[0.06] text-[#6e6e73] dark:bg-white/[0.1] dark:text-[#a1a1a6]'
    case 'disconnected':
      return 'bg-black/[0.05] text-[#86868b] dark:bg-white/[0.08] dark:text-[#8e8e93]'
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
