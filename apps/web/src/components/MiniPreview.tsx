import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { useEffect, useMemo, useRef } from 'react'
import { Box3, ExtrudeGeometry, Group, Shape, Vector3, type Object3D } from 'three'
import { useGlb } from '@/lib/glb'
import { useStudio } from '@/state/studio'
import type { ProposalOption } from '@/types/forge'

const still = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

export function GlbPreview({ path }: { path: string }) {
  const projectId = useStudio((s) => s.projectId)
  const { object, error } = useGlb(projectId, path, 0)
  if (error) return <p className="grid h-full place-items-center text-sm text-soft">The preview couldn’t be loaded.</p>
  return (
    <Canvas frameloop="demand" dpr={[1, 2]} camera={{ fov: 30, near: 0.01, far: 20 }} role="img" aria-label="Concept preview">
      <hemisphereLight args={['#ffffff', '#33454b', 2.2]} /><directionalLight position={[1, 2, 2]} intensity={2} />
      {object && <Fitted object={object} />}
    </Canvas>
  )
}

function Fitted({ object }: { object: Object3D }) {
  const { camera, invalidate } = useThree()
  const copy = useMemo(() => object.clone(true), [object])
  useEffect(() => {
    const b = new Box3().setFromObject(copy)
    const c = b.getCenter(new Vector3())
    camera.position.copy(c).add(new Vector3(0.9, 0.5, 1).normalize().multiplyScalar(b.getSize(new Vector3()).length() * 1.75))
    camera.lookAt(c)
    invalidate()
  }, [copy, camera, invalidate])
  return <primitive object={copy} />
}

type Kind = 'direct' | 'gears' | 'worm' | 'belt' | 'screw' | 'rack'
function kindOf(o: ProposalOption): Kind {
  const t = `${o.id} ${o.title}`.toLowerCase()
  if (/worm/.test(t)) return 'worm'
  if (/belt|pulley/.test(t)) return 'belt'
  if (/screw/.test(t)) return 'screw'
  if (/rack/.test(t)) return 'rack'
  return /spur|planet|\d:1|gears|gear reduction/.test(t) ? 'gears' : 'direct'
}

/** A generic illustration of how the mechanism moves. It isn't the designed geometry. */
export function MechanismPreview({ option }: { option: ProposalOption }) {
  const kind = kindOf(option)
  return (
    <Canvas dpr={1} frameloop={still() ? 'demand' : 'always'} camera={{ fov: 30, position: [2.6, 2, 5.4] }} role="img" aria-label={`How it moves: ${option.title}`}>
      <hemisphereLight args={['#ffffff', '#33454b', 2]} /><directionalLight position={[2, 4, 4]} intensity={2.4} />
      <group position={[0, -0.1, 0]}><Mechanism kind={kind} /></group>
    </Canvas>
  )
}

const DRIVE = '#c79a3c'
const OUT = '#8fa3a8'

function useGear(teeth: number, r: number, depth = 0.3) {
  return useMemo(() => {
    const s = new Shape()
    for (let i = 0; i < teeth; i++) {
      for (const [f, k] of [[0, -1], [0.25, -1], [0.38, 1], [0.62, 1], [0.75, -1]] as const) {
        const a = ((i + f) / teeth) * 2 * Math.PI
        const q = r + k * 0.065
        if (i || f) s.lineTo(Math.cos(a) * q, Math.sin(a) * q)
        else s.moveTo(Math.cos(a) * q, Math.sin(a) * q)
      }
    }
    return new ExtrudeGeometry(s, { depth, bevelEnabled: false }).translate(0, 0, -depth / 2)
  }, [teeth, r, depth])
}

