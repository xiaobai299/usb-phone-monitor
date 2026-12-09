import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { errorMessage } from '../lib/format'
import type {
  DeviceInfo,
  DisplayMonitorInfo,
  DisplayOverview,
  VddConfigResult,
} from '../types/api'
import { DisplayTopology } from './DisplayTopology'
import { SegmentedControl, ToggleSwitch } from './ui/Controls'

interface ExtendDisplayPanelProps {
  devices: DeviceInfo[]
  backendOnline: boolean
  onRefreshDevices: () => void
  onSessionActiveChange?: (active: boolean) => void
}

const VDD_PRESETS = [
  { label: '2560×1600 @ 144Hz', width: 2560, height: 1600, refreshHz: 144 },
  { label: '3200×2000 @ 144Hz', width: 3200, height: 2000, refreshHz: 144 },
  { label: '2560×1600 @ 120Hz', width: 2560, height: 1600, refreshHz: 120 },
  { label: '2880×1800 @ 120Hz', width: 2880, height: 1800, refreshHz: 120 },
  { label: '1920×1200 @ 60Hz', width: 1920, height: 1200, refreshHz: 60 },
]

interface ScenePreset {
  id: string
  title: string
  desc: string
  fps: number
  maxWidth: number
  bitRate: number
  videoCodec: 'h264' | 'hevc'
  chroma: '420' | '444'
  sharpen: 'off' | 'mild' | 'strong'
}

const SCENE_PRESETS: readonly ScenePreset[] = [
  {
    id: 'code-sharp',
    title: '代码与阅读极锐',
    desc: 'H.265 · 144Hz · 轻度锐化',
    fps: 144,
    maxWidth: 0,
    bitRate: 20_000_000,
    videoCodec: 'hevc',
    chroma: '420',
    sharpen: 'mild',
  },
  {
    id: 'esports',
    title: '高刷极速低延迟',
    desc: 'H.264 · 144Hz · 30 Mbps',
    fps: 144,
    maxWidth: 0,
    bitRate: 30_000_000,
    videoCodec: 'h264',
    chroma: '420',
    sharpen: 'off',
  },
  {
    id: 'office-eco',
    title: '省电日常办公',
    desc: 'H.265 · 60Hz · 轻度锐化',
    fps: 60,
    maxWidth: 0,
    bitRate: 12_000_000,
    videoCodec: 'hevc',
    chroma: '420',
    sharpen: 'mild',
  },
  {
    id: 'chroma-444',
    title: '4:4:4 色彩无损',
    desc: 'H.265 4:4:4 · 120Hz · 实验',
    fps: 120,
    maxWidth: 0,
    bitRate: 30_000_000,
    videoCodec: 'hevc',
    chroma: '444',
    sharpen: 'off',
  },
]

