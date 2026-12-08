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

export function MonitorWall({
  devices,
  selectedSerial,
  backendOnline,
  onSelect,
  onRefresh,
}: MonitorWallProps) {
  const isDesktop = isDesktopEnvironment()
  return (
    <section className="panel flex h-full flex-col p-4">
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-baseline gap-2">
          <h2 className="text-[15px] font-semibold tracking-[-0.015em] text-[#1d1d1f] dark:text-[#f5f5f7]">
            已连设备
          </h2>
          <span className="text-[12px] tabular-nums text-[#86868b]">{devices.length}</span>
        </div>
        <button type="button" className="btn-subtle px-2 py-1 text-[12px]" onClick={onRefresh}>
          扫描
        </button>
      </div>

      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto pr-0.5">
        {devices.length === 0 ? (
          <div className="surface-inset px-4 py-8 text-center">
            <p className="text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">暂无设备接入</p>
            <p className="mt-1.5 text-[12px] leading-relaxed text-[#6e6e73] dark:text-[#a1a1a6]">
              连接 USB 数据线并允许调试后自动出现
            </p>
            {!backendOnline && (
              <p className="mt-3 text-[12px] text-rose-600 dark:text-rose-400">
                {isDesktop
                  ? `本地引擎未连接（${API_ENDPOINT_LABEL}）`
                  : `未连接后端（${API_ENDPOINT_LABEL}）`}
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