function Mechanism({ kind }: { kind: Kind }) {
  const a = useRef<Group>(null)
  const b = useRef<Group>(null)
  const small = useGear(12, 0.42)
  const large = useGear(36, 1.26)
  useFrame(({ clock }) => {
    const t = still() ? 0 : clock.elapsedTime * 1.2
    if (a.current) a.current.rotation[kind === 'worm' || kind === 'screw' ? 'x' : 'z'] = t
    if (!b.current) return
    if (kind === 'gears') b.current.rotation.z = -t / 3
    if (kind === 'belt') b.current.rotation.z = t / 2
    if (kind === 'worm') b.current.rotation.z = t / 12
    if (kind === 'screw') b.current.position.x = Math.sin(t * 0.5) * 0.9
    if (kind === 'rack') { a.current!.rotation.z = Math.sin(t * 0.6) * 2; b.current.position.x = -Math.sin(t * 0.6) * 2 * 0.42 }
  })
  const rod = (len: number, r: number, color: string, axis: 'x' | 'z' = 'z') => (
    <mesh rotation={axis === 'z' ? [Math.PI / 2, 0, 0] : [0, 0, Math.PI / 2]}><cylinderGeometry args={[r, r, len, 28]} /><meshStandardMaterial color={color} /></mesh>
  )
  const motor = <mesh position={[0, 0, -1]} rotation={[Math.PI / 2, 0, 0]}><cylinderGeometry args={[0.45, 0.45, 1.1, 32]} /><meshStandardMaterial color="#53626a" /></mesh>
  switch (kind) {
    case 'gears': return (
      <>
        <group position={[-1.15, 0, 0]}>{motor}<group ref={a}><mesh geometry={small}><meshStandardMaterial color={DRIVE} /></mesh>{rod(0.9, 0.1, '#ddd')}</group></group>
        <group position={[0.55, 0, 0]}><group ref={b}><mesh geometry={large}><meshStandardMaterial color={OUT} /></mesh>{rod(1, 0.13, '#ddd')}</group></group>
      </>
    )
    case 'worm': return (
      <>
        <group position={[0, -1.02, 0]}><group ref={a}>{rod(2.6, 0.22, DRIVE, 'x')}
          {Array.from({ length: 9 }, (_, i) => <mesh key={i} position={[-0.8 + i * 0.2, 0, 0]} rotation={[0, Math.PI / 2 + 0.25, 0]}><torusGeometry args={[0.24, 0.05, 8, 24]} /><meshStandardMaterial color={DRIVE} /></mesh>)}</group></group>
        <group position={[0, 0.28, 0]} scale={0.8}><group ref={b}><mesh geometry={large}><meshStandardMaterial color={OUT} /></mesh>{rod(1, 0.13, '#ddd')}</group></group>
      </>
    )
    case 'belt': return (
      <>
        <group position={[-1.2, 0, 0]}><group ref={a}><mesh geometry={small}><meshStandardMaterial color={DRIVE} /></mesh></group></group>
        <group position={[0.9, 0, 0]} scale={0.67}><group ref={b}><mesh geometry={large}><meshStandardMaterial color={OUT} /></mesh></group></group>
        {[1, -1].map((s) => <mesh key={s} position={[-0.15, s * 0.68, 0]} rotation={[0, 0, s * 0.2]}><boxGeometry args={[2.1, 0.06, 0.26]} /><meshStandardMaterial color="#39464b" /></mesh>)}
      </>
    )
    case 'screw': return <><group ref={a}>{rod(3, 0.14, DRIVE, 'x')}</group><group ref={b}><mesh><boxGeometry args={[0.6, 0.7, 0.7]} /><meshStandardMaterial color={OUT} /></mesh></group></>
    case 'rack': return <><group ref={a}><mesh geometry={small}><meshStandardMaterial color={DRIVE} /></mesh></group><group ref={b}><mesh position={[0, -0.62, 0]}><boxGeometry args={[2.6, 0.25, 0.3]} /><meshStandardMaterial color={OUT} /></mesh></group></>
    case 'direct': return <>{motor}<group ref={a}>{rod(1, 0.12, '#ddd')}<mesh position={[0.45, 0, 0.45]}><boxGeometry args={[1.3, 0.34, 0.16]} /><meshStandardMaterial color={OUT} /></mesh></group></>
  }
}
