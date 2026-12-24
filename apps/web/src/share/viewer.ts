// The code inside a shared page (`page.ts`). It has no server: everything that it shows is in the page itself.
import {
  Box3, Color, DirectionalLight, DoubleSide, EdgesGeometry, Fog, GridHelper, Group, LineBasicMaterial, LineSegments, Mesh, MeshStandardMaterial, PerspectiveCamera, PMREMGenerator, Scene, Vector3, WebGLRenderer, type Object3D,
} from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { along, base, travel, type Way } from '@/lib/joints'
import { coupled, explodeOffsets, Kinematics } from '@/lib/kinematics'
import { humanize } from '@/lib/labels'
import type { Joint, Part } from '@/types/forge'
import type { Shared } from './page'

const DEEP = new Color('#0a2a38')
const ROUND_TRIP_MS = 4000

const view = document.getElementById('view')!
const controls = document.getElementById('controls')!

async function show({ assembly, parts }: Shared): Promise<void> {
  const renderer = new WebGLRenderer({ antialias: true, alpha: true })
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2))
  renderer.domElement.setAttribute('role', 'img')
  renderer.domElement.setAttribute('aria-label', '3D model')
  view.append(renderer.domElement)
  const scene = new Scene()
  const light = new PMREMGenerator(renderer)
  scene.environment = light.fromScene(new RoomEnvironment(), 0.04).texture
  scene.environmentIntensity = 0.5
  const sun = new DirectionalLight('#ffffff', 1.5)
  sun.position.set(0.6, 1, 0.8)
  scene.add(sun)

  const loader = new GLTFLoader()
  const models = new Map<string, Object3D>()
  await Promise.all(Object.entries(parts).map(async ([id, part]) => {
    const bytes = Uint8Array.from(atob(part.glb), (c) => c.charCodeAt(0))
    const model = (await loader.parseAsync(bytes.buffer, '')).scene
    const material = new MeshStandardMaterial({ color: new Color(part.finish.color).lerp(DEEP, 0.25), metalness: part.finish.metalness, roughness: part.finish.roughness, side: DoubleSide })
    const line = new LineBasicMaterial({ color: '#8be4ff', transparent: true, opacity: 0.6 })
    const meshes: Mesh[] = []
    model.traverse((o) => { if (o instanceof Mesh) meshes.push(o) })
    for (const m of meshes) { m.material = material; m.add(new LineSegments(new EdgesGeometry(m.geometry, 30), line)) }
    models.set(id, model)
  }))

  const groups = new Map<string, Group>()
  for (const i of assembly.instances) {
    const model = models.get(i.part_id)
    if (!model) continue
    const group = new Group()
    group.matrixAutoUpdate = false
    group.add(model.clone())
    groups.set(i.id, group)
    scene.add(group)
  }
  const machine = new Kinematics(assembly)
  const apart = explodeOffsets(assembly, sized(parts, models))
  const places = new Map<string, number>() // of the joints that somebody moved, in radians or metres
  let spread = 0
  const draw = () => renderer.render(scene, camera)
  const place = () => {
    for (const [id, matrix] of machine.pose(coupled(assembly, new Map(places)))) {
      const group = groups.get(id)
      if (!group) continue
      group.matrix.copy(matrix)
      const away = apart.get(id)
      if (away) group.matrix.setPosition(new Vector3().setFromMatrixPosition(matrix).addScaledVector(away, spread))
      group.matrixWorldNeedsUpdate = true
    }
    draw()
  }

  const camera = new PerspectiveCamera(35, 1, 0.001, 100)
  for (const [id, matrix] of machine.home) groups.get(id)?.matrix.copy(matrix)
  scene.updateMatrixWorld(true)
  const box = new Box3()
  for (const g of groups.values()) box.union(new Box3().setFromObject(g))
  const middle = box.getCenter(new Vector3())
  const size = Math.max(box.getSize(new Vector3()).length(), 0.01)
  const round = 10 ** Math.floor(Math.log10(size / 8)) // squares of 1, 2, 5, 10, 20 … mm
  const cell = round * (size / 8 / round >= 5 ? 5 : size / 8 / round >= 2 ? 2 : 1)
  const grid = new GridHelper(cell * 40, 40, '#2f6d86', '#173c4d')
  grid.position.set(middle.x, box.min.y - size * 0.001, middle.z)
  scene.add(grid)
  scene.fog = new Fog('#061018', size * 4, size * 9)
  const orbit = new OrbitControls(camera, renderer.domElement)
  orbit.target.copy(middle)
  orbit.addEventListener('change', draw)
  // Far enough away for a lid that opens. It follows the window until somebody turns the model.
  const way = new Vector3(0.7, 0.6, 1).normalize()
  let touched = false
  orbit.addEventListener('start', () => { touched = true })
  const fit = () => {
    const { clientWidth: w, clientHeight: h } = view
    if (!w || !h) return
    renderer.setSize(w, h)
    camera.aspect = w / h
    if (!touched) camera.position.copy(middle).addScaledVector(way, (size * 2.1) / Math.min(1, camera.aspect))
    camera.updateProjectionMatrix()
    orbit.update()
    draw()
  }
  new ResizeObserver(fit).observe(view)
  fit()
  place()

  const nameOf = (j: Joint) => {
    const part = assembly.instances.find((i) => i.id === j.child)?.part_id
    const name = parts[part ?? '']?.name
    if (!name) return humanize(j.id)
    return assembly.instances.filter((i) => i.part_id === part).length > 1 ? `${humanize(j.child!)} (${name})` : name
  }
  const done = new Set<string>()
  for (const j of assembly.joints) {
    if ((j.kind !== 'revolute' && j.kind !== 'prismatic') || done.has(j.id)) continue
    const together = along(assembly, j.id) // gears turn with it and need no slider of their own
    for (const id of [j.id, ...together.keys()]) done.add(id)
    const [low, high] = travel(j)
    const unit = j.kind === 'revolute' ? '°' : ' mm'
    controls.append(row(nameOf(j), low, high, unit, (v) => { places.set(j.id, base(j.kind as Way, v)); place() }))
  }
  if (assembly.instances.length > 1) controls.append(row('Spread apart', 0, 100, ' %', (v) => { spread = v / 100; place() }))
  controls.hidden = !controls.children.length
  document.body.dataset.ready = String(groups.size)
}

