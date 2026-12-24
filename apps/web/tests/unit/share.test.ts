import { expect, it } from 'vitest'
import { fileName, pageOf, toBase64, type Shared } from '@/share/page'

const shared = (title: string): Shared => ({
  title, assembly: { instances: [], joints: [], loads: [] } as unknown as Shared['assembly'],
  parts: { a: { name: '</script><script>alert(1)</script>', glb: 'AAAA', finish: { color: '#fff', metalness: 0, roughness: 1 } } },
})

it('keeps text from the project from becoming code', () => {
  const page = pageOf(shared('<img src=x onerror="alert(1)">'), 'const a = "</script>", b = "<!--", c = "$&"')
  expect(page).not.toContain('<img')
  expect(page.match(/<\/script>/g)).toHaveLength(2) // the ends of its own two
  expect(page).toContain('const a = "\\x3c/script>", b = "\\x3c!--", c = "$&"')
  const data = /<script id="model" type="application\/json">(.*?)<\/script>/s.exec(page)![1]!
  expect(JSON.parse(data)).toEqual(shared('<img src=x onerror="alert(1)">'))
})

it('allows the page to load and send nothing', () => {
  expect(pageOf(shared('Box'), '')).toContain('content="default-src \'none\'; script-src \'unsafe-inline\'; style-src')
})

it('writes long files and names', () => {
  const bytes = Uint8Array.from({ length: 100_000 }, (_, i) => i % 251)
  expect(Uint8Array.from(atob(toBase64(bytes.buffer)), (c) => c.charCodeAt(0))).toEqual(bytes)
  expect([fileName('Try 30: box / lid'), fileName('صندوق'), fileName('../..')]).toEqual(['try-30-box-lid.html', 'صندوق.html', 'model.html'])
  expect([fileName('Müller’s Café'), fileName('हिन्दी'), fileName('CON')]).toEqual(['muller-s-cafe.html', 'हिन्दी.html', 'con-model.html'])
})
