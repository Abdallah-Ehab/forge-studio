// A small GLB writer, so mock parts are real glTF files that go through the same loader as the backend's.
// Input: millimetres, Z-up (Forge data). Output: metres, Y-up, with `extras.part_id`.
type P3 = [number, number, number]
interface Solid { pos: number[]; nor: number[] }

function tri(s: Solid, a: P3, b: P3, c: P3): void {
  const u = [b[0] - a[0], b[1] - a[1], b[2] - a[2]] as const
  const v = [c[0] - a[0], c[1] - a[1], c[2] - a[2]] as const
  const n: P3 = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
  const l = Math.hypot(...n) || 1
  for (const p of [a, b, c]) {
    s.pos.push(p[0] / 1000, p[2] / 1000, -p[1] / 1000)
    s.nor.push(n[0] / l, n[2] / l, -n[1] / l)
  }
}

/** Extrude a counter-clockwise outline (star-shaped about its centre) along an axis, centred at `c`. */
function prism(outline: [number, number][], h: number, c: P3, axis: 'x' | 'y' | 'z'): Solid {
  const s: Solid = { pos: [], nor: [] }
  const map = (u: number, v: number, w: number): P3 =>
    axis === 'z' ? [c[0] + u, c[1] + v, c[2] + w] : axis === 'x' ? [c[0] + w, c[1] + u, c[2] + v] : [c[0] + v, c[1] + w, c[2] + u]
  const n = outline.length
  for (let i = 0; i < n; i++) {
    const [u0, v0] = outline[i]!
    const [u1, v1] = outline[(i + 1) % n]!
    const a = map(u0, v0, -h / 2), b = map(u1, v1, -h / 2), t = map(u0, v0, h / 2), r = map(u1, v1, h / 2)
    tri(s, a, b, r); tri(s, a, r, t)
    tri(s, map(0, 0, h / 2), t, r); tri(s, map(0, 0, -h / 2), b, a)
  }
  return s
}

export const box = (size: P3, c: P3): Solid =>
  prism([[-size[0] / 2, -size[1] / 2], [size[0] / 2, -size[1] / 2], [size[0] / 2, size[1] / 2], [-size[0] / 2, size[1] / 2]], size[2], c, 'z')

export const cyl = (r: number, h: number, c: P3, axis: 'x' | 'y' | 'z' = 'z', n = 40): Solid =>
  prism(Array.from({ length: n }, (_, i) => [r * Math.cos((2 * Math.PI * i) / n), r * Math.sin((2 * Math.PI * i) / n)]), h, c, axis)

export function gear(teeth: number, module: number, h: number, c: P3, axis: 'x' | 'y' | 'z'): Solid {
  const rp = (teeth * module) / 2
  const pts: [number, number][] = []
  for (let i = 0; i < teeth; i++) {
    for (const [f, r] of [[0, rp - 1.2 * module], [0.22, rp - 1.2 * module], [0.36, rp + module], [0.62, rp + module], [0.78, rp - 1.2 * module]] as const) {
      const a = ((i + f) / teeth) * 2 * Math.PI
      pts.push([r * Math.cos(a), r * Math.sin(a)])
    }
  }
  return prism(pts, h, c, axis)
}

export interface Mesh { glb: ArrayBuffer; min: P3; max: P3 }

export function toGlb(partId: string, solids: Solid[], color: P3, metal = 0.2): Mesh {
  const pos = new Float32Array(solids.flatMap((s) => s.pos))
  const nor = new Float32Array(solids.flatMap((s) => s.nor))
  const min: P3 = [Infinity, Infinity, Infinity]
  const max: P3 = [-Infinity, -Infinity, -Infinity]
  pos.forEach((v, i) => { min[i % 3] = Math.min(min[i % 3]!, v); max[i % 3] = Math.max(max[i % 3]!, v) })
  const count = pos.length / 3
  const json = JSON.stringify({
    asset: { version: '2.0', generator: 'forge-web mock' }, scene: 0, scenes: [{ nodes: [0] }],
    nodes: [{ mesh: 0, name: partId, extras: { part_id: partId } }],
    meshes: [{ primitives: [{ attributes: { POSITION: 0, NORMAL: 1 }, material: 0 }] }],
    materials: [{ pbrMetallicRoughness: { baseColorFactor: [...color, 1], metallicFactor: metal, roughnessFactor: 0.55 } }],
    accessors: [
      { bufferView: 0, componentType: 5126, count, type: 'VEC3', min, max },
      { bufferView: 1, componentType: 5126, count, type: 'VEC3' },
    ],
    bufferViews: [
      { buffer: 0, byteOffset: 0, byteLength: pos.byteLength },
      { buffer: 0, byteOffset: pos.byteLength, byteLength: nor.byteLength },
    ],
    buffers: [{ byteLength: pos.byteLength + nor.byteLength }],
  })
  const text = new TextEncoder().encode(json.padEnd(Math.ceil(json.length / 4) * 4))
  const binLen = pos.byteLength + nor.byteLength
  const glb = new ArrayBuffer(28 + text.length + binLen)
  const d = new DataView(glb)
  const u8 = new Uint8Array(glb)
  d.setUint32(0, 0x46546c67, true); d.setUint32(4, 2, true); d.setUint32(8, glb.byteLength, true)
  d.setUint32(12, text.length, true); d.setUint32(16, 0x4e4f534a, true)
  u8.set(text, 20)
  d.setUint32(20 + text.length, binLen, true); d.setUint32(24 + text.length, 0x004e4942, true)
  u8.set(new Uint8Array(pos.buffer), 28 + text.length)
  u8.set(new Uint8Array(nor.buffer), 28 + text.length + pos.byteLength)
  // Back to Z-up millimetres for the Part's bounding box.
  return {
    glb,
    min: [min[0] * 1000, -max[2] * 1000, min[1] * 1000],
    max: [max[0] * 1000, -min[2] * 1000, max[1] * 1000],
  }
}
