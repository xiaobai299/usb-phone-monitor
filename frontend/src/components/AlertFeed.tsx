import type { AlertItem } from '../types/api'
import { formatTime } from '../lib/format'

interface AlertFeedProps {
  alerts: AlertItem[]
  onDismiss: (id: string) => void
}

function levelDot(level: AlertItem['level']): string {
  if (level === 'error') return 'bg-rose-400'
  if (level === 'warning') return 'bg-amber-400'
  return 'bg-sky-400'
}

export function AlertFeed({ alerts, onDismiss }: AlertFeedProps) {
  return (
    <section className="panel p-3">
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">告警与事件</h2>
        <span className="font-mono text-[10px] text-slate-500">{alerts.length}</span>
      </div>
      {alerts.length === 0 ? (
        <p className="py-4 text-center text-[11px] text-slate-600">暂无告警</p>
      ) : (
        <ul className="max-h-56 space-y-1.5 overflow-y-auto pr-1">
          {alerts.map(alert => (
            <li
              key={alert.id}
              className="flex items-start gap-2 rounded-md border border-white/5 bg-white/[0.02] px-2 py-1.5"
            >
              <span className={`mt-1.5 inline-block h-1.5 w-1.5 shrink-0 rounded-full ${levelDot(alert.level)}`} />
              <div className="min-w-0 flex-1">
                <p className="text-[11px] leading-snug text-slate-300">{alert.message}</p>
                <p className="mt-0.5 font-mono text-[10px] text-slate-600">
                  {formatTime(alert.at)}
                  {alert.serial ? ` · ${alert.serial}` : ''}
                  {alert.code ? ` · ${alert.code}` : ''}
                </p>
              </div>
              <button
                type="button"
                className="shrink-0 rounded px-1 text-slate-600 transition hover:text-slate-300"
                aria-label="忽略该告警"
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
