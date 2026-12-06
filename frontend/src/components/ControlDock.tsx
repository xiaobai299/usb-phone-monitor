import { useEffect, useRef, useState } from 'react'
import type { ControlApi } from '../hooks/useControl'
import { api } from '../lib/api'
import { errorMessage } from '../lib/format'
import { ScreenshotModal } from './ScreenshotModal'

interface ControlDockProps {
  serial: string
  control: ControlApi
  onRefresh: () => void | Promise<void>
}

interface Feedback {
  ok: boolean
  message: string
}

const KEY_BUTTONS: { label: string; keycode: number }[] = [
  { label: '返回', keycode: 4 },
  { label: 'Home', keycode: 3 },
  { label: '多任务', keycode: 187 },
  { label: '回车', keycode: 66 },
  { label: '音量 +', keycode: 24 },
  { label: '音量 −', keycode: 25 },
  { label: '电源键', keycode: 26 },
]

const CHANNEL_LABEL: Record<ControlApi['status'], string> = {
  idle: '未连接',
  connecting: '连接中',
  open: '已连接',
  closed: '已断开',
}

const CHANNEL_DOT: Record<ControlApi['status'], string> = {
  idle: 'bg-slate-500',
  connecting: 'bg-amber-400 animate-pulse',
  open: 'bg-emerald-400 animate-pulse',
  closed: 'bg-rose-500',
}

interface ScreenshotPreview {
  url: string
  blob: Blob
  capturedAt: number
}

