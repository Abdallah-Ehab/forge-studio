import { Line, OrbitControls } from '@react-three/drei'
import { Canvas, useFrame, useThree, type ThreeEvent } from '@react-three/fiber'
import { useEffect, useMemo, useRef, type ComponentRef, type ReactNode, type RefObject } from 'react'
import {
  Box3, Color, DoubleSide, EdgesGeometry, Group, LineBasicMaterial, LineSegments, Matrix4, type BufferGeometry, Mesh, MeshStandardMaterial, PMREMGenerator, Vector3, type PerspectiveCamera, type Plane,
} from 'three'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import { finishOf } from '@/lib/finish'
import { useGlb } from '@/lib/glb'
import { partBox } from '@/lib/kinematics'
import { sig } from '@/lib/units'
import { useStudio } from '@/state/studio'
import type { Part, PartInstance } from '@/types/forge'

type Controls = ComponentRef<typeof OrbitControls>

/** The camera pose, shared so that two compared scenes move together. */
export interface SharedView { position: Vector3; target: Vector3; owner: object | null; listeners: Set<() => void> }
export const makeSharedView = (): SharedView => ({ position: new Vector3(), target: new Vector3(), owner: null, listeners: new Set() })

export function Stage3D({ children, bounds, view, fitKey, onMiss, label }: {
  children: ReactNode; bounds: Box3; view?: SharedView; fitKey: number; onMiss?: () => void; label: string
}) {
  return (
    <Canvas frameloop="demand" dpr={[1, 2]} camera={{ fov: 35, near: 0.005, far: 50 }} onPointerMissed={onMiss} aria-label={label} role="img"
      gl={{ antialias: true }} className="table-light" onCreated={({ gl }) => { gl.localClippingEnabled = true }}
      fallback={<p className="p-6">This browser can’t show 3D graphics. Turn on hardware acceleration and reload.</p>}>
      <Lights />
      <Table bounds={bounds} />
      <Rig bounds={bounds} view={view} fitKey={fitKey} />
      {children}
    </Canvas>
  )
}

/** The lit table under the work. One square is 20 mm, and every fifth line is stronger. */
function Table({ bounds }: { bounds: Box3 }) {
  const empty = bounds.isEmpty()
  const c = empty ? new Vector3() : bounds.getCenter(new Vector3())
  const radius = empty ? 0.3 : Math.max(0.12, bounds.getSize(new Vector3()).length() * 1.3)
  const uniforms = useMemo(() => ({ centre: { value: new Vector3() }, radius: { value: 1 } }), [])
  uniforms.centre.value.copy(c)
  uniforms.radius.value = radius
  return (
    <mesh position={[c.x, empty ? 0 : bounds.min.y - 0.0005, c.z]} rotation={[-Math.PI / 2, 0, 0]} scale={radius * 2} raycast={() => null}>
      <planeGeometry />
      <shaderMaterial transparent depthWrite={false} side={DoubleSide} uniforms={uniforms}
        vertexShader="varying vec3 at; void main() { vec4 w = modelMatrix * vec4(position, 1.0); at = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }"
        fragmentShader={`varying vec3 at; uniform vec3 centre; uniform float radius;
          float grid(float cell) { vec2 p = at.xz / cell; vec2 w = fwidth(p); vec2 d = abs(fract(p - 0.5) - 0.5) / max(w, vec2(1e-5));
            return (1.0 - min(min(d.x, d.y), 1.0)) * (1.0 - smoothstep(0.2, 0.6, max(w.x, w.y))); }
          void main() { float r = distance(at.xz, centre.xz) / radius; float fade = pow(max(0.0, 1.0 - r), 1.5);
            float a = max(grid(0.02) * 0.28, grid(0.1) * 0.6) + 0.16 * fade; gl_FragColor = vec4(0.42, 0.85, 1.0, a * fade); }`} />
    </mesh>
  )
}

