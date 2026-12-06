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

function toneClass(tone: WarningItem['tone']): string {
  return tone === 'error'
    ? 'border-rose-400/30 bg-rose-500/10'
    : 'border-amber-400/30 bg-amber-400/10'
}

function dotClass(tone: WarningItem['tone']): string {
  return tone === 'error' ? 'bg-rose-400' : 'bg-amber-400'
}

export function AlertBanner({ device, onOpenGuide }: AlertBannerProps) {
  const warnings: WarningItem[] = []

  if (device.usbState === 'unauthorized') {
    warnings.push({
      tone: 'error',
      title: 'USB 调试未授权',
      detail: '请解锁手机并在「允许 USB 调试吗？」弹窗中点击允许，建议勾选「一律允许使用这台计算机进行调试」。',
    })
  }

  if (device.usbState === 'offline' || device.usbState === 'disconnected') {
    warnings.push({
      tone: 'error',
      title: '设备连接已断开',
      detail: '请检查数据线/接口，重新插拔后等待监控墙自动刷新。若手机处于熄屏，可能被系统挂起 USB 调试。',
    })
  }

  if (device.screen.hasSecureFlag) {
    warnings.push({
      tone: 'warning',
      title: '检测到 FLAG_SECURE 安全窗口',
      detail: '锁屏密码界面可能触发安全键盘导致投屏黑屏。建议关闭系统「安全键盘」，或使用下方解锁面板盲输密码。',
    })
  }

  if (!device.capabilities.touchInject) {
    warnings.push({
      tone: 'warning',
      title: '模拟点击/输入权限受限',
      detail: '国产 ROM 常默认拦截 INJECT_EVENTS。请在开发者选项中开启「USB 调试（安全设置）」，并优先使用 UHID 虚拟键盘通道解锁。',
    })
  }

  if (warnings.length === 0) return null

  return (
    <div className="space-y-2">
      {warnings.map((warning, index) => (
        <div
          key={`${warning.title}-${index}`}
          className={`flex flex-wrap items-start gap-2 rounded-lg border px-3 py-2 ${toneClass(warning.tone)}`}
        >
          <span className={`mt-1.5 inline-block h-1.5 w-1.5 shrink-0 rounded-full ${dotClass(warning.tone)}`} />
          <div className="min-w-0 flex-1">
            <p
              className={`text-xs font-semibold ${
                warning.tone === 'error' ? 'text-rose-200' : 'text-amber-200'
              }`}
            >
              {warning.title}
            </p>
            <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">{warning.detail}</p>
          </div>
          <button type="button" className="btn shrink-0" onClick={onOpenGuide}>
            排查指引
          </button>
        </div>
      ))}
    </div>
  )
}
