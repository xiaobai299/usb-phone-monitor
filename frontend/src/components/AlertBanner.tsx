import type { DeviceInfo } from '../types/api'

interface AlertBannerProps {
  device: DeviceInfo
  onOpenGuide: () => void
}

interface WarningItem {
  tone: 'error' | 'warning'
  title: string
  detail: string
}

export function AlertBanner({ device, onOpenGuide }: AlertBannerProps) {
  const warnings: WarningItem[] = []

  if (device.usbState === 'unauthorized') {
    warnings.push({
      tone: 'error',
      title: 'USB 调试未授权',
      detail: '请解锁手机并在弹窗中允许本机 USB 调试，建议勾选「一律允许」。',
    })
  }

  if (device.usbState === 'offline' || device.usbState === 'disconnected') {
    warnings.push({
      tone: 'error',
      title: '设备连接已断开',
      detail: '请检查数据线并重新插拔，等待左侧列表自动恢复。',
    })
  }

  if (device.screen.hasSecureFlag) {
    warnings.push({
      tone: 'warning',
      title: '检测到 FLAG_SECURE 安全窗口',
      detail: '系统安全键盘可能使密码界面黑屏，可关闭「安全键盘」或使用右侧解锁面板盲输。',
    })
  }

  if (!device.capabilities.touchInject) {
    warnings.push({
      tone: 'warning',
      title: '模拟点击 / 输入权限受限',
      detail: '请在开发者选项开启「USB 调试（安全设置）」，或优先使用 UHID 虚拟键盘解锁。',
    })
  }

  if (warnings.length === 0) return null

  return (
    <div className="space-y-2">
      {warnings.map((warning, index) => (
        <div
          key={`${warning.title}-${index}`}
          className={`flex flex-wrap items-center gap-3 rounded-2xl border px-4 py-3 ${
            warning.tone === 'error'
              ? 'border-rose-500/25 bg-rose-500/[0.08] text-rose-800 dark:text-rose-200'
              : 'border-amber-500/25 bg-amber-500/[0.09] text-amber-900 dark:text-amber-200'
          }`}
        >
          <span
            className={`inline-block h-2 w-2 shrink-0 rounded-full ${
              warning.tone === 'error' ? 'bg-rose-500' : 'bg-amber-500'
            }`}
          />
          <div className="min-w-0 flex-1">
            <p className="text-[13px] font-semibold">{warning.title}</p>
            <p className="mt-0.5 text-[12px] opacity-85">{warning.detail}</p>
          </div>
          <button type="button" className="btn shrink-0 py-1.5 text-[12px]" onClick={onOpenGuide}>
            排查指引
          </button>
        </div>
      ))}
    </div>
  )
}
