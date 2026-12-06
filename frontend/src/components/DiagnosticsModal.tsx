import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { errorMessage } from '../lib/format'
import type { DiagnoseResult } from '../types/api'

interface DiagnosticsModalProps {
  serial: string
  onClose: () => void
}

const GUIDE_ITEMS: { rom: string; steps: string[] }[] = [
  {
    rom: '小米 / Redmi（MIUI / HyperOS）',
    steps: [
      '设置 → 更多设置 → 开发者选项 → 开启「USB 调试（安全设置）」',
      '锁屏密码界面黑屏时，关闭系统设置中的「安全键盘」',
      '在「USB 调试」弹窗中勾选「一律允许使用这台计算机进行调试」',
    ],
  },
  {
    rom: 'OPPO / 一加 / realme（ColorOS）',
    steps: [
      '开发者选项 → 开启「USB 调试（安全设置）」',
      '关闭「禁止权限监控」与「隐匿锁屏通知」相关限制',
      '必要时关闭「系统分身」后重试',
    ],
  },
  {
    rom: 'vivo / iQOO（OriginOS）',
    steps: [
      '开发者选项 → 开启「USB 调试（安全设置）」',
      '关闭「安全输入法」或切换为系统默认输入法',
    ],
  },
  {
    rom: '华为 / 荣耀（EMUI / HarmonyOS / MagicOS）',
    steps: [
      '关闭「纯净模式」对 ADB 的限制',
      '开发者选项 → 开启「仅充电模式下允许 ADB 调试」',
    ],
  },
  {
    rom: '通用检查',
    steps: [
      '确认数据线支持数据传输（非纯充电线）',
      '手机解锁后重新插拔 USB，并在弹窗中允许调试',
      '若仍无法模拟点击，优先使用 UHID 虚拟键盘方式解锁',
    ],
  },
]

function checkTone(value: boolean, badWhenTrue?: boolean): string {
  const good = badWhenTrue ? !value : value
  return good
    ? 'border-emerald-400/30 bg-emerald-400/10 text-emerald-300'
    : 'border-rose-400/30 bg-rose-400/10 text-rose-300'
}

function checkLabel(value: boolean, badWhenTrue?: boolean): string {
  const good = badWhenTrue ? !value : value
  return good ? '正常' : '异常'
}