const ENCODER_LABELS: Record<string, string> = {
  auto: '自动（优先硬件编码）',
  h264_nvenc: 'NVIDIA NVENC H.264',
  h264_amf: 'AMD AMF H.264',
  h264_qsv: 'Intel QuickSync H.264',
  libx264: 'CPU libx264（软件兜底）',
  hevc_nvenc: 'NVIDIA NVENC H.265',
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
  const [sessionSecret, setSessionSecret] = useState<{
    sessionId: string
    token: string
    tabletUrl: string
  } | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null)

  const initialPrefs = useMemo(() => loadDisplayPrefs(), [])

  const [selectedMonitorId, setSelectedMonitorId] = useState('')
  const [selectedSerial, setSelectedSerial] = useState(() => initialPrefs.serial ?? '')
  const [fps, setFps] = useState(() => initialPrefs.fps ?? 144)
  const [maxWidth, setMaxWidth] = useState(() => initialPrefs.maxWidth ?? 0)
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

  const [showAdvanced, setShowAdvanced] = useState(false)
  const [showVddGuide, setShowVddGuide] = useState(false)
  const [vddWidth, setVddWidth] = useState(2560)
  const [vddHeight, setVddHeight] = useState(1600)
  const [vddRefreshHz, setVddRefreshHz] = useState(144)
  const [vddConfig, setVddConfig] = useState<VddConfigResult | null>(null)
  const [showPreviewModal, setShowPreviewModal] = useState(false)

  const onlineDevices = useMemo(
    () => devices.filter(device => device.usbState === 'device'),
    [devices],
  )

  const loadOverview = useCallback(
    async (silent = false) => {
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
          if (
            data.session?.monitor?.id &&
            data.monitors.some(m => m.id === data.session.monitor?.id)
          ) {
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
    },
    [onSessionActiveChange, autoStartSynced],
  )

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
    void api.displayAutoManage(autoManageVirtual).catch(() => undefined)
  }, [backendOnline, autoManageVirtual])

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
      .catch(() => undefined)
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

  const activePresetId = useMemo(() => {
    const match = SCENE_PRESETS.find(
      p =>
        p.fps === fps &&
        p.maxWidth === maxWidth &&
        p.bitRate === bitRate &&
        p.videoCodec === videoCodec &&
        p.chroma === chroma &&
        p.sharpen === sharpen,
    )
    return match?.id ?? null
  }, [fps, maxWidth, bitRate, videoCodec, chroma, sharpen])

  const applyPreset = async (preset: ScenePreset) => {
    const codecToUse = preset.videoCodec === 'hevc' && encoders.length > 0 && !hasHevcEncoder
      ? 'h264'
      : preset.videoCodec
    setFps(preset.fps)
    setMaxWidth(preset.maxWidth)
    setBitRate(preset.bitRate)
    setVideoCodec(codecToUse)
    setChroma(preset.chroma)
    setEncoder('auto')
    setSharpen(preset.sharpen)
    if (session?.active) {
      try {
        await api.displaySharpen(preset.sharpen)
      } catch {
        // 忽略
      }
      setFeedback({
        ok: true,
        text: `已套用「${preset.title}」预设，点击下方「应用参数并重启」立即生效`,
      })
    } else {
      setFeedback({ ok: true, text: `已选择「${preset.title}」画质预设` })
    }
  }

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
      if (nextSession.token && nextSession.tabletUrl) {
        setSessionSecret({
          sessionId: nextSession.sessionId,
          token: nextSession.token,
          tabletUrl: nextSession.tabletUrl,
        })
      }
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
                ? `已启动副屏并在 ${opened.serial} 上拉起原生全屏端`
                : `已启动副屏并在 ${opened.serial} 上拉起浏览器`,
          })
        } catch (openErr) {
          setFeedback({
            ok: true,
            text: `副屏已启动，但自动唤起平板失败（${errorMessage(openErr)}），请手动点「在平板打开」`,
          })
        }
      } else {
        setFeedback({
          ok: true,
          text: nextSession.reverseActive
            ? '有线副屏已启动，USB 隧道已就绪'
            : '副屏推流已启动（未绑定设备，可在高级选项中本机预览）',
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
      setSessionSecret(null)
      onSessionActiveChange?.(false)
      setShowPreviewModal(false)
      setFeedback({
        ok: true,
        text: autoManageVirtual ? '已停止副屏并自动切回单屏' : '已停止有线副屏',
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
        text: next ? '已开启按需自动展开 / 收起虚拟副屏' : '已关闭自动收起，保持手动状态',
      })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const handleToggleAutoStart = async (next: boolean) => {
    const targetSerial = next ? selectedSerial || autoStartSerial : autoStartSerial
    if (next && !targetSerial) {
      setFeedback({ ok: false, text: '请先插上并选中目标 Android 平板，再开启即插即用' })
      return
    }
    setAutoStartEnabled(next)
    if (next && targetSerial) setAutoStartSerial(targetSerial)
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
          ? `已开启即插即用（锁定 ${saved.serial}）：插线或打开软件自动启动`
          : '已关闭即插即用',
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
      setFeedback({ ok: true, text: `已将即插即用绑定设备切换为 ${saved.serial}` })
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const handleOpenTablet = async () => {
    if (busy || !session?.active) return
    const target = selectedSerial || session.serial || ''
    if (!target) {
      setFeedback({ ok: false, text: '请先选择一台已连接的 Android 平板' })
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
            ? `已在 ${res.serial} 上拉起原生全屏端`
            : `已在 ${res.serial} 上拉起浏览器`,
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
    if (encoder !== 'auto') {
      const matches = next === 'hevc' ? isHevcEncoder(encoder) : !isHevcEncoder(encoder)
      if (!matches) setEncoder('auto')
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
            ? '已关闭文字锐化（实时生效）'
            : next === 'mild'
              ? '已切换为轻度文字锐化（实时生效）'
              : '已切换为强力文字锐化（实时生效）',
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
        text: next ? '已开启平板触控反控' : '已锁定为仅观看模式',
      })
    } catch (err) {
      setTouchEnabled(!next)
      setFeedback({ ok: false, text: errorMessage(err) })
    }
  }

  const ensureSessionSecret = async (): Promise<{ token: string; tabletUrl: string } | null> => {
    if (!session?.active) return null
    if (sessionSecret && sessionSecret.sessionId === session.sessionId && sessionSecret.token) {
      return { token: sessionSecret.token, tabletUrl: sessionSecret.tabletUrl }
    }
    try {
      const creds = await api.displayTabletToken()
      setSessionSecret({
        sessionId: session.sessionId,
        token: creds.token,
        tabletUrl: creds.tabletUrl,
      })
      return creds
    } catch (err) {
      setFeedback({ ok: false, text: errorMessage(err) })
      return null
    }
  }

  const handleCopyTabletUrl = async () => {
    const creds = await ensureSessionSecret()
    if (!creds) return
    await handleCopyText(creds.tabletUrl, '副屏链接')
  }

  const handleOpenPreviewModal = async () => {
    const creds = await ensureSessionSecret()
    if (!creds) return
    setShowPreviewModal(true)
  }

  const handleCopyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setFeedback({ ok: true, text: `已复制${label}` })
    } catch {
      setFeedback({ ok: false, text: `无法写入剪贴板，请手动复制${label}` })
    }
  }

  return (
    <div className="mx-auto w-full max-w-[1440px] space-y-5 px-5 py-6">
      {/* 实时状态条（仅在推流中或 FFmpeg 缺失时显示，避免平时噪声） */}
      {overview && !overview.ffmpegAvailable && (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-rose-500/25 bg-rose-500/[0.08] px-4 py-3 text-[13px] text-rose-700 dark:text-rose-300">
          <span>未检测到 FFmpeg，请安装 FFmpeg（如 winget install Gyan.FFmpeg）以启用有线扩展副屏。</span>
          <button type="button" className="btn shrink-0" onClick={() => void loadOverview(false)}>
            重新检测
          </button>
        </div>
      )}

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_420px]">
        {/* 左栏：显示器空间拓扑与虚拟屏管理 */}
        <div className="space-y-4">
          <section className="panel p-5">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-[15px] font-semibold tracking-[-0.015em] text-[#1d1d1f] dark:text-[#f5f5f7]">
                  显示器排列与投送目标
                </h2>
                <p className="mt-0.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                  {session?.active ? (
                    <span className="inline-flex flex-wrap items-center gap-x-2 tabular-nums text-[#248a3d] dark:text-[#30d158]">
                      <span>投送中 · {session.fps.toFixed(0)} FPS</span>
                      <span>· {session.outputResolution.width}×{session.outputResolution.height}</span>
                      <span>· {(session.videoCodecUsed || 'h264').toUpperCase()} {session.chromaUsed || '420'}</span>
                      <span>· {session.clients} 台已连</span>
                    </span>
                  ) : virtualDisplay?.hasActiveVirtualMonitor ? (
                    '虚拟扩展副屏已展开，选中它即可独立双屏工作'
                  ) : hasCollapsedVirtual ? (
                    '虚拟屏平时自动收起以防丢鼠标，启动副屏时自动展开'
                  ) : (
                    '选择主屏镜像体验，或安装虚拟显示器驱动实现独立双屏'
                  )}
                </p>
              </div>

              <div className="flex items-center gap-2">
                {virtualDisplay?.hasVirtualAdapter && (
                  <button
                    type="button"
                    className="btn"
                    disabled={!backendOnline || busy !== null}
                    onClick={() => void handleToggleVirtualDisplay(!virtualDisplay.hasActiveVirtualMonitor)}
                  >
                    {busy === 'virtual'
                      ? '切换中…'
                      : virtualDisplay.hasActiveVirtualMonitor
                        ? '收起虚拟屏'
                        : '展开虚拟屏'}
                  </button>
                )}
                <button
                  type="button"
                  className="btn-subtle"
                  disabled={!backendOnline || loading}
                  onClick={() => {
                    onRefreshDevices()
                    void loadOverview(false)
                  }}
                >
                  刷新
                </button>
              </div>
            </div>

            {loading && monitors.length === 0 ? (
              <div className="surface-inset flex h-56 items-center justify-center text-[13px] text-[#86868b]">
                正在读取显示器拓扑…
              </div>
            ) : (
              <DisplayTopology
                monitors={monitors}
                selectedMonitorId={selectedMonitorId}
                streamingMonitorId={session?.active ? (session.monitor?.id ?? null) : null}
                hasCollapsedVirtual={hasCollapsedVirtual}
                autoVirtualId={AUTO_VIRTUAL_MONITOR_ID}
                onSelect={setSelectedMonitorId}
              />
            )}

            {/* 精简文字规格明细行（去重冗余嵌套卡片） */}
            {monitors.length > 0 && (
              <div className="mt-4 divide-y hairline-divider rounded-xl border border-black/[0.06] bg-black/[0.015] dark:border-white/[0.07] dark:bg-white/[0.02]">
                {monitors.map(monitor => {
                  const selected = monitor.id === selectedMonitorId
                  return (
                    <button
                      key={monitor.id}
                      type="button"
                      onClick={() => setSelectedMonitorId(monitor.id)}
                      className={`flex w-full items-center justify-between gap-3 px-3.5 py-2.5 text-left transition-colors first:rounded-t-xl last:rounded-b-xl ${
                        selected
                          ? 'bg-[#0071e3]/[0.08] text-[#1d1d1f] dark:bg-[#0a84ff]/[0.14] dark:text-[#f5f5f7]'
                          : 'hover:bg-black/[0.03] dark:hover:bg-white/[0.04]'
                      }`}
                    >
                      <div className="flex min-w-0 items-center gap-2.5">
                        <span
                          className={`h-2 w-2 shrink-0 rounded-full ${
                            selected ? 'bg-[#0071e3] dark:bg-[#0a84ff]' : 'bg-black/15 dark:bg-white/20'
                          }`}
                        />
                        <div className="min-w-0">
                          <p className="truncate text-[13px] font-medium">
                            {monitor.friendlyName || monitor.deviceName}
                            <span className="ml-2 text-[12px] font-normal text-[#6e6e73] dark:text-[#a1a1a6]">
                              {monitor.isVirtual ? '虚拟扩展屏' : monitor.primary ? '主屏' : '外接屏'}
                            </span>
                          </p>
                          {monitor.adapterName && (
                            <p className="truncate text-[12px] text-[#86868b]">{monitor.adapterName}</p>
                          )}
                        </div>
                      </div>
                      <span className="shrink-0 font-mono text-[12px] tabular-nums text-[#6e6e73] dark:text-[#a1a1a6]">
                        {monitor.bounds.width}×{monitor.bounds.height} · {monitor.refreshHz}Hz · {monitor.scalePercent}%
                      </span>
                    </button>
                  )
                })}

                {hasCollapsedVirtual && (
                  <button
                    type="button"
                    onClick={() => setSelectedMonitorId(AUTO_VIRTUAL_MONITOR_ID)}
                    className={`flex w-full items-center justify-between gap-3 rounded-b-xl px-3.5 py-2.5 text-left transition-colors ${
                      selectedMonitorId === AUTO_VIRTUAL_MONITOR_ID
                        ? 'bg-[#0071e3]/[0.08] text-[#1d1d1f] dark:bg-[#0a84ff]/[0.14] dark:text-[#f5f5f7]'
                        : 'hover:bg-black/[0.03] dark:hover:bg-white/[0.04]'
                    }`}
                  >
                    <div className="flex min-w-0 items-center gap-2.5">
                      <span
                        className={`h-2 w-2 shrink-0 rounded-full ${
                          selectedMonitorId === AUTO_VIRTUAL_MONITOR_ID
                            ? 'bg-[#0071e3] dark:bg-[#0a84ff]'
                            : 'bg-black/15 dark:bg-white/20'
                        }`}
                      />
                      <div className="min-w-0">
                        <p className="truncate text-[13px] font-medium">虚拟扩展副屏（自动按需展开）</p>
                        <p className="truncate text-[12px] text-[#86868b]">
                          当前已收起 · 启动副屏自动展开，停止或拔线自动收回
                        </p>
                      </div>
                    </div>
                    <span className="shrink-0 text-[12px] font-medium text-[#0071e3] dark:text-[#0a84ff]">
                      推荐
                    </span>
                  </button>
                )}
              </div>
            )}

            {selectedMonitor && selectedMonitor.refreshHz > 0 && selectedMonitor.refreshHz < fps && (
              <p className="mt-3 rounded-xl bg-amber-500/10 px-3.5 py-2.5 text-[12px] text-amber-800 dark:text-amber-200">
                当前屏幕刷新率为 {selectedMonitor.refreshHz}Hz，低于目标 {fps} FPS。可在 Windows「系统 → 显示 → 高级显示器」切到 {fps}Hz 跑满高刷。
              </p>
            )}
          </section>

          {/* 折叠式虚拟驱动与分辨率配置助手 */}
          <section className="panel overflow-hidden">
            <button
              type="button"
              onClick={() => setShowVddGuide(prev => !prev)}
              className="flex w-full items-center justify-between px-5 py-3.5 text-left transition-colors hover:bg-black/[0.02] dark:hover:bg-white/[0.03]"
            >
              <div>
                <h3 className="text-[14px] font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">
                  虚拟显示器驱动与分辨率配置助手
                </h3>
                <p className="mt-0.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                  生成 16:10 / 144Hz 自定义分辨率 XML 片段，配置开源 Virtual Display Driver
                </p>
              </div>
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                className={`h-4 w-4 shrink-0 text-[#86868b] transition-transform duration-150 ${
                  showVddGuide ? 'rotate-180' : ''
                }`}
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="M6 9l6 6 6-6" />
              </svg>
            </button>

            {showVddGuide && (
              <div className="grid gap-4 border-t hairline-divider p-5 md:grid-cols-2">
                <div className="space-y-2">
                  <p className="text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">启用步骤</p>
                  <ol className="space-y-1.5 text-[12px] leading-relaxed text-[#6e6e73] dark:text-[#a1a1a6]">
                    {(vddConfig?.guideSteps ?? [
                      '安装开源 Virtual Display Driver 或启用本机虚拟显示适配器。',
                      '将右侧 XML 片段写入驱动目录的 vdd_settings.xml 并重载驱动。',
                      '按 Win + P 选择「扩展」，调整主屏与副屏相对位置。',
                      '回到本页点「刷新」，选中虚拟副屏即可独立双屏工作。',
                    ]).map((step, index) => (
                      <li key={index}>
                        <span className="mr-1.5 font-mono text-[#0071e3] dark:text-[#0a84ff]">{index + 1}.</span>
                        {step}
                      </li>
                    ))}
                  </ol>
                </div>

                <div className="space-y-3">
                  <div className="flex flex-wrap gap-1.5">
                    {VDD_PRESETS.map(preset => (
                      <button
                        key={preset.label}
                        type="button"
                        className="rounded-lg border border-black/10 bg-black/[0.03] px-2.5 py-1 text-[12px] text-[#1d1d1f] transition-colors hover:border-[#0071e3]/50 dark:border-white/10 dark:bg-white/[0.05] dark:text-[#f5f5f7]"
                        onClick={() => {
                          setVddWidth(preset.width)
                          setVddHeight(preset.height)
                          setVddRefreshHz(preset.refreshHz)
                        }}
                      >
                        {preset.label}
                      </button>
                    ))}
                  </div>

                  <div className="grid grid-cols-3 gap-2">
                    <label className="text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                      宽
                      <input
                        type="number"
                        min={640}
                        max={7680}
                        step={2}
                        className="field mt-1 py-1.5"
                        value={vddWidth}
                        onChange={e => setVddWidth(Number(e.target.value) || 2560)}
                      />
                    </label>
                    <label className="text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                      高
                      <input
                        type="number"
                        min={480}
                        max={4320}
                        step={2}
                        className="field mt-1 py-1.5"
                        value={vddHeight}
                        onChange={e => setVddHeight(Number(e.target.value) || 1600)}
                      />
                    </label>
                    <label className="text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                      刷新率
                      <input
                        type="number"
                        min={30}
                        max={240}
                        className="field mt-1 py-1.5"
                        value={vddRefreshHz}
                        onChange={e => setVddRefreshHz(Number(e.target.value) || 144)}
                      />
                    </label>
                  </div>

                  {vddConfig && (
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between">
                        <span className="text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">vdd_settings.xml</span>
                        <button
                          type="button"
                          className="btn-subtle py-1 text-[12px] text-[#0071e3] dark:text-[#0a84ff]"
                          onClick={() => void handleCopyText(vddConfig.xmlSnippet, 'XML 配置')}
                        >
                          复制片段
                        </button>
                      </div>
                      <pre className="surface-inset max-h-28 overflow-auto p-2.5 font-mono text-[11px] text-[#1d1d1f] dark:text-[#d1d1d6]">
                        {vddConfig.xmlSnippet}
                      </pre>
                    </div>
                  )}
                </div>
              </div>
            )}
          </section>
        </div>

        {/* 右栏：精简控制面板（一键预设 + 实时锐化 + 滑动开关 + 折叠高级设置） */}
        <section className="panel space-y-5 p-5">
          <div>
            <h2 className="text-[15px] font-semibold tracking-[-0.015em] text-[#1d1d1f] dark:text-[#f5f5f7]">
              副屏连接与画质
            </h2>
            <p className="mt-0.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
              纯 USB 有线隧道直连，不依赖局域网 Wi-Fi
            </p>
          </div>

          {/* 目标平板选择 */}
          <label className="block">
            <span className="text-[12px] font-medium text-[#6e6e73] dark:text-[#a1a1a6]">目标 Android 平板</span>
            <select
              className="field mt-1.5"
              value={selectedSerial}
              onChange={event => setSelectedSerial(event.target.value)}
            >
              <option value="">不绑定设备（仅本机预览）</option>
              {onlineDevices.map(device => (
                <option key={device.serial} value={device.serial}>
                  {device.brand ? `${device.brand} ` : ''}
                  {device.model || device.serial}（{device.serial}）
                </option>
              ))}
            </select>
          </label>

          {/* 一键画质场景预设 */}
          <div className="space-y-2">
            <span className="block text-[12px] font-medium text-[#6e6e73] dark:text-[#a1a1a6]">
              画质预设
            </span>
            <div className="grid grid-cols-2 gap-2">
              {SCENE_PRESETS.map(preset => {
                const active = activePresetId === preset.id
                return (
                  <button
                    key={preset.id}
                    type="button"
                    onClick={() => void applyPreset(preset)}
                    className={`rounded-xl border px-3 py-2.5 text-left transition-colors duration-150 ${
                      active
                        ? 'border-[#0071e3] bg-[#0071e3]/[0.08] dark:border-[#0a84ff] dark:bg-[#0a84ff]/[0.16]'
                        : 'border-black/[0.08] bg-black/[0.02] hover:border-black/20 dark:border-white/[0.09] dark:bg-white/[0.03] dark:hover:border-white/20'
                    }`}
                  >
                    <p
                      className={`text-[13px] font-semibold ${
                        active ? 'text-[#0071e3] dark:text-[#409cff]' : 'text-[#1d1d1f] dark:text-[#f5f5f7]'
                      }`}
                    >
                      {preset.title}
                    </p>
                    <p className="mt-0.5 text-[11px] text-[#6e6e73] dark:text-[#a1a1a6]">{preset.desc}</p>
                  </button>
                )
              })}
            </div>
          </div>

          {/* 实时平板 GPU 文字锐化（免重启） */}
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">平板文字锐化</p>
              <p className="text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">GPU CAS 实时生效，免重启</p>
            </div>
            <SegmentedControl<'off' | 'mild' | 'strong'>
              size="sm"
              ariaLabel="平板文字锐化档位"
              value={sharpen}
              onChange={next => void handleChangeSharpen(next)}
              options={[
                { value: 'off', label: '关闭' },
                { value: 'mild', label: '轻度' },
                { value: 'strong', label: '强力' },
              ]}
            />
          </div>

          {/* 分组行为开关（Apple 列表风格，用 1px 分隔线代替嵌套盒子） */}
          <div className="divide-y hairline-divider border-y hairline-divider">
            <div className="py-3">
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <p className="text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">
                    即插即用自动开启副屏
                  </p>
                  <p className="mt-0.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    {autoStartEnabled && autoStartSerial
                      ? `已锁定 ${autoStartSerial}，插线或打开软件自动拉起`
                      : '插上常用平板自动展开并投屏'}
                  </p>
                </div>
                <ToggleSwitch
                  checked={autoStartEnabled}
                  label="即插即用自动开启副屏"
                  onChange={next => void handleToggleAutoStart(next)}
                />
              </div>
              {autoStartEnabled && autoStartSerial && selectedSerial && selectedSerial !== autoStartSerial && (
                <div className="mt-2 flex items-center justify-between gap-2 text-[12px] text-amber-700 dark:text-amber-300">
                  <span>当前绑定仍是 {autoStartSerial}</span>
                  <button
                    type="button"
                    className="font-medium text-[#0071e3] hover:underline dark:text-[#0a84ff]"
                    onClick={() => void handleRebindAutoStartSerial()}
                  >
                    改为绑定 {selectedSerial}
                  </button>
                </div>
              )}
            </div>

            <div className="flex items-center justify-between gap-3 py-3">
              <div className="min-w-0">
                <p className="text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">
                  按需自动展开 / 收起虚拟屏
                </p>
                <p className="mt-0.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                  平时保持单屏不丢鼠标，停止或拔线自动收回
                </p>
              </div>
              <ToggleSwitch
                checked={autoManageVirtual}
                label="按需自动展开或收起虚拟屏"
                onChange={next => void handleToggleAutoManage(next)}
              />
            </div>

            <div className="flex items-center justify-between gap-3 py-3">
              <div className="min-w-0">
                <p className="text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">
                  允许平板触控反控鼠标
                </p>
                <p className="mt-0.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                  支持单击拖拽、长按右键与双指滚轮
                </p>
              </div>
              <ToggleSwitch
                checked={touchEnabled}
                label="允许平板触控反控鼠标"
                onChange={next => void handleToggleTouch(next)}
              />
            </div>
          </div>

          {/* 折叠式详细参数抽屉 */}
          <div>
            <button
              type="button"
              onClick={() => setShowAdvanced(prev => !prev)}
              className="flex w-full items-center justify-between text-[13px] font-medium text-[#6e6e73] transition-colors hover:text-[#1d1d1f] dark:text-[#a1a1a6] dark:hover:text-[#f5f5f7]"
            >
              <span>
                高级参数与连接详情
                <span className="ml-2 font-mono text-[11px] font-normal text-[#86868b]">
                  {fps} FPS · {(bitRate / 1_000_000).toFixed(0)}M · {videoCodec.toUpperCase()} {chroma}
                </span>
              </span>
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                className={`h-4 w-4 transition-transform duration-150 ${showAdvanced ? 'rotate-180' : ''}`}
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="M6 9l6 6 6-6" />
              </svg>
            </button>

            {showAdvanced && (
              <div className="mt-3 space-y-3 rounded-xl bg-black/[0.025] p-3.5 dark:bg-white/[0.03]">
                <div className="grid grid-cols-2 gap-2.5">
                  <label className="block text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    目标帧率
                    <select className="field mt-1 py-1.5" value={fps} onChange={e => setFps(Number(e.target.value))}>
                      <option value={144}>144 FPS</option>
                      <option value={120}>120 FPS</option>
                      <option value={90}>90 FPS</option>
                      <option value={60}>60 FPS</option>
                      <option value={30}>30 FPS</option>
                    </select>
                  </label>
                  <label className="block text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    输出最大宽度
                    <select
                      className="field mt-1 py-1.5"
                      value={maxWidth}
                      onChange={e => setMaxWidth(Number(e.target.value))}
                    >
                      <option value={0}>原画分辨率</option>
                      <option value={2560}>2560 px</option>
                      <option value={1920}>1920 px</option>
                      <option value={1600}>1600 px</option>
                      <option value={1280}>1280 px</option>
                    </select>
                  </label>
                  <label className="block text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    视频码率
                    <select
                      className="field mt-1 py-1.5"
                      value={bitRate}
                      onChange={e => setBitRate(Number(e.target.value))}
                    >
                      <option value={6_000_000}>6 Mbps</option>
                      <option value={12_000_000}>12 Mbps</option>
                      <option value={20_000_000}>20 Mbps</option>
                      <option value={30_000_000}>30 Mbps</option>
                      <option value={40_000_000}>40 Mbps</option>
                    </select>
                  </label>
                  <label className="block text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    视频编码
                    <select
                      className="field mt-1 py-1.5"
                      value={videoCodec}
                      onChange={e => handleChangeVideoCodec(e.target.value === 'hevc' ? 'hevc' : 'h264')}
                    >
                      <option value="hevc" disabled={encoders.length > 0 && !hasHevcEncoder}>
                        H.265 / HEVC
                      </option>
                      <option value="h264">H.264 / AVC</option>
                    </select>
                  </label>
                  <label className="block text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    色彩采样
                    <select
                      className="field mt-1 py-1.5"
                      value={chroma}
                      onChange={e => setChroma(e.target.value === '444' ? '444' : '420')}
                    >
                      <option value="420">4:2:0（全硬件 144Hz）</option>
                      <option value="444">4:4:4（无损色度·实验）</option>
                    </select>
                  </label>
                  <label className="block text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    编码器
                    <select
                      className="field mt-1 py-1.5"
                      value={encoder}
                      onChange={e => setEncoder(e.target.value)}
                    >
                      <option value="auto">{ENCODER_LABELS.auto}</option>
                      {visibleEncoders.map(item => (
                        <option key={item} value={item}>
                          {ENCODER_LABELS[item] ?? item}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <label className="block text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                  抓屏引擎
                  <select
                    className="field mt-1 py-1.5"
                    value={captureMode}
                    onChange={e => setCaptureMode(e.target.value)}
                  >
                    <option value="auto">自动（优先 DXGI ddagrab GPU 零拷贝）</option>
                    <option value="ddagrab">DXGI ddagrab</option>
                    <option value="gdigrab">GDI gdigrab（兜底）</option>
                  </select>
                </label>

                <div className="flex items-center justify-between pt-1">
                  <span className="text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">启动后自动拉起平板全屏</span>
                  <ToggleSwitch
                    checked={autoOpenTablet}
                    label="启动后自动拉起平板全屏"
                    onChange={setAutoOpenTablet}
                  />
                </div>

                {chroma === '444' && (
                  <p className="rounded-lg bg-amber-500/10 px-3 py-2 text-[12px] text-amber-800 dark:text-amber-200">
                    部分 Android 硬件解码器仅加速 4:2:0；若 4:4:4 掉帧或提示不支持，切回「代码与阅读极锐」即可跑满 144Hz。
                  </p>
                )}

                {session?.active && (
                  <div className="space-y-2 border-t hairline-divider pt-3">
                    <p className="break-all rounded-lg bg-black/[0.04] px-2.5 py-1.5 font-mono text-[11px] text-[#6e6e73] dark:bg-black/30 dark:text-[#a1a1a6]">
                      副屏访问令牌已受保护 · 点击下方按需复制链接或本机预览
                    </p>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        className="btn flex-1 py-1.5 text-[12px]"
                        onClick={() => void handleCopyTabletUrl()}
                      >
                        复制链接
                      </button>
                      <button
                        type="button"
                        className="btn flex-1 py-1.5 text-[12px]"
                        onClick={() => void handleOpenPreviewModal()}
                      >
                        本机预览
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 主操作按钮区 */}
          <div className="space-y-2.5 pt-1">
            <button
              type="button"
              className="btn-primary w-full py-2.5 text-[14px]"
              disabled={busy !== null || !selectedMonitorId || !backendOnline}
              onClick={() => void handleStart()}
            >
              {busy === 'start' ? '正在启动…' : session?.active ? '应用参数并重启副屏' : '启动有线副屏'}
            </button>

            {session?.active && (
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  className="btn py-2"
                  disabled={busy !== null || !(selectedSerial || session.serial)}
                  onClick={() => void handleOpenTablet()}
                >
                  {busy === 'open' ? '拉起中…' : '在平板打开'}
                </button>
                <button
                  type="button"
                  className="btn-danger py-2"
                  disabled={busy !== null}
                  onClick={() => void handleStop()}
                >
                  {busy === 'stop' ? '停止中…' : '停止副屏'}
                </button>
              </div>
            )}
          </div>

          {session?.lastError && (
            <div className="rounded-xl bg-rose-500/10 px-3.5 py-2.5 text-[12px] text-rose-700 dark:text-rose-300">
              {session.lastError}
            </div>
          )}

          {feedback && (
            <p
              className={`text-[12px] ${
                feedback.ok ? 'text-[#248a3d] dark:text-[#30d158]' : 'text-rose-600 dark:text-rose-400'
              }`}
            >
              {feedback.text}
            </p>
          )}
        </section>
      </div>

      {/* 本机内嵌预览弹窗 */}
      {showPreviewModal && session?.active && sessionSecret?.sessionId === session.sessionId && sessionSecret.token && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4 backdrop-blur-md"
          role="dialog"
          aria-modal="true"
          aria-label="平板副屏本机预览"
          onClick={() => setShowPreviewModal(false)}
        >
          <div
            className="panel flex h-[86vh] w-full max-w-5xl flex-col overflow-hidden p-4"
            onClick={event => event.stopPropagation()}
          >
            <div className="mb-3 flex items-center justify-between gap-2 border-b hairline-divider pb-3">
              <div>
                <h3 className="text-[15px] font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">
                  平板副屏本机预览
                </h3>
                <p className="font-mono text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                  {session.monitor?.friendlyName || session.monitor?.id} · {session.outputResolution.width}×{session.outputResolution.height}
                </p>
              </div>
              <button type="button" className="btn" onClick={() => setShowPreviewModal(false)}>
                关闭
              </button>
            </div>
            <iframe
              src={`/tablet?token=${encodeURIComponent(sessionSecret.token)}`}
              title="平板副屏预览"
              className="min-h-0 flex-1 rounded-xl border border-black/10 bg-black dark:border-white/10"
            />
          </div>
        </div>
      )}
    </div>
  )
}
