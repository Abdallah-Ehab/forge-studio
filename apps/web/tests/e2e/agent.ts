import { spawn, type ChildProcess } from 'node:child_process'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { BIN, type ForgeServer } from './server'

type Data = Record<string, any> // eslint-disable-line
export type Result = { ok: boolean; data: Data }
/** What the scripted agent says before it waits: a finished call, a gate that needs approval, or the end. */
export type Step = { called?: string; args: Data; data: Data; gate?: string; done?: boolean }

/** The agent process in agent.py. */
export class Agent {
  private readonly lines: AsyncIterator<string>
  private errors = ''
  private constructor(private readonly proc: ChildProcess) {
    this.lines = createInterface({ input: proc.stdout! })[Symbol.asyncIterator]()
    proc.stderr!.on('data', (d) => { this.errors = (this.errors + String(d)).slice(-3000) })
  }
  static async start(server: ForgeServer, ...args: string[]): Promise<Agent> {
    const agent = new Agent(spawn(join(BIN, 'python'), [join(import.meta.dirname, 'agent.py'), ...args], { env: server.env, stdio: 'pipe' }))
    await agent.read()
    return agent
  }
  private async read<T>(): Promise<T> {
    const { value, done } = await this.lines.next()
    if (done) throw new Error(`the agent process ended\n${this.errors}`)
    return JSON.parse(value) as T
  }
  async call(name: string, args: Data = {}): Promise<Result> {
    this.proc.stdin!.write(`${JSON.stringify({ name, args })}\n`)
    return this.read()
  }
  /** Let the scripted agent go on to its next step. */
  async next(): Promise<Step> {
    this.proc.stdin!.write('\n')
    return this.read()
  }
  stop(): void { this.proc.stdin!.end(); this.proc.kill() }
}
