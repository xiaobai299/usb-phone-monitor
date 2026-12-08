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
    ? 'bg-[#34c759]/12 text-[#1d7a36] dark:bg-[#30d158]/18 dark:text-[#30d158]'
    : 'bg-rose-500/12 text-rose-700 dark:bg-rose-500/20 dark:text-rose-300'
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
    { label: 'ADB 授权', value: result?.adbAuthorized },
    { label: '触控/输入权限', value: result?.touchInject },
    { label: 'UHID 虚拟键盘', value: result?.uhidKeyboard },
    { label: 'FLAG_SECURE', value: result?.hasSecureFlag, badWhenTrue: true },
    { label: '安全键盘', value: result?.secureKeyboardDetected, badWhenTrue: true },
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
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-md"
      role="dialog"
      aria-modal="true"
      aria-label="设备诊断与排查指引"
      onClick={onClose}
    >
      <div
        className="panel max-h-[88vh] w-full max-w-2xl overflow-y-auto p-5"
        onClick={event => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b hairline-divider pb-3.5">
          <div>
            <h2 className="text-[16px] font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">
              设备诊断与排查指引
            </h2>
            <p className="mt-0.5 font-mono text-[12px] text-[#86868b]">{serial}</p>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" className="btn" onClick={() => setReloadToken(token => token + 1)}>
              重新检测
            </button>
            <button type="button" className="btn-primary" onClick={onClose}>
              完成
            </button>
          </div>
        </div>

        <section className="mt-4">
          <h3 className="mb-2.5 text-[13px] font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">
            诊断结果
          </h3>
          {loading ? (
            <div className="surface-inset flex items-center gap-2.5 px-3.5 py-4 text-[13px] text-[#6e6e73] dark:text-[#a1a1a6]">
              <span className="h-4 w-4 animate-spin rounded-full border-2 border-[#0071e3]/25 border-t-[#0071e3]" />
              正在检测设备状态…
            </div>
          ) : error ? (
            <div className="rounded-xl bg-rose-500/10 px-3.5 py-3 text-[13px] text-rose-700 dark:text-rose-300">
              {error}
            </div>
          ) : (
            <div className="space-y-3">
              {visibleChecks.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {visibleChecks.map(item => (
                    <span
                      key={item.label}
                      className={`rounded-lg px-2.5 py-1 text-[12px] font-medium ${checkTone(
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
                <p className="text-[12px] tabular-nums text-[#6e6e73] dark:text-[#a1a1a6]">
                  通过 {summary.ok} · 提醒 {summary.warn} · 异常 {summary.error}
                </p>
              )}

              {checks.length > 0 && (
                <ul className="divide-y hairline-divider rounded-xl border border-black/[0.06] bg-black/[0.015] dark:border-white/[0.08] dark:bg-white/[0.02]">
                  {checks.map((check, index) => {
                    const status = check.status ?? (check.ok || check.passed ? 'ok' : 'error')
                    const icon = status === 'ok' ? '✓' : status === 'warn' ? '!' : '✕'
                    const iconTone =
                      status === 'ok'
                        ? 'text-[#248a3d] dark:text-[#30d158]'
                        : status === 'warn'
                          ? 'text-amber-600 dark:text-amber-300'
                          : 'text-rose-600 dark:text-rose-400'
                    const detail = check.detail ?? check.message
                    return (
                      <li key={`${check.id ?? check.name ?? check.label ?? 'check'}-${index}`} className="px-3.5 py-2.5 text-[12px]">
                        <div className="flex items-start gap-2">
                          <span className={`font-bold ${iconTone}`}>{icon}</span>
                          <span className="font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">
                            {check.label ?? check.name ?? '检查项'}
                          </span>
                          {detail && <span className="text-[#6e6e73] dark:text-[#a1a1a6]">{detail}</span>}
                        </div>
                        {check.recommendation && (
                          <p className="mt-1 pl-5 text-[12px] text-amber-700 dark:text-amber-300">
                            建议：{check.recommendation}
                          </p>
                        )}
                      </li>
                    )
                  })}
                </ul>
              )}

              {findings.length > 0 && (
                <ul className="space-y-2">
                  {findings.map((finding, index) => (
                    <li
                      key={`${finding.title ?? 'finding'}-${index}`}
                      className="rounded-xl bg-amber-500/10 px-3.5 py-2.5 text-[12px]"
                    >
                      <p className="font-semibold text-amber-800 dark:text-amber-200">
                        {finding.title ?? '发现潜在问题'}
                      </p>
                      {(finding.message ?? finding.detail) && (
                        <p className="mt-0.5 text-[#6e6e73] dark:text-[#a1a1a6]">
                          {finding.message ?? finding.detail}
                        </p>
                      )}
                      {finding.suggestion && (
                        <p className="mt-0.5 text-[#6e6e73] dark:text-[#a1a1a6]">建议：{finding.suggestion}</p>
                      )}
                    </li>
                  ))}
                </ul>
              )}

              {suggestions.length > 0 && (
                <ul className="list-inside list-disc space-y-1 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                  {suggestions.map((suggestion, index) => (
                    <li key={`${suggestion}-${index}`}>{suggestion}</li>
                  ))}
                </ul>
              )}

              {result && (
                <details className="surface-inset px-3 py-2">
                  <summary className="cursor-pointer text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    查看原始诊断 JSON
                  </summary>
                  <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-[11px] text-[#6e6e73] dark:text-[#a1a1a6]">
                    {JSON.stringify(result, null, 2)}
                  </pre>
                </details>
              )}
            </div>
          )}
        </section>

        <section className="mt-5">
          <h3 className="mb-2.5 text-[13px] font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">
            国产 ROM 权限指引
          </h3>
          <div className="divide-y hairline-divider rounded-xl border border-black/[0.06] bg-black/[0.015] dark:border-white/[0.08] dark:bg-white/[0.02]">
            {GUIDE_ITEMS.map(item => (
              <div key={item.rom} className="px-3.5 py-3">
                <p className="text-[13px] font-medium text-[#1d1d1f] dark:text-[#f5f5f7]">{item.rom}</p>
                <ul className="mt-1 space-y-0.5 text-[12px] leading-relaxed text-[#6e6e73] dark:text-[#a1a1a6]">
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
