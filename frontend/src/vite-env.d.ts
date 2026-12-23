/// <reference types="vite/client" />

export interface DesktopSaveResult {
  saved: boolean
  canceled?: boolean
  path?: string
}

export interface DesktopAppBridge {
  isDesktop: boolean
  getApiToken?: () => string
  savePng?: (defaultName: string, bytes: Uint8Array) => Promise<DesktopSaveResult>
  copyPng?: (bytes: Uint8Array) => Promise<{ copied: boolean }>
  restartBackend?: () => Promise<{ restarting: boolean }>
  openLogs?: () => Promise<void>
  openReleaseUrl?: (url: string) => Promise<{ opened: boolean }>
  setTitleBarTheme?: (theme: 'light' | 'dark') => Promise<void>
}

declare global {
  interface Window {
    desktopApp?: DesktopAppBridge
  }
}
