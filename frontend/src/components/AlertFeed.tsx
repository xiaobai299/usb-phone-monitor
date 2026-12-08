import { useState } from 'react'
import type { AlertItem } from '../types/api'
import { formatTime } from '../lib/format'

interface AlertFeedProps {
  alerts: AlertItem[]
  onDismiss: (id: string) => void
}

function levelDot(level: AlertItem['level']): string {
  if (level === 'error') return 'bg-rose-500'
  if (level === 'warning') return 'bg-amber-500'
  return 'bg-[#0071e3] dark:bg-[#0a84ff]'
}

export function AlertFeed({ alerts, onDismiss }: AlertFeedProps) {
  const [open, setOpen] = useState(false)

  if (alerts.length === 0) return null

  return (
    <section className="panel overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen(prev => !prev)}
        className="flex w-full items-center justify-between px-4 py-2.5 text-left transition-colors hover:bg-black/[0.02] dark:hover:bg-white/[0.03]"
      >
        <div className="flex items-center gap-2 text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">
          <span className={`inline-block h-2 w-2 rounded-full ${levelDot(alerts[0].level)}`} />
          <span>最近事件与提醒</span>
          <span className="font-mono text-[12px] text-[#86868b]">({alerts.length})</span>
        </div>
        <span className="text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
          {open ? '收起' : alerts[0].message.slice(0, 36)}
        </span>
      </button>

      {open && (
        <ul className="max-h-52 divide-y hairline-divider overflow-y-auto border-t hairline-divider">
          {alerts.map(alert => (
            <li key={alert.id} className="flex items-start gap-2.5 px-4 py-2.5">
              <span className={`mt-1.5 inline-block h-1.5 w-1.5 shrink-0 rounded-full ${levelDot(alert.level)}`} />
              <div className="min-w-0 flex-1">
                <p className="text-[12px] leading-snug text-[#1d1d1f] dark:text-[#f5f5f7]">{alert.message}</p>
                <p className="mt-0.5 font-mono text-[11px] text-[#86868b]">
                  {formatTime(alert.at)}
                  {alert.serial ? ` · ${alert.serial}` : ''}
                </p>
              </div>
              <button
                type="button"
                className="shrink-0 rounded px-1.5 text-[14px] text-[#86868b] transition-colors hover:text-[#1d1d1f] dark:hover:text-[#f5f5f7]"
                aria-label="忽略该提醒"
                onClick={() => onDismiss(alert.id)}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
