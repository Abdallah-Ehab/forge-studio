import { Line } from '@react-three/drei'
import { useThree, type ThreeEvent } from '@react-three/fiber'
import { useEffect, useMemo, useRef, useState, type ComponentRef } from 'react'
import { BoxGeometry, BufferAttribute, BufferGeometry, DoubleSide, EdgesGeometry, Group, LineBasicMaterial, Line as ThreeLine, type Matrix4, Mesh, Plane, Vector3 } from 'three'
import type { OrbitControls } from '@react-three/drei'
import { atStart, boxSlab, brightFloor, driven, jumpOf, linesOf, wallsOf, type FloorOut, type Slab } from '@/lib/floor'
import type { RunFrames } from '@/lib/frames'
import type { Playback } from '@/state/playback'
import { metres, toScene } from '@/lib/kinematics'
import { toBase } from '@/lib/units'
import type { QuantityVec3 } from '@/types/forge'

export type Places = Record<string, [number, number]>

/** What stands on the floor. With `move`, a person can drag the boxes. */
export function FloorScene({ out, places, move }: { out: FloorOut; places: Places; move: ((id: string, x: number, y: number) => void) | null }) {
  const level = toBase(out.level)
  const walls = useMemo(() => wallsOf(out.floor), [out.floor])
  const lines = useMemo(() => linesOf(out.floor), [out.floor])
  const sheet = useMemo(() => brightFloor(out.floor), [out.floor])
  return (
    <group position={[0, level, 0]}>
      {!!lines.length && <mesh position={[sheet.x, 0.0002, -sheet.y]} rotation={[-Math.PI / 2, 0, 0]} raycast={() => null}><planeGeometry args={[sheet.wide, sheet.deep]} /><meshBasicMaterial color="#8fa9b4" transparent opacity={0.55} side={DoubleSide} depthWrite={false} /></mesh>}
      {walls.map((s) => <Block key={s.key} s={s} color="#3d6f86" opacity={0.28} />)}
      {lines.map((s) => <mesh key={s.key} position={[s.x, 0.0006, -s.y]} rotation={[-Math.PI / 2, 0, s.turned]} raycast={() => null}><planeGeometry args={[s.wide, s.deep]} /><meshBasicMaterial color="#04080b" side={DoubleSide} /></mesh>)}
      {out.floor.boxes.map((b) => {
        const s = boxSlab(b)
        const at = places[b.id]
        return <Block key={b.id} s={at ? { ...s, x: at[0], y: at[1] } : s} color="#c98a3c" opacity={0.85} move={move ? (x, y) => move(b.id, x, y) : undefined} level={level} />
      })}
    </group>
  )
}

function Block({ s, color, opacity, move, level = 0 }: { s: Slab; color: string; opacity: number; move?: (x: number, y: number) => void; level?: number }) {
  const { controls, gl, invalidate } = useThree()
  const [over, setOver] = useState(false)
  const held = useRef<{ dx: number; dy: number } | null>(null)
  const edges = useMemo(() => { const box = new BoxGeometry(s.wide, s.high, s.deep); const e = new EdgesGeometry(box); box.dispose(); return e }, [s.wide, s.high, s.deep])
  useEffect(() => () => edges.dispose(), [edges])
  useEffect(() => { invalidate() }, [s, over, invalidate])
  const orbit = (on: boolean) => { if (controls) (controls as ComponentRef<typeof OrbitControls>).enabled = on }
  const drop = () => { if (held.current) { held.current = null; orbit(true) } }
  useEffect(() => () => { gl.domElement.style.cursor = '' }, [gl])
  const spot = (e: ThreeEvent<PointerEvent>) => e.ray.intersectPlane(new Plane(new Vector3(0, 1, 0), -level), new Vector3())
  return (
    <group position={[s.x, s.high / 2, -s.y]} rotation={[0, s.turned, 0]}>
      <mesh raycast={move ? Mesh.prototype.raycast : () => null}
        onPointerOver={move && (() => { setOver(true); gl.domElement.style.cursor = 'grab' })} onPointerOut={move && (() => { setOver(false); gl.domElement.style.cursor = '' })}
        onPointerDown={move && ((e) => {
          const p = spot(e)
          if (!p) return
          e.stopPropagation()
          ;(e.target as Element).setPointerCapture(e.pointerId)
          held.current = { dx: s.x - p.x, dy: s.y + p.z }
          orbit(false)
        })}
        onPointerMove={move && ((e) => {
          const p = held.current && spot(e)
          if (p) { e.stopPropagation(); move(p.x + held.current!.dx, -p.z + held.current!.dy) }
        })}
        onPointerUp={move && drop} onPointerCancel={move && drop}>
        <boxGeometry args={[s.wide, s.high, s.deep]} />
        <meshStandardMaterial color={over ? '#ffb45e' : color} transparent opacity={opacity} roughness={0.8} depthWrite={opacity > 0.5} />
      </mesh>
      <lineSegments geometry={edges} raycast={() => null}><lineBasicMaterial color={move ? '#ffd9a0' : '#8be4ff'} transparent opacity={0.7} /></lineSegments>
    </group>
  )
}