export function ControlDock({ serial, control, onRefresh }: ControlDockProps) {
  const [pending, setPending] = useState<string | null>(null)
  const [feedback, setFeedback] = useState<Feedback | null>(null)
  const [clipboardText, setClipboardText] = useState('')
  const [pasteAfterSet, setPasteAfterSet] = useState(true)
  const [keyboardText, setKeyboardText] = useState('')
  const [screenshot, setScreenshot] = useState<ScreenshotPreview | null>(null)
  const screenshotUrlRef = useRef<string | null>(null)

  const replaceScreenshot = (next: ScreenshotPreview | null) => {
    if (screenshotUrlRef.current && screenshotUrlRef.current !== next?.url) {
      URL.revokeObjectURL(screenshotUrlRef.current)
    }
    screenshotUrlRef.current = next?.url ?? null
    setScreenshot(next)
  }

  useEffect(() => {
    replaceScreenshot(null)
    setFeedback(null)
  }, [serial])

  useEffect(() => {
    return () => {
      if (screenshotUrlRef.current) {
        URL.revokeObjectURL(screenshotUrlRef.current)
        screenshotUrlRef.current = null
      }
    }
  }, [])

  const runAction = async (key: string, action: () => Promise<unknown>) => {
    if (pending) return
    setPending(key)
    setFeedback(null)
    try {
      await action()
      setFeedback({ ok: true, message: '指令已执行' })
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      setPending(null)
      void onRefresh()
    }
  }

  const handleScreenshot = async () => {
    if (pending) return
    setPending('screenshot')
    setFeedback(null)
    try {
      const response = await fetch(api.screenshotUrl(serial), { cache: 'no-store' })
      if (!response.ok) {
        let serverMessage = ''
        try {
          const errJson = (await response.json()) as { message?: unknown }
          if (typeof errJson?.message === 'string') serverMessage = errJson.message
        } catch {
          // 非 JSON 错误响应，按状态码兜底
        }
        throw new Error(serverMessage || `截屏失败（HTTP ${response.status}）`)
      }
      const blob = await response.blob()
      if (blob.size === 0 || (blob.type && !blob.type.startsWith('image/'))) {
        throw new Error('截屏返回数据无效，请确认设备已连接且屏幕可用')
      }
      const url = URL.createObjectURL(blob)
      replaceScreenshot({ url, blob, capturedAt: Date.now() })
      setFeedback({ ok: true, message: '已获取截屏，可在预览窗口查看、复制或保存' })
    } catch (err) {
      setFeedback({ ok: false, message: errorMessage(err) })
    } finally {
      setPending(null)
    }
  }

  const handleClipboard = async () => {
    if (!clipboardText.trim() || pending) return
    await runAction('clipboard', () => api.clipboard(serial, clipboardText, pasteAfterSet))
  }

  const handleSendText = () => {
    if (!keyboardText) return
    const sent = control.sendText(keyboardText)
    setFeedback(
      sent
        ? { ok: true, message: '文本已通过控制通道发送' }
        : { ok: false, message: '控制通道未连接，无法发送文本' },
    )
  }

  const channelOpen = control.status === 'open'

  return (
    <section className="panel p-4">
      <div className="flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">快捷操作</h2>
        <span className="inline-flex items-center gap-1.5 text-[10px] text-slate-500">
          <span className={`inline-block h-1.5 w-1.5 rounded-full ${CHANNEL_DOT[control.status]}`} />
          控制通道 {CHANNEL_LABEL[control.status]}
        </span>
      </div>

      <div className="mt-3 grid grid-cols-4 gap-2">
        {KEY_BUTTONS.map(button => (
          <button
            key={button.keycode}
            type="button"
            className="btn"
            disabled={pending !== null}
            onClick={() => void runAction(`key-${button.keycode}`, () => api.keyevent(serial, button.keycode))}
          >
            {pending === `key-${button.keycode}` ? '…' : button.label}
          </button>
        ))}
      </div>

      <div className="mt-2 grid grid-cols-3 gap-2">
        <button
          type="button"
          className="btn"
          disabled={pending !== null}
          onClick={() => void runAction('wake', () => api.power(serial, 'wake'))}
        >
          唤醒
        </button>
        <button
          type="button"
          className="btn"
          disabled={pending !== null}
          onClick={() => void runAction('sleep', () => api.power(serial, 'sleep'))}
        >
          息屏
        </button>
        <button
          type="button"
          className="btn"
          disabled={pending !== null}
          onClick={() => void handleScreenshot()}
        >
          {pending === 'screenshot' ? '截屏中…' : '截屏'}
        </button>
      </div>

      <div className="mt-4 space-y-2">
        <h3 className="text-[11px] font-semibold text-slate-400">剪贴板</h3>
        <div className="flex gap-2">
          <input
            className="field"
            value={clipboardText}
            onChange={event => setClipboardText(event.target.value)}
            placeholder="要发送到手机的文本"
          />
          <button
            type="button"
            className="btn shrink-0"
            disabled={pending !== null || clipboardText.trim().length === 0}
            onClick={() => void handleClipboard()}
          >
            {pending === 'clipboard' ? '发送中…' : '发送'}
          </button>
        </div>
        <label className="flex items-center gap-1.5 text-[11px] text-slate-500">
          <input
            type="checkbox"
            className="accent-cyan-400"
            checked={pasteAfterSet}
            onChange={event => setPasteAfterSet(event.target.checked)}
          />
          写入后自动粘贴到当前输入框
        </label>
      </div>

      <div className="mt-4 space-y-2">
        <h3 className="text-[11px] font-semibold text-slate-400">文本输入（控制通道）</h3>
        <div className="flex gap-2">
          <input
            className="field"
            value={keyboardText}
            onChange={event => setKeyboardText(event.target.value)}
            placeholder="输入要键入手机的文本"
            onKeyDown={event => {
              if (event.key === 'Enter') {
                event.preventDefault()
                handleSendText()
              }
            }}
          />
          <button
            type="button"
            className="btn shrink-0"
            disabled={!channelOpen || keyboardText.length === 0}
            onClick={handleSendText}
          >
            键入
          </button>
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            className="btn flex-1"
            disabled={!channelOpen}
            onClick={() => control.sendKey('press', 'Backspace', 'Backspace')}
          >
            退格
          </button>
          <button
            type="button"
            className="btn flex-1"
            disabled={!channelOpen}
            onClick={() => control.sendKey('press', 'Enter', 'Enter')}
          >
            回车
          </button>
        </div>
        {!channelOpen && (
          <p className="text-[10px] text-slate-600">
            控制通道未连接时，文本输入不可用（可先使用上方 ADB 快捷键）。
          </p>
        )}
      </div>

      {control.lastAck && (
        <p className="mt-3 truncate text-[10px] text-slate-600" title={control.lastAck.message}>
          最近回执：{control.lastAck.type}
          {typeof control.lastAck.code === 'number' ? ` (code=${control.lastAck.code})` : ''}
          {control.lastAck.message ? ` · ${control.lastAck.message}` : ''}
        </p>
      )}

      {feedback && (
        <p className={`mt-2 text-[11px] ${feedback.ok ? 'text-emerald-300' : 'text-rose-300'}`}>{feedback.message}</p>
      )}

      {screenshot && (
        <ScreenshotModal
          serial={serial}
          imageUrl={screenshot.url}
          blob={screenshot.blob}
          capturedAt={screenshot.capturedAt}
          capturing={pending === 'screenshot'}
          onRetake={() => void handleScreenshot()}
          onClose={() => replaceScreenshot(null)}
        />
      )}
    </section>
  )
}
