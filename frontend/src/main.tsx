import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { TabletDisplayApp } from './tablet/TabletDisplayApp'
import './index.css'

const container = document.getElementById('root')
if (!container) {
  throw new Error('未找到 #root 挂载节点')
}

const isTabletRoute =
  typeof window !== 'undefined' && window.location.pathname.startsWith('/tablet')

createRoot(container).render(
  <StrictMode>
    {isTabletRoute ? <TabletDisplayApp /> : <App />}
  </StrictMode>,
)
