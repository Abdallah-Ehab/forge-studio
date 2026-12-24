import { Line, OrbitControls } from '@react-three/drei'
import { Canvas, useFrame, useThree, type ThreeEvent } from '@react-three/fiber'
import { useEffect, useLayoutEffect, useMemo, useRef, type ComponentRef, type ReactNode, type RefObject } from 'react'
import {
  AdditiveBlending, Box3, CanvasTexture, Color, DoubleSide, EdgesGeometry, Group, LineBasicMaterial, LineSegments, Matrix4, type BufferGeometry, Mesh, MeshStandardMaterial, Plane, PMREMGenerator, type ShaderMaterial, Sprite, Vector3, type PerspectiveCamera,
} from 'three'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import { clamp01, easeOut, useEffects } from '@/lib/effects'
import { finishOf } from '@/lib/finish'
import { useGlb } from '@/lib/glb'
import { partBox } from '@/lib/kinematics'
import { cornerNear, firstVisible } from '@/lib/spot'
import { sig } from '@/lib/units'
import { useStudio } from '@/state/studio'
import type { Part, PartInstance } from '@/types/forge'

type Controls = ComponentRef<typeof OrbitControls>

/** The camera pose, shared so that two compared scenes move together. */
export interface SharedView { position: Vector3; target: Vector3; owner: object | null; listeners: Set<() => void> }
export const makeSharedView = (): SharedView => ({ position: new Vector3(), target: new Vector3(), owner: null, listeners: new Set() })

export function Stage3D({ children, bounds, view, fitKey, onMiss, label, snug = false }: {
  /** Comes as near as the corners of `bounds` allow. Good for something flat and wide, such as a room. */
  snug?: boolean
  children: ReactNode; bounds: Box3; view?: SharedView; fitKey: number; onMiss?: () => void; label: string
}) {
  return (
    <Canvas frameloop="demand" dpr={[1, 2]} camera={{ fov: 35, near: 0.005, far: 50 }} onPointerMissed={onMiss} aria-label={label} role="img"
      gl={{ antialias: true }} className="table-light" onCreated={({ gl }) => { gl.localClippingEnabled = true }}
      fallback={<p className="p-6">This browser can’t show 3D graphics. Turn on hardware acceleration and reload.</p>}>
      <Camera />
      <Lights />
      <Table bounds={bounds} />
      <Rig bounds={bounds} view={view} fitKey={fitKey} snug={snug} />
      {children}
    </Canvas>
  )
}

/** Makes a picture of the 3D view that was opened last. */
export const picture: { take: (() => Promise<Blob | null>) | null } = { take: null }

function Camera() {
  const { gl, scene, camera } = useThree()
  useEffect(() => {
    const take = () => {
      gl.render(scene, camera) // the browser forgets the pixels after it has shown them
      const from = gl.domElement
      const to = document.createElement('canvas')
      to.width = from.width
      to.height = from.height
      const paper = to.getContext('2d')!
      paper.fillStyle = '#061018' // the view itself is see-through
      paper.fillRect(0, 0, to.width, to.height)
      paper.drawImage(from, 0, 0)
      return new Promise<Blob | null>((done) => to.toBlob(done, 'image/png'))
    }
    picture.take = take
    return () => { if (picture.take === take) picture.take = null }
  }, [gl, scene, camera])
  return null
}

