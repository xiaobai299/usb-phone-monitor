import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { api } from '../lib/api'
import { errorMessage } from '../lib/format'
import type { DeviceInfo, UnlockMethod } from '../types/api'
import { SegmentedControl, ToggleSwitch } from './ui/Controls'

interface UnlockPanelProps {
  device: DeviceInfo
  onRefresh: () => void | Promise<void>
}

type Tab = 'password' | 'pattern'
type Busy = 'wake' | 'password' | 'pattern' | null

interface Feedback {
  ok: boolean
  message: string
}

const METHOD_OPTIONS: { value: UnlockMethod; label: string }[] = [
  { value: 'auto', label: '自动（优先 UHID）' },
  { value: 'uhid', label: 'UHID 虚拟键盘' },
  { value: 'scrcpy_text', label: 'scrcpy 文本注入' },
  { value: 'adb_input', label: 'ADB input（兜底）' },
]

const PATTERN_NODES = [1, 2, 3, 4, 5, 6, 7, 8, 9]
const sleep = (ms: number) => new Promise<void>(resolve => window.setTimeout(resolve, ms))

function nodeX(node: number): number {
  return ((node - 1) % 3) * (100 / 3) + 100 / 6
}

function nodeY(node: number): number {
  return Math.floor((node - 1) / 3) * (100 / 3) + 100 / 6
}

