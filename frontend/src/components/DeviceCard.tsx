import type { DeviceInfo } from '../types/api'
import { shortActivity, USB_STATE_LABEL } from '../lib/format'

interface DeviceCardProps {
  device: DeviceInfo
  selected: boolean
  onSelect: (serial: string) => void
}

function batteryColor(level: number): string {
  if (level <= 20) return 'bg-rose-500'
  if (level <= 45) return 'bg-amber-500'
  return 'bg-[#34c759] dark:bg-[#30d158]'
}

function usbDot(state: DeviceInfo['usbState']): string {
  if (state === 'device') return 'bg-[#34c759]'
  if (state === 'unauthorized') return 'bg-rose-500'
  return 'bg-[#86868b]'
}

export function DeviceCard({ device, selected, onSelect }: DeviceCardProps) {
  const locked = device.screen.isLocked
  const level = Math.max(0, Math.min(100, device.battery.level))

  return (
    <button
      type="button"
      onClick={() => onSelect(device.serial)}
      className={`w-full rounded-xl border p-3 text-left transition-colors duration-150 ${
        selected
          ? 'border-[#0071e3] bg-[#0071e3]/[0.07] dark:border-[#0a84ff] dark:bg-[#0a84ff]/[0.15]'
          : 'border-black/[0.06] bg-black/[0.015] hover:bg-black/[0.04] dark:border-white/[0.07] dark:bg-white/[0.02] dark:hover:bg-white/[0.05]'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-[14px] font-semibold tracking-[-0.01em] text-[#1d1d1f] dark:text-[#f5f5f7]">
            {device.brand ? `${device.brand} ` : ''}
            {device.model || '未知机型'}
          </p>
          <p className="mt-0.5 truncate font-mono text-[11px] text-[#86868b]">
            {device.serial}
            {device.androidVersion ? ` · Android ${device.androidVersion}` : ''}
          </p>
        </div>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
          <span className={`inline-block h-1.5 w-1.5 rounded-full ${usbDot(device.usbState)}`} />
          {USB_STATE_LABEL[device.usbState]}
        </span>
      </div>

      {/* 电量进度条 + 锁屏与亮灭屏简明状态 */}
      <div className="mt-3 flex items-center justify-between gap-2 text-[12px] tabular-nums text-[#6e6e73] dark:text-[#a1a1a6]">
        <span>
          {locked ? '已锁定' : '已解锁'} · {device.screen.isAwake ? '亮屏' : '息屏'}
          {device.screen.hasSecureFlag ? ' · 安全窗口' : ''}
        </span>
        <span className="font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">
          {level}%{device.battery.charging ? ' ⚡' : ''}
        </span>
      </div>
      <div className="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-black/[0.08] dark:bg-white/[0.1]">
        <div className={`h-full rounded-full ${batteryColor(level)}`} style={{ width: `${level}%` }} />
      </div>

      <div className="mt-2.5 flex items-center justify-between gap-2 text-[11px] text-[#86868b]">
        <span className="truncate" title={device.screen.currentActivity}>
          {shortActivity(device.screen.currentActivity)}
        </span>
        <span className="shrink-0 font-mono tabular-nums text-[#0071e3] dark:text-[#409cff]">
          {device.stream.fps > 0 ? `${device.stream.fps} FPS` : '待机'}
        </span>
      </div>
    </button>
  )
}
