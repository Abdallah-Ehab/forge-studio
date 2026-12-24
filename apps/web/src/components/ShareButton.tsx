import { useState } from 'react'
import { errorText } from '@/lib/api'
import { finishOf } from '@/lib/finish'
import { saveFile } from '@/lib/save'
import { fileName, pageOf, toBase64, VIEWER, type Shared } from '@/share/page'
import { api, useStudio } from '@/state/studio'
import type { Assembly, Part } from '@/types/forge'

/** Saves the 3D model as one web page that anybody can open, turn and move, without Forge. */
export function ShareButton({ assembly, parts, order }: { assembly: Assembly; parts: Record<string, Part>; order: string[] }) {
  const project = useStudio((s) => s.live.project)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!project) return null
  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const code = await fetch(`/${VIEWER}`)
      if (!code.ok || !code.headers.get('content-type')?.includes('javascript')) throw new Error('The page can’t be made with this version of Forge. Restart Forge and try again.')
      const used = [...new Set(assembly.instances.map((i) => i.part_id))].filter((id) => parts[id]?.exports.glb)
      const shared: Shared = { title: project.name, assembly, parts: {} }
      await Promise.all(used.map(async (id) => {
        const part = parts[id]!
        shared.parts[id] = { name: part.name, glb: toBase64(await api.file(project.id, part.exports.glb!)), finish: finishOf(part.material, order.indexOf(id)) }
      }))
      saveFile(fileName(project.name), new Blob([pageOf(shared, await code.text())], { type: 'text/html' }))
    } catch (e) { setError(errorText(e, 'The page wasn’t made.')) }
    setBusy(false)
  }
  return <>
    <button className="btn" disabled={busy} title="Save the 3D model as a web page. Anybody can open it and turn it around, without Forge" onClick={() => void save()}>{busy ? 'Working…' : 'Share'}</button>
    {error && <span role="alert" className="text-bad">{error}</span>}
  </>
}
