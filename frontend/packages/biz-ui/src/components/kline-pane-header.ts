import type { SubPaneKey } from './interactive-kline-utils'

export type PaneHeaderOptions = {
  paneKey: SubPaneKey
  title: string
  labels: { drag: string; up: string; down: string; close: string }
  onMove: (offset: -1 | 1) => void
  /** Another pane's header was dropped on this pane. */
  onDrop: (dragged: string) => void
  onClose: () => void
}

export type PaneHeader = {
  element: HTMLElement
  setMovable: (canMoveUp: boolean, canMoveDown: boolean) => void
  cleanup: () => void
}

/** Drag payload type, so dropping files or text on a chart does nothing. */
const DRAG_TYPE = 'application/x-panwatch-kline-pane'
const BUTTON_CLASS =
  'inline-flex h-6 w-6 items-center justify-center rounded text-[13px] leading-none transition-colors hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-30'
const DROP_CLASSES = ['ring-2', 'ring-primary/60', 'rounded-xl']

/**
 * Title bar of an indicator pane: drag it (or use the arrows) to reorder, close to hide.
 * Built with plain DOM because the panes themselves are created imperatively.
 */
export function createPaneHeader(paneWrap: HTMLElement, options: PaneHeaderOptions): PaneHeader {
  const { labels } = options
  const listeners = new AbortController()
  const { signal } = listeners

  const element = document.createElement('div')
  element.className =
    'flex cursor-grab select-none items-center justify-between gap-2 border-b border-border/40 bg-accent/15 px-2.5 py-0.5 text-[11px] text-muted-foreground active:cursor-grabbing'
  element.draggable = true
  element.title = labels.drag
  const title = document.createElement('span')
  title.textContent = `⠿ ${options.title}`
  const actions = document.createElement('div')
  actions.className = 'flex items-center'

  const addButton = (text: string, label: string, onClick: () => void) => {
    const button = document.createElement('button')
    button.type = 'button'
    button.className = BUTTON_CLASS
    button.textContent = text
    button.title = label
    button.setAttribute('aria-label', `${label} ${options.title}`)
    button.addEventListener('click', onClick, { signal })
    actions.appendChild(button)
    return button
  }
  const up = addButton('↑', labels.up, () => {
    options.onMove(-1)
    up.focus()
  })
  const down = addButton('↓', labels.down, () => {
    options.onMove(1)
    down.focus()
  })
  addButton('✕', labels.close, options.onClose)
  element.append(title, actions)

  const accepts = (event: DragEvent) => !!event.dataTransfer?.types.includes(DRAG_TYPE)
  const highlight = (on: boolean) => {
    for (const name of DROP_CLASSES) paneWrap.classList.toggle(name, on)
  }
  element.addEventListener('dragstart', event => {
    if (!event.dataTransfer) return
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData(DRAG_TYPE, options.paneKey)
  }, { signal })
  paneWrap.addEventListener('dragover', event => {
    if (!accepts(event)) return
    event.preventDefault()
    highlight(true)
  }, { signal })
  paneWrap.addEventListener('dragleave', event => {
    if (!paneWrap.contains(event.relatedTarget as Node | null)) highlight(false)
  }, { signal })
  paneWrap.addEventListener('drop', event => {
    if (!accepts(event)) return
    event.preventDefault()
    highlight(false)
    options.onDrop(event.dataTransfer!.getData(DRAG_TYPE))
  }, { signal })

  return {
    element,
    setMovable: (canMoveUp, canMoveDown) => {
      up.disabled = !canMoveUp
      down.disabled = !canMoveDown
    },
    cleanup: () => listeners.abort(),
  }
}
