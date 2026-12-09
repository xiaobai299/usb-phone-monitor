import { useCallback, useEffect, useRef, useState } from 'react'
import { WS_BASE, wsAuthProtocols } from '../lib/api'
import { roundCoord } from '../lib/format'

export type ControlStatus = 'idle' | 'connecting' | 'open' | 'closed'

export type TouchAction = 'down' | 'move' | 'up'

export interface ControlMessage {
  type: string
  [key: string]: unknown
}

export interface AckInfo {
  type: string
  code?: number
  message: string
  at: number
}

export interface ControlApi {
  status: ControlStatus
  lastAck: AckInfo | null
  send: (message: ControlMessage) => boolean
  sendTouch: (action: TouchAction, x: number, y: number, pointerId?: number) => boolean
  sendScroll: (x: number, y: number, hScroll: number, vScroll: number) => boolean
  sendKey: (action: 'down' | 'up' | 'press', key: string, code?: string, text?: string) => boolean
  sendText: (value: string) => boolean
}

/** /ws/control/{serial} 控制通道：自动重连 + ack/error 回执 */
export function useControl(serial: string | null): ControlApi {
  const [status, setStatus] = useState<ControlStatus>('idle')
  const [lastAck, setLastAck] = useState<AckInfo | null>(null)
  const socketRef = useRef<WebSocket | null>(null)
  const retryRef = useRef<number | undefined>(undefined)

  useEffect(() => {
    if (!serial) {
      setStatus('idle')
      setLastAck(null)
      return
    }

    let disposed = false
    let attempt = 0

    const connect = () => {
      if (disposed) return
      setStatus('connecting')
      const socket = new WebSocket(
        `${WS_BASE}/ws/control/${encodeURIComponent(serial)}`,
        wsAuthProtocols(),
      )
      socketRef.current = socket

      socket.onopen = () => {
        if (disposed) return
        attempt = 0
        setStatus('open')
      }

      socket.onmessage = event => {
        if (typeof event.data !== 'string') return
        try {
          const message = JSON.parse(event.data) as ControlMessage
          if (message.type === 'ack' || message.type === 'error') {
            setLastAck({
              type: message.type,
              code: typeof message.code === 'number' ? message.code : undefined,
              message: typeof message.message === 'string' ? message.message : '',
              at: Date.now(),
            })
          }
        } catch {
          // 忽略非 JSON 回执
        }
      }

      socket.onclose = () => {
        if (disposed) return
        setStatus('closed')
        attempt += 1
        const delay = Math.min(500 * 2 ** Math.min(attempt, 4), 5000)
        retryRef.current = window.setTimeout(connect, delay)
      }

      socket.onerror = () => {
        // onclose 统一处理
      }
    }

    connect()

    return () => {
      disposed = true
      if (retryRef.current !== undefined) window.clearTimeout(retryRef.current)
      socketRef.current?.close()
      socketRef.current = null
      setStatus('idle')
    }
  }, [serial])

  const send = useCallback((message: ControlMessage): boolean => {
    const socket = socketRef.current
    if (!socket || socket.readyState !== WebSocket.OPEN) return false
    socket.send(JSON.stringify(message))
    return true
  }, [])

  const sendTouch = useCallback(
    (action: TouchAction, x: number, y: number, pointerId = 0) =>
      send({
        type: 'touch',
        action,
        x: roundCoord(x),
        y: roundCoord(y),
        pointerId,
      }),
    [send],
  )

  const sendScroll = useCallback(
    (x: number, y: number, hScroll: number, vScroll: number) =>
      send({
        type: 'scroll',
        x: roundCoord(x),
        y: roundCoord(y),
        hScroll,
        vScroll,
      }),
    [send],
  )

  const sendKey = useCallback(
    (action: 'down' | 'up' | 'press', key: string, code?: string, text?: string) =>
      send({ type: 'key', action, key, code: code ?? key, text: text ?? '' }),
    [send],
  )

  const sendText = useCallback((value: string) => send({ type: 'text', value }), [send])

  return { status, lastAck, send, sendTouch, sendScroll, sendKey, sendText }
}
