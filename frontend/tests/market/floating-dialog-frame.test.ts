import { describe, expect, it } from 'vitest'

import { clampDialogFrame, parseDialogFrame } from '@panwatch/biz-ui/components/floating-dialog-frame'

const viewport = { width: 1440, height: 900 }

describe('floating dialog frame', () => {
  it('keeps a frame inside the viewport', () => {
    expect(clampDialogFrame({ x: -50, y: -20, width: 800, height: 600 }, viewport)).toEqual({ x: 0, y: 0, width: 800, height: 600 })
    expect(clampDialogFrame({ x: 1000, y: 700, width: 800, height: 600 }, viewport)).toEqual({ x: 640, y: 300, width: 800, height: 600 })
  })

  it('enforces minimum size and caps at viewport size', () => {
    expect(clampDialogFrame({ x: 0, y: 0, width: 100, height: 100 }, viewport)).toEqual({ x: 0, y: 0, width: 480, height: 320 })
    expect(clampDialogFrame({ x: 0, y: 0, width: 3000, height: 2000 }, viewport)).toEqual({ x: 0, y: 0, width: 1440, height: 900 })
  })

  it('rounds coordinates', () => {
    expect(clampDialogFrame({ x: 10.4, y: 10.6, width: 600.5, height: 400.2 }, viewport)).toEqual({ x: 10, y: 11, width: 601, height: 400 })
  })

  it('parses stored frames and rejects invalid ones', () => {
    expect(parseDialogFrame(null)).toBeNull()
    expect(parseDialogFrame('oops')).toBeNull()
    expect(parseDialogFrame(JSON.stringify({ x: 1, y: 2, width: 'a', height: 4 }))).toBeNull()
    expect(parseDialogFrame(JSON.stringify({ x: 1, y: 2, width: 700, height: 500 }))).toEqual({ x: 1, y: 2, width: 700, height: 500 })
  })
})
