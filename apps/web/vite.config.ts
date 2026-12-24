import { fileURLToPath } from 'node:url'
import tailwind from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { build, type Plugin } from 'vite'
import { defineConfig } from 'vitest/config'

const backend = process.env.FORGE_API ?? 'http://127.0.0.1:8765'

const alias = { '@': fileURLToPath(new URL('./src', import.meta.url)) }

const VIEWER = 'share-viewer.js' // as in src/share/page.ts
/** The code of a shared 3D page, all in one file, because such a page can't load anything. */
function shareViewer(): Plugin {
  const make = async (): Promise<string> => {
    const out = await build({
      configFile: false, logLevel: 'warn', resolve: { alias },
      build: { write: false, lib: { entry: fileURLToPath(new URL('./src/share/viewer.ts', import.meta.url)), formats: ['iife'], name: 'shared' } },
    })
    const files = [out].flat().flatMap((o) => ('output' in o ? o.output : []))
    const code = files.find((f) => f.type === 'chunk')
    if (!code || files.length !== 1) throw new Error('the code of the shared page must be one file')
    return code.code
  }
  return {
    name: 'share-viewer',
    async generateBundle() { this.emitFile({ type: 'asset', fileName: VIEWER, source: await make() }) },
    configureServer(server) {
      server.middlewares.use(`/${VIEWER}`, (_req, res, next) => { make().then((code) => res.setHeader('content-type', 'text/javascript').end(code), next) })
    },
  }
}

export default defineConfig({
  plugins: [react(), tailwind(), shareViewer()],
  resolve: { alias },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: { '/api': backend, '/ws': { target: backend, ws: true } },
  },
  build: { chunkSizeWarningLimit: 1700 },
  test: { include: ['tests/unit/**/*.test.ts'], environment: 'node' },
})