/** The sizes of the parts, which only the models know here. */
function sized(parts: Shared['parts'], models: Map<string, Object3D>): Record<string, Part> {
  return Object.fromEntries(Object.keys(parts).map((id) => {
    const { min, max } = new Box3().setFromObject(models.get(id)!)
    const at = (x: number, y: number, z: number) => ({ value: [x, -z, y], unit: 'm' })
    return [id, { bounding_box: { min: at(min.x, min.y, max.z), max: at(max.x, max.y, min.z) } } as Part]
  }))
}

/** A slider with a name, its number, and a button that moves it there and back. */
function row(name: string, low: number, high: number, unit: string, set: (v: number) => void): HTMLElement {
  const label = document.createElement('label')
  label.className = 'row'
  const title = document.createElement('span')
  title.textContent = title.title = name
  const slider = document.createElement('input')
  Object.assign(slider, { type: 'range', min: String(low), max: String(high), step: String((high - low) / 200), value: String(Math.min(high, Math.max(low, 0))) })
  const number = document.createElement('output')
  const play = document.createElement('button')
  play.type = 'button'
  let playing = 0
  const put = (v: number) => { number.textContent = `${Math.round(v)}${unit}`; set(v) }
  const stop = () => { cancelAnimationFrame(playing); playing = 0; play.textContent = '▶'; play.setAttribute('aria-label', `Play ${name}`) }
  slider.addEventListener('input', () => { stop(); put(Number(slider.value)) })
  play.addEventListener('click', () => {
    if (playing) { stop(); return }
    // Begins where it is, and goes on from there.
    const at = high > low ? (Number(slider.value) - low) / (high - low) : 0
    const start = performance.now() - (Math.acos(1 - 2 * at) / (2 * Math.PI)) * ROUND_TRIP_MS
    const step = (now: number) => {
      const v = low + (high - low) * (0.5 - 0.5 * Math.cos(((now - start) / ROUND_TRIP_MS) * 2 * Math.PI))
      slider.value = String(v)
      put(v)
      playing = requestAnimationFrame(step)
    }
    playing = requestAnimationFrame(step)
    play.textContent = '❚❚'
    play.setAttribute('aria-label', `Stop ${name}`)
  })
  stop()
  number.textContent = `${Math.round(Number(slider.value))}${unit}`
  label.append(title, slider, number, play)
  return label
}

show(JSON.parse(document.getElementById('model')!.textContent!) as Shared).catch((e: unknown) => {
  const said = document.createElement('p')
  said.setAttribute('role', 'alert')
  said.textContent = 'This browser can’t show the 3D model. Turn on hardware acceleration, or try another browser.'
  view.replaceChildren(said)
  console.error(e)
})