const BEAM = '#8be4ff'
const DEEP = new Color('#0a2a38')
/** Light along a part's outline, as if it were projected. Its own colour stays readable. */
const rim: MeshStandardMaterial['onBeforeCompile'] = (shader) => {
  shader.fragmentShader = shader.fragmentShader.replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
    totalEmissiveRadiance += vec3(0.16, 0.6, 0.85) * pow(1.0 - abs(dot(normalize(vViewPosition), normal)), 3.0);`)
}
const edgeCache = new WeakMap<BufferGeometry, EdgesGeometry>()
function edgesOf(g: BufferGeometry): EdgesGeometry {
  let e = edgeCache.get(g)
  if (!e) edgeCache.set(g, (e = new EdgesGeometry(g, 30)))
  return e
}

function Lights() {
  const { gl, scene, invalidate } = useThree()
  useEffect(() => {
    const pm = new PMREMGenerator(gl)
    const env = pm.fromScene(new RoomEnvironment(), 0.04)
    scene.environment = env.texture
    scene.environmentIntensity = 0.4
    invalidate()
    return () => { scene.environment = null; env.dispose(); pm.dispose() }
  }, [gl, scene, invalidate])
  return <><directionalLight position={[0.6, 1, 0.8]} intensity={1.5} /><directionalLight position={[-0.8, 0.3, -0.5]} intensity={0.5} /></>
}

function Rig({ bounds, view, fitKey }: { bounds: Box3; view?: SharedView; fitKey: number }) {
  const controls = useRef<Controls>(null)
  const { camera, invalidate, size } = useThree()
  const last = useRef({ key: -1, radius: 0, touched: false })
  useEffect(() => {
    if (bounds.isEmpty() || !controls.current) return
    const r = Math.max(0.01, bounds.getSize(new Vector3()).length() / 2)
    // Refit on request, and while parts are added, but never after the user has moved the camera.
    const grown = Math.abs(r / last.current.radius - 1) > 0.05
    if (last.current.key === fitKey && (last.current.touched || !grown)) return
    last.current = { key: fitKey, radius: r, touched: false }
    const c = bounds.getCenter(new Vector3())
    const cam = camera as PerspectiveCamera
    const half = Math.tan((cam.fov * Math.PI) / 360) * Math.min(1, size.width / size.height)
    cam.position.copy(c).add(new Vector3(0.85, 0.55, 1).normalize().multiplyScalar((r / half) * 1.15))
    controls.current.target.copy(c)
    controls.current.update()
    invalidate()
  }, [bounds, fitKey, camera, invalidate, size])
  useEffect(() => {
    if (!view) return
    const sync = () => {
      if (view.owner === controls.current || !controls.current) return
      camera.position.copy(view.position)
      controls.current.target.copy(view.target)
      controls.current.update()
      invalidate()
    }
    view.listeners.add(sync)
    return () => { view.listeners.delete(sync) }
  }, [view, camera, invalidate])
  return (
    <OrbitControls ref={controls} makeDefault enableDamping={false} minDistance={0.03} maxDistance={8}
      onStart={() => { last.current.touched = true; if (view) view.owner = controls.current }}
      onChange={() => {
        if (!view || view.owner !== controls.current || !controls.current) return
        view.position.copy(camera.position)
        view.target.copy(controls.current.target)
        view.listeners.forEach((l) => l())
      }} />
  )
}

export type Tone = 'none' | 'selected' | 'clash' | 'stall'
/** Emissive colour and strength, and how far the part's own colour moves towards it. */
const TONES: Record<Tone, [string, number, number]> = { none: ['#000000', 0, 0], selected: ['#4cc3e6', 0.3, 0.35], clash: ['#ff3b2e', 0.3, 0.75], stall: ['#ff3b2e', 0.4, 0.8] }

/** One placed part. The parent owns the group's matrix, so replay can move it without rendering React. */
export function PartMesh({ part, version, tone, clip, fresh, ghost = false }: {
  part: Part; version: number; tone: Tone; clip: Plane | null; fresh: number | undefined; ghost?: boolean
}) {
  const projectId = useStudio((s) => s.projectId)
  const { object, error } = useGlb(projectId, part.exports.glb, version)
  const invalidate = useThree((s) => s.invalidate)
  const order = useStudio((s) => s.view.partOrder.indexOf(part.id))
  const pop = useRef<Group>(null)
  const materials = useRef<MeshStandardMaterial[]>([])
  const edges = useRef<LineBasicMaterial | null>(null)
  const model = useMemo(() => {
    if (!object) return null
    let root = object
    object.traverse((o) => { if (root === object && o.userData.part_id === part.id) root = o })
    const copy = root.clone(true)
    materials.current = []
    const line = (edges.current = new LineBasicMaterial({ color: BEAM, transparent: true, opacity: 0.75 }))
    const meshes: Mesh[] = []
    copy.traverse((o) => {
      if (!(o instanceof Mesh)) return
      const m = (o.material as MeshStandardMaterial).clone()
      m.side = DoubleSide
      const finish = finishOf(part.material, order)
      m.color.set(finish.color).lerp(DEEP, 0.45) // dark bodies let the lit edges carry the shape
      m.metalness = finish.metalness
      m.roughness = finish.roughness
      m.userData.base = m.color.clone()
      m.onBeforeCompile = rim
      o.material = m
      meshes.push(o)
      materials.current.push(m)
    })
    for (const o of meshes) {
      const l = new LineSegments(edgesOf(o.geometry as BufferGeometry), line)
      l.raycast = () => undefined // a click is for the part, and lines catch clicks from far away
      o.add(l)
    }
    return copy
  }, [object, part.id, part.material, order])
  useEffect(() => () => { model?.traverse((o) => { if (o instanceof Mesh) (o.material as MeshStandardMaterial).dispose() }); edges.current?.dispose() }, [model])
  useEffect(() => {
    for (const m of materials.current) {
      m.emissive.set(TONES[tone][0])
      m.emissiveIntensity = TONES[tone][1]
      m.color.copy(m.userData.base as Color).lerp(new Color(TONES[tone][0]), TONES[tone][2])
      m.clippingPlanes = clip ? [clip] : []
      m.transparent = ghost
      m.opacity = ghost ? 0.25 : 1
      m.needsUpdate = true
    }
    if (edges.current) {
      edges.current.color.set(tone === 'none' || tone === 'selected' ? BEAM : TONES[tone][0])
      edges.current.opacity = ghost ? 0.25 : tone === 'none' ? 0.75 : 1
      edges.current.clippingPlanes = clip ? [clip] : []
      edges.current.needsUpdate = true
    }
    invalidate()
  }, [model, tone, clip, ghost, invalidate])
  const settled = useRef(false)
  useFrame(() => {
    if (settled.current || !model || !pop.current) return
    const age = fresh ? (Date.now() - fresh) / 700 : 1
    if (age >= 1) {
      settled.current = true
      pop.current.scale.setScalar(1)
      if (tone === 'none') for (const m of materials.current) m.emissiveIntensity = 0
      return
    }
    const e = 1 - (1 - age) ** 3
    pop.current.scale.setScalar(0.7 + 0.3 * e)
    if (tone === 'none') for (const m of materials.current) { m.emissive.set('#f0cf56'); m.emissiveIntensity = 0.8 * (1 - e) }
    invalidate()
  })
  const box = useMemo(() => partBox(part), [part])
  if (!model) {
    if (!box || (part.exports.glb && !error)) return null
    // No model file: show the bounding box, so the part isn't silently missing.
    const s = box.getSize(new Vector3())
    return <mesh position={box.getCenter(new Vector3())}><boxGeometry args={[s.x, s.y, s.z]} /><meshBasicMaterial color="#7f9daa" wireframe /></mesh>
  }
  return <group ref={pop}><primitive object={model} /></group>
}

export type Groups = RefObject<Map<string, Group>>

export function Instances({ instances, parts, versions, groups, tones, clip, fresh, onPick, place }: {
  instances: PartInstance[]; parts: Record<string, Part>; versions: Record<string, number>; groups: Groups
  tones: Map<string, Tone>; clip: Plane | null; fresh: Record<string, number>; onPick?: (id: string) => void
  place: (id: string) => Matrix4
}) {
  const invalidate = useThree((s) => s.invalidate)
  useEffect(() => {
    for (const [id, g] of groups.current) { g.matrix.copy(place(id)); g.matrixWorldNeedsUpdate = true }
    invalidate()
  }, [place, instances, groups, invalidate])
  return instances.map((i) => {
    const part = parts[i.part_id]
    if (!part) return null
    return (
      <group key={i.id} matrixAutoUpdate={false} userData={{ instance_id: i.id, part_id: i.part_id }}
        ref={(g) => { if (g) groups.current.set(i.id, g); else groups.current.delete(i.id) }}
        onClick={onPick && ((e: ThreeEvent<MouseEvent>) => { if (e.delta < 5) { e.stopPropagation(); onPick(i.id) } })}>
        <PartMesh part={part} version={versions[i.part_id] ?? 0} tone={tones.get(i.id) ?? 'none'} clip={clip} fresh={fresh[`inst:${i.id}`]} />
      </group>
    )
  })
}

/** A text label that stays on a 3D point. Placed directly in the DOM, so labels cost no React renders while orbiting. */
export function SceneLabel({ at, text, tone = 'plain' }: { at: Vector3; text: string; tone?: 'plain' | 'bad' }) {
  const { gl, camera, size, invalidate } = useThree()
  const el = useRef<HTMLSpanElement | null>(null)
  useEffect(() => {
    const span = document.createElement('span')
    span.dataset.testid = 'scene-label'
    span.className = `pointer-events-none absolute top-0 left-0 rounded-sm px-1.5 py-0.5 font-read text-xs whitespace-nowrap ${tone === 'bad' ? 'bg-bad text-screen' : 'bg-ink text-screen'}`
    span.textContent = text
    gl.domElement.parentElement!.appendChild(span)
    el.current = span
    invalidate()
    return () => span.remove()
  }, [gl, text, tone, invalidate])
  const p = useMemo(() => new Vector3(), [])
  useFrame(() => {
    if (!el.current) return
    p.copy(at).project(camera)
    el.current.style.visibility = p.z > 1 ? 'hidden' : 'visible'
    el.current.style.transform = `translate(${((p.x + 1) / 2) * size.width}px, ${((1 - p.y) / 2) * size.height}px) translate(-50%, -50%)`
  })
  return null
}

/** Overall width, depth and height of a box, drawn along its edges like on a drawing. */
export function Dimensions({ box }: { box: Box3 }) {
  const { min, max } = box
  const s = box.getSize(new Vector3())
  const gap = s.length() * 0.05
  const mm = (v: number) => `${sig(v * 1000, 4).replace(/\.0+$/, '')} mm`
  const lines: [Vector3, Vector3, number][] = [
    [new Vector3(min.x, min.y, max.z + gap), new Vector3(max.x, min.y, max.z + gap), s.x],
    [new Vector3(max.x + gap, min.y, min.z), new Vector3(max.x + gap, min.y, max.z), s.z],
    [new Vector3(min.x - gap, min.y, max.z), new Vector3(min.x - gap, max.y, max.z), s.y],
  ]
  return lines.map(([a, b, len], i) => (
    <group key={i}>
      <Line points={[a, b]} color="#e8f3f6" lineWidth={1.4} />
      <SceneLabel at={a.clone().lerp(b, 0.5)} text={mm(len)} />
    </group>
  ))
}
