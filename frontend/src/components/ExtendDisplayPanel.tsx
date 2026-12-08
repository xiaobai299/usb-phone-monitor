import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { errorMessage } from '../lib/format'
import type {
  DeviceInfo,
  DisplayMonitorInfo,
  DisplayOverview,
  VddConfigResult,
} from '../types/api'

interface ExtendDisplayPanelProps {
  devices: DeviceInfo[]
  backendOnline: boolean
  onRefreshDevices: () => void
  onSessionActiveChange?: (active: boolean) => void
}

const VDD_PRESETS = [
  { label: '2560×1600 @ 144Hz（16:10 电竞高刷）', width: 2560, height: 1600, refreshHz: 144 },
  { label: '3200×2000 @ 144Hz（3.2K 原生高刷）', width: 3200, height: 2000, refreshHz: 144 },
  { label: '2560×1600 @ 120Hz（16:10 旗舰平板）', width: 2560, height: 1600, refreshHz: 120 },
  { label: '2880×1800 @ 120Hz（3K 高刷平板）', width: 2880, height: 1800, refreshHz: 120 },
  { label: '1920×1200 @ 60Hz（FHD+ 通用）', width: 1920, height: 1200, refreshHz: 60 },
]

const ENCODER_LABELS: Record<string, string> = {
  auto: '自动（优先硬件编码）',
  h264_nvenc: 'NVIDIA NVENC H.264（推荐）',
  h264_amf: 'AMD AMF H.264',
  h264_qsv: 'Intel QuickSync H.264',
  libx264: 'CPU libx264（通用兜底）',
  hevc_nvenc: 'NVIDIA NVENC H.265（推荐）',
  hevc_amf: 'AMD AMF H.265',
  hevc_qsv: 'Intel QuickSync H.265',
  libx265: 'CPU libx265（软件兜底）',
}

function isHevcEncoder(name: string): boolean {
  return name.startsWith('hevc_') || name === 'libx265'
}

const DISPLAY_PREFS_KEY = 'uphone.display.prefs.v1'
const AUTO_VIRTUAL_MONITOR_ID = 'auto-virtual'

interface StoredDisplayPrefs {
  serial?: string
  fps?: number
  maxWidth?: number
  bitRate?: number
  encoder?: string
  captureMode?: string
  videoCodec?: 'h264' | 'hevc'
  chroma?: '420' | '444'
  sharpen?: 'off' | 'mild' | 'strong'
  touchEnabled?: boolean
  autoOpenTablet?: boolean
  autoManageVirtual?: boolean
}

