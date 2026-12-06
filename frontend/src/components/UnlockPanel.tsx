import { useState } from 'react'
import type { FormEvent } from 'react'
import { api } from '../lib/api'
import { errorMessage } from '../lib/format'
import type { DeviceInfo, UnlockMethod } from '../types/api'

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
  const [tab, setTab] = useState<Tab>('password')
  const [credential, setCredential] = useState('')
  const [method, setMethod] = useState<UnlockMethod>('auto')
  const [swipeBeforeInput, setSwipeBeforeInput] = useState(true)
  const [pressEnter, setPressEnter] = useState(true)
  const [pattern, setPattern] = useState<number[]>([])
  const [busy, setBusy] = useState<Busy>(null)
  const [feedback, setFeedback] = useState<Feedback | null>(null)

  const locked = device.screen.isLocked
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
      setFeedback({ ok: true, message: '已发送唤醒与上滑，若密码键盘未出现可再次点击' })
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      finish()
    }
  }

  const handleWake = async () => {
    if (isBusy) return
    setBusy('wake')
    setFeedback(null)
    try {
      await api.power(device.serial, 'wake')
      setFeedback({ ok: true, message: '已发送唤醒指令' })
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      finish()
    }
  }

  const handleSwipeUp = async () => {
    if (isBusy) return
    setBusy('wake')
    setFeedback(null)
    try {
      await api.swipeUp(device.serial)
      setFeedback({ ok: true, message: '已发送上滑手势' })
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
          ? `解锁成功（通道：${result.methodUsed || method}）`
          : '解锁请求已执行，但设备仍处于锁定状态',
      })
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      // 密码提交后立即清空，不缓存、不落盘
      setCredential('')
      finish()
    }
  }

  const handlePatternUnlock = async () => {
    if (isBusy) return
    if (pattern.length < 4) {
      setFeedback({ ok: false, message: '图案解锁至少需要连接 4 个点' })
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
          ? `图案解锁成功（通道：${result.methodUsed || method}）`
          : '图案解锁请求已执行，但设备仍处于锁定状态',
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
      className={`panel p-4 ${
        locked ? 'border-amber-400/30 bg-amber-400/[0.03]' : ''
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-2">
          <span
            className={`flex h-7 w-7 items-center justify-center rounded-md ${
              locked ? 'bg-amber-400/10 text-amber-300 ring-1 ring-amber-400/30' : 'bg-emerald-400/10 text-emerald-300 ring-1 ring-emerald-400/30'
            }`}
          >
            <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" aria-hidden="true">
              <rect x="5" y="10" width="14" height="10" rx="2" stroke="currentColor" strokeWidth="1.6" />
              <path
                d={locked ? 'M8 10V7.5a4 4 0 0 1 8 0V10' : 'M8 10V7.5a4 4 0 0 1 7.5-2'}
                stroke="currentColor"
                strokeWidth="1.6"
                strokeLinecap="round"
              />
            </svg>
          </span>
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              锁屏解锁面板
            </h2>
            <p className={`text-[11px] ${locked ? 'text-amber-300' : 'text-emerald-300'}`}>
              {locked ? '设备当前处于锁定状态' : '设备当前已解锁'}
            </p>
          </div>
        </div>

        <div className="ml-auto flex flex-wrap gap-2">
          <button type="button" className="btn" disabled={isBusy} onClick={() => void handleWakeAndSwipe()}>
            {busy === 'wake' ? '执行中…' : '唤醒并上滑'}
          </button>
          <button type="button" className="btn" disabled={isBusy} onClick={() => void handleWake()}>
            仅唤醒
          </button>
          <button type="button" className="btn" disabled={isBusy} onClick={() => void handleSwipeUp()}>
            仅上滑
          </button>
        </div>
      </div>

      <div className="mt-3 flex gap-1 rounded-lg border border-white/5 bg-black/20 p-1 text-[11px]">
        <button
          type="button"
          className={`flex-1 rounded-md px-2 py-1.5 transition ${
            tab === 'password' ? 'bg-cyan-400/15 text-cyan-200' : 'text-slate-500 hover:text-slate-300'
          }`}
          onClick={() => setTab('password')}
        >
          密码 / PIN
        </button>
        <button
          type="button"
          className={`flex-1 rounded-md px-2 py-1.5 transition ${
            tab === 'pattern' ? 'bg-cyan-400/15 text-cyan-200' : 'text-slate-500 hover:text-slate-300'
          }`}
          onClick={() => setTab('pattern')}
        >
          3×3 图案
        </button>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-[11px] text-slate-400">
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            className="accent-cyan-400"
            checked={swipeBeforeInput}
            onChange={event => setSwipeBeforeInput(event.target.checked)}
          />
          输入前自动上滑
        </label>
        {tab === 'password' && (
          <label className="flex items-center gap-1.5">
            <input
              type="checkbox"
              className="accent-cyan-400"
              checked={pressEnter}
              onChange={event => setPressEnter(event.target.checked)}
            />
            提交后按回车
          </label>
        )}
        <label className="ml-auto flex items-center gap-1.5">
          <span className="text-slate-500">注入方式</span>
          <select
            className="rounded-md border border-white/10 bg-[#070d16] px-2 py-1 text-[11px] text-slate-300 focus:border-cyan-400/50 focus:outline-none"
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
      </div>

      {tab === 'password' ? (
        <form className="mt-3 space-y-2" onSubmit={event => void handlePasswordUnlock(event)}>
          <input
            type="password"
            className="field font-mono tracking-widest"
            value={credential}
            onChange={event => setCredential(event.target.value)}
            placeholder="输入锁屏 PIN / 密码"
            autoComplete="off"
            name="device-unlock-credential"
            aria-label="锁屏密码"
          />
          <button
            type="submit"
            className="btn-primary w-full"
            disabled={isBusy || credential.length === 0}
          >
            {busy === 'password' ? '正在解锁…' : '解锁并进入桌面'}
          </button>
          <p className="text-[10px] leading-relaxed text-slate-600">
            密码仅用于本次解锁请求，提交后立即清空，不写入日志、Memorix 记忆或本地存储。
          </p>
        </form>
      ) : (
        <div className="mt-3 space-y-3">
          <div className="relative mx-auto aspect-square w-full max-w-[220px]">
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
                    className={`flex items-center justify-center rounded-full border font-mono text-xs transition ${
                      active
                        ? 'border-cyan-400/70 bg-cyan-400/20 text-cyan-100 shadow-[0_0_12px_rgba(34,211,238,0.25)]'
                        : 'border-white/15 bg-white/[0.03] text-slate-600 hover:border-cyan-400/40 hover:text-slate-300'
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
                  stroke="rgba(34, 211, 238, 0.85)"
                  strokeWidth="2.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              )}
              {pattern.map(node => (
                <circle key={node} cx={nodeX(node)} cy={nodeY(node)} r="2.2" fill="#22d3ee" />
              ))}
            </svg>
          </div>

          <div className="flex flex-wrap items-center justify-center gap-2">
            <span className="font-mono text-[11px] text-slate-500">
              {pattern.length > 0 ? pattern.join(' → ') : '点击九宫格绘制解锁图案'}
            </span>
            <button
              type="button"
              className="btn"
              disabled={pattern.length === 0}
              onClick={() => setPattern(prev => prev.slice(0, -1))}
            >
              撤销
            </button>
            <button type="button" className="btn" disabled={pattern.length === 0} onClick={() => setPattern([])}>
              清空
            </button>
          </div>

          <button
            type="button"
            className="btn-primary w-full"
            disabled={isBusy || pattern.length < 4}
            onClick={() => void handlePatternUnlock()}
          >
            {busy === 'pattern' ? '正在解锁…' : '提交图案解锁'}
          </button>
          <p className="text-[10px] leading-relaxed text-slate-600">
            按 1~9 九宫格编号生成 patternNodes，由后端以连续触摸轨迹注入，适用于图案解锁设备。
          </p>
        </div>
      )}

      {feedback && (
        <p className={`mt-2 text-[11px] ${feedback.ok ? 'text-emerald-300' : 'text-rose-300'}`}>
          {feedback.message}
        </p>
      )}
    </section>
  )
}
