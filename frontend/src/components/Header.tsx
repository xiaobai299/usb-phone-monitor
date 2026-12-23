import { useEffect, useRef, useState } from 'react'
import { api, API_ENDPOINT_LABEL, isDesktopEnvironment } from '../lib/api'
import type { ThemePreference } from '../hooks/useTheme'
import type { HealthInfo, MonitorStatus, UpdateCheckResult } from '../types/api'
import { SegmentedControl } from './ui/Controls'

export type WorkspaceTab = 'monitor' | 'display'

interface HeaderProps {
  health: HealthInfo | null
  backendOnline: boolean
  monitorStatus: MonitorStatus
  deviceCount: number
  activeTab: WorkspaceTab
  displayActive?: boolean
  themePreference: ThemePreference
  onThemeCycle: () => void
  onTabChange: (tab: WorkspaceTab) => void
  onRefresh: () => void
}

const THEME_LABEL: Record<ThemePreference, string> = {
  light: '浅色外观',
  system: '跟随系统',
  dark: '深色外观',
}

function formatAdbVersion(raw: string | null | undefined): string {
  if (!raw) return '就绪'
  const match = raw.match(/\b(\d+\.\d+\.\d+)\b/)
  if (match) {
    const isMock = /\bmock\b/i.test(raw)
    return isMock ? `v${match[1]} (mock)` : `v${match[1]}`
  }
  return raw
}

function ThemeIcon({ pref }: { pref: ThemePreference }) {
  if (pref === 'light') {
    return (
      <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
        <circle cx="12" cy="12" r="4" />
        <path
          strokeLinecap="round"
          d="M12 3v2M12 19v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M3 12h2M19 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"
        />
      </svg>
    )
  }
  if (pref === 'dark') {
    return (
      <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
        <path
          strokeLinecap="round"
          strokeLinejoin="round"
          d="M20.354 15.354A9 9 0 018.646 3.646 9.003 9.003 0 0012 21a9.003 9.003 0 008.354-5.646z"
        />
      </svg>
    )
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
      <rect x="3" y="4.5" width="18" height="12" rx="2" />
      <path strokeLinecap="round" d="M8.5 20h7M12 16.5V20" />
    </svg>
  )
}

