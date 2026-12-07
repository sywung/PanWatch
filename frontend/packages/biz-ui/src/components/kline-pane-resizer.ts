import { clampPaneHeight } from './interactive-kline-utils'

const KEYBOARD_STEP = 10

export type PaneResizerOptions = {
  label: string
  getHeight: () => number
  /** Called continuously while dragging, with a clamped height. */
  onResize: (height: number) => void
  /** Called once when a drag or key press finishes. */
  onCommit: (height: number) => void
  /** Called on double click to restore the default height. */
  onReset: () => void
}

/**
 * A horizontal drag handle that changes a chart pane's height.
 * Built with plain DOM because the panes themselves are created imperatively.
 */
export function createPaneResizer(options: PaneResizerOptions): { element: HTMLElement; cleanup: () => void } {
  const handle = document.createElement('div')
  handle.className =
    'group flex h-3 w-full cursor-row-resize touch-none select-none items-center justify-center outline-none'
  handle.setAttribute('role', 'separator')
  handle.setAttribute('aria-orientation', 'horizontal')
  handle.setAttribute('aria-label', options.label)
  handle.title = options.label
  handle.tabIndex = 0
  const grip = document.createElement('div')
  grip.className =
    'h-1 w-12 rounded-full bg-border transition-colors group-hover:bg-primary/60 group-focus-visible:bg-primary/80'
  handle.appendChild(grip)

  let startY = 0
  let startHeight = 0
  let current = 0
  let dragging = false

  const onPointerMove = (event: PointerEvent) => {
    if (!dragging) return
    current = clampPaneHeight(startHeight + event.clientY - startY)
    options.onResize(current)
  }
  const endDrag = (event: PointerEvent) => {
    if (!dragging) return
    dragging = false
    try { handle.releasePointerCapture(event.pointerId) } catch { /* already released */ }
    options.onCommit(current)
  }
  const onPointerDown = (event: PointerEvent) => {
    if (event.button !== 0) return
    event.preventDefault()
    event.stopPropagation()
    dragging = true
    startY = event.clientY
    startHeight = options.getHeight()
    current = startHeight
    handle.setPointerCapture(event.pointerId)
  }
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
    event.preventDefault()
    const next = clampPaneHeight(options.getHeight() + (event.key === 'ArrowDown' ? KEYBOARD_STEP : -KEYBOARD_STEP))
    options.onResize(next)
    options.onCommit(next)
  }
  const onDoubleClick = () => options.onReset()

  handle.addEventListener('pointerdown', onPointerDown)
  handle.addEventListener('pointermove', onPointerMove)
  handle.addEventListener('pointerup', endDrag)
  handle.addEventListener('pointercancel', endDrag)
  handle.addEventListener('keydown', onKeyDown)
  handle.addEventListener('dblclick', onDoubleClick)

  return {
    element: handle,
    cleanup: () => {
      handle.removeEventListener('pointerdown', onPointerDown)
      handle.removeEventListener('pointermove', onPointerMove)
      handle.removeEventListener('pointerup', endDrag)
      handle.removeEventListener('pointercancel', endDrag)
      handle.removeEventListener('keydown', onKeyDown)
      handle.removeEventListener('dblclick', onDoubleClick)
      handle.remove()
    },
  }
}