/** The lit table under the work. One square is 20 mm, and every fifth line is stronger. */
function Table({ bounds }: { bounds: Box3 }) {
  const empty = bounds.isEmpty()
  const c = empty ? new Vector3() : bounds.getCenter(new Vector3())
  const radius = empty ? 0.3 : Math.max(0.12, bounds.getSize(new Vector3()).length() * 1.3)
  const uniforms = useMemo(() => ({ centre: { value: new Vector3() }, radius: { value: 1 } }), [])
  // The material may keep a copy of the uniforms, so they are set there.
  const material = useRef<ShaderMaterial>(null)
  const invalidate = useThree((state) => state.invalidate)
  useLayoutEffect(() => {
    const now = material.current!.uniforms as typeof uniforms
    now.centre.value.set(c.x, c.y, c.z)
    now.radius.value = radius
    invalidate()
  }, [c.x, c.y, c.z, radius, invalidate])
  return (
    <mesh position={[c.x, empty ? 0 : bounds.min.y - 0.0005, c.z]} rotation={[-Math.PI / 2, 0, 0]} scale={radius * 2} raycast={() => null}>
      <planeGeometry />
      <shaderMaterial ref={material} transparent depthWrite={false} side={DoubleSide} uniforms={uniforms}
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

/** How far from the middle of a box a camera has to be, looking from `way`, to see all of its corners. */
export function snugDistance(bounds: Box3, way: Vector3, fov: number, aspect: number): number {
  const right = new Vector3(0, 1, 0).cross(way).normalize()
  const up = way.clone().cross(right)
  const c = bounds.getCenter(new Vector3())
  const high = Math.tan((fov * Math.PI) / 360)
  let far = 0
  for (const x of [bounds.min.x, bounds.max.x]) for (const y of [bounds.min.y, bounds.max.y]) for (const z of [bounds.min.z, bounds.max.z]) {
    const v = new Vector3(x, y, z).sub(c)
    far = Math.max(far, v.dot(way) + Math.max(Math.abs(v.dot(right)) / (high * aspect), Math.abs(v.dot(up)) / high))
  }
  return far
}

function Rig({ bounds, view, fitKey, snug }: { bounds: Box3; view?: SharedView; fitKey: number; snug: boolean }) {
  const controls = useRef<Controls>(null)
  const { camera, invalidate, size } = useThree()
  const last = useRef({ key: -1, radius: 0, aspect: 0, touched: false })
  useEffect(() => {
    if (bounds.isEmpty() || !controls.current) return
    const r = Math.max(0.01, bounds.getSize(new Vector3()).length() / 2)
    // Refit on request, while parts are added, and when a panel makes the view narrower, but never after the user has moved the camera.
    const aspect = Math.min(1, size.width / size.height)
    const grown = Math.abs(r / last.current.radius - 1) > 0.05 || Math.abs(aspect / last.current.aspect - 1) > 0.05
    if (last.current.key === fitKey && (last.current.touched || !grown)) return
    last.current = { key: fitKey, radius: r, aspect, touched: false }
    const c = bounds.getCenter(new Vector3())
    const cam = camera as PerspectiveCamera
    const half = Math.tan((cam.fov * Math.PI) / 360) * aspect
    const way = new Vector3(0.85, snug ? 0.85 : 0.55, 1).normalize()
    cam.position.copy(c).add(way.multiplyScalar(snug ? snugDistance(bounds, way, cam.fov, size.width / size.height) * 1.08 : (r / half) * 1.15))
    controls.current.target.copy(c)
    controls.current.update()
    invalidate()
  }, [bounds, fitKey, camera, invalidate, size, snug])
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
  const scan = useRef<Mesh>(null)
  const effects = useEffects()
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
  // A part that arrives live is built from the bottom up by a line of light.
  const settled = useRef(false)
  const level = useMemo(() => new Plane(new Vector3(0, -1, 0), 0), [])
  const extent = useRef<Box3 | null>(null)
  useFrame(() => {
    if (settled.current || !model || !pop.current) return
    const age = fresh && effects === 'full' ? (Date.now() - fresh) / SCAN_MS : 1
    const done = age >= 1
    if (!done && !extent.current) { pop.current.updateWorldMatrix(true, true); extent.current = new Box3().setFromObject(pop.current) }
    const planes = [...(clip ? [clip] : []), ...(done ? [] : [level])]
    for (const m of [...materials.current, ...(edges.current ? [edges.current] : [])]) {
      if ((m.clippingPlanes?.length ?? 0) !== planes.length) { m.clippingPlanes = planes; m.needsUpdate = true }
    }
    if (scan.current) scan.current.visible = !done
    if (done) { settled.current = true; return }
    const { min, max } = extent.current!
    level.constant = min.y + (max.y - min.y) * easeOut(age)
    if (scan.current) {
      // Its parent moves with the part, so the line is put in place in world coordinates.
      const s = extent.current!.getSize(new Vector3()).multiplyScalar(1.15)
      scan.current.matrixAutoUpdate = false
      scan.current.matrix.copy(scan.current.parent!.matrixWorld).invert()
        .multiply(new Matrix4().makeTranslation((min.x + max.x) / 2, level.constant, (min.z + max.z) / 2))
        .multiply(new Matrix4().makeRotationX(-Math.PI / 2)).multiply(new Matrix4().makeScale(s.x, s.z, 1))
    }
    invalidate()
  })
  const box = useMemo(() => partBox(part), [part])
  if (!model) {
    if (!box || (part.exports.glb && !error)) return null
    // No model file: show the bounding box, so the part isn't silently missing.
    const s = box.getSize(new Vector3())
    return <mesh position={box.getCenter(new Vector3())}><boxGeometry args={[s.x, s.y, s.z]} /><meshBasicMaterial color="#7f9daa" wireframe /></mesh>
  }
  return (
    <group>
      <group ref={pop}><primitive object={model} /></group>
      {fresh && <mesh ref={scan} visible={false} raycast={() => null}><planeGeometry /><meshBasicMaterial color={BEAM} transparent opacity={0.35} side={DoubleSide} depthWrite={false} blending={AdditiveBlending} /></mesh>}
    </group>
  )
}
const SCAN_MS = 1100

const FLY_S = 0.65
const TURN_S = 0.9
const FLASH_S = 0.35
const SETTLE_MS = 200
const LOAD_MS = 6000 // a part that can't be loaded must not hide the others
const UP = new Vector3(0, 1, 0)

/** Puts the assembly together: parts fly in one after the other, flash where they lock, then the camera turns back. */
export function Assembling({ order, offsets, joints, place, groups, calm, begin, onDone }: {
  order: string[]; offsets: Map<string, Vector3>; joints: Map<string, Vector3>; place: (id: string) => Matrix4; groups: Groups
  /** Parts only appear in turn, without flying, flashes or a turning camera. */
  calm: boolean
  /** Asked once everything is loaded. False leaves the parts where they are. */
  begin: () => boolean
  onDone: () => void
}) {
  const { camera, controls, invalidate } = useThree()
  const waiting = useRef({ since: performance.now(), changed: performance.now() })
  useEffect(() => { waiting.current.changed = performance.now() }, [order])
  const start = useRef<{ at: number; target: Vector3; arm: Vector3 } | null>(null)
  const flash = useRef<Sprite>(null)
  const glow = useMemo(() => {
    const c = document.createElement('canvas')
    c.width = c.height = 64
    const ctx = c.getContext('2d')!
    const g = ctx.createRadialGradient(32, 32, 0, 32, 32, 32)
    g.addColorStop(0, '#ffffff'); g.addColorStop(0.25, '#8be4ffaa'); g.addColorStop(1, '#8be4ff00')
    ctx.fillStyle = g
    ctx.fillRect(0, 0, 64, 64)
    return new CanvasTexture(c)
  }, [])
  useEffect(() => () => glow.dispose(), [glow])
  const step = Math.min(0.25, 1.4 / Math.max(1, order.length))
  const built = step * (order.length - 1) + FLY_S
  useEffect(() => {
    invalidate()
    const all = groups.current
    return () => { // also when it is skipped
      for (const [id, g] of all) { g.visible = true; g.matrix.copy(place(id)); g.updateMatrixWorld(true) }
      invalidate()
    }
  }, [groups, place, invalidate])
  useFrame(() => {
    if (!start.current) {
      // The models load one by one, and the history may still be coming in. Until then nothing shows.
      const now = performance.now()
      const loaded = order.every((id) => groups.current.get(id)?.children.length)
      if (now - waiting.current.since < LOAD_MS && (!loaded || now - waiting.current.changed < SETTLE_MS)) {
        for (const g of groups.current.values()) g.visible = false
        invalidate()
        return
      }
      if (!begin()) { onDone(); return }
      const target = (controls as Controls | null)?.target.clone() ?? new Vector3()
      start.current = { at: performance.now(), target, arm: camera.position.clone().sub(target) }
    }
    const { at, target, arm } = start.current
    const t = (performance.now() - at) / 1000
    let newest: { id: string; age: number } | null = null
    order.forEach((id, n) => {
      const g = groups.current.get(id)
      if (!g) return
      const own = t - n * step
      g.visible = own >= (calm ? FLY_S / 2 : 0)
      const away = calm ? 0 : 1.4 * (1 - easeOut(own / FLY_S))
      g.matrix.copy(place(id))
      const o = offsets.get(id)
      if (o && away > 0) g.matrix.premultiply(new Matrix4().makeTranslation(o.clone().multiplyScalar(away)))
      g.matrixWorldNeedsUpdate = true
      const age = own - FLY_S * 0.8
      if (age >= 0 && age < FLASH_S) newest = { id, age }
    })
    const s = flash.current
    if (s) {
      const now = newest as { id: string; age: number } | null
      const p = now && !calm ? joints.get(now.id) : undefined
      s.visible = !!p
      if (now && p) {
        s.position.copy(p)
        s.scale.setScalar(arm.length() * 0.16 * (0.5 + now.age / FLASH_S))
        s.material.opacity = 1 - now.age / FLASH_S
      }
    }
    if (!calm) {
      const left = 1 - easeOut((t - built) / TURN_S)
      camera.position.copy(target).add(arm.clone().applyAxisAngle(UP, -0.7 * clamp01(left)))
      camera.lookAt(target)
    }
    if (t >= built + (calm ? 0 : TURN_S)) onDone()
    else invalidate()
  })
  return <sprite ref={flash} visible={false} raycast={() => null}><spriteMaterial map={glow} transparent depthTest={false} blending={AdditiveBlending} /></sprite>
}

export type Groups = RefObject<Map<string, Group>>

export function Instances({ instances, parts, versions, groups, tones, clip, fresh, onPick, place, instead }: {
  instances: PartInstance[]; parts: Record<string, Part>; versions: Record<string, number>; groups: Groups
  tones: Map<string, Tone>; clip: Plane | null; fresh: Record<string, number>
  /** `point` is where it was clicked, in the part's own frame, and `corner` is a corner next to it. */
  onPick?: (id: string, point: Vector3, corner: Vector3 | null) => void
  place: (id: string) => Matrix4
  /** Something else to draw in the place of one part. The others are then only hinted at. */
  instead?: { id: string; node: ReactNode }
}) {
  const invalidate = useThree((s) => s.invalidate)
  const size = useThree((s) => s.size)
  useEffect(() => {
    for (const [id, g] of groups.current) { g.matrix.copy(place(id)); g.updateMatrixWorld(true) } // now, as a click can come before the next picture
    invalidate()
  }, [place, instances, groups, invalidate])
  return instances.map((i) => {
    const part = parts[i.part_id]
    if (!part) return null
    return (
      <group key={i.id} matrixAutoUpdate={false} userData={{ instance_id: i.id, part_id: i.part_id }}
        ref={(g) => { if (g) groups.current.set(i.id, g); else groups.current.delete(i.id) }}
        onClick={onPick && ((e: ThreeEvent<MouseEvent>) => { 
          if (e.delta >= 5) return
          e.stopPropagation()
          const hit = firstVisible(e.intersections, clip) // a click passes through what is cut away
          if (!hit) return
          const corner = cornerNear(hit.hit, e.camera, size, clip)
          onPick(hit.instanceId, hit.group.worldToLocal(hit.point.clone()), corner && hit.group.worldToLocal(corner))
        })}>
        {instead?.id === i.id ? instead.node
          : <PartMesh part={part} version={versions[i.part_id] ?? 0} tone={tones.get(i.id) ?? 'none'} clip={clip} fresh={fresh[`inst:${i.id}`]} ghost={!!instead} />}
      </group>
    )
  })
}

/** A text label that stays on a 3D point. Placed directly in the DOM, so labels cost no React renders while orbiting. */
export function SceneLabel({ at, text, tone = 'plain' }: { at: Vector3; text: string; tone?: 'plain' | 'bad' | 'spot' }) {
  const { gl, camera, size, invalidate } = useThree()
  const el = useRef<HTMLSpanElement | null>(null)
  useEffect(() => {
    const span = document.createElement('span')
    span.dataset.testid = 'scene-label'
    if (tone === 'spot') span.dataset.testid = 'spot-marker'
    span.className = tone === 'spot' ? 'pointer-events-none absolute top-0 left-0 size-4 rounded-full border-2 border-ink bg-live/40 ring-2 ring-screen'
      : `pointer-events-none absolute top-0 left-0 rounded-sm px-1.5 py-0.5 font-read text-xs whitespace-nowrap ${tone === 'bad' ? 'bg-bad text-screen' : 'bg-ink text-screen'}`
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

/** The axis of a joint. It's drawn through the parts, because most of it lies inside of them. */
export function AxisLine({ ends }: { ends: [Vector3, Vector3] }) {
  return <Line points={ends} color="#ffd166" lineWidth={2} dashed dashSize={ends[0].distanceTo(ends[1]) / 30} gapSize={ends[0].distanceTo(ends[1]) / 60} depthTest={false} renderOrder={10} />
}

/** From one measured place to the other. */
export function Ruler({ ends, text }: { ends: [Vector3, Vector3]; text: string }) {
  return <>
    <Line points={ends} color="#ffd166" lineWidth={2} depthTest={false} renderOrder={10} />
    <SceneLabel at={ends[0].clone().lerp(ends[1], 0.5)} text={text} />
  </>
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