export function UnlockPanel({ device, onRefresh }: UnlockPanelProps) {
  const locked = device.screen.isLocked
  const [expanded, setExpanded] = useState(locked)
  const [tab, setTab] = useState<Tab>('password')
  const [credential, setCredential] = useState('')
  const [method, setMethod] = useState<UnlockMethod>('auto')
  const [swipeBeforeInput, setSwipeBeforeInput] = useState(true)
  const [pressEnter, setPressEnter] = useState(true)
  const [pattern, setPattern] = useState<number[]>([])
  const [busy, setBusy] = useState<Busy>(null)
  const [feedback, setFeedback] = useState<Feedback | null>(null)

  // 切换设备或锁屏态变化时，自动与当前设备锁屏状态保持一致
  useEffect(() => {
    setExpanded(locked)
  }, [locked, device.serial])

  const isBusy = busy !== null

  const finish = () => {
    setBusy(null)
    void onRefresh()
  }

  const handleWakeAndSwipe = async () => {
    if (isBusy) return
    setBusy('wake')
    setFeedback(null)
    try {
      await api.power(device.serial, 'wake')
      await sleep(450)
      await api.swipeUp(device.serial)
      setFeedback({ ok: true, message: '已唤醒并上滑锁屏界面' })
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      finish()
    }
  }

  const handlePasswordUnlock = async (event: FormEvent) => {
    event.preventDefault()
    if (isBusy || credential.length === 0) return
    setBusy('password')
    setFeedback(null)
    try {
      const result = await api.unlock(device.serial, {
        mode: 'pin_or_password',
        credential,
        method,
        swipeBeforeInput,
        pressEnter,
      })
      setFeedback({
        ok: result.unlocked,
        message: result.unlocked
          ? `解锁成功（${result.methodUsed || method}）`
          : '已提交解锁，设备仍处于锁定状态',
      })
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      setCredential('')
      finish()
    }
  }

  const handlePatternUnlock = async () => {
    if (isBusy) return
    if (pattern.length < 4) {
      setFeedback({ ok: false, message: '图案至少连接 4 个点' })
      return
    }
    setBusy('pattern')
    setFeedback(null)
    try {
      const result = await api.unlock(device.serial, {
        mode: 'pattern',
        patternNodes: pattern,
        method,
        swipeBeforeInput,
      })
      setFeedback({
        ok: result.unlocked,
        message: result.unlocked
          ? `图案解锁成功（${result.methodUsed || method}）`
          : '已执行图案解锁，设备仍处于锁定状态',
      })
      if (result.unlocked) setPattern([])
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      finish()
    }
  }

  const toggleNode = (node: number) => {
    if (isBusy) return
    setPattern(prev => (prev.includes(node) ? prev : [...prev, node]))
  }

  return (
    <section
      className={`panel overflow-hidden ${
        locked ? 'ring-1 ring-amber-500/35' : ''
      }`}
    >
      <button
        type="button"
        onClick={() => setExpanded(prev => !prev)}
        className="flex w-full items-center justify-between gap-3 px-4 py-3.5 text-left transition-colors hover:bg-black/[0.02] dark:hover:bg-white/[0.03]"
      >
        <div className="flex items-center gap-2.5">
          <span
            className={`flex h-7 w-7 items-center justify-center rounded-lg ${
              locked
                ? 'bg-amber-500/15 text-amber-600 dark:text-amber-300'
                : 'bg-[#34c759]/15 text-[#248a3d] dark:text-[#30d158]'
            }`}
          >
            <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" aria-hidden="true">
              <rect x="5" y="10" width="14" height="10" rx="2" stroke="currentColor" strokeWidth="1.7" />
              <path
                d={locked ? 'M8 10V7.5a4 4 0 0 1 8 0V10' : 'M8 10V7.5a4 4 0 0 1 7.5-2'}
                stroke="currentColor"
                strokeWidth="1.7"
                strokeLinecap="round"
              />
            </svg>
          </span>
          <div>
            <h2 className="text-[14px] font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">锁屏解锁</h2>
            <p
              className={`text-[12px] ${
                locked ? 'text-amber-600 dark:text-amber-300' : 'text-[#6e6e73] dark:text-[#a1a1a6]'
              }`}
            >
              {locked ? '设备已锁定，可在此直接解锁' : '当前已解锁（点击展开）'}
            </p>
          </div>
        </div>

        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          className={`h-4 w-4 shrink-0 text-[#86868b] transition-transform duration-150 ${
            expanded ? 'rotate-180' : ''
          }`}
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="M6 9l6 6 6-6" />
        </svg>
      </button>

      {expanded && (
        <div className="space-y-3.5 border-t hairline-divider p-4">
          <div className="flex items-center justify-between gap-2">
            <SegmentedControl<Tab>
              size="sm"
              ariaLabel="解锁模式"
              value={tab}
              onChange={setTab}
              options={[
                { value: 'password', label: '密码 / PIN' },
                { value: 'pattern', label: '3×3 图案' },
              ]}
            />
            <button
              type="button"
              className="btn py-1 text-[12px]"
              disabled={isBusy}
              onClick={() => void handleWakeAndSwipe()}
            >
              {busy === 'wake' ? '执行中' : '唤醒上滑'}
            </button>
          </div>

          {tab === 'password' ? (
            <form className="space-y-2.5" onSubmit={event => void handlePasswordUnlock(event)}>
              <input
                type="password"
                className="field font-mono tracking-widest"
                value={credential}
                onChange={event => setCredential(event.target.value)}
                placeholder="输入锁屏 PIN 或密码"
                autoComplete="off"
                name="device-unlock-credential"
                aria-label="锁屏密码"
              />
              <button
                type="submit"
                className="btn-primary w-full py-2"
                disabled={isBusy || credential.length === 0}
              >
                {busy === 'password' ? '正在解锁…' : '解锁并进入桌面'}
              </button>
            </form>
          ) : (
            <div className="space-y-3">
              <div className="relative mx-auto aspect-square w-full max-w-[200px]">
                <div className="grid h-full w-full grid-cols-3 gap-3">
                  {PATTERN_NODES.map(node => {
                    const index = pattern.indexOf(node)
                    const active = index >= 0
                    return (
                      <button
                        key={node}
                        type="button"
                        onClick={() => toggleNode(node)}
                        aria-label={`图案节点 ${node}`}
                        className={`flex items-center justify-center rounded-full border font-mono text-[12px] font-semibold transition-colors ${
                          active
                            ? 'border-[#0071e3] bg-[#0071e3] text-white dark:border-[#0a84ff] dark:bg-[#0a84ff]'
                            : 'border-black/15 bg-black/[0.03] text-[#86868b] hover:border-[#0071e3]/60 dark:border-white/15 dark:bg-white/[0.04]'
                        }`}
                      >
                        {active ? index + 1 : ''}
                      </button>
                    )
                  })}
                </div>
                <svg viewBox="0 0 100 100" className="pointer-events-none absolute inset-0 h-full w-full">
                  {pattern.length > 1 && (
                    <polyline
                      points={pattern.map(node => `${nodeX(node)},${nodeY(node)}`).join(' ')}
                      fill="none"
                      stroke="#0071e3"
                      strokeWidth="2.4"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  )}
                </svg>
              </div>
              <div className="flex items-center justify-between gap-2 text-[12px]">
                <span className="font-mono text-[#6e6e73] dark:text-[#a1a1a6]">
                  {pattern.length > 0 ? pattern.join(' → ') : '点击绘制图案'}
                </span>
                <div className="flex gap-1.5">
                  <button
                    type="button"
                    className="btn py-1 text-[12px]"
                    disabled={pattern.length === 0}
                    onClick={() => setPattern(prev => prev.slice(0, -1))}
                  >
                    撤销
                  </button>
                  <button
                    type="button"
                    className="btn py-1 text-[12px]"
                    disabled={pattern.length === 0}
                    onClick={() => setPattern([])}
                  >
                    清空
                  </button>
                </div>
              </div>
              <button
                type="button"
                className="btn-primary w-full py-2"
                disabled={isBusy || pattern.length < 4}
                onClick={() => void handlePatternUnlock()}
              >
                {busy === 'pattern' ? '正在解锁…' : '提交图案解锁'}
              </button>
            </div>
          )}

          {/* 精简选项行 */}
          <div className="space-y-2 border-t hairline-divider pt-3 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
            <div className="flex items-center justify-between">
              <span>输入前自动上滑</span>
              <ToggleSwitch checked={swipeBeforeInput} label="输入前自动上滑" onChange={setSwipeBeforeInput} />
            </div>
            {tab === 'password' && (
              <div className="flex items-center justify-between">
                <span>提交后按回车</span>
                <ToggleSwitch checked={pressEnter} label="提交后按回车" onChange={setPressEnter} />
              </div>
            )}
            <label className="flex items-center justify-between gap-2 pt-0.5">
              <span>注入通道</span>
              <select
                className="rounded-lg border border-black/10 bg-black/[0.03] px-2 py-1 text-[12px] text-[#1d1d1f] focus:border-[#0071e3] focus:outline-none dark:border-white/10 dark:bg-white/[0.06] dark:text-[#f5f5f7]"
                value={method}
                onChange={event => setMethod(event.target.value as UnlockMethod)}
              >
                {METHOD_OPTIONS.map(option => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <p className="text-[11px] text-[#86868b]">密码仅在内存瞬时传递，提交后立即清空不落盘。</p>
          </div>

          {feedback && (
            <p
              className={`text-[12px] ${
                feedback.ok ? 'text-[#248a3d] dark:text-[#30d158]' : 'text-rose-600 dark:text-rose-400'
              }`}
            >
              {feedback.message}
            </p>
          )}
        </div>
      )}
    </section>
  )
}
