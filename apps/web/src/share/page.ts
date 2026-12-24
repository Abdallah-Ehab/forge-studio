// One web page with a 3D model in it, which opens in any browser, without Forge and without the internet.
import type { Finish } from '@/lib/finish'
import type { Assembly } from '@/types/forge'

/** What the page is made from. `glb` is the model file of a part, in base64. */
export interface Shared {
  title: string
  assembly: Assembly
  parts: Record<string, { name: string; glb: string; finish: Finish }>
}

/** The server gives the code of the page at this address. It is built by `vite.config.ts`. */
export const VIEWER = 'share-viewer.js'

const escape = (text: string) => text.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!)

/** Nothing in the page may load anything or send anything: whoever gets it can open it without a worry. */
const POLICY = 'default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:'

const STYLE = `
  :root { color-scheme: dark; font: 15px/1.45 system-ui, sans-serif; color: #dbe9ee; background: #061018 }
  body { margin: 0; height: 100dvh; display: flex; flex-direction: column; overflow: hidden }
  header { padding: .7rem 1rem .2rem } h1 { margin: 0; font-size: 1.15rem; overflow-wrap: anywhere } p { margin: .1rem 0; color: #9db4be }
  #view { flex: 1; min-height: 0; position: relative } canvas { position: absolute; inset: 0; touch-action: none }
  #controls { display: grid; gap: .35rem 1.5rem; grid-template-columns: repeat(auto-fit, minmax(min(18rem, 100%), 1fr)); max-height: 38dvh; overflow-y: auto; padding: .7rem 1rem; background: #0b1a24; border-top: 1px solid #21465a }
  .row { display: grid; grid-template-columns: 7rem 1fr 4.2rem auto; align-items: center; gap: .6rem } .row span { overflow: hidden; text-overflow: ellipsis }
  output { text-align: right; font-variant-numeric: tabular-nums } input { accent-color: #8be4ff; min-width: 0; margin: 0 }
  button { font: inherit; color: inherit; background: #12293a; border: 1px solid #2f5f78; border-radius: 4px; padding: .1rem .6rem; min-width: 2.6rem; cursor: pointer }
  :focus-visible { outline: 2px solid #ffd45e; outline-offset: 2px }`

export function pageOf(shared: Shared, viewer: string): string {
  // Neither text from the project nor the code may end its script early.
  const data = JSON.stringify(shared).replaceAll('<', '\\u003c')
  const code = viewer.replace(/<(?=\/script|!--)/gi, '\\x3c')
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="${POLICY}">
<title>${escape(shared.title)}</title><style>${STYLE}</style></head>
<body><header><h1>${escape(shared.title)}</h1><p>Drag to turn it, scroll or pinch to come closer.</p></header>
<main id="view"></main><section id="controls" aria-label="Movement"></section>
<script id="model" type="application/json">${data}</script>
<script>${code}</script></body></html>
`
}

export function toBase64(bytes: ArrayBuffer): string {
  const all = new Uint8Array(bytes)
  let text = ''
  for (let i = 0; i < all.length; i += 0x8000) text += String.fromCharCode(...all.subarray(i, i + 0x8000))
  return btoa(text)
}

/** A file name that every computer accepts. Accents go from Latin letters; in other scripts the marks are part of the word. */
export function fileName(title: string): string {
  const plain = title.normalize('NFD').replace(/(\p{Script=Latin})\p{M}+/gu, '$1').normalize('NFC')
  const name = plain.replace(/[^\p{L}\p{M}\p{N}]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 60).toLowerCase() || 'model'
  return `${/^(con|prn|aux|nul|com\d|lpt\d)$/.test(name) ? `${name}-model` : name}.html` // Windows keeps those for itself
}
