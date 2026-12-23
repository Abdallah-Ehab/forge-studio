import { useEffect, useState } from 'react'
import { ApiError, errorText } from '@/lib/api'
import { humanize } from '@/lib/labels'
import { differing, endPreview, openOffers, preview, sizeText, usePreview } from '@/lib/variants'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { PartVariants } from '@/types/forge'
import { Icon, Reading } from './ui'

/** Versions of a part to choose from. Only the user can, and it approves nothing. */
export function VariantCard() {
  const view = useStudio((s) => s.view)
  const replaying = useStudio((s) => s.replay !== null)
  const offers = openOffers(view)
  const offer = offers[0]
  // One thing at a time: with a question and an approval as well, nothing else would fit.
  const asking = useStudio((s) => Object.values(s.view.questions).some((q) => q.status === 'open'))
  if (!offer || asking) return null
  return <Card key={offer.id} offer={offer} name={view.parts[offer.part_id]!.name} more={offers.length - 1} readOnly={replaying} />
}

const partChanged = (e: unknown): boolean => e instanceof ApiError && !!(e.details as { part_changed?: boolean } | undefined)?.part_changed

function Card({ offer, name, more, readOnly }: { offer: PartVariants; name: string; more: number; readOnly: boolean }) {
  const projectId = useStudio((s) => s.projectId)
  const waiting = useStudio((s) => s.view.pending !== null)
  const shown = usePreview((s) => s.offerId === offer.id)
  const [choice, setChoice] = useState(offer.recommended_id ?? offer.variants[0]!.id)
  const [declining, setDeclining] = useState(false)
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [newer, setNewer] = useState(false) // the part has changed since, so ask again
  useEffect(() => endPreview, [])
  const choose = (id: string) => { setChoice(id); setError(null); setNewer(false); if (shown) preview(offer.id, id) }
  const look = () => {
    if (shown) { endPreview(); return }
    preview(offer.id, choice)
    useUi.getState().setTab('cad')
  }
  const send = async (variant_id: string | null) => {
    if (!projectId || busy) return
    setBusy(true)
    setError(null)
    try {
      await api.callTool(projectId, 'cad_pick_variant', { variant_id, part_id: offer.part_id, offer_id: offer.id, comment: comment.trim() || null, replace_newer: newer })
      // The card closes when the event arrives, so it never shows a choice that wasn't saved.
    } catch (e) {
      setBusy(false)
      setNewer(partChanged(e))
      setError(errorText(e, 'Your choice wasn’t saved.'))
    }
  }
  const names = differing(offer.variants).slice(0, 5)
  return (
    <section aria-label={`Versions of ${name}`} data-testid="variant-card" className={`relative z-10 ${waiting ? 'max-h-[38%]' : 'max-h-[55%]'} shrink-0 overflow-y-auto border-t-2 border-beam bg-panel px-4 py-3 text-sm`}>
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="text-lg leading-tight font-semibold">{offer.question || `Choose a version of ${name}`}</h2>
        <button className="shrink-0 text-soft underline underline-offset-3 hover:text-ink" aria-pressed={shown} onClick={look}>{shown ? 'Stop showing' : 'Show in 3D'}</button>
      </div>
      <p className="mt-0.5 text-soft">{offer.question ? `${name}. ` : ''}This changes the part. It doesn’t approve anything.{more > 0 && ` ${more} more to choose after this.`}</p>
      <fieldset className="mt-2 grid gap-1.5" disabled={busy || readOnly}>
        <legend className="sr-only">Version</legend>
        {offer.variants.map((v) => (
          <label key={v.id} className={`flex cursor-pointer gap-2.5 rounded border px-2.5 py-1.5 ${choice === v.id ? 'border-beam bg-raised' : 'border-edge2'}`}>
            <input type="radio" name={offer.id} checked={choice === v.id} onChange={() => choose(v.id)} className="mt-1 self-start accent-beam" />
            <span className="min-w-0">
              <span className="font-medium">{v.title}</span>{v.id === offer.recommended_id && <span className="ml-2 text-soft">Recommended</span>}
              {v.summary && <span className="block text-soft">{v.summary}</span>}
              {v.pros.map((t) => <span key={t} className="flex gap-1.5"><b aria-label="For" className="w-3 shrink-0 text-center text-good">+</b>{t}</span>)}
              {v.cons.map((t) => <span key={t} className="flex gap-1.5"><b aria-label="Against" className="w-3 shrink-0 text-center text-warn">−</b>{t}</span>)}
              <span className="mt-0.5 block text-xs text-soft">{sizeText(v)}, <Reading v={v.mass} />{v.material && ` of ${v.material}`}
                {names.filter((n) => v.parameters[n] !== undefined).map((n) => <span key={n}>, {humanize(n).toLowerCase()} <Reading v={v.parameters[n]} /></span>)}</span>
            </span>
          </label>
        ))}
      </fieldset>
      {error && <p role="alert" className="mt-2 rounded border border-bad/70 px-2.5 py-1.5">{error}</p>}
      {readOnly ? <p className="mt-2 text-soft">You’re watching a replay. Go back to live to choose.</p> : declining ? (
        <form className="mt-2" onSubmit={(e) => { e.preventDefault(); void send(null) }}>
          <label className="font-medium" htmlFor="variant-comment">What would you like instead? (optional)</label>
          <textarea id="variant-comment" autoFocus rows={2} className="field mt-1" value={comment} onChange={(e) => setComment(e.target.value)} />
          <div className="mt-2 flex gap-2">
            <button className="btn btn-main" disabled={busy}>Use none of these</button>
            <button type="button" className="btn" disabled={busy} onClick={() => { setDeclining(false); setComment('') }}>Back</button>
          </div>
        </form>
      ) : (
        <div className="mt-2.5 grid gap-1.5">
          {waiting && <p className="text-soft">Answer the approval below first. Then you can choose.</p>}
          <div className="flex gap-2">
            <button className="btn btn-main flex-1" disabled={busy || waiting} onClick={() => void send(choice)}>{busy ? 'Making the part…' : newer ? 'Use it anyway' : 'Use this version'}</button>
            <button className="btn" disabled={busy} onClick={() => { setDeclining(true); setError(null); setNewer(false) }}>None of these…</button>
          </div>
        </div>
      )}
    </section>
  )
}

/** Says in the 3D view that it isn't showing the real part. */
export function PreviewNote({ name, title }: { name: string; title: string }) {
  return (
    <p role="status" data-testid="preview-note" className="absolute top-3 left-1/2 z-10 flex -translate-x-1/2 items-center gap-3 rounded border border-beam bg-panel px-3 py-1.5 text-sm">
      <span className="flex items-center gap-1.5"><Icon name="eye" />This is how {name} would look as “{title}”.</span>
      <button className="underline underline-offset-3" onClick={endPreview}>Show the real part</button>
    </p>
  )
}
