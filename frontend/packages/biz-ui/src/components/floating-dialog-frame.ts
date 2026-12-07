export type DialogFrame = { x: number; y: number; width: number; height: number }
export type Viewport = { width: number; height: number }

export const MIN_DIALOG_WIDTH = 480
export const MIN_DIALOG_HEIGHT = 320

/** Clamp a dialog's position and size so it stays fully on screen. */
export function clampDialogFrame(frame: DialogFrame, viewport: Viewport): DialogFrame {
  const width = Math.round(Math.min(viewport.width, Math.max(MIN_DIALOG_WIDTH, frame.width)))
  const height = Math.round(Math.min(viewport.height, Math.max(MIN_DIALOG_HEIGHT, frame.height)))
  const x = Math.round(Math.min(Math.max(0, frame.x), viewport.width - width))
  const y = Math.round(Math.min(Math.max(0, frame.y), viewport.height - height))
  return { x, y, width, height }
}

export function parseDialogFrame(raw: string | null): DialogFrame | null {
  if (!raw) return null
  try {
    const value = JSON.parse(raw) as Record<string, unknown>
    const keys = ['x', 'y', 'width', 'height'] as const
    if (!value || typeof value !== 'object') return null
    if (!keys.every(key => typeof value[key] === 'number' && Number.isFinite(value[key]))) return null
    return { x: value.x as number, y: value.y as number, width: value.width as number, height: value.height as number }
  } catch {
    return null
  }
}