export function DiagnosticsModal({ serial, onClose }: DiagnosticsModalProps) {
  const [result, setResult] = useState<DiagnoseResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [reloadToken, setReloadToken] = useState(0)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    api
      .diagnose(serial)
      .then(data => {
        if (!cancelled) setResult(data)
      })
      .catch(err => {
        if (!cancelled) setError(errorMessage(err))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [serial, reloadToken])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  const knownChecks: { label: string; value: boolean | undefined; badWhenTrue?: boolean }[] = [
    { label: 'ADB 授权状态', value: result?.adbAuthorized },
    { label: '模拟点击 / 输入权限', value: result?.touchInject },
    { label: 'UHID 虚拟键盘', value: result?.uhidKeyboard },
    { label: 'FLAG_SECURE 安全窗口', value: result?.hasSecureFlag, badWhenTrue: true },
    { label: '安全键盘检测', value: result?.secureKeyboardDetected, badWhenTrue: true },
  ]
  const visibleChecks = knownChecks.filter(item => typeof item.value === 'boolean')
  const findings = Array.isArray(result?.findings) ? result.findings : []
  const suggestions = Array.isArray(result?.recommendations)
    ? result.recommendations
    : Array.isArray(result?.suggestions)
      ? result.suggestions
      : []
  const checks = Array.isArray(result?.checks) ? result.checks : []
  const summary = result?.summary

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="设备诊断与排查指引"
      onClick={onClose}
    >
      <div
        className="panel max-h-[88vh] w-full max-w-2xl overflow-y-auto p-5"
        onClick={event => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">设备诊断与排查指引</h2>
            <p className="mt-0.5 font-mono text-[11px] text-slate-500">{serial}</p>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" className="btn" onClick={() => setReloadToken(token => token + 1)}>
              重新检测
            </button>
            <button type="button" className="btn" onClick={onClose}>
              关闭
            </button>
          </div>
        </div>

        <section className="mt-4">
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">后端诊断结果</h3>
          {loading ? (
            <div className="flex items-center gap-2 rounded-lg border border-white/10 bg-white/[0.02] px-3 py-4 text-xs text-slate-400">
              <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-cyan-400/30 border-t-cyan-300" />
              正在检测设备状态…
            </div>
          ) : error ? (
            <div className="rounded-lg border border-rose-400/30 bg-rose-500/10 px-3 py-3 text-xs text-rose-200">
              {error}
            </div>
          ) : (
            <div className="space-y-2">
              {visibleChecks.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {visibleChecks.map(item => (
                    <span
                      key={item.label}
                      className={`rounded-md border px-2 py-1 text-[11px] ${checkTone(
                        item.value as boolean,
                        item.badWhenTrue,
                      )}`}
                    >
                      {item.label}：{checkLabel(item.value as boolean, item.badWhenTrue)}
                    </span>
                  ))}
                </div>
              )}

              {summary && (
                <div className="flex flex-wrap gap-2 text-[11px]">
                  <span className="rounded border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 text-emerald-300">
                    通过 {summary.ok}
                  </span>
                  <span className="rounded border border-amber-400/30 bg-amber-400/10 px-2 py-0.5 text-amber-300">
                    警告 {summary.warn}
                  </span>
                  <span className="rounded border border-rose-400/30 bg-rose-400/10 px-2 py-0.5 text-rose-300">
                    异常 {summary.error}
                  </span>
                </div>
              )}

              {checks.length > 0 && (
                <ul className="space-y-1.5">
                  {checks.map((check, index) => {
                    const status = check.status ?? (check.ok || check.passed ? 'ok' : 'error')
                    const icon = status === 'ok' ? '✓' : status === 'warn' ? '!' : '✕'
                    const iconTone =
                      status === 'ok'
                        ? 'text-emerald-300'
                        : status === 'warn'
                          ? 'text-amber-300'
                          : 'text-rose-300'
                    const detail = check.detail ?? check.message
                    return (
                      <li
                        key={`${check.id ?? check.name ?? check.label ?? 'check'}-${index}`}
                        className="rounded-md border border-white/5 bg-white/[0.02] px-2.5 py-2 text-[11px]"
                      >
                        <div className="flex items-start gap-2">
                          <span className={`font-bold ${iconTone}`}>{icon}</span>
                          <span className="font-medium text-slate-200">{check.label ?? check.name ?? '检查项'}</span>
                          {detail && <span className="text-slate-400">{detail}</span>}
                        </div>
                        {check.recommendation && (
                          <p className="mt-1 pl-4 text-[10px] text-amber-300/90">建议：{check.recommendation}</p>
                        )}
                      </li>
                    )
                  })}
                </ul>
              )}

              {findings.length > 0 && (
                <ul className="space-y-1.5">
                  {findings.map((finding, index) => (
                    <li
                      key={`${finding.title ?? 'finding'}-${index}`}
                      className="rounded-md border border-amber-400/20 bg-amber-400/5 px-2 py-1.5 text-[11px]"
                    >
                      <p className="font-medium text-amber-200">{finding.title ?? '发现潜在问题'}</p>
                      {(finding.message ?? finding.detail) && (
                        <p className="mt-0.5 text-slate-400">{finding.message ?? finding.detail}</p>
                      )}
                      {finding.suggestion && <p className="mt-0.5 text-slate-500">建议：{finding.suggestion}</p>}
                    </li>
                  ))}
                </ul>
              )}

              {suggestions.length > 0 && (
                <ul className="list-inside list-disc space-y-0.5 text-[11px] text-slate-400">
                  {suggestions.map((suggestion, index) => (
                    <li key={`${suggestion}-${index}`}>{suggestion}</li>
                  ))}
                </ul>
              )}

              {visibleChecks.length === 0 && checks.length === 0 && findings.length === 0 && suggestions.length === 0 && (
                <p className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-3 text-xs text-slate-400">
                  后端未返回结构化诊断项，请参考下方排查指引。
                </p>
              )}

              {result && (
                <details className="rounded-md border border-white/5 bg-black/20 px-2 py-1.5">
                  <summary className="cursor-pointer text-[11px] text-slate-500">原始诊断数据</summary>
                  <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px] text-slate-500">
                    {JSON.stringify(result, null, 2)}
                  </pre>
                </details>
              )}
            </div>
          )}
        </section>

        <section className="mt-5">
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">国产 ROM 排查指引</h3>
          <div className="space-y-2">
            {GUIDE_ITEMS.map(item => (
              <div key={item.rom} className="rounded-lg border border-white/5 bg-white/[0.02] px-3 py-2">
                <p className="text-[11px] font-semibold text-slate-300">{item.rom}</p>
                <ul className="mt-1 space-y-0.5 text-[11px] leading-relaxed text-slate-500">
                  {item.steps.map(step => (
                    <li key={step}>· {step}</li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  )
}