function loadDisplayPrefs(): StoredDisplayPrefs {
  if (typeof window === 'undefined') return {}
  try {
    const raw = window.localStorage.getItem(DISPLAY_PREFS_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as StoredDisplayPrefs
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

function saveDisplayPrefs(prefs: StoredDisplayPrefs): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(DISPLAY_PREFS_KEY, JSON.stringify(prefs))
  } catch {
    // 忽略隐私模式或配额限制
  }
}

function isLikelyTablet(device: DeviceInfo): boolean {
  const name = `${device.brand || ''} ${device.model || ''}`.toLowerCase()
  if (/\b(tb\d|pad|tab|sm-[tx]|lenovo\s*tb|xiaomi\s*pad|matepad)\b/i.test(name)) {
    return true
  }
  const w = device.resolution?.width ?? 0
  const h = device.resolution?.height ?? 0
  const longSide = Math.max(w, h)
  const shortSide = Math.min(w, h)
  return longSide >= 1920 && shortSide >= 1200 && shortSide / Math.max(1, longSide) >= 0.58
}

function chooseDefaultDevice(devices: DeviceInfo[], savedSerial: string): string {
  if (savedSerial && devices.some(d => d.serial === savedSerial)) return savedSerial
  const tablet = devices.find(isLikelyTablet)
  if (tablet) return tablet.serial
  return devices[0]?.serial ?? ''
}

function chooseDefaultMonitor(
  monitors: DisplayMonitorInfo[],
  hasCollapsedVirtual: boolean,
): string {
  const virtualMon = monitors.find(item => item.isVirtual)
  if (virtualMon) return virtualMon.id
  if (hasCollapsedVirtual) return AUTO_VIRTUAL_MONITOR_ID
  const secondary = monitors.find(item => !item.primary)
  if (secondary) return secondary.id
  return monitors[0]?.id ?? ''
}

export function ExtendDisplayPanel({
  devices,
  backendOnline,
  onRefreshDevices,
  onSessionActiveChange,
}: ExtendDisplayPanelProps) {
  const [overview, setOverview] = useState<DisplayOverview | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null)

  const initialPrefs = useMemo(() => loadDisplayPrefs(), [])

  const [selectedMonitorId, setSelectedMonitorId] = useState('')
  const [selectedSerial, setSelectedSerial] = useState(() => initialPrefs.serial ?? '')
  const [fps, setFps] = useState(() => initialPrefs.fps ?? 60)
  const [maxWidth, setMaxWidth] = useState(() => initialPrefs.maxWidth ?? 1920)
  const [bitRate, setBitRate] = useState(() => initialPrefs.bitRate ?? 20_000_000)
  const [encoder, setEncoder] = useState(() => initialPrefs.encoder ?? 'auto')
  const [captureMode, setCaptureMode] = useState(() => initialPrefs.captureMode ?? 'auto')
  const [videoCodec, setVideoCodec] = useState<'h264' | 'hevc'>(
    () => initialPrefs.videoCodec ?? 'hevc',
  )
  const [chroma, setChroma] = useState<'420' | '444'>(() => initialPrefs.chroma ?? '420')
  const [sharpen, setSharpen] = useState<'off' | 'mild' | 'strong'>(
    () => initialPrefs.sharpen ?? 'mild',
  )
  const [touchEnabled, setTouchEnabled] = useState(() => initialPrefs.touchEnabled ?? true)
  const [autoOpenTablet, setAutoOpenTablet] = useState(() => initialPrefs.autoOpenTablet ?? true)
  const [autoManageVirtual, setAutoManageVirtual] = useState(
    () => initialPrefs.autoManageVirtual ?? true,
  )
  const [autoStartEnabled, setAutoStartEnabled] = useState(false)
  const [autoStartSerial, setAutoStartSerial] = useState('')
  const [autoStartSynced, setAutoStartSynced] = useState(false)

  const [showVddGuide, setShowVddGuide] = useState(false)
  const [vddWidth, setVddWidth] = useState(2560)
  const [vddHeight, setVddHeight] = useState(1600)
  const [vddRefreshHz, setVddRefreshHz] = useState(120)
  const [vddConfig, setVddConfig] = useState<VddConfigResult | null>(null)
  const [showPreviewModal, setShowPreviewModal] = useState(false)

  const onlineDevices = useMemo(
    () => devices.filter(device => device.usbState === 'device'),
    [devices],
  )

  const loadOverview = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const data = await api.displayMonitors()
      setOverview(data)
      onSessionActiveChange?.(Boolean(data.session?.active))
      const hasCollapsedVirtual = Boolean(
        data.virtualDisplay?.hasVirtualAdapter && !data.virtualDisplay?.hasActiveVirtualMonitor,
      )
      setSelectedMonitorId(prev => {
        if (prev === AUTO_VIRTUAL_MONITOR_ID) {
          const activeVirt = data.monitors.find(m => m.isVirtual)
          if (activeVirt) return activeVirt.id
          if (hasCollapsedVirtual) return AUTO_VIRTUAL_MONITOR_ID
        }
        if (prev && data.monitors.some(m => m.id === prev)) return prev
        if (data.session?.monitor?.id && data.monitors.some(m => m.id === data.session.monitor?.id)) {
          return data.session.monitor.id
        }
        return chooseDefaultMonitor(data.monitors, hasCollapsedVirtual)
      })
      if (data.session?.active) {
        setTouchEnabled(Boolean(data.session.touchEnabled))
        if (
          data.session.sharpen === 'off' ||
          data.session.sharpen === 'mild' ||
          data.session.sharpen === 'strong'
        ) {
          setSharpen(data.session.sharpen)
        }
        if (data.session.serial) {
          setSelectedSerial(data.session.serial)
        }
      }
      if (data.autoStart && !autoStartSynced) {
        setAutoStartEnabled(Boolean(data.autoStart.enabled))
        setAutoStartSerial(data.autoStart.serial || '')
        setAutoStartSynced(true)
      }
    } catch (err) {
      if (!silent) {
        setFeedback({ ok: false, text: errorMessage(err) })
      }
    } finally {
      if (!silent) setLoading(false)
    }
  }, [onSessionActiveChange, autoStartSynced])

  useEffect(() => {
    void loadOverview(false)
    const timer = window.setInterval(() => void loadOverview(true), 2500)
    return () => window.clearInterval(timer)
  }, [loadOverview])

  useEffect(() => {
    setSelectedSerial(prev => {
      if (prev && onlineDevices.some(d => d.serial === prev)) return prev
      return chooseDefaultDevice(onlineDevices, initialPrefs.serial ?? '')
    })
  }, [onlineDevices, initialPrefs.serial])

  useEffect(() => {
    saveDisplayPrefs({
      serial: selectedSerial || undefined,
      fps,
      maxWidth,
      bitRate,
      encoder,
      captureMode,
      videoCodec,
      chroma,
      sharpen,
      touchEnabled,
      autoOpenTablet,
      autoManageVirtual,
    })
  }, [
    selectedSerial,
    fps,
    maxWidth,
    bitRate,
    encoder,
    captureMode,
    videoCodec,
    chroma,
    sharpen,
    touchEnabled,
    autoOpenTablet,
    autoManageVirtual,
  ])

  useEffect(() => {
    if (!backendOnline) return
    void api.displayAutoManage(autoManageVirtual).catch(() => {
      // 静默忽略启动瞬间的网络抖动
    })
  }, [backendOnline, autoManageVirtual])

  // 仅同步帧率/码率/画质/触控等参数到后端；绝不因拔掉平板导致下拉框切到手机而静默改写 autoStartSerial！
  useEffect(() => {
    if (!backendOnline || !autoStartSynced || !autoStartEnabled || !autoStartSerial) return
    void api
      .displayAutoStart({
        enabled: true,
        openTablet: autoOpenTablet,
        fps,
        maxWidth,
        bitRate,
        encoder,
        captureMode,
        videoCodec,
        chroma,
        sharpen,
        touchEnabled,
      })
      .catch(() => {
        // 静默忽略瞬时网络抖动
      })
  }, [
    backendOnline,
    autoStartSynced,
    autoStartEnabled,
    autoStartSerial,
    autoOpenTablet,
    fps,
    maxWidth,
    bitRate,
    encoder,
    captureMode,
    videoCodec,
    chroma,
    sharpen,
    touchEnabled,
  ])

  const loadVddSnippet = useCallback(async (w: number, h: number, hz: number) => {
    try {
      const data = await api.displayVddConfig(w, h, hz)
      setVddConfig(data)
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }, [])

  useEffect(() => {
    if (showVddGuide) {
      void loadVddSnippet(vddWidth, vddHeight, vddRefreshHz)
    }
  }, [showVddGuide, vddWidth, vddHeight, vddRefreshHz, loadVddSnippet])

  useEffect(() => {
    if (!showPreviewModal) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setShowPreviewModal(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [showPreviewModal])

  const session = overview?.session ?? null
  const monitors = overview?.monitors ?? []
  const virtualDisplay = overview?.virtualDisplay ?? null
  const encoders = overview?.encoders ?? []
  const hasHevcEncoder = encoders.some(isHevcEncoder)
  const visibleEncoders = encoders.filter(item =>
    videoCodec === 'hevc' ? isHevcEncoder(item) : !isHevcEncoder(item),
  )

  useEffect(() => {
    if (encoders.length > 0 && !hasHevcEncoder && videoCodec === 'hevc') {
      setVideoCodec('h264')
      setEncoder('auto')
    }
  }, [encoders.length, hasHevcEncoder, videoCodec])
  const hasCollapsedVirtual = Boolean(
    virtualDisplay?.hasVirtualAdapter && !virtualDisplay?.hasActiveVirtualMonitor,
  )
  const selectedMonitor = monitors.find(item => item.id === selectedMonitorId) ?? null
  const isAutoVirtualSelected = selectedMonitorId === AUTO_VIRTUAL_MONITOR_ID && hasCollapsedVirtual

  const handleStart = async () => {
    if (!selectedMonitorId || busy) return
    setBusy('start')
    setFeedback(null)
    try {
      const nextSession = await api.displayStart({
        monitorId: selectedMonitorId,
        serial: selectedSerial || null,
        fps,
        maxWidth,
        bitRate,
        encoder,
        captureMode,
        videoCodec,
        chroma,
        sharpen,
        touchEnabled,
        autoManageVirtual,
      })
      setOverview(prev => (prev ? { ...prev, session: nextSession } : prev))
      if (nextSession.monitor?.id) {
        setSelectedMonitorId(nextSession.monitor.id)
      }
      onSessionActiveChange?.(Boolean(nextSession.active))

      if (autoOpenTablet && selectedSerial) {
        try {
          const opened = await api.displayOpenTablet(selectedSerial)
          setFeedback({
            ok: true,
            text:
              opened.mode === 'native_app'
                ? `有线副屏已启动，并已在设备 ${opened.serial} 上自动拉起原生全屏端`
                : `有线副屏已启动，并已在设备 ${opened.serial} 上拉起浏览器`,
          })
        } catch (openErr) {
          setFeedback({
            ok: true,
            text: `有线副屏已启动，但自动唤起平板失败（${errorMessage(openErr)}），请手动点击「一键在平板打开全屏副屏」`,
          })
        }
      } else {
        setFeedback({
          ok: true,
          text: nextSession.reverseActive
            ? '有线副屏已启动，USB 反向隧道已建立，点击「一键在平板打开」即可全屏显示'
            : '副屏推流已启动（未绑定 USB 设备，可复制链接或点击本机预览测试）',
        })
      }
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    } finally {
      setBusy(null)
      void loadOverview(true)
    }
  }

  const handleStop = async () => {
    if (busy) return
    setBusy('stop')
    setFeedback(null)
    try {
      const nextSession = await api.displayStop()
      setOverview(prev => (prev ? { ...prev, session: nextSession } : prev))
      onSessionActiveChange?.(false)
      setShowPreviewModal(false)
      setFeedback({
        ok: true,
        text: autoManageVirtual
          ? '已停止有线副屏、清理 USB 隧道并自动收起虚拟副屏（已切回单屏防丢鼠标）'
          : '已停止有线副屏并清理 USB 隧道',
      })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    } finally {
      setBusy(null)
      void loadOverview(true)
    }
  }

  const handleToggleVirtualDisplay = async (nextActive: boolean) => {
    if (busy) return
    setBusy('virtual')
    setFeedback(null)
    try {
      const data = await api.displayVirtualToggle(nextActive)
      setOverview(data.overview)
      onSessionActiveChange?.(Boolean(data.overview.session?.active))
      if (nextActive) {
        const virt = data.overview.monitors.find(item => item.isVirtual)
        if (virt) setSelectedMonitorId(virt.id)
      } else {
        setSelectedMonitorId(
          data.overview.virtualDisplay?.hasVirtualAdapter
            ? AUTO_VIRTUAL_MONITOR_ID
            : (data.overview.monitors[0]?.id ?? ''),
        )
      }
      setFeedback({ ok: true, text: data.result.message })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    } finally {
      setBusy(null)
    }
  }

  const handleToggleAutoManage = async (next: boolean) => {
    setAutoManageVirtual(next)
    try {
      await api.displayAutoManage(next)
      setFeedback({
        ok: true,
        text: next
          ? '已开启按需自动管理：未启动、停止、拔线或关闭应用时自动收起虚拟副屏'
          : '已关闭自动收起：虚拟副屏将保持你手动设置的展开/收起状态',
      })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const handleToggleAutoStart = async (next: boolean) => {
    const targetSerial = next ? (selectedSerial || autoStartSerial) : autoStartSerial
    if (next && !targetSerial) {
      setFeedback({
        ok: false,
        text: '请先插上并在上方下拉框选中目标 Android 平板，再开启「插线即自动启动副屏」',
      })
      return
    }
    setAutoStartEnabled(next)
    if (next && targetSerial) {
      setAutoStartSerial(targetSerial)
    }
    try {
      const saved = await api.displayAutoStart({
        enabled: next,
        ...(next && targetSerial ? { serial: targetSerial } : {}),
        openTablet: autoOpenTablet,
        fps,
        maxWidth,
        bitRate,
        encoder,
        captureMode,
        videoCodec,
        chroma,
        sharpen,
        touchEnabled,
      })
      setAutoStartEnabled(saved.enabled)
      setAutoStartSerial(saved.serial)
      setAutoStartSynced(true)
      setFeedback({
        ok: true,
        text: saved.enabled
          ? `已开启即插即用（锁定平板 ${saved.serial}）：拔线不丢失绑定，下次插线或打开软件自动启动副屏`
          : '已关闭插线自动开启副屏',
      })
    } catch (err) {
      setAutoStartEnabled(!next)
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const handleRebindAutoStartSerial = async () => {
    if (!selectedSerial) return
    try {
      const saved = await api.displayAutoStart({
        enabled: true,
        serial: selectedSerial,
        openTablet: autoOpenTablet,
        fps,
        maxWidth,
        bitRate,
        encoder,
        captureMode,
        videoCodec,
        chroma,
        sharpen,
        touchEnabled,
      })
      setAutoStartEnabled(saved.enabled)
      setAutoStartSerial(saved.serial)
      setFeedback({
        ok: true,
        text: `已将即插即用绑定设备切换为 ${saved.serial}`,
      })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const handleOpenTablet = async () => {
    if (busy || !session?.active) return
    const target = selectedSerial || session.serial || ''
    if (!target) {
      setFeedback({ ok: false, text: '请先选择一台已通过 USB 连接并授权的 Android 平板' })
      return
    }
    setBusy('open')
    setFeedback(null)
    try {
      const res = await api.displayOpenTablet(target)
      setFeedback({
        ok: true,
        text:
          res.mode === 'native_app'
            ? `已在设备 ${res.serial} 上拉起原生沉浸全屏端（无地址栏、自动横屏防息屏）`
            : `已在设备 ${res.serial} 上拉起浏览器，点顶部小横条即可全屏显示`,
      })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    } finally {
      setBusy(null)
      void loadOverview(true)
    }
  }

  const handleChangeVideoCodec = (next: 'h264' | 'hevc') => {
    setVideoCodec(next)
    // 切换编码族时把具体编码器复位为自动，避免混用 h264/hevc 编码器名
    if (encoder !== 'auto') {
      const encoderMatches = next === 'hevc' ? isHevcEncoder(encoder) : !isHevcEncoder(encoder)
      if (!encoderMatches) {
        setEncoder('auto')
      }
    }
  }

  const handleChangeSharpen = async (next: 'off' | 'mild' | 'strong') => {
    setSharpen(next)
    if (!session?.active) return
    try {
      const updated = await api.displaySharpen(next)
      setOverview(prev => (prev ? { ...prev, session: updated } : prev))
      setFeedback({
        ok: true,
        text:
          next === 'off'
            ? '已关闭平板文字锐化（实时生效）'
            : next === 'mild'
              ? '已切换为轻度文字锐化（实时生效，无需重启副屏）'
              : '已切换为强力文字锐化（实时生效，无需重启副屏）',
      })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const handleToggleTouch = async (next: boolean) => {
    setTouchEnabled(next)
    if (!session?.active) return
    try {
      const updated = await api.displayTouch(next)
      setOverview(prev => (prev ? { ...prev, session: updated } : prev))
      setFeedback({
        ok: true,
        text: next ? '已开启平板触控反控电脑鼠标' : '已关闭平板触控反控（仅观看防误触）',
      })
    } catch (err) {
      setTouchEnabled(!next)
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const handleCopyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setFeedback({ ok: true, text: `已复制${label}` })
    } catch {
      setFeedback({ ok: false, text: `无法自动写入剪贴板，请手动选中复制${label}` })
    }
  }

  return (
    <div className="mx-auto w-full max-w-[1600px] space-y-4 px-4 py-4">
      {/* 顶部运行状态概览条 */}
      <section className="panel flex flex-wrap items-center gap-3 p-4">
        <div className="flex items-center gap-3">
          <div
            className={`flex h-10 w-10 items-center justify-center rounded-xl ring-1 ${
              session?.active
                ? 'bg-emerald-400/15 text-emerald-300 ring-emerald-400/35'
                : 'bg-cyan-400/10 text-cyan-300 ring-cyan-400/25'
            }`}
          >
            <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5" aria-hidden="true">
              <rect x="2.5" y="4.5" width="13" height="10" rx="1.8" stroke="currentColor" strokeWidth="1.6" />
              <rect x="13.5" y="10.5" width="8" height="9" rx="1.6" fill="#0b1421" stroke="currentColor" strokeWidth="1.6" />
              <path d="M6.5 18h4.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            </svg>
          </div>
          <div>
            <h2 className="text-sm font-semibold text-slate-100">USB 有线扩展副屏（PC → Android 平板）</h2>
            <p className="mt-0.5 text-[11px] text-slate-400">
              电脑抓屏硬件编码经 <span className="font-mono text-cyan-300">adb reverse</span> USB 隧道直连平板，优先自动拉起原生沉浸全屏端（支持浏览器兜底），不走 Wi-Fi。
            </p>
          </div>
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-2 text-[11px]">
          <span className="rounded-md border border-white/10 bg-white/[0.03] px-2.5 py-1 text-slate-300">
            状态：
            <span className={session?.active ? 'font-semibold text-emerald-300' : 'text-slate-400'}>
              {session?.active ? '推流运行中' : '未启动'}
            </span>
          </span>
          <span className="rounded-md border border-white/10 bg-white/[0.03] px-2.5 py-1 text-slate-300">
            FFmpeg：
            <span className={overview?.ffmpegAvailable ? 'text-emerald-300' : 'text-rose-300'}>
              {overview?.ffmpegAvailable ? '就绪' : '未检测到'}
            </span>
          </span>
          {session?.active && (
            <>
              <span className="rounded-md border border-cyan-400/25 bg-cyan-400/10 px-2.5 py-1 font-mono text-cyan-200">
                {session.fps.toFixed(0)} FPS · {session.outputResolution.width}×{session.outputResolution.height}
              </span>
              <span className="rounded-md border border-white/10 bg-white/[0.03] px-2.5 py-1 font-mono text-slate-300">
                {(session.videoCodecUsed || 'h264').toUpperCase()} {session.chromaUsed || '420'} ·{' '}
                {session.encoderUsed || '—'} / {session.captureUsed || '—'}
              </span>
              <span className="rounded-md border border-white/10 bg-white/[0.03] px-2.5 py-1 text-slate-300">
                已连平板 <span className="font-mono text-cyan-300">{session.clients}</span>
              </span>
            </>
          )}
          <button
            type="button"
            className="btn"
            disabled={!backendOnline || loading}
            onClick={() => {
              onRefreshDevices()
              void loadOverview(false)
            }}
          >
            刷新显示器
          </button>
        </div>
      </section>

      {virtualDisplay && (
        <section
          className={`flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3 text-xs ${
            virtualDisplay.hasActiveVirtualMonitor
              ? 'border-emerald-400/30 bg-emerald-500/10 text-emerald-200'
              : virtualDisplay.hasVirtualAdapter
                ? 'border-cyan-400/30 bg-cyan-500/10 text-cyan-100'
                : 'border-amber-400/30 bg-amber-400/10 text-amber-100'
          }`}
        >
          <span
            className={`inline-block h-2 w-2 shrink-0 rounded-full ${
              virtualDisplay.hasActiveVirtualMonitor
                ? 'bg-emerald-400'
                : virtualDisplay.hasVirtualAdapter
                  ? 'bg-cyan-400'
                  : 'bg-amber-400'
            }`}
          />
          <div className="min-w-0 flex-1">
            <p className="font-medium">
              虚拟扩展屏状态：当前活动显示器 {virtualDisplay.activeMonitorCount} 块
              {virtualDisplay.hasActiveVirtualMonitor
                ? '（虚拟副屏已展开，可直接拖拽窗口扩展工作）'
                : virtualDisplay.hasVirtualAdapter
                  ? '（虚拟副屏已收起 · 单屏防丢鼠标模式，启动副屏时将自动展开）'
                  : '（尚未安装虚拟显示器驱动，可先选主屏体验，或按指引安装开源 Virtual Display Driver）'}
            </p>
            <p className="mt-0.5 text-[11px] opacity-85">{virtualDisplay.recommendedAction}</p>
          </div>
          {virtualDisplay.hasVirtualAdapter && (
            <button
              type="button"
              className={
                virtualDisplay.hasActiveVirtualMonitor
                  ? 'btn shrink-0 border-amber-400/40 bg-amber-500/15 text-amber-100 hover:bg-amber-500/25'
                  : 'btn shrink-0 border-cyan-400/40 bg-cyan-500/15 text-cyan-100 hover:bg-cyan-500/25'
              }
              disabled={!backendOnline || busy !== null}
              onClick={() => void handleToggleVirtualDisplay(!virtualDisplay.hasActiveVirtualMonitor)}
            >
              {busy === 'virtual'
                ? '切换中…'
                : virtualDisplay.hasActiveVirtualMonitor
                  ? '收起虚拟屏（切回单屏）'
                  : '手动展开虚拟屏'}
            </button>
          )}
          <button
            type="button"
            className="btn shrink-0"
            onClick={() => setShowVddGuide(prev => !prev)}
          >
            {showVddGuide ? '收起虚拟屏配置指引' : '虚拟副屏驱动与分辨率指引'}
          </button>
        </section>
      )}

      {showVddGuide && (
        <section className="panel space-y-3 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                开源虚拟显示器驱动（Virtual Display Driver）配置助手
              </h3>
              <p className="mt-0.5 text-[11px] text-slate-500">
                安装后可在 Windows「显示设置」里真正扩展出一块与平板原生比例一致的独立副屏。
              </p>
            </div>
            {virtualDisplay && virtualDisplay.adapters.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {virtualDisplay.adapters.map((adapter, idx) => {
                  const label =
                    typeof adapter === 'string'
                      ? adapter
                      : adapter.provider
                        ? `${adapter.name}（${adapter.provider}）`
                        : adapter.name
                  return (
                    <span
                      key={`${label}-${idx}`}
                      className="rounded border border-cyan-400/25 bg-cyan-400/10 px-2 py-0.5 text-[10px] text-cyan-200"
                    >
                      已检测到：{label}
                    </span>
                  )
                })}
              </div>
            )}
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <div className="space-y-2 rounded-lg border border-white/5 bg-white/[0.02] p-3">
              <p className="text-[11px] font-semibold text-slate-300">启用步骤</p>
              <ol className="space-y-1.5 text-[11px] leading-relaxed text-slate-400">
                {(vddConfig?.guideSteps ?? [
                  '安装开源 Virtual Display Driver（MikeTheTech/Virtual-Display-Driver）或启用本机已有虚拟显示适配器。',
                  '将右侧平板自定义分辨率 XML 片段写入 vdd_settings.xml 并重载驱动。',
                  '按 Win + P 选择「扩展」，在系统显示设置中排列主屏与虚拟副屏位置。',
                  '回到本页点击「刷新显示器」，选中虚拟副屏并点击「启动有线副屏」。',
                ]).map((step, index) => (
                  <li key={index}>
                    <span className="mr-1.5 font-mono text-cyan-300">{index + 1}.</span>
                    {step}
                  </li>
                ))}
              </ol>
            </div>

            <div className="space-y-2 rounded-lg border border-white/5 bg-white/[0.02] p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] font-semibold text-slate-300">平板原生分辨率预设</span>
                <div className="flex flex-wrap gap-1">
                  {VDD_PRESETS.map(preset => (
                    <button
                      key={preset.label}
                      type="button"
                      className="rounded border border-white/10 bg-white/[0.03] px-2 py-0.5 text-[10px] text-slate-300 hover:border-cyan-400/40 hover:text-cyan-200"
                      onClick={() => {
                        setVddWidth(preset.width)
                        setVddHeight(preset.height)
                        setVddRefreshHz(preset.refreshHz)
                      }}
                    >
                      {preset.width}×{preset.height}@{preset.refreshHz}
                    </button>
                  ))}
                </div>
              </div>

              <div className="grid grid-cols-3 gap-2">
                <label className="text-[10px] text-slate-500">
                  宽（px）
                  <input
                    type="number"
                    min={640}
                    max={7680}
                    step={2}
                    className="field mt-1 py-1 text-xs"
                    value={vddWidth}
                    onChange={event => setVddWidth(Number(event.target.value) || 1920)}
                  />
                </label>
                <label className="text-[10px] text-slate-500">
                  高（px）
                  <input
                    type="number"
                    min={480}
                    max={4320}
                    step={2}
                    className="field mt-1 py-1 text-xs"
                    value={vddHeight}
                    onChange={event => setVddHeight(Number(event.target.value) || 1200)}
                  />
                </label>
                <label className="text-[10px] text-slate-500">
                  刷新率（Hz）
                  <input
                    type="number"
                    min={30}
                    max={240}
                    className="field mt-1 py-1 text-xs"
                    value={vddRefreshHz}
                    onChange={event => setVddRefreshHz(Number(event.target.value) || 60)}
                  />
                </label>
              </div>

              {vddConfig && (
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <span className="text-[10px] text-slate-500">vdd_settings.xml 片段</span>
                    <button
                      type="button"
                      className="btn px-2 py-0.5 text-[10px]"
                      onClick={() => void handleCopyText(vddConfig.xmlSnippet, '分辨率 XML 配置')}
                    >
                      复制 XML
                    </button>
                  </div>
                  <pre className="max-h-32 overflow-auto rounded-md border border-white/10 bg-[#050911] p-2 font-mono text-[10px] text-cyan-200">
                    {vddConfig.xmlSnippet}
                  </pre>
                </div>
              )}
            </div>
          </div>
        </section>
      )}

      {/* 主操作区：左显示器选择 + 右推流与平板控制 */}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_440px]">
        <section className="panel space-y-3 p-4">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              第一步：选择要投送到平板的电脑显示器
            </h3>
            <span className="font-mono text-[10px] text-slate-500">{monitors.length} 块活动屏幕</span>
          </div>

          {loading && monitors.length === 0 ? (
            <div className="flex items-center justify-center py-12 text-xs text-slate-500">
              正在枚举本机显示器…
            </div>
          ) : monitors.length === 0 ? (
            <div className="rounded-lg border border-dashed border-white/10 px-4 py-10 text-center text-xs text-slate-500">
              未获取到活动显示器，请确认后端已在线并点击「刷新显示器」。
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              {monitors.map(monitor => {
                const selected = monitor.id === selectedMonitorId
                const isStreaming = session?.active && session.monitor?.id === monitor.id
                return (
                  <button
                    key={monitor.id}
                    type="button"
                    onClick={() => setSelectedMonitorId(monitor.id)}
                    className={`rounded-xl border p-3.5 text-left transition ${
                      selected
                        ? 'border-cyan-400/50 bg-cyan-400/[0.08] ring-1 ring-cyan-400/35'
                        : 'border-white/10 bg-white/[0.02] hover:border-white/20 hover:bg-white/[0.04]'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="truncate text-sm font-semibold text-slate-100">
                          {monitor.friendlyName || monitor.deviceName}
                        </p>
                        <p className="mt-0.5 truncate font-mono text-[11px] text-slate-500">
                          {monitor.deviceName} · #{monitor.index}
                        </p>
                      </div>
                      <div className="flex shrink-0 flex-wrap gap-1">
                        {monitor.isVirtual && (
                          <span className="rounded border border-emerald-400/35 bg-emerald-400/10 px-1.5 py-0.5 text-[10px] text-emerald-300">
                            虚拟副屏
                          </span>
                        )}
                        {monitor.primary && (
                          <span className="rounded border border-sky-400/35 bg-sky-400/10 px-1.5 py-0.5 text-[10px] text-sky-300">
                            主屏
                          </span>
                        )}
                        {isStreaming && (
                          <span className="rounded border border-cyan-400/40 bg-cyan-400/20 px-1.5 py-0.5 text-[10px] text-cyan-200">
                            投送中
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="mt-3 grid grid-cols-3 gap-2 rounded-lg border border-white/5 bg-black/25 px-2.5 py-2 font-mono text-[11px]">
                      <div>
                        <span className="block text-[9px] text-slate-500">物理分辨率</span>
                        <span className="text-slate-200">
                          {monitor.bounds.width}×{monitor.bounds.height}
                        </span>
                      </div>
                      <div>
                        <span className="block text-[9px] text-slate-500">刷新率 / 缩放</span>
                        <span className="text-cyan-300">
                          {monitor.refreshHz}Hz · {monitor.scalePercent}%
                        </span>
                      </div>
                      <div>
                        <span className="block text-[9px] text-slate-500">桌面坐标</span>
                        <span className="text-slate-400">
                          ({monitor.bounds.x}, {monitor.bounds.y})
                        </span>
                      </div>
                    </div>

                    {monitor.adapterName && (
                      <p className="mt-2 truncate text-[10px] text-slate-500" title={monitor.adapterName}>
                        显卡：{monitor.adapterName}
                      </p>
                    )}
                  </button>
                )
              })}
              {hasCollapsedVirtual && (
                <button
                  type="button"
                  onClick={() => setSelectedMonitorId(AUTO_VIRTUAL_MONITOR_ID)}
                  className={`rounded-xl border border-dashed p-3.5 text-left transition ${
                    isAutoVirtualSelected
                      ? 'border-cyan-400/60 bg-cyan-400/[0.1] ring-1 ring-cyan-400/35'
                      : 'border-white/15 bg-white/[0.02] hover:border-cyan-400/35 hover:bg-white/[0.04]'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="truncate text-sm font-semibold text-slate-100">
                        虚拟扩展副屏（按需自动展开）
                      </p>
                      <p className="mt-0.5 truncate font-mono text-[11px] text-slate-500">
                        当前已收起 · 保持单屏不丢鼠标
                      </p>
                    </div>
                    <span className="shrink-0 rounded border border-cyan-400/35 bg-cyan-400/15 px-1.5 py-0.5 text-[10px] text-cyan-200">
                      推荐
                    </span>
                  </div>
                  <p className="mt-3 rounded-lg border border-white/5 bg-black/25 px-2.5 py-2 text-[11px] leading-relaxed text-slate-300">
                    点击右侧「启动有线副屏」时自动展开虚拟显示器（保留上次设好的分辨率与 144Hz 刷新率），停止、拔线或退出应用时自动收起。
                  </p>
                </button>
              )}
            </div>
          )}

          {selectedMonitor && selectedMonitor.primary && !virtualDisplay?.hasActiveVirtualMonitor && (
            <p className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2 text-[11px] text-slate-400">
              {hasCollapsedVirtual
                ? '提示：当前选中的是电脑主屏（镜像模式）；如需独立双屏，可直接点选上方「虚拟扩展副屏（按需自动展开）」。'
                : '提示：当前选中的是电脑主屏（镜像模式，适合先验证 USB 有线延迟与平板触控）；开启虚拟扩展屏后切换到虚拟副屏即可实现独立双屏工作。'}
            </p>
          )}
        </section>

        {/* 右侧：USB 隧道参数与启停控制 */}
        <section className="panel space-y-4 p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            第二步：配置参数并启动 USB 有线副屏
          </h3>

          <div className="space-y-3 text-xs">
            <label className="block">
              <span className="text-[11px] text-slate-400">目标 USB 平板（自动建 adb reverse 隧道）</span>
              <select
                className="field mt-1 py-2 text-xs"
                value={selectedSerial}
                onChange={event => setSelectedSerial(event.target.value)}
              >
                <option value="">不绑定 ADB 设备（仅本机预览 / 手动输入链接）</option>
                {onlineDevices.map(device => (
                  <option key={device.serial} value={device.serial}>
                    {device.brand ? `${device.brand} ` : ''}
                    {device.model || device.serial}（{device.serial}）
                  </option>
                ))}
              </select>
            </label>

            <div className="grid grid-cols-2 gap-2.5">
              <label className="block">
                <span className="text-[11px] text-slate-400">目标帧率</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={fps}
                  onChange={event => setFps(Number(event.target.value))}
                >
                  <option value={144}>144 FPS（极限高刷）</option>
                  <option value={120}>120 FPS（高刷丝滑）</option>
                  <option value={90}>90 FPS（高刷均衡）</option>
                  <option value={60}>60 FPS（推荐办公）</option>
                  <option value={30}>30 FPS（低负载省电）</option>
                </select>
              </label>

              <label className="block">
                <span className="text-[11px] text-slate-400">输出最大宽度</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={maxWidth}
                  onChange={event => setMaxWidth(Number(event.target.value))}
                >
                  <option value={0}>原画（按副屏物理分辨率）</option>
                  <option value={2560}>2560 px（2K 锐利文字）</option>
                  <option value={1920}>1920 px（1080P+ 均衡）</option>
                  <option value={1600}>1600 px（极速低延迟）</option>
                  <option value={1280}>1280 px（轻量）</option>
                </select>
              </label>

              <label className="block">
                <span className="text-[11px] text-slate-400">视频码率</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={bitRate}
                  onChange={event => setBitRate(Number(event.target.value))}
                >
                  <option value={6_000_000}>6 Mbps</option>
                  <option value={12_000_000}>12 Mbps</option>
                  <option value={20_000_000}>20 Mbps（推荐·高清晰文字）</option>
                  <option value={30_000_000}>30 Mbps（120Hz+ 锐利近无损）</option>
                  <option value={40_000_000}>40 Mbps（144Hz 极限画质）</option>
                </select>
              </label>

              <label className="block">
                <span className="text-[11px] text-slate-400">视频编码格式</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={videoCodec}
                  onChange={event =>
                    handleChangeVideoCodec(event.target.value === 'hevc' ? 'hevc' : 'h264')
                  }
                >
                  <option value="hevc" disabled={encoders.length > 0 && !hasHevcEncoder}>
                    H.265 / HEVC（推荐·同等码率文字更锐利）
                  </option>
                  <option value="h264">H.264 / AVC（极致兼容低延迟）</option>
                </select>
              </label>

              <label className="block">
                <span className="text-[11px] text-slate-400">色彩采样（清晰模式）</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={chroma}
                  onChange={event => setChroma(event.target.value === '444' ? '444' : '420')}
                >
                  <option value="420">4:2:0 标准（全硬件 144Hz 推荐）</option>
                  <option value="444">4:4:4 无损色度（红蓝小字清晰·实验）</option>
                </select>
              </label>

              <label className="block">
                <span className="text-[11px] text-slate-400">文字锐化（平板 GPU 实时）</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={sharpen}
                  onChange={event =>
                    void handleChangeSharpen(
                      event.target.value === 'strong'
                        ? 'strong'
                        : event.target.value === 'mild'
                          ? 'mild'
                          : 'off',
                    )
                  }
                >
                  <option value="mild">轻度锐化（推荐·代码/网页清晰无白边）</option>
                  <option value="strong">强力锐化（小字/表格高对比）</option>
                  <option value="off">关闭（原画直出）</option>
                </select>
              </label>

              <label className="block">
                <span className="text-[11px] text-slate-400">硬件编码器</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={encoder}
                  onChange={event => setEncoder(event.target.value)}
                >
                  <option value="auto">{ENCODER_LABELS.auto}</option>
                  {visibleEncoders.map(item => (
                    <option key={item} value={item}>
                      {ENCODER_LABELS[item] ?? item}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className="text-[11px] text-slate-400">抓屏引擎</span>
                <select
                  className="field mt-1 py-2 text-xs"
                  value={captureMode}
                  onChange={event => setCaptureMode(event.target.value)}
                >
                  <option value="auto">自动（优先 DXGI ddagrab）</option>
                  <option value="ddagrab">DXGI ddagrab（GPU 零拷贝）</option>
                  <option value="gdigrab">GDI gdigrab（兼容兜底）</option>
                </select>
              </label>
            </div>

            {chroma === '444' && (
              <p className="rounded-lg border border-amber-400/25 bg-amber-400/10 px-3 py-2 text-[11px] text-amber-200">
                提示：4:4:4 模式可完整保留深色 IDE 中红/蓝色细字边缘，但多数 Android 硬件解码器仅加速 4:2:0；若平板提示不支持或高刷掉帧，建议切回「H.265 + 4:2:0 + 轻度文字锐化」以跑满真 144Hz。
              </p>
            )}

            {selectedMonitor && selectedMonitor.refreshHz > 0 && selectedMonitor.refreshHz < fps && (
              <p className="rounded-lg border border-cyan-400/25 bg-cyan-400/10 px-3 py-2 text-[11px] text-cyan-200">
                提示：当前显示器系统刷新率为 {selectedMonitor.refreshHz}Hz，低于目标 {fps} FPS；请在 Windows「设置 → 系统 → 显示 → 高级显示器」将其切到 {fps}Hz 以跑满真 {fps} 帧。
              </p>
            )}

            {fps >= 90 && (maxWidth === 0 || maxWidth >= 2560) && bitRate <= 12_000_000 && (
              <p className="rounded-lg border border-amber-400/25 bg-amber-400/10 px-3 py-2 text-[11px] text-amber-200">
                建议：当前为高分辨率 + {fps} FPS 高刷模式，将码率提高到 20~30 Mbps 可显著减少文字压缩模糊（USB 带宽完全富裕）。
              </p>
            )}

            <div className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2.5">
              <label className="flex items-center justify-between gap-2">
                <div>
                  <p className="text-xs font-medium text-slate-200">
                    插上常用平板时自动开启有线副屏（即插即用）
                  </p>
                  <p className="text-[10px] text-slate-500">
                    {autoStartEnabled && autoStartSerial
                      ? `已锁定绑定 ${autoStartSerial}：插线或打开软件时自动展开副屏并推流，拔线自动收起回单屏。`
                      : '记住当前选中的平板与帧率/码率，插上 USB 线或打开软件自动变身副屏。'}
                  </p>
                </div>
                <input
                  type="checkbox"
                  className="h-4 w-4 shrink-0 accent-cyan-400"
                  checked={autoStartEnabled}
                  onChange={event => void handleToggleAutoStart(event.target.checked)}
                />
              </label>
              {autoStartEnabled && autoStartSerial && selectedSerial && selectedSerial !== autoStartSerial && (
                <div className="mt-2 flex items-center justify-between gap-2 border-t border-white/10 pt-2 text-[10px] text-amber-200">
                  <span>
                    当前绑定仍是 <span className="font-mono">{autoStartSerial}</span>（未随下拉框变更）
                  </span>
                  <button
                    type="button"
                    className="btn shrink-0 px-2 py-0.5 text-[10px]"
                    onClick={() => void handleRebindAutoStartSerial()}
                  >
                    改为绑定 {selectedSerial}
                  </button>
                </div>
              )}
            </div>

            <label className="flex items-center justify-between rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2.5">
              <div>
                <p className="text-xs font-medium text-slate-200">按需自动展开 / 收起虚拟副屏（防丢鼠标）</p>
                <p className="text-[10px] text-slate-500">
                  平时保持单屏；启动副屏自动展开，停止、拔掉平板线或关闭应用时自动收起切回单屏。
                </p>
              </div>
              <input
                type="checkbox"
                className="h-4 w-4 accent-cyan-400"
                checked={autoManageVirtual}
                onChange={event => void handleToggleAutoManage(event.target.checked)}
              />
            </label>

            <label className="flex items-center justify-between rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2.5">
              <div>
                <p className="text-xs font-medium text-slate-200">启动或修改参数后自动在平板打开全屏</p>
                <p className="text-[10px] text-slate-500">
                  已绑定 USB 平板时一键完成推流与刷新，无需再次手动点「一键打开」。
                </p>
              </div>
              <input
                type="checkbox"
                className="h-4 w-4 accent-cyan-400"
                checked={autoOpenTablet}
                onChange={event => setAutoOpenTablet(event.target.checked)}
              />
            </label>

            <label className="flex items-center justify-between rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2.5">
              <div>
                <p className="text-xs font-medium text-slate-200">允许平板触控反控电脑鼠标</p>
                <p className="text-[10px] text-slate-500">
                  支持单指点击/拖拽、长按右键、双指滚动；关闭后平板仅作显示防误触。
                </p>
              </div>
              <input
                type="checkbox"
                className="h-4 w-4 accent-cyan-400"
                checked={touchEnabled}
                onChange={event => void handleToggleTouch(event.target.checked)}
              />
            </label>
          </div>

          <div className="flex flex-wrap gap-2 pt-1">
            <button
              type="button"
              className="btn-primary flex-1 py-2"
              disabled={busy !== null || !selectedMonitorId || !backendOnline}
              onClick={() => void handleStart()}
            >
              {busy === 'start' ? '启动中…' : session?.active ? '应用新参数并重启副屏' : '启动有线副屏'}
            </button>
            {session?.active && (
              <button
                type="button"
                className="btn border-rose-400/35 bg-rose-500/10 text-rose-200 hover:border-rose-400/60 hover:bg-rose-500/20"
                disabled={busy !== null}
                onClick={() => void handleStop()}
              >
                {busy === 'stop' ? '停止中…' : '停止副屏'}
              </button>
            )}
          </div>

          {session?.active && (
            <div className="space-y-2.5 rounded-xl border border-cyan-400/25 bg-cyan-400/[0.05] p-3">
              <div className="flex items-center justify-between text-[11px]">
                <span className="font-semibold text-cyan-200">平板全屏连接入口</span>
                <span className="font-mono text-[10px] text-emerald-300">
                  {session.reverseActive ? 'USB 隧道已就绪' : '本机回环模式'}
                </span>
              </div>
              <div className="rounded-lg border border-white/10 bg-[#050911] px-2.5 py-2 font-mono text-[11px] break-all text-slate-300">
                {session.tabletUrl}
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className="btn-primary flex-1"
                  disabled={busy !== null || !(selectedSerial || session.serial)}
                  onClick={() => void handleOpenTablet()}
                >
                  {busy === 'open' ? '拉起中…' : '一键在平板打开全屏副屏'}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => void handleCopyText(session.tabletUrl, '副屏链接')}
                >
                  复制链接
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => setShowPreviewModal(true)}
                >
                  本机预览
                </button>
              </div>
            </div>
          )}

          {session?.lastError && (
            <div className="rounded-lg border border-rose-400/30 bg-rose-500/10 px-3 py-2 text-[11px] text-rose-200">
              最近推流错误：{session.lastError}
            </div>
          )}

          {feedback && (
            <p className={`text-[11px] ${feedback.ok ? 'text-emerald-300' : 'text-rose-300'}`}>
              {feedback.text}
            </p>
          )}
        </section>
      </div>

      {/* 本机内嵌预览弹窗（兼容 Electron 与浏览器，无需弹窗 window.open） */}
      {showPreviewModal && session?.active && session.tabletUrl && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-label="平板副屏本机预览"
          onClick={() => setShowPreviewModal(false)}
        >
          <div
            className="panel flex h-[86vh] w-full max-w-5xl flex-col overflow-hidden p-3"
            onClick={event => event.stopPropagation()}
          >
            <div className="mb-2 flex items-center justify-between gap-2 border-b border-white/5 pb-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">平板副屏本机预览（/tablet）</h3>
                <p className="font-mono text-[10px] text-slate-500">
                  {session.monitor?.friendlyName || session.monitor?.id} · {session.outputResolution.width}×{session.outputResolution.height}
                </p>
              </div>
              <button type="button" className="btn" onClick={() => setShowPreviewModal(false)}>
                关闭预览
              </button>
            </div>
            <iframe
              src={`/tablet?token=${encodeURIComponent(session.token)}`}
              title="平板副屏预览"
              className="min-h-0 flex-1 rounded-lg border border-white/10 bg-black"
            />
          </div>
        </div>
      )}
    </div>
  )
}
