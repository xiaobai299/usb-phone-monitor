import { API_ENDPOINT_LABEL, isDesktopEnvironment } from '../lib/api'
import type { DeviceInfo } from '../types/api'
import { DeviceCard } from './DeviceCard'

interface MonitorWallProps {
  devices: DeviceInfo[]
  selectedSerial: string | null
  backendOnline: boolean
  onSelect: (serial: string) => void
  onRefresh: () => void
}

export function MonitorWall({ devices, selectedSerial, backendOnline, onSelect, onRefresh }: MonitorWallProps) {
  const isDesktop = isDesktopEnvironment()
  return (
    <section className="panel flex h-full flex-col p-3">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
          监控墙
          <span className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
            {devices.length}
          </span>
        </h2>
        <button type="button" className="btn" onClick={onRefresh}>
          扫描设备
        </button>
      </div>

      <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto pr-1">
        {devices.length === 0 ? (
          <div className="rounded-lg border border-dashed border-white/10 px-4 py-8 text-center">
            <div className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-white/5">
              <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5 text-slate-500" aria-hidden="true">
                <rect x="6" y="2.5" width="12" height="19" rx="2.5" stroke="currentColor" strokeWidth="1.6" />
                <path d="M9 7.5h6M9 11h6M9 14.5h4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
              </svg>
            </div>
            <p className="text-sm font-medium text-slate-300">暂无设备接入</p>
            <ol className="mx-auto mt-3 max-w-[240px] space-y-1 text-left text-[11px] leading-relaxed text-slate-500">
              <li>1. 使用数据线连接手机与电脑</li>
              <li>2. 在开发者选项中开启「USB 调试」</li>
              <li>3. 手机弹窗中点击「允许」授权</li>
            </ol>
            {!backendOnline && (
              <p className="mt-3 text-[11px] text-rose-300/90">
                {isDesktop
                  ? `本地设备引擎未连接（${API_ENDPOINT_LABEL}），请等待重连或重启引擎`
                  : `后端未连接，请确认 ${API_ENDPOINT_LABEL} 服务已启动`}
              </p>
            )}
          </div>
        ) : (
          devices.map(device => (
            <DeviceCard
              key={device.serial}
              device={device}
              selected={device.serial === selectedSerial}
              onSelect={onSelect}
            />
          ))
        )}
      </div>
    </section>
  )
}
