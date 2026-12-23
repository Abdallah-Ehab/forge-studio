/** How a part looks. Colour here means material; saturated colours stay free for selection, overlaps and loads. */
export interface Finish { color: string; metalness: number; roughness: number }

const metal = (color: string): Finish => ({ color, metalness: 0.35, roughness: 0.42 })
const matte = (color: string): Finish => ({ color, metalness: 0, roughness: 0.7 })

const KNOWN: Record<string, Finish> = {
  aluminium: metal('#bcc4c6'), steel: metal('#8d969b'), stainless_steel: metal('#a4adb1'), brass: metal('#b39650'),
  rubber: matte('#33383b'), circuit_board: matte('#2f5d4a'), nylon: matte('#d3d6d0'),
}
/** Printed plastic comes in any colour, so neighbouring parts take different neutral tones. */
const PLASTIC = ['#71838b', '#a9b4b6', '#586870', '#8d9c98'].map(matte)
const OTHER = matte('#4a5459')

export function finishOf(material: string | null, index: number): Finish {
  const m = material?.toLowerCase() ?? ''
  if (['pla', 'petg', 'abs', 'acrylic'].includes(m)) return PLASTIC[Math.max(0, index) % PLASTIC.length]!
  return KNOWN[m] ?? OTHER
}
