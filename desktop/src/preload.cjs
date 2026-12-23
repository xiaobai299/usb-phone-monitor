const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('desktopSplash', {
  getState: () => ipcRenderer.invoke('splash:get-state'),
  retry: () => ipcRenderer.invoke('splash:retry'),
  openLogs: () => ipcRenderer.invoke('desktop:open-logs'),
  onStatus: callback => {
    const handler = (_event, payload) => callback(payload)
    ipcRenderer.on('splash:status', handler)
    return () => ipcRenderer.removeListener('splash:status', handler)
  },
})

contextBridge.exposeInMainWorld('desktopApp', {
  isDesktop: true,
  getApiToken: () => ipcRenderer.sendSync('desktop:get-api-token-sync'),
  savePng: (defaultName, bytes) => ipcRenderer.invoke('desktop:save-png', { defaultName, bytes }),
  copyPng: bytes => ipcRenderer.invoke('desktop:copy-png', bytes),
  restartBackend: () => ipcRenderer.invoke('desktop:restart-backend'),
  openLogs: () => ipcRenderer.invoke('desktop:open-logs'),
  openReleaseUrl: url => ipcRenderer.invoke('desktop:open-release-url', url),
  setTitleBarTheme: theme => ipcRenderer.invoke('desktop:set-theme', theme),
})
