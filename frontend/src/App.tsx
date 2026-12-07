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
import { api, API_ENDPOINT_LABEL, isDesktopEnvironment } from './lib/api'

function EmptyState({ backendOnline, onRefresh }: { backendOnline: boolean; onRefresh: () => void }) {
  return (
    <div className="panel flex min-h-[420px] flex-col items-center justify-center px-6 py-12 text-center">
      <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-cyan-400/10 ring-1 ring-cyan-400/20">
        <svg viewBox="0 0 24 24" fill="none" className="h-7 w-7 text-cyan-300/80" aria-hidden="true">
          <rect x="6" y="2.5" width="12" height="19" rx="2.5" stroke="currentColor" strokeWidth="1.5" />
          <path d="M10.5 5.5h3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          <circle cx="12" cy="18.2" r="1" fill="currentColor" />
        </svg>
      </div>
      <h2 className="mt-4 text-base font-semibold text-slate-100">等待设备接入</h2>
      <p className="mt-1 max-w-md text-xs leading-relaxed text-slate-500">
        连接 Android 手机并开启 USB 调试后，设备会自动出现在左侧监控墙中；选中设备即可查看实时画面、键鼠操控与锁屏解锁。
      </p>
      <ol className="mt-4 space-y-1 text-left text-[11px] leading-relaxed text-slate-500">
        <li>1. 使用支持数据传输的 USB 数据线连接手机</li>
        <li>2. 开发者选项 → 开启「USB 调试」与「USB 调试（安全设置）」</li>
        <li>3. 手机弹窗中允许本机调试，等待设备卡片出现</li>
      </ol>
      <div className="mt-5 flex items-center gap-2">
        <button type="button" className="btn-primary" onClick={onRefresh}>
          刷新设备列表
        </button>
        {!backendOnline && <span className="text-[11px] text-rose-300">后端服务未连接</span>}
      </div>
    </div>
  )
}

export default function App() {
  const { devices, health, backendOnline, monitorStatus, alerts, refresh, dismissAlert } = useMonitor()
  const [selectedSerial, setSelectedSerial] = useState<string | null>(null)
  const [diagnosticsSerial, setDiagnosticsSerial] = useState<string | null>(null)
  const [activeTab, setActiveTab] = useState<WorkspaceTab>(() =>
    typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('mode') === 'display'
      ? 'display'
      : 'monitor',
  )
  const [displayActive, setDisplayActive] = useState(false)

  // 切到「有线副屏」页后，立即暂停后台已无观看端的手机 scrcpy 推流，降低手机发热并释放 USB 带宽
  useEffect(() => {
    if (!backendOnline || activeTab !== 'display') return
    const timer = window.setTimeout(() => {
      void api.pauseStreams(false).catch(() => {
        // 静默忽略瞬时网络抖动
      })
    }, 180)
    return () => window.clearTimeout(timer)
  }, [activeTab, backendOnline])

  // 在「手机监控」页也定期同步一次副屏运行状态（如插上平板自动开启副屏时点亮顶栏绿点）
  useEffect(() => {
    if (!backendOnline || activeTab === 'display') return
    let cancelled = false
    const syncDisplayStatus = () => {
      void api
        .displayMonitors()
        .then(data => {
          if (!cancelled) setDisplayActive(Boolean(data.session?.active))
        })
        .catch(() => {
          // 静默忽略
        })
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
        <main className="mx-auto flex w-full max-w-[1600px] flex-col gap-4 px-4 py-4 lg:flex-row">
        <aside className="w-full lg:sticky lg:top-[69px] lg:h-[calc(100vh-85px)] lg:w-[360px] lg:shrink-0 xl:w-[400px]">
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
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-rose-400/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              <span>
                {isDesktop ? (
                  <>
                    本地设备引擎未连接（<span className="font-mono text-rose-100">{API_ENDPOINT_LABEL}</span>
                    ），等待自动重连或可手动重启设备引擎。
                  </>
                ) : (
                  <>
                    后端服务未连接（<span className="font-mono text-rose-100">{API_ENDPOINT_LABEL}</span>
                    ），请先运行 <span className="font-mono text-rose-100">python -m app.main</span>，页面会自动重试。
                  </>
                )}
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
                  立即重试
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

              <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
                <div className="min-w-0 space-y-4">
                  <StreamPlayer device={selectedDevice} control={control} />
                  <UnlockPanel device={selectedDevice} onRefresh={refresh} />
                </div>
                <div className="space-y-4">
                  <ControlDock serial={selectedDevice.serial} control={control} onRefresh={refresh} />
                </div>
              </div>
            </>
          ) : (
            <EmptyState backendOnline={backendOnline} onRefresh={() => void refresh(true)} />
          )}

          <AlertFeed alerts={alerts} onDismiss={dismissAlert} />

          <footer className="pb-4 text-center text-[10px] text-slate-600">
            仅限本机使用 · 后端绑定 127.0.0.1 · 锁屏密码不落盘 · 遵循 docs/PROTOCOL.md 通信契约
          </footer>
        </section>
      </main>
      )}

      {diagnosticsSerial && (
        <DiagnosticsModal serial={diagnosticsSerial} onClose={() => setDiagnosticsSerial(null)} />
      )}
    </div>
  )
}
