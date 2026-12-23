import { useEffect, useMemo, useState } from 'react'
import { AlertBanner } from './components/AlertBanner'
import { AlertFeed } from './components/AlertFeed'
import { ControlDock } from './components/ControlDock'
import { DiagnosticsModal } from './components/DiagnosticsModal'
import { ExtendDisplayPanel } from './components/ExtendDisplayPanel'
import { Header } from './components/Header'
import type { WorkspaceTab } from './components/Header'
import { MonitorWall } from './components/MonitorWall'
import { StreamPlayer } from './components/StreamPlayer'
import { UnlockPanel } from './components/UnlockPanel'
import { useControl } from './hooks/useControl'
import { useMonitor } from './hooks/useMonitor'
import { useTheme } from './hooks/useTheme'
import { api, API_ENDPOINT_LABEL, isDesktopEnvironment } from './lib/api'

function EmptyState({ backendOnline, onRefresh }: { backendOnline: boolean; onRefresh: () => void }) {
  return (
    <div className="panel flex min-h-[440px] flex-col items-center justify-center px-6 py-14 text-center">
      <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-[#0071e3]/10 text-[#0071e3] dark:bg-[#0a84ff]/15 dark:text-[#409cff]">
        <svg viewBox="0 0 24 24" fill="none" className="h-7 w-7" aria-hidden="true">
          <rect x="6" y="2.5" width="12" height="19" rx="2.5" stroke="currentColor" strokeWidth="1.6" />
          <path d="M10.5 5.5h3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          <circle cx="12" cy="18.2" r="1" fill="currentColor" />
        </svg>
      </div>
      <h2 className="mt-4 text-[17px] font-semibold tracking-[-0.015em] text-[#1d1d1f] dark:text-[#f5f5f7]">
        等待 Android 设备接入
      </h2>
      <p className="mt-1.5 max-w-md text-[13px] leading-relaxed text-[#6e6e73] dark:text-[#a1a1a6]">
        用 USB 数据线连接手机并允许调试后，设备会自动出现在左侧列表中，点选即可实时投屏、操控与解锁。
      </p>
      <ol className="mt-5 space-y-1.5 text-left text-[13px] leading-relaxed text-[#6e6e73] dark:text-[#a1a1a6]">
        <li>1. 使用支持数据传输的 USB 线连接电脑</li>
        <li>2. 开发者选项开启「USB 调试」与「USB 调试（安全设置）」</li>
        <li>3. 在手机弹窗中点击允许本机调试</li>
      </ol>
      <div className="mt-6 flex items-center gap-3">
        <button type="button" className="btn-primary" onClick={onRefresh}>
          刷新设备列表
        </button>
        {!backendOnline && <span className="text-[12px] text-rose-600 dark:text-rose-400">本地引擎未连接</span>}
      </div>
    </div>
  )
}

const ACTIVE_TAB_STORAGE_KEY = 'uphone.activeTab.v1'

function readInitialWorkspaceTab(): WorkspaceTab {
  if (typeof window === 'undefined') return 'monitor'
  const queryMode = new URLSearchParams(window.location.search).get('mode')
  if (queryMode === 'display') return 'display'
  if (queryMode === 'monitor') return 'monitor'
  try {
    const stored = window.localStorage.getItem(ACTIVE_TAB_STORAGE_KEY)
    if (stored === 'display' || stored === 'monitor') return stored
  } catch {
    // 忽略存储受限环境
  }
  return 'monitor'
}

export default function App() {
  const { preference: themePreference, cyclePreference } = useTheme()
  const { devices, health, backendOnline, monitorStatus, alerts, refresh, dismissAlert } = useMonitor()
  const [selectedSerial, setSelectedSerial] = useState<string | null>(null)
  const [diagnosticsSerial, setDiagnosticsSerial] = useState<string | null>(null)
  const [activeTab, setActiveTabState] = useState<WorkspaceTab>(() => readInitialWorkspaceTab())
  const [displayActive, setDisplayActive] = useState(false)

  const setActiveTab = (next: WorkspaceTab) => {
    setActiveTabState(next)
    try {
      window.localStorage.setItem(ACTIVE_TAB_STORAGE_KEY, next)
    } catch {
      // 忽略存储受限环境
    }
  }

  // 切到「有线副屏」页后，立即暂停后台已无观看端的手机 scrcpy 推流
  useEffect(() => {
    if (!backendOnline || activeTab !== 'display') return
    const timer = window.setTimeout(() => {
      void api.pauseStreams(false).catch(() => undefined)
    }, 180)
    return () => window.clearTimeout(timer)
  }, [activeTab, backendOnline])

  // 在「手机监控」页定期同步副屏状态，点亮顶栏分段控件绿点
  useEffect(() => {
    if (!backendOnline || activeTab === 'display') return
    let cancelled = false
    const syncDisplayStatus = () => {
      void api
        .displayMonitors()
        .then(data => {
          if (!cancelled) setDisplayActive(Boolean(data.session?.active))
        })
        .catch(() => undefined)
    }
    syncDisplayStatus()
    const timer = window.setInterval(syncDisplayStatus, 3500)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [activeTab, backendOnline])

  useEffect(() => {
    if (devices.length === 0) {
      setSelectedSerial(null)
      return
    }
    setSelectedSerial(prev =>
      prev && devices.some(device => device.serial === prev) ? prev : devices[0].serial,
    )
  }, [devices])

  const selectedDevice = useMemo(
    () => devices.find(device => device.serial === selectedSerial) ?? null,
    [devices, selectedSerial],
  )

  const control = useControl(selectedDevice?.serial ?? null)
  const isDesktop = isDesktopEnvironment()

  return (
    <div className="min-h-screen">
      <Header
        health={health}
        backendOnline={backendOnline}
        monitorStatus={monitorStatus}
        deviceCount={devices.length}
        activeTab={activeTab}
        displayActive={displayActive}
        themePreference={themePreference}
        onThemeCycle={cyclePreference}
        onTabChange={setActiveTab}
        onRefresh={() => void refresh(true)}
      />

      {activeTab === 'display' ? (
        <ExtendDisplayPanel
          devices={devices}
          backendOnline={backendOnline}
          onRefreshDevices={() => void refresh(true)}
          onSessionActiveChange={setDisplayActive}
        />
      ) : (
        <main className="mx-auto flex w-full max-w-[1440px] flex-col gap-5 px-5 py-5 lg:flex-row">
          <aside className="w-full lg:sticky lg:top-[72px] lg:h-[calc(100vh-92px)] lg:w-[304px] lg:shrink-0 xl:w-[320px]">
            <MonitorWall
              devices={devices}
              selectedSerial={selectedDevice?.serial ?? null}
              backendOnline={backendOnline}
              onSelect={setSelectedSerial}
              onRefresh={() => void refresh(true)}
            />
          </aside>

          <section className="min-w-0 flex-1 space-y-4">
            {!backendOnline && (
              <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-rose-500/25 bg-rose-500/[0.08] px-4 py-3 text-[13px] text-rose-700 dark:text-rose-200">
                <span>
                  {isDesktop
                    ? `本地设备引擎未连接（${API_ENDPOINT_LABEL}），等待自动重连或可手动重启引擎。`
                    : `后端服务未连接（${API_ENDPOINT_LABEL}），请先启动后端服务。`}
                </span>
                <div className="ml-auto flex items-center gap-2">
                  {isDesktop && window.desktopApp?.restartBackend && (
                    <button
                      type="button"
                      className="btn"
                      onClick={() => void window.desktopApp?.restartBackend?.()}
                    >
                      重启引擎
                    </button>
                  )}
                  <button type="button" className="btn" onClick={() => void refresh(true)}>
                    重试
                  </button>
                </div>
              </div>
            )}

            {selectedDevice ? (
              <>
                <AlertBanner
                  device={selectedDevice}
                  onOpenGuide={() => setDiagnosticsSerial(selectedDevice.serial)}
                />

                <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_356px]">
                  <div className="min-w-0 space-y-4">
                    <StreamPlayer
                      key={selectedDevice.serial}
                      device={selectedDevice}
                      control={control}
                    />
                  </div>
                  <div className="space-y-4">
                    <ControlDock
                      serial={selectedDevice.serial}
                      control={control}
                      onRefresh={refresh}
                      onOpenDiagnostics={() => setDiagnosticsSerial(selectedDevice.serial)}
                    />
                    <UnlockPanel device={selectedDevice} onRefresh={refresh} />
                  </div>
                </div>
              </>
            ) : (
              <EmptyState backendOnline={backendOnline} onRefresh={() => void refresh(true)} />
            )}

            <AlertFeed alerts={alerts} onDismiss={dismissAlert} />
          </section>
        </main>
      )}

      {diagnosticsSerial && (
        <DiagnosticsModal serial={diagnosticsSerial} onClose={() => setDiagnosticsSerial(null)} />
      )}
    </div>
  )
}
