import type { Object3D } from 'three'
import { Mesh } from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { useEffect, useState } from 'react'
import { api } from '@/state/studio'

const cache = new Map<string, { version: number; object: Promise<Object3D> }>()

/** Loads a GLB once per version. An old version's geometry is freed when a newer one is requested. */
export function loadGlb(projectId: string, path: string, version: number): Promise<Object3D> {
  const key = `${projectId}/${path}`
  const hit = cache.get(key)
  if (hit?.version === version) return hit.object
  void hit?.object.then((o) => o.traverse((m) => { if (m instanceof Mesh) m.geometry.dispose() }), () => undefined)
  const object = api.file(projectId, path).then((buf) => new GLTFLoader().parseAsync(buf, '')).then((g) => g.scene as Object3D)
  cache.set(key, { version, object })
  object.catch(() => { if (cache.get(key)?.object === object) cache.delete(key) })
  return object
}

/** Finds the part by `userData.part_id`; a file with a single unmarked part is used whole. */
export function pickPart(root: Object3D, partId: string): Object3D {
  let found: Object3D | undefined
  root.traverse((o) => { if (!found && o.userData.part_id === partId) found = o })
  return found ?? root
}

export function useGlb(projectId: string | null, path: string | null | undefined, version: number): { object?: Object3D; error?: string } {
  const [state, setState] = useState<{ object?: Object3D; error?: string }>({})
  useEffect(() => {
    if (!projectId || !path) return
    let stale = false
    loadGlb(projectId, path, version).then(
      (object) => { if (!stale) setState({ object }) },
      (e: unknown) => { if (!stale) setState({ error: e instanceof Error ? e.message : String(e) }) },
    )
    return () => { stale = true }
  }, [projectId, path, version])
  return state
}
