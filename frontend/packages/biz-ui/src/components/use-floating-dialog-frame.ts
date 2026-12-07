import { useCallback, useEffect, useRef, useState, type CSSProperties, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from 'react'

import { clampDialogFrame, parseDialogFrame, type DialogFrame } from './floating-dialog-frame'

const DESKTOP_QUERY = '(min-width: 768px)'
/** Elements inside the drag area that must keep their own click behaviour. */
const INTERACTIVE_SELECTOR = 'button, a, input, select, textarea, [role="button"], [role="switch"], [role="combobox"]'

type Mode = 'move' | 'resize'

function viewport() {
  return { width: window.innerWidth, height: window.innerHeight }
}

function readFrame(storageKey: string): DialogFrame | null {
  try {
    const frame = parseDialogFrame(window.localStorage.getItem(storageKey))
    return frame ? clampDialogFrame(frame, viewport()) : null
  } catch {
    return null
  }
}

function writeFrame(storageKey: string, frame: DialogFrame | null) {
  try {
    if (frame) window.localStorage.setItem(storageKey, JSON.stringify(frame))
    else window.localStorage.removeItem(storageKey)
  } catch {
    // The frame still applies for this session when storage is unavailable.
  }
}

function useIsDesktop() {
  const [isDesktop, setIsDesktop] = useState(() => typeof window !== 'undefined' && !!window.matchMedia?.(DESKTOP_QUERY).matches)
  useEffect(() => {
    const media = window.matchMedia?.(DESKTOP_QUERY)
    if (!media) return
    const onChange = () => setIsDesktop(media.matches)
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [])
  return isDesktop
}

/**
 * Lets a desktop dialog be moved by its header and resized from its corner.
 * `frame` is null while the dialog uses its default centered layout.
 */
export function useFloatingDialogFrame(storageKey: string) {
  const isDesktop = useIsDesktop()
  const [frame, setFrame] = useState<DialogFrame | null>(() => (typeof window === 'undefined' ? null : readFrame(storageKey)))
  const contentRef = useRef<HTMLDivElement | null>(null)
  const dragRef = useRef<{ mode: Mode; startX: number; startY: number; origin: DialogFrame } | null>(null)
  const frameRef = useRef(frame)
  frameRef.current = frame

  useEffect(() => {
    const onResize = () => setFrame(current => (current ? clampDialogFrame(current, viewport()) : current))
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  const begin = useCallback((mode: Mode, event: ReactPointerEvent<HTMLElement>) => {
    if (!isDesktop || event.button !== 0 || !contentRef.current) return
    if (mode === 'move' && (event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) return
    event.preventDefault()
    const rect = contentRef.current.getBoundingClientRect()
    const origin = frameRef.current ?? { x: rect.left, y: rect.top, width: rect.width, height: rect.height }
    dragRef.current = { mode, startX: event.clientX, startY: event.clientY, origin }
    event.currentTarget.setPointerCapture(event.pointerId)
  }, [isDesktop])

  const move = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    const drag = dragRef.current
    if (!drag) return
    const dx = event.clientX - drag.startX
    const dy = event.clientY - drag.startY
    const { origin } = drag
    const next = drag.mode === 'move'
      ? { ...origin, x: origin.x + dx, y: origin.y + dy }
      : { ...origin, width: origin.width + dx, height: origin.height + dy }
    setFrame(clampDialogFrame(next, viewport()))
  }, [])

  const end = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    if (!dragRef.current) return
    dragRef.current = null
    try { event.currentTarget.releasePointerCapture(event.pointerId) } catch { /* already released */ }
    writeFrame(storageKey, frameRef.current)
  }, [storageKey])

  const reset = useCallback(() => {
    setFrame(null)
    writeFrame(storageKey, null)
  }, [storageKey])

  const active = isDesktop && frame != null
  const contentStyle: CSSProperties | undefined = active
    ? {
        left: frame.x,
        top: frame.y,
        width: frame.width,
        height: frame.height,
        maxWidth: 'none',
        maxHeight: 'none',
        transform: 'none',
        display: 'flex',
        flexDirection: 'column',
      }
    : undefined

  return {
    isDesktop,
    /** True when the user has moved or resized the dialog. */
    active,
    contentRef,
    contentStyle,
    /** Spread on the header that acts as the drag handle. */
    dragHandleProps: isDesktop
      ? {
          onPointerDown: (event: ReactPointerEvent<HTMLElement>) => begin('move', event),
          onPointerMove: move,
          onPointerUp: end,
          onPointerCancel: end,
          onDoubleClick: (event: ReactMouseEvent<HTMLElement>) => {
            if (!(event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) reset()
          },
          style: { cursor: 'move' } as CSSProperties,
        }
      : {},
    /** Spread on the bottom-right corner grip. */
    resizeHandleProps: {
      onPointerDown: (event: ReactPointerEvent<HTMLElement>) => begin('resize', event),
      onPointerMove: move,
      onPointerUp: end,
      onPointerCancel: end,
    },
    reset,
  }
}
