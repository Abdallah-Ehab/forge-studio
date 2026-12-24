import { useEffect, useState } from 'react'
import { errorText } from '@/lib/api'
import { fmtScalar } from '@/lib/units'
import { api } from '@/state/studio'
import type { Component } from '@/types/forge'

const words = (name: string) => { const text = name.replaceAll('_', ' '); return text[0]!.toUpperCase() + text.slice(1) }
/** Users write the sources of their own parts themselves, so only real web addresses become links. */
const isLink = (text: string) => /^https?:\/\//.test(text)

/** What a part of the library is and can do, and where the numbers come from. Loads when it's opened. */
export function PartInfo({ projectId, id }: { projectId: string; id: string }) {
  const [open, setOpen] = useState(false)
  const [part, setPart] = useState<Component | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!open || part) return
    let gone = false
    api.callTool(projectId, 'parts_get', { part_id: id }).then(
      (r) => { if (!gone) { setPart((r as { part: Component }).part); setError(null) } },
      (e) => { if (!gone) setError(errorText(e, 'The details couldn’t be loaded.')) })
    return () => { gone = true }
  }, [open, part, projectId, id])
  const sources = part ? [...new Set([part.datasheet_url, ...(part.source_urls ?? [])].filter((s): s is string => !!s))] : []
  const pins = (part?.pins ?? []).filter((p) => p.description)
  return (
    <details open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>About this part</summary>
      <div className="mt-2 grid gap-2">
        {!part && <p className={error ? 'text-bad' : 'text-soft'} role={error ? 'alert' : undefined}>{error ?? 'Loading…'}</p>}
        {part?.description && <p>{part.description}</p>}
        {part && Object.keys(part.params ?? {}).length > 0 && (
          <dl className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-0.5">
            {Object.entries(part.params ?? {}).map(([name, v]) => <div key={name} className="contents"><dt className="text-soft">{words(name)}</dt><dd className="text-right font-read [overflow-wrap:anywhere]">{fmtScalar(v)}</dd></div>)}
          </dl>
        )}
        {pins.length > 0 && <ul className="grid gap-0.5">{pins.map((p) => <li key={p.id}><b className="font-semibold">{p.name || p.id}</b> <span className="text-soft">{p.description}</span></li>)}</ul>}
        {(part?.notes ?? []).length > 0 && <ul className="grid list-disc gap-1 pl-4 text-soft">{part!.notes!.map((n) => <li key={n}>{n}</li>)}</ul>}
        {part && <p className="text-soft">{part.verification === 'verified' ? 'The numbers were checked against the source.' : 'Nobody has checked these numbers against a data sheet.'}</p>}
        {sources.map((s, i) => isLink(s)
          ? <a key={s} href={s} target="_blank" rel="noreferrer noopener" className="underline underline-offset-3 [overflow-wrap:anywhere]">{s === part?.datasheet_url ? 'Open the data sheet' : `Open source ${i + 1}`}</a>
          : <p key={s} className="text-soft [overflow-wrap:anywhere]">Source: {s}</p>)}
      </div>
    </details>
  )
}
