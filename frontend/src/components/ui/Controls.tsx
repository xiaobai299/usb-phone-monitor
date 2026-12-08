import type { ReactNode } from 'react'

interface ToggleSwitchProps {
  checked: boolean
  disabled?: boolean
  label: string
  onChange: (next: boolean) => void
}

/** Apple 风格顺滑开关（替代原生 checkbox） */
export function ToggleSwitch({ checked, disabled = false, label, onChange }: ToggleSwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-[22px] w-[38px] shrink-0 cursor-pointer items-center rounded-full p-[2px] transition-colors duration-200 focus:outline-none focus:ring-2 focus:ring-[#0071e3]/35 disabled:cursor-not-allowed disabled:opacity-45 ${
        checked ? 'bg-[#34c759] dark:bg-[#30d158]' : 'bg-black/[0.14] dark:bg-white/[0.18]'
      }`}
    >
      <span
        className={`inline-block h-[18px] w-[18px] rounded-full bg-white shadow-[0_1px_3px_rgba(0,0,0,0.28)] transition-transform duration-200 ease-out ${
          checked ? 'translate-x-[16px]' : 'translate-x-0'
        }`}
      />
    </button>
  )
}

export interface SegmentedOption<T extends string> {
  value: T
  label: ReactNode
  badgeDot?: boolean
}

interface SegmentedControlProps<T extends string> {
  value: T
  options: readonly SegmentedOption<T>[]
  onChange: (next: T) => void
  ariaLabel: string
  size?: 'sm' | 'md'
  className?: string
}

/** macOS 风格连接式分段胶囊控制器 */
export function SegmentedControl<T extends string>({
  value,
  options,
  onChange,
  ariaLabel,
  size = 'md',
  className = '',
}: SegmentedControlProps<T>) {
  const pad = size === 'sm' ? 'px-2.5 py-1 text-[12px]' : 'px-3.5 py-1.5 text-[13px]'
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={`inline-flex items-center rounded-xl bg-black/[0.06] p-[3px] dark:bg-white/[0.08] ${className}`}
    >
      {options.map(option => {
        const active = option.value === value
        return (
          <button
            key={option.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(option.value)}
            className={`inline-flex flex-1 items-center justify-center gap-1.5 whitespace-nowrap rounded-[9px] font-medium transition-colors duration-150 ${pad} ${
              active
                ? 'bg-white text-[#1d1d1f] shadow-[0_1px_3px_rgba(0,0,0,0.12),0_0_0_0.5px_rgba(0,0,0,0.04)] dark:bg-[#3a3a3c] dark:text-[#f5f5f7] dark:shadow-[0_1px_2px_rgba(0,0,0,0.45)]'
                : 'text-[#6e6e73] hover:text-[#1d1d1f] dark:text-[#a1a1a6] dark:hover:text-[#f5f5f7]'
            }`}
          >
            {option.label}
            {option.badgeDot && (
              <span className="inline-block h-1.5 w-1.5 rounded-full bg-[#34c759]" />
            )}
          </button>
        )
      })}
    </div>
  )
}
