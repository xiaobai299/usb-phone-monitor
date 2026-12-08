import type { DisplayMonitorInfo } from '../types/api'

interface DisplayTopologyProps {
  monitors: DisplayMonitorInfo[]
  selectedMonitorId: string
  streamingMonitorId: string | null
  hasCollapsedVirtual: boolean
  autoVirtualId: string
  onSelect: (id: string) => void
}

interface BoxItem {
  id: string
  title: string
  subtitle: string
  x: number
  y: number
  width: number
  height: number
  isPrimary: boolean
  isVirtual: boolean
  isCollapsedPlaceholder: boolean
  refreshHz: number
  scalePercent: number
}

/**
 * 仿 macOS「显示器排列」的可视化双屏拓扑图：
 * 按 Windows 真实桌面坐标与宽高比例绘制每块屏幕，直接点击屏幕即可选中投送目标。
 */
export function DisplayTopology({
  monitors,
  selectedMonitorId,
  streamingMonitorId,
  hasCollapsedVirtual,
  autoVirtualId,
  onSelect,
}: DisplayTopologyProps) {
  const items: BoxItem[] = monitors.map(m => ({
    id: m.id,
    title: m.isVirtual ? '虚拟副屏' : m.primary ? '主显示器' : m.friendlyName || `显示器 ${m.index + 1}`,
    subtitle: `${m.bounds.width}×${m.bounds.height}`,
    x: m.bounds.x,
    y: m.bounds.y,
    width: Math.max(640, m.bounds.width),
    height: Math.max(480, m.bounds.height),
    isPrimary: m.primary,
    isVirtual: m.isVirtual,
    isCollapsedPlaceholder: false,
    refreshHz: m.refreshHz,
    scalePercent: m.scalePercent,
  }))

  // 虚拟屏当前已收起时，在主屏右侧绘制虚线占位，提示启动时自动展开的位置
  if (hasCollapsedVirtual && !items.some(item => item.isVirtual)) {
    const anchor = items.find(i => i.isPrimary) ?? items[0]
    const baseW = anchor ? Math.round(anchor.width * 0.85) : 2560
    const baseH = Math.round(baseW * (10 / 16))
    const placeX = anchor ? anchor.x + anchor.width + 160 : 2720
    const placeY = anchor ? anchor.y + Math.round((anchor.height - baseH) / 2) : 0
    items.push({
      id: autoVirtualId,
      title: '虚拟扩展副屏',
      subtitle: '按需自动展开',
      x: placeX,
      y: placeY,
      width: baseW,
      height: baseH,
      isPrimary: false,
      isVirtual: true,
      isCollapsedPlaceholder: true,
      refreshHz: 144,
      scalePercent: 100,
    })
  }

  if (items.length === 0) {
    return (
      <div className="surface-inset flex h-56 items-center justify-center text-[13px] text-[#86868b]">
        未检测到活动显示器，请点击右上角刷新
      </div>
    )
  }

  const minX = Math.min(...items.map(i => i.x))
  const minY = Math.min(...items.map(i => i.y))
  const maxX = Math.max(...items.map(i => i.x + i.width))
  const maxY = Math.max(...items.map(i => i.y + i.height))
  const totalW = Math.max(1, maxX - minX)
  const totalH = Math.max(1, maxY - minY)

  // 将逻辑坐标规范到 680×210 的居中展示画布内
  const stageW = 680
  const stageH = 216
  const padX = 36
  const padY = 26
  const scale = Math.min((stageW - padX * 2) / totalW, (stageH - padY * 2) / totalH)
  const drawW = totalW * scale
  const drawH = totalH * scale
  const offsetX = (stageW - drawW) / 2
  const offsetY = (stageH - drawH) / 2

  return (
    <div className="relative overflow-hidden rounded-2xl border border-black/[0.06] bg-[#eceef2] px-4 py-5 dark:border-white/[0.07] dark:bg-[#141518]">
      {/* 极淡点阵参考网格 */}
      <div
        className="pointer-events-none absolute inset-0 opacity-45 dark:opacity-25"
        style={{
          backgroundImage: 'radial-gradient(rgba(110,110,115,0.28) 1px, transparent 1px)',
          backgroundSize: '18px 18px',
        }}
      />

      <div className="relative mx-auto w-full max-w-[680px]" style={{ aspectRatio: `${stageW} / ${stageH}` }}>
        {items.map(item => {
          const leftPct = ((offsetX + (item.x - minX) * scale) / stageW) * 100
          const topPct = ((offsetY + (item.y - minY) * scale) / stageH) * 100
          const widthPct = ((item.width * scale) / stageW) * 100
          const heightPct = ((item.height * scale) / stageH) * 100

          const selected = item.id === selectedMonitorId
          const streaming = streamingMonitorId === item.id

          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelect(item.id)}
              style={{
                left: `${leftPct}%`,
                top: `${topPct}%`,
                width: `${widthPct}%`,
                height: `${heightPct}%`,
              }}
              className={`group absolute flex flex-col items-center justify-center rounded-xl p-2 text-center transition-transform duration-150 hover:scale-[1.015] focus:outline-none ${
                item.isCollapsedPlaceholder
                  ? selected
                    ? 'border-2 border-dashed border-[#0071e3] bg-[#0071e3]/[0.09] text-[#0071e3] shadow-sm dark:border-[#0a84ff] dark:bg-[#0a84ff]/[0.14] dark:text-[#66b2ff]'
                    : 'border-2 border-dashed border-black/20 bg-white/55 text-[#6e6e73] hover:border-[#0071e3]/60 dark:border-white/20 dark:bg-white/[0.04] dark:text-[#a1a1a6]'
                  : selected
                    ? 'border-2 border-[#0071e3] bg-white text-[#1d1d1f] shadow-[0_8px_24px_-10px_rgba(0,113,227,0.45)] dark:border-[#0a84ff] dark:bg-[#23252a] dark:text-[#f5f5f7]'
                    : 'border border-black/15 bg-white/92 text-[#1d1d1f] shadow-sm hover:border-[#0071e3]/50 dark:border-white/15 dark:bg-[#1e1f23] dark:text-[#f5f5f7]'
              }`}
            >
              {/* 顶部微状态条 */}
              <div className="flex items-center gap-1.5">
                {streaming && (
                  <span className="inline-block h-2 w-2 rounded-full bg-[#34c759] shadow-[0_0_8px_rgba(52,199,89,0.7)]" />
                )}
                <span className="truncate text-[13px] font-semibold tracking-[-0.01em]">
                  {item.title}
                </span>
              </div>
              <span className="mt-1 font-mono text-[11px] tabular-nums text-[#6e6e73] dark:text-[#a1a1a6]">
                {item.subtitle}
                {!item.isCollapsedPlaceholder && item.refreshHz > 0 ? ` · ${item.refreshHz}Hz` : ''}
              </span>

              {/* 底部主屏支架/平板微饰线 */}
              <span
                className={`mt-2 h-[3px] rounded-full ${
                  item.isVirtual ? 'w-7 bg-[#0071e3]/45 dark:bg-[#0a84ff]/55' : 'w-10 bg-black/15 dark:bg-white/20'
                }`}
              />
            </button>
          )
        })}
      </div>

      <p className="relative mt-2 text-center text-[12px] text-[#6e6e73] dark:text-[#8e8e93]">
        点击上方屏幕切换投送目标 · 按 Windows 实际桌面坐标比例排列
      </p>
    </div>
  )
}