export function Header({
  health,
  backendOnline,
  monitorStatus,
  deviceCount,
  activeTab,
  displayActive = false,
  themePreference,
  onThemeCycle,
  onTabChange,
  onRefresh,
}: HeaderProps) {
  const [healthOpen, setHealthOpen] = useState(false)
  const [updateInfo, setUpdateInfo] = useState<UpdateCheckResult | null>(null)
  const [checkingUpdate, setCheckingUpdate] = useState(false)
  const [updateHint, setUpdateHint] = useState('')
  const checkedOnceRef = useRef(false)
  const popoverRef = useRef<HTMLDivElement>(null)
  const isDesktop = isDesktopEnvironment()

  // 启动后静默检查一次更新（后端带 6 小时缓存，离线时静默降级不弹错）
  useEffect(() => {
    if (!backendOnline || checkedOnceRef.current) return
    checkedOnceRef.current = true
    void api
      .checkUpdate(false)
      .then(info => {
        if (!info.error) setUpdateInfo(info)
      })
      .catch(() => undefined)
  }, [backendOnline])

  const handleCheckUpdate = async () => {
    if (checkingUpdate || !backendOnline) return
    setCheckingUpdate(true)
    setUpdateHint('')
    try {
      const info = await api.checkUpdate(true)
      setUpdateInfo(info)
      if (info.error) {
        setUpdateHint(info.error)
      } else if (info.hasUpdate) {
        setUpdateHint(`发现新版 v${info.latestVersion}`)
      } else {
        setUpdateHint(`已是最新 v${info.currentVersion}`)
      }
    } catch {
      setUpdateHint('检查更新失败，请稍后重试')
    } finally {
      setCheckingUpdate(false)
    }
  }

  const handleOpenReleasePage = () => {
    const url =
      updateInfo?.releaseUrl || 'https://github.com/xiaobai299/usb-phone-monitor/releases/latest'
    if (isDesktop && window.desktopApp?.openReleaseUrl) {
      void window.desktopApp.openReleaseUrl(url).catch(() => undefined)
    } else {
      window.open(url, '_blank', 'noopener,noreferrer')
    }
  }

  useEffect(() => {
    if (!healthOpen) return
    const handleOutside = (event: MouseEvent) => {
      if (popoverRef.current && !popoverRef.current.contains(event.target as Node)) {
        setHealthOpen(false)
      }
    }
    const handleEsc = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setHealthOpen(false)
    }
    document.addEventListener('mousedown', handleOutside)
    window.addEventListener('keydown', handleEsc)
    return () => {
      document.removeEventListener('mousedown', handleOutside)
      window.removeEventListener('keydown', handleEsc)
    }
  }, [healthOpen])

  const allHealthy =
    backendOnline && Boolean(health?.adbAvailable) && monitorStatus === 'open'
  const statusDot = !backendOnline
    ? 'bg-rose-500'
    : allHealthy
      ? 'bg-[#34c759]'
      : 'bg-amber-500'
  const statusSummary = !backendOnline
    ? '引擎离线'
    : allHealthy
      ? `就绪 · ${deviceCount} 台`
      : '检查状态'

  return (
    <header
      className="titlebar-drag sticky top-0 z-30 h-[52px] border-b backdrop-blur-xl"
      style={{
        backgroundColor: 'var(--bg-header)',
        borderColor: 'var(--border-hairline)',
      }}
    >
      <div
        className={`mx-auto flex h-full w-full max-w-[1600px] items-center justify-between gap-3 px-4 ${
          isDesktop ? 'pr-[148px]' : ''
        }`}
      >
        {/* 左侧品牌标题 */}
        <div className="titlebar-no-drag flex items-center gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] bg-[#0071e3] text-white shadow-[0_2px_8px_rgba(0,113,227,0.32)] dark:bg-[#0a84ff]">
            <svg viewBox="0 0 24 24" fill="none" className="h-[18px] w-[18px]" aria-hidden="true">
              <rect x="3" y="4.5" width="12.5" height="9.5" rx="2" stroke="currentColor" strokeWidth="1.8" />
              <rect
                x="13.5"
                y="10.5"
                width="7.5"
                height="9"
                rx="1.8"
                fill="currentColor"
                fillOpacity="0.18"
                stroke="currentColor"
                strokeWidth="1.8"
              />
              <path d="M6.5 17.5h4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
            </svg>
          </div>
          <h1 className="text-[15px] font-semibold tracking-[-0.015em] text-[#1d1d1f] dark:text-[#f5f5f7]">
            USB 手机监控台
          </h1>
        </div>

        {/* 中央工作区切换（macOS 分段胶囊） */}
        <div className="titlebar-no-drag">
          <SegmentedControl<WorkspaceTab>
            value={activeTab}
            ariaLabel="工作区切换"
            onChange={onTabChange}
            options={[
              { value: 'monitor', label: '手机监控' },
              { value: 'display', label: '有线副屏', badgeDot: displayActive },
            ]}
          />
        </div>

        {/* 右侧极简状态胶囊、主题切换与刷新 */}
        <div className="titlebar-no-drag flex items-center gap-1.5">
          <div ref={popoverRef} className="relative">
            <button
              type="button"
              onClick={() => setHealthOpen(prev => !prev)}
              aria-expanded={healthOpen}
              className="inline-flex items-center gap-2 rounded-full border border-black/[0.08] bg-white/80 px-3 py-1.5 text-[12px] font-medium text-[#1d1d1f] transition-colors hover:bg-white dark:border-white/[0.1] dark:bg-white/[0.06] dark:text-[#f5f5f7] dark:hover:bg-white/[0.1]"
            >
              <span className={`inline-block h-2 w-2 rounded-full ${statusDot}`} />
              <span className="tabular-nums">{statusSummary}</span>
              {updateInfo?.hasUpdate && (
                <span
                  title={`发现新版本 v${updateInfo.latestVersion}`}
                  className="inline-block h-1.5 w-1.5 rounded-full bg-[#0071e3] dark:bg-[#0a84ff]"
                />
              )}
            </button>

            {healthOpen && (
              <div className="panel absolute right-0 top-[calc(100%+8px)] z-50 w-80 p-3.5 text-[12px]">
                <div className="flex items-center justify-between gap-2 pb-2.5 border-b hairline-divider">
                  <span className="shrink-0 font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">本地设备引擎</span>
                  <span className="truncate font-mono text-[11px] text-[#86868b]">{API_ENDPOINT_LABEL}</span>
                </div>

                <dl className="mt-2.5 space-y-2">
                  <div className="flex items-center justify-between gap-3">
                    <dt className="shrink-0 whitespace-nowrap text-[#6e6e73] dark:text-[#a1a1a6]">后端服务</dt>
                    <dd className={backendOnline ? 'font-medium text-[#248a3d] dark:text-[#30d158]' : 'font-medium text-rose-500'}>
                      {backendOnline ? '运行正常' : '未连接'}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="shrink-0 whitespace-nowrap text-[#6e6e73] dark:text-[#a1a1a6]">ADB 工具</dt>
                    <dd
                      title={health?.adbAvailable ? health.adbVersion || '就绪' : '未检测到'}
                      className="min-w-0 truncate text-right tabular-nums text-[#1d1d1f] dark:text-[#f5f5f7]"
                    >
                      {health?.adbAvailable ? formatAdbVersion(health.adbVersion) : '未检测到'}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="shrink-0 whitespace-nowrap text-[#6e6e73] dark:text-[#a1a1a6]">scrcpy 服务</dt>
                    <dd className="shrink-0 tabular-nums text-[#1d1d1f] dark:text-[#f5f5f7]">
                      {health?.scrcpyServerReady ? `v${health.scrcpyVersion || '就绪'}` : '未就绪'}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="shrink-0 whitespace-nowrap text-[#6e6e73] dark:text-[#a1a1a6]">监控通道</dt>
                    <dd className="shrink-0 text-[#1d1d1f] dark:text-[#f5f5f7]">
                      {monitorStatus === 'open' ? '已连接' : monitorStatus === 'connecting' ? '连接中' : '已断开'}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="shrink-0 whitespace-nowrap text-[#6e6e73] dark:text-[#a1a1a6]">软件版本</dt>
                    <dd className="flex items-center gap-2 tabular-nums text-[#1d1d1f] dark:text-[#f5f5f7]">
                      <span>v{health?.version || updateInfo?.currentVersion || '1.5.2'}</span>
                      {updateInfo?.hasUpdate ? (
                        <button
                          type="button"
                          onClick={handleOpenReleasePage}
                          className="rounded-md bg-[#0071e3] px-1.5 py-0.5 text-[11px] font-medium text-white hover:bg-[#0077ed] dark:bg-[#0a84ff]"
                        >
                          新版 v{updateInfo.latestVersion}
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={checkingUpdate || !backendOnline}
                          onClick={() => void handleCheckUpdate()}
                          className="text-[11px] font-medium text-[#0071e3] hover:underline disabled:opacity-45 dark:text-[#409cff]"
                        >
                          {checkingUpdate ? '检查中…' : '检查更新'}
                        </button>
                      )}
                    </dd>
                  </div>
                </dl>
                {updateHint && (
                  <p className="mt-2 text-[11px] text-[#6e6e73] dark:text-[#a1a1a6]">{updateHint}</p>
                )}

                <div className="mt-3 flex items-center gap-2 border-t hairline-divider pt-2.5">
                  <button
                    type="button"
                    className="btn flex-1 py-1.5 text-[12px]"
                    onClick={() => {
                      setHealthOpen(false)
                      onRefresh()
                    }}
                  >
                    刷新设备
                  </button>
                  {isDesktop && window.desktopApp?.openLogs && (
                    <button
                      type="button"
                      className="btn py-1.5 text-[12px]"
                      onClick={() => {
                        setHealthOpen(false)
                        void window.desktopApp?.openLogs?.()
                      }}
                    >
                      日志
                    </button>
                  )}
                  {isDesktop && window.desktopApp?.restartBackend && (
                    <button
                      type="button"
                      className="btn py-1.5 text-[12px]"
                      onClick={() => {
                        setHealthOpen(false)
                        void window.desktopApp?.restartBackend?.()
                      }}
                    >
                      重启
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={onThemeCycle}
            title={`切换外观（当前：${THEME_LABEL[themePreference]}）`}
            aria-label={`切换外观（当前：${THEME_LABEL[themePreference]}）`}
            className="inline-flex h-8 items-center gap-1 rounded-full px-2.5 text-[12px] font-medium text-[#6e6e73] transition-colors hover:bg-black/[0.05] hover:text-[#1d1d1f] dark:text-[#a1a1a6] dark:hover:bg-white/[0.08] dark:hover:text-[#f5f5f7]"
          >
            <ThemeIcon pref={themePreference} />
            <span className="hidden sm:inline">{THEME_LABEL[themePreference].slice(0, 2)}</span>
          </button>

          <button
            type="button"
            onClick={onRefresh}
            title="刷新设备与状态"
            aria-label="刷新设备与状态"
            className="inline-flex h-8 w-8 items-center justify-center rounded-full text-[#6e6e73] transition-colors hover:bg-black/[0.05] hover:text-[#1d1d1f] dark:text-[#a1a1a6] dark:hover:bg-white/[0.08] dark:hover:text-[#f5f5f7]"
          >
            <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                d="M20 11a8 8 0 10-2.34 5.66M20 11V6m0 5h-5"
              />
            </svg>
          </button>
        </div>
      </div>
    </header>
  )
}
