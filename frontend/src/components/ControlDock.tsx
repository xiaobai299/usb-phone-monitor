import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import type { ControlApi } from '../hooks/useControl'
import { api } from '../lib/api'
import { errorMessage } from '../lib/format'
import { ScreenshotModal } from './ScreenshotModal'
import { ToggleSwitch } from './ui/Controls'

interface ControlDockProps {
  serial: string
  control: ControlApi
  onRefresh: () => void | Promise<void>
  onOpenDiagnostics?: () => void
}

interface Feedback {
  ok: boolean
  message: string
}

interface ScreenshotPreview {
  url: string
  blob: Blob
  capturedAt: number
}

interface QuickActionItem {
  id: string
  label: string
  icon: ReactNode
  onClick: () => void
}

export function ControlDock({ serial, control, onRefresh, onOpenDiagnostics }: ControlDockProps) {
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
          // 非 JSON 错误响应
        }
        throw new Error(serverMessage || `截屏失败（HTTP ${response.status}）`)
      }
      const blob = await response.blob()
      if (blob.size === 0 || (blob.type && !blob.type.startsWith('image/'))) {
        throw new Error('截屏返回数据无效，请确认设备已连接且屏幕可用')
      }
      const url = URL.createObjectURL(blob)
      replaceScreenshot({ url, blob, capturedAt: Date.now() })
      setFeedback({ ok: true, message: '已获取截屏' })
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
        ? { ok: true, message: '已发送文本到设备' }
        : { ok: false, message: '控制通道未连接，无法发送' },
    )
    if (sent) setKeyboardText('')
  }

  const channelOpen = control.status === 'open'

  const quickActions: QuickActionItem[] = [
    {
      id: 'back',
      label: '返回',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <path strokeLinecap="round" strokeLinejoin="round" d="M15 18l-6-6 6-6" />
        </svg>
      ),
      onClick: () => void runAction('back', () => api.keyevent(serial, 4)),
    },
    {
      id: 'home',
      label: '主页',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <circle cx="12" cy="12" r="5" />
        </svg>
      ),
      onClick: () => void runAction('home', () => api.keyevent(serial, 3)),
    },
    {
      id: 'recents',
      label: '多任务',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <rect x="6" y="6" width="12" height="12" rx="2" />
        </svg>
      ),
      onClick: () => void runAction('recents', () => api.keyevent(serial, 187)),
    },
    {
      id: 'screenshot',
      label: pending === 'screenshot' ? '截屏中' : '截屏',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <path strokeLinecap="round" strokeLinejoin="round" d="M4 8V6a2 2 0 012-2h2M16 4h2a2 2 0 012 2v2M20 16v2a2 2 0 01-2 2h-2M8 20H6a2 2 0 01-2-2v-2" />
          <circle cx="12" cy="12" r="3" />
        </svg>
      ),
      onClick: () => void handleScreenshot(),
    },
    {
      id: 'wake',
      label: '亮屏',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <circle cx="12" cy="12" r="3.5" />
          <path strokeLinecap="round" d="M12 3v2M12 19v2M4.93 4.93l1.4 1.4M17.66 17.66l1.4 1.4M3 12h2M19 12h2" />
        </svg>
      ),
      onClick: () => void runAction('wake', () => api.power(serial, 'wake')),
    },
    {
      id: 'sleep',
      label: '息屏',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <path strokeLinecap="round" strokeLinejoin="round" d="M20 15.2A8 8 0 018.8 4 8.5 8.5 0 1020 15.2z" />
        </svg>
      ),
      onClick: () => void runAction('sleep', () => api.power(serial, 'sleep')),
    },
    {
      id: 'vol-up',
      label: '音量 +',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <path strokeLinecap="round" strokeLinejoin="round" d="M11 5L6 9H3v6h3l5 4V5zM16 12h5M18.5 9.5v5" />
        </svg>
      ),
      onClick: () => void runAction('vol-up', () => api.keyevent(serial, 24)),
    },
    {
      id: 'vol-down',
      label: '音量 −',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4" stroke="currentColor" strokeWidth="1.8">
          <path strokeLinecap="round" strokeLinejoin="round" d="M11 5L6 9H3v6h3l5 4V5zM16 12h5" />
        </svg>
      ),
      onClick: () => void runAction('vol-down', () => api.keyevent(serial, 25)),
    },
  ]

  return (
    <section className="panel space-y-4 p-4">
      <div className="flex items-center justify-between">
        <h2 className="text-[15px] font-semibold tracking-[-0.015em] text-[#1d1d1f] dark:text-[#f5f5f7]">
          快捷控制
        </h2>
        <div className="flex items-center gap-2">
          <span className="inline-flex items-center gap-1.5 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
            <span
              className={`inline-block h-1.5 w-1.5 rounded-full ${
                channelOpen ? 'bg-[#34c759]' : 'bg-amber-500'
              }`}
            />
            {channelOpen ? '已就绪' : '通道未连'}
          </span>
          {onOpenDiagnostics && (
            <button
              type="button"
              className="btn-subtle px-2 py-1 text-[12px] text-[#0071e3] dark:text-[#409cff]"
              onClick={onOpenDiagnostics}
            >
              诊断
            </button>
          )}
        </div>
      </div>

      {/* 图标化高频操作网格 */}
      <div className="grid grid-cols-4 gap-2">
        {quickActions.map(item => (
          <button
            key={item.id}
            type="button"
            disabled={pending !== null}
            onClick={item.onClick}
            className="flex flex-col items-center justify-center gap-1 rounded-xl border border-black/[0.07] bg-black/[0.02] px-1.5 py-2.5 text-[#1d1d1f] transition-colors duration-150 hover:bg-black/[0.06] active:scale-[0.98] disabled:opacity-45 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-[#f5f5f7] dark:hover:bg-white/[0.08]"
          >
            <span className="text-[#0071e3] dark:text-[#409cff]">{item.icon}</span>
            <span className="text-[11px] font-medium">{item.label}</span>
          </button>
        ))}
      </div>

      {/* 剪贴板与文本直输 */}
      <div className="space-y-3 border-t hairline-divider pt-3.5">
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-[12px] font-medium text-[#6e6e73] dark:text-[#a1a1a6]">剪贴板推送</span>
            <div className="flex items-center gap-2 text-[12px] text-[#6e6e73] dark:text-[#a1a1a6]">
              <span>自动粘贴</span>
              <ToggleSwitch
                checked={pasteAfterSet}
                label="写入剪贴板后自动粘贴"
                onChange={setPasteAfterSet}
              />
            </div>
          </div>
          <div className="flex gap-2">
            <input
              className="field"
              value={clipboardText}
              onChange={event => setClipboardText(event.target.value)}
              placeholder="发送到手机剪贴板…"
            />
            <button
              type="button"
              className="btn shrink-0"
              disabled={pending !== null || clipboardText.trim().length === 0}
              onClick={() => void handleClipboard()}
            >
              {pending === 'clipboard' ? '发送中' : '发送'}
            </button>
          </div>
        </div>

        <div className="space-y-2">
          <span className="block text-[12px] font-medium text-[#6e6e73] dark:text-[#a1a1a6]">
            实时文本输入
          </span>
          <div className="flex gap-2">
            <input
              className="field"
              value={keyboardText}
              onChange={event => setKeyboardText(event.target.value)}
              placeholder="输入后回车键入手机…"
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
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              className="btn py-1.5 text-[12px]"
              disabled={!channelOpen}
              onClick={() => control.sendKey('press', 'Backspace', 'Backspace')}
            >
              退格
            </button>
            <button
              type="button"
              className="btn py-1.5 text-[12px]"
              disabled={!channelOpen}
              onClick={() => control.sendKey('press', 'Enter', 'Enter')}
            >
              回车
            </button>
          </div>
        </div>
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
