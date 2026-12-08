import { useEffect, useState } from 'react'
import { errorMessage, formatTime } from '../lib/format'

interface ScreenshotModalProps {
  serial: string
  imageUrl: string
  blob: Blob
  capturedAt: number
  capturing: boolean
  onRetake: () => void
  onClose: () => void
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function buildFileName(serial: string, timestamp: number): string {
  const dt = new Date(timestamp)
  const pad = (n: number) => String(n).padStart(2, '0')
  const stamp = `${dt.getFullYear()}${pad(dt.getMonth() + 1)}${pad(dt.getDate())}-${pad(dt.getHours())}${pad(dt.getMinutes())}${pad(dt.getSeconds())}`
  const safeSerial = serial.replace(/[^A-Za-z0-9._-]/g, '_') || 'device'
  return `screenshot-${safeSerial}-${stamp}.png`
}

export function ScreenshotModal({
  serial,
  imageUrl,
  blob,
  capturedAt,
  capturing,
  onRetake,
  onClose,
}: ScreenshotModalProps) {
  const [dimensions, setDimensions] = useState<{ width: number; height: number } | null>(null)
  const [busy, setBusy] = useState<'save' | 'copy' | null>(null)
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null)

  useEffect(() => {
    setDimensions(null)
    setNotice(null)
  }, [imageUrl])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  const fileName = buildFileName(serial, capturedAt)

  const handleSave = async () => {
    if (busy) return
    setBusy('save')
    setNotice(null)
    try {
      const desktopSave = window.desktopApp?.savePng
      if (typeof desktopSave === 'function') {
        const bytes = new Uint8Array(await blob.arrayBuffer())
        const res = await desktopSave(fileName, bytes)
        if (res.saved) {
          setNotice({ ok: true, text: res.path ? `已保存：${res.path}` : `已保存 ${fileName}` })
        }
        return
      }
      const link = document.createElement('a')
      link.href = imageUrl
      link.download = fileName
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      setNotice({ ok: true, text: `已下载 ${fileName}` })
    } catch (err) {
      setNotice({ ok: false, text: errorMessage(err) })
    } finally {
      setBusy(null)
    }
  }

  const handleCopy = async () => {
    if (busy) return
    setBusy('copy')
    setNotice(null)
    try {
      const desktopCopy = window.desktopApp?.copyPng
      if (typeof desktopCopy === 'function') {
        const bytes = new Uint8Array(await blob.arrayBuffer())
        await desktopCopy(bytes)
        setNotice({ ok: true, text: '已复制到系统剪贴板' })
        return
      }
      if (typeof ClipboardItem === 'undefined' || !navigator.clipboard?.write) {
        throw new Error('当前浏览器不支持写入图片剪贴板，请使用「保存 PNG」')
      }
      await navigator.clipboard.write([
        new ClipboardItem({ [blob.type || 'image/png']: blob }),
      ])
      setNotice({ ok: true, text: '已复制到系统剪贴板' })
    } catch (err) {
      setNotice({ ok: false, text: errorMessage(err) })
    } finally {
      setBusy(null)
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-md"
      role="dialog"
      aria-modal="true"
      aria-label="手机截屏预览"
      onClick={onClose}
    >
      <div
        className="panel flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden p-5"
        onClick={event => event.stopPropagation()}
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b hairline-divider pb-3.5">
          <div>
            <h2 className="text-[15px] font-semibold text-[#1d1d1f] dark:text-[#f5f5f7]">手机截屏预览</h2>
            <p className="mt-0.5 font-mono text-[12px] text-[#86868b]">
              {serial} · {formatTime(capturedAt)}
              {dimensions ? ` · ${dimensions.width}×${dimensions.height}` : ''}
              {` · ${formatSize(blob.size)}`}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn"
              disabled={capturing || busy !== null}
              onClick={onRetake}
            >
              {capturing ? '截屏中…' : '重拍'}
            </button>
            <button
              type="button"
              className="btn"
              disabled={capturing || busy !== null}
              onClick={() => void handleCopy()}
            >
              {busy === 'copy' ? '复制中…' : '复制'}
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={capturing || busy !== null}
              onClick={() => void handleSave()}
            >
              {busy === 'save' ? '保存中…' : '保存 PNG'}
            </button>
            <button type="button" className="btn-subtle" onClick={onClose}>
              关闭
            </button>
          </div>
        </div>

        <div className="mt-3.5 flex min-h-[260px] flex-1 items-center justify-center overflow-auto rounded-2xl bg-[#0d0e11] p-4">
          <img
            src={imageUrl}
            alt={`设备 ${serial} 截屏`}
            className="max-h-[68vh] w-auto rounded-lg object-contain shadow-2xl"
            onLoad={event => {
              const img = event.currentTarget
              if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                setDimensions({ width: img.naturalWidth, height: img.naturalHeight })
              }
            }}
          />
        </div>

        {notice && (
          <p
            className={`mt-3 truncate text-[12px] ${
              notice.ok ? 'text-[#248a3d] dark:text-[#30d158]' : 'text-rose-600 dark:text-rose-400'
            }`}
            title={notice.text}
          >
            {notice.text}
          </p>
        )}
      </div>
    </div>
  )
}
