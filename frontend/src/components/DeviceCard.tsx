import type { DeviceInfo } from '../types/api'
import { shortActivity, usbStateBadgeClass, USB_STATE_LABEL } from '../lib/format'

interface DeviceCardProps {
  device: DeviceInfo
  selected: boolean
  onSelect: (serial: string) => void
}

function batteryTone(level: number): string {
  if (level <= 20) return 'bg-rose-500'
  if (level <= 45) return 'bg-amber-400'
  return 'bg-emerald-400'
}

export function DeviceCard({ device, selected, onSelect }: DeviceCardProps) {
  const locked = device.screen.isLocked
  const level = Math.max(0, Math.min(100, device.battery.level))

  return (
    <button
      type="button"
      onClick={() => onSelect(device.serial)}
      className={`panel w-full p-3 text-left transition ${
        selected
          ? 'border-cyan-400/40 ring-1 ring-cyan-400/40'
          : 'hover:border-white/15 hover:bg-[#0d1826]'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-sm font-semibold text-slate-100">
            {device.brand ? `${device.brand} ` : ''}
            {device.model || '未知机型'}
          </p>
          <p className="mt-0.5 truncate font-mono text-[11px] text-slate-500">{device.serial}</p>
        </div>
        <span
          className={`shrink-0 rounded-md border px-1.5 py-0.5 text-[10px] font-medium ${usbStateBadgeClass(
            device.usbState,
          )}`}
        >
          {USB_STATE_LABEL[device.usbState]}
        </span>
      </div>

      <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[10px]">
        <span
          className={`rounded border px-1.5 py-0.5 ${
            locked
              ? 'border-amber-400/30 bg-amber-400/10 text-amber-300'
              : 'border-emerald-400/30 bg-emerald-400/10 text-emerald-300'
          }`}
        >
          {locked ? '已锁定' : '已解锁'}
        </span>
        <span
          className={`rounded border px-1.5 py-0.5 ${
            device.screen.isAwake
              ? 'border-sky-400/30 bg-sky-400/10 text-sky-300'
              : 'border-slate-500/30 bg-slate-500/10 text-slate-400'
          }`}
        >
          {device.screen.isAwake ? '亮屏' : '息屏'}
        </span>
        {device.screen.hasSecureFlag && (
          <span className="rounded border border-rose-400/30 bg-rose-400/10 px-1.5 py-0.5 text-rose-300">
            FLAG_SECURE
          </span>
        )}
        <span className="rounded border border-white/10 bg-white/[0.03] px-1.5 py-0.5 text-slate-400">
          Android {device.androidVersion || '—'}
        </span>
      </div>

      <div className="mt-2.5">
        <div className="flex items-center justify-between text-[10px] text-slate-500">
          <span>
            电量 {level}%{device.battery.charging ? ' · 充电中' : ''}
            {device.battery.tempC > 0 ? ` · ${device.battery.tempC.toFixed(1)}°C` : ''}
          </span>
          <span className="font-mono">
            {device.resolution.width > 0 ? `${device.resolution.width}×${device.resolution.height}` : '—'}
          </span>
        </div>
        <div className="mt-1 h-1 w-full overflow-hidden rounded-full bg-white/5">
          <div className={`h-full rounded-full ${batteryTone(level)}`} style={{ width: `${level}%` }} />
        </div>
      </div>

      <div className="mt-2.5 flex items-center justify-between gap-2 text-[10px] text-slate-500">
        <span className="truncate" title={device.screen.currentActivity}>
          前台：<span className="text-slate-400">{shortActivity(device.screen.currentActivity)}</span>
        </span>
        <span className="shrink-0 font-mono text-cyan-300/80">{device.stream.fps} FPS</span>
      </div>
    </button>
  )
}
