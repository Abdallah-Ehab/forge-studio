import { useMemo } from 'react'
import { create } from 'zustand'
import type { StudioState } from '@/state/reducer'
import type { Part, PartVariant, PartVariants } from '@/types/forge'

/** The version that the 3D view shows in the part's place. It only counts while its offer is open. */
export const usePreview = create<{ offerId: string; variantId: string } | { offerId: null }>()(() => ({ offerId: null }))
export const preview = (offerId: string, variantId: string): void => usePreview.setState({ offerId, variantId }, true)
export const endPreview = (): void => usePreview.setState({ offerId: null }, true)

export const openOffers = (view: StudioState): PartVariants[] =>
  Object.values(view.variants).filter((o) => o.status === 'open' && view.parts[o.part_id])

export const asPart = (part: Part, v: PartVariant): Part =>
  ({ ...part, material: v.material, mass: v.mass, bounding_box: v.bounding_box, exports: { ...part.exports, glb: v.glb } })

/** The state with the previewed version instead of the real part, and which one that is. */
export function usePreviewed(view: StudioState): { view: StudioState; shown: { part: Part; variant: PartVariant } | null } {
  const now = usePreview()
  return useMemo(() => {
    const offer = now.offerId === null ? undefined : openOffers(view).find((o) => o.id === now.offerId)
    const variant = now.offerId === null ? undefined : offer?.variants.find((v) => v.id === now.variantId)
    const part = offer && view.parts[offer.part_id]
    if (!part || !variant) return { view, shown: null }
    return { view: { ...view, parts: { ...view.parts, [part.id]: asPart(part, variant) } }, shown: { part, variant } }
  }, [view, now])
}

/** "80 × 60 × 5 mm" */
export function sizeText({ bounding_box: b }: PartVariant): string {
  return `${b.max.value.map((x, i) => Number((x - b.min.value[i]!).toPrecision(4))).join(' × ')} ${b.max.unit}`
}

/** The parameters that versions share but set differently. Those of only one shape would say little. */
export function differing(variants: PartVariant[]): string[] {
  const names = [...new Set(variants.flatMap((v) => Object.keys(v.parameters)))]
  return names.filter((n) => new Set(variants.flatMap((v) => (n in v.parameters ? [JSON.stringify(v.parameters[n])] : []))).size > 1)
}
