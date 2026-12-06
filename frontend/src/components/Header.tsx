import { API_BASE } from '../lib/api'
import type { HealthInfo, MonitorStatus } from '../types/api'

export type WorkspaceTab = 'monitor' | 'display'

interface HeaderProps {
  health: HealthInfo | null
  backendOnline: boolean
  monitorStatus: MonitorStatus
  deviceCount: number
  activeTab: WorkspaceTab
  displayActive?: boolean
  onTabChange: (tab: WorkspaceTab) => void
  onRefresh: () => void
}

function StatusChip({
  label,
  ok,
  detail,
}: {
  label: string
  ok: boolean
  detail?: string
}) {
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-white/[0.03] px-2 py-1 text-slate-400"
      title={detail}
    >
      <span className={`inline-block h-1.5 w-1.5 rounded-full ${ok ? 'bg-emerald-400' : 'bg-rose-500'}`} />
      <span>{label}</span>
      <span className={ok ? 'text-emerald-300' : 'text-rose-300'}>{ok ? '正常' : '异常'}</span>
    </span>
  )
}

export function Header({
  health,
  backendOnline,
  monitorStatus,
  deviceCount,
  activeTab,
  displayActive = false,
  onTabChange,
  onRefresh,
}: HeaderProps) {
  const monitorText =
    monitorStatus === 'open' ? '已连接' : monitorStatus === 'connecting' ? '连接中' : '已断开'

  return (
    <header className="sticky top-0 z-30 border-b border-white/5 bg-[#070b12]/90 backdrop-blur">
      <div className="mx-auto flex w-full max-w-[1600px] flex-wrap items-center gap-3 px-4 py-3">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-cyan-400/10 ring-1 ring-cyan-400/30">
            <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5 text-cyan-300" aria-hidden="true">
              <rect x="6" y="2.5" width="12" height="19" rx="2.5" stroke="currentColor" strokeWidth="1.6" />
              <path d="M10.5 5.5h3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
              <circle cx="12" cy="18.2" r="1" fill="currentColor" />
            </svg>
          </div>
          <div>
            <h1 className="text-sm font-semibold tracking-wide text-slate-100">USB 手机监控台</h1>
            <p className="text-[11px] text-slate-500">
              USB Phone Monitor · {API_BASE.replace(/^https?:\/\//, '')}
            </p>
          </div>
        </div>

        <nav
          className="flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] p-1 text-xs"
          aria-label="功能模式切换"
        >
          <button
            type="button"
            onClick={() => onTabChange('monitor')}
            className={`rounded-md px-3 py-1 font-medium transition ${
              activeTab === 'monitor'
                ? 'bg-cyan-400/20 text-cyan-100 ring-1 ring-cyan-400/40'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            手机监控
          </button>
          <button
            type="button"
            onClick={() => onTabChange('display')}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 font-medium transition ${
              activeTab === 'display'
                ? 'bg-cyan-400/20 text-cyan-100 ring-1 ring-cyan-400/40'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            有线副屏
            {displayActive && <span className="inline-block h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />}
          </button>
        </nav>

        <div className="ml-auto flex flex-wrap items-center gap-2 text-[11px]">
          <span className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-white/[0.03] px-2 py-1">
            <span
              className={`inline-block h-1.5 w-1.5 rounded-full ${backendOnline ? 'bg-emerald-400' : 'bg-rose-500'}`}
            />
            <span className="text-slate-400">后端</span>
            <span className={backendOnline ? 'text-emerald-300' : 'text-rose-300'}>
              {backendOnline ? '在线' : '离线'}
            </span>
          </span>

          <StatusChip
            label="ADB"
            ok={Boolean(health?.adbAvailable)}
            detail={health ? `adb ${health.adbVersion || '未知版本'}` : '尚未获取环境信息'}
          />
          <StatusChip
            label="scrcpy"
            ok={Boolean(health?.scrcpyServerReady)}
            detail={health ? `scrcpy ${health.scrcpyVersion || '未知版本'}` : '尚未获取环境信息'}
          />

          <span className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-white/[0.03] px-2 py-1">
            <span
              className={`inline-block h-1.5 w-1.5 rounded-full ${
                monitorStatus === 'open' ? 'bg-emerald-400 animate-pulse' : 'bg-amber-400 animate-pulse'
              }`}
            />
            <span className="text-slate-400">监控通道</span>
            <span className={monitorStatus === 'open' ? 'text-emerald-300' : 'text-amber-300'}>{monitorText}</span>
          </span>

          <span className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-white/[0.03] px-2 py-1">
            <span className="text-slate-400">设备</span>
            <span className="font-mono text-cyan-300">{deviceCount}</span>
          </span>

          <button type="button" className="btn" onClick={onRefresh}>
            刷新
          </button>
        </div>
      </div>
    </header>
  )
}
