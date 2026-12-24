import { spawn, type ChildProcess } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { expect } from '@playwright/test'

export const PORT = Number(process.env.FORGE_E2E_LIVE_PORT ?? 5185)
export const BASE = `http://127.0.0.1:${PORT}`
export const BIN = join(import.meta.dirname, '../../../../.venv/bin')

/** How long `forge serve` may take to answer. It needs a few seconds, but over 30 on a very busy machine. */
export const START_MS = 90_000

const exited = (p: ChildProcess) => new Promise<void>((done) => { if (p.exitCode !== null || p.signalCode) done(); else p.once('exit', () => done()) })

/** A real `forge serve` on temporary folders. The signing key is there too, so tests never touch the user's. */
export class ForgeServer {
  private proc: ChildProcess | null = null
  private constructor(private readonly dir: string, readonly env: NodeJS.ProcessEnv) {}

  readonly projectDir = (id: string) => join(this.dir, 'projects', id)

  static async create(): Promise<ForgeServer> {
    const dir = await mkdtemp(join(tmpdir(), 'forge-live-'))
    return new ForgeServer(dir, { ...process.env, FORGE_PROJECTS_DIR: join(dir, 'projects'), FORGE_CONFIG_DIR: join(dir, 'config'), ARDUINO_DIRECTORIES_USER: join(dir, 'sketchbook') })
  }
  async start(): Promise<void> {
    // `forge serve` always serves apps/web/dist, so another build folder needs the launcher. So does a scripted agent.
    const dist = process.env.FORGE_E2E_DIST ?? (this.env.FORGE_E2E_AGENT && 'dist')
    const [cmd, args, env] = dist
      ? [join(BIN, 'python'), [join(import.meta.dirname, 'serve.py')], { ...this.env, FORGE_E2E_DIST: resolve(import.meta.dirname, '../..', dist) }]
      : [join(BIN, 'forge'), [], this.env]
    this.proc = spawn(cmd, [...args, 'serve', '--port', String(PORT)], { env, stdio: 'ignore' })
    await expect.poll(() => fetch(`${BASE}/api/projects`).then((r) => r.status, () => 0), { timeout: START_MS }).toBe(200)
  }
  async stop(): Promise<void> {
    if (!this.proc) return
    this.proc.kill()
    await exited(this.proc)
    this.proc = null
  }
  async remove(): Promise<void> { await this.stop(); await rm(this.dir, { recursive: true, force: true }) }
}