const MOST = 6000 // places on the drawn way
const APART = 0.004

/** The way that the machine has driven or flown, up to the moment that is shown. */
export function Track({ frames, playback, level }: { frames: RunFrames; playback: Playback; level: number }) {
  const invalidate = useThree((s) => s.invalidate)
  const line = useMemo(() => {
    const g = new BufferGeometry()
    g.setAttribute('position', new BufferAttribute(new Float32Array(MOST * 3), 3))
    g.setDrawRange(0, 0)
    const l = new ThreeLine(g, new LineBasicMaterial({ color: '#3ee070' }))
    l.frustumCulled = false // it grows all the time
    l.raycast = () => undefined
    return l
  }, [])
  useEffect(() => () => { line.geometry.dispose(); (line.material as LineBasicMaterial).dispose() }, [line])
  useEffect(() => {
    const at = line.geometry.getAttribute('position') as BufferAttribute
    let [count, next] = [0, 0]
    let last: { x: number; y: number; up: number } | null = null
    return playback.onTick((t) => {
      const end = Math.min(frames.count - 1, Math.floor(t / frames.dt))
      if (end < next - 1) { count = 0; next = 0; last = null }
      for (; next <= end; next++) {
        const p = driven(frames, next * frames.dt)
        if (!p) break
        if (last && Math.hypot(p.x - last.x, p.y - last.y, p.up - last.up) > jumpOf(frames)) count = 0 // put back at the start
        last = p
        const far = count ? Math.hypot(p.x - at.getX(count - 1), level + 0.001 + p.up - at.getY(count - 1), -p.y - at.getZ(count - 1)) : 1
        if (far < APART && count) continue
        if (count === MOST) { at.copyArray(at.array.slice(3)); count-- }
        at.setXYZ(count++, p.x, level + 0.001 + p.up, -p.y)
        at.needsUpdate = true
      }
      line.geometry.setDrawRange(0, count)
      invalidate()
    })
  }, [frames, playback, level, line, invalidate])
  return <primitive object={line} />
}

/** Moves the camera along with the machine, however the person has turned it. */
export function FollowCamera({ frames, playback, out, level, near }: { frames: RunFrames; playback: Playback; out: FloorOut | null; level: number; /** How close it comes, in m. */ near: number }) {
  const { camera, controls } = useThree()
  useEffect(() => {
    const orbit = controls as ComponentRef<typeof OrbitControls> | null
    if (!orbit) return
    const now = driven(frames, playback.t)
    const at = now ? new Vector3(now.x, now.up, -now.y) : out ? new Vector3().setFromMatrixPosition(atStart(out.floor)) : new Vector3()
    // First look at it from close by, from the side that the person looks from.
    const arm = camera.position.clone().sub(orbit.target).setLength(near)
    orbit.target.copy(at).setY(at.y + level + 0.04)
    camera.position.copy(orbit.target).add(arm)
    orbit.update()
    return playback.onTick((t) => {
      const p = driven(frames, t)
      if (!p) return
      const step = new Vector3(p.x - at.x, p.up - at.y, -p.y - at.z)
      at.add(step)
      camera.position.add(step)
      orbit.target.add(step)
      orbit.update()
    })
  }, [frames, playback, out, level, near, camera, controls])
  return null
}

const CONE = (7.5 * Math.PI) / 180

/** What a distance sensor sees now, as a flat cone up to the nearest thing. It moves with the part that carries it. */
export function Sight({ link, far, pose, playback }: { link: { point: QuantityVec3; direction: [number, number, number] }; far: number; pose: () => Matrix4 | undefined; playback: Playback }) {
  const group = useRef<Group>(null)
  const now = useRef(pose)
  now.current = pose
  const points = useMemo(() => {
    const from = metres(link.point)
    const way = toScene(link.direction).normalize()
    const ends = [-CONE, 0, CONE].map((a) => from.clone().add(way.clone().applyAxisAngle(new Vector3(0, 1, 0), a).multiplyScalar(far)))
    return [from, ...ends, from]
  }, [link, far])
  const invalidate = useThree((s) => s.invalidate)
  useEffect(() => { invalidate() }, [points, invalidate])
  useEffect(() => playback.onTick(() => {
    const m = now.current()
    if (m && group.current) { group.current.matrix.copy(m); group.current.matrixWorldNeedsUpdate = true }
  }), [playback])
  return <group ref={group} matrixAutoUpdate={false}><Line points={points} color="#ffd23e" lineWidth={1.2} transparent opacity={0.75} raycast={() => null} /></group>
}
