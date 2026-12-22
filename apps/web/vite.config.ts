import { fileURLToPath } from 'node:url'
import tailwind from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

const backend = process.env.FORGE_API ?? 'http://127.0.0.1:8765'

export default defineConfig({
  plugins: [react(), tailwind()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: { '/api': backend, '/ws': { target: backend, ws: true } },
  },
  build: { chunkSizeWarningLimit: 1700 },
  test: { include: ['tests/unit/**/*.test.ts'], environment: 'node' },
})
