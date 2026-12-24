import { fileUrl } from './api'
import type { MaterialProfile, PrinterProfile, PrintPlan, Quantity, QuantityVec3 } from '@/types/forge'

export interface PrintProfiles { printers: PrinterProfile[]; materials: MaterialProfile[] }
export interface PrintCheck { id: 'bed' | 'wall' | 'overhang' | 'mesh' | 'material'; status: 'ok' | 'warning' | 'problem' | 'not_checked'; text: string }
export interface PartPrint {
  part_id: string; name: string; piece_of: string | null; make: 'print' | 'buy'; guessed: boolean; quantity: number; size: QuantityVec3 | null
  material: MaterialProfile | null; own_material: boolean; weight: Quantity | null
  orientation: { down: [number, number, number]; as_drawn: boolean; text: string; reason: string } | null
  checks: PrintCheck[]
}
export interface PrintReport { plan: PrintPlan; outdated: string[]; parts: PartPrint[]; notes: string[] }

export interface BedPlan {
  bed_x: Quantity; bed_y: Quantity; left_out: string[]; notes: string[]
  beds: { path: string; material: string; parts: { part_id: string; name: string; outline: [number, number][]; height: Quantity }[] }[]
}

export const CHECK: Record<PrintCheck['id'], string> = { bed: 'Size', wall: 'Walls', overhang: 'Support', mesh: 'Surface', material: 'Material' }

/** Grams of all pieces of these parts, or null while the weight of one isn't known. A part that isn't in the assembly counts once. */
export function totalWeight(parts: PartPrint[]): number | null {
  let sum = 0
  for (const p of parts) {
    if (!p.weight || p.weight.unit !== 'g') return null
    sum += p.weight.value * Math.max(1, p.quantity)
  }
  return sum
}

/** An id for a profile that the user named, different from those in use. */
export function profileId(name: string, taken: string[]): string {
  const base = name.normalize('NFKD').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'mine'
  let id = base
  for (let n = 2; taken.includes(id); n++) id = `${base}-${n}`
  return id
}

export function download(projectId: string, path: string): void {
  const link = document.createElement('a')
  link.href = fileUrl(projectId, path)
  link.download = path.split('/').pop()!
  link.click()
}

/** Runs `job` again after it ends if it was asked for meanwhile, and never twice at once. */
export function oneAtATime(job: () => Promise<void>): () => void {
  let running = false
  let again = false
  return () => {
    if (running) { again = true; return }
    running = true
    void (async () => {
      do { again = false; await job() } while (again)
      running = false
    })()
  }
}
