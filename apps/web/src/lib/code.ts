import { ApiError, errorText, type Api } from './api'

export interface BoardPin { pin: string; in_code: string; net: string; connected_to: string[]; input_only: boolean }
/** A display, sensor or other module that can be imitated when the code runs. `problem` says why it can't answer. */
export interface BusWiring { ref: string; name: string; address: string | null; problem: string | null; clock: boolean }
/** One microcontroller, from `firmware_get`. */
export interface BoardCode {
  ref: string; name: string; ide_name: string | null; in_circuit: boolean; can_check: boolean; pins: BoardPin[]; bus_parts: BusWiring[]; path: string
  code: string | null; revision: string | null; starter: string
}

export interface CodeProblem { severity: 'error' | 'warning'; message: string; line: number | null; column: number | null; file: string | null }
/** A library that the user has to install first. `help` says it in words, with the command in it. */
export interface MissingLibrary { header: string; library: string | null; command: string | null; help: string }
/** What `firmware_check` found. */
export interface CodeCheck {
  ok: boolean; problems: CodeProblem[]; missing: MissingLibrary[]
  program_used: number | null; program_max: number | null; memory_used: number | null; memory_max: number | null
}

/** A real board on a USB cable, from `firmware_ports`. `problem` says why it can't be used yet. */
export interface ConnectedBoard { port: string; name: string | null; board: string | null; problem: string | null }

/** What `firmware_run` returns. */
export interface CodeRun {
  run: { id: string }; serial: string; seconds: number; settled: boolean; notes: string[]
  parts: { ref: string; name: string; address: string | null; answered: boolean; message: string }[]
  images: { path: string; caption: string }[]
}

export type SaveState =
  | { kind: 'saved' | 'waiting' | 'new' }
  | { kind: 'failed'; why: string }
  /** Someone else changed the code since it was read. Nothing is saved until the user chooses. */
  | { kind: 'conflict'; theirs: BoardCode }

const DELAY = 700

/** Saves one board's code while the user types. It outlives the view, so leaving the tab loses nothing. */
export class CodeFile {
  text: string
  state: SaveState
  onChange: () => void = () => undefined
  private revision: string | null
  private timer: ReturnType<typeof setTimeout> | null = null
  private running: Promise<void> | null = null
  private dirty = false

  constructor(private readonly api: Pick<Api, 'callTool'>, private readonly projectId: string, public board: BoardCode) {
    this.text = board.code ?? board.starter
    this.revision = board.revision
    this.state = { kind: board.code === null ? 'new' : 'saved' }
  }

  /** The revision of what is in the project. */
  get saved(): string | null { return this.revision }

  private set(state: SaveState): void { this.state = state; this.onChange() }

  edit(text: string): void {
    this.text = text
    this.dirty = true
    if (this.state.kind === 'conflict') return
    this.set({ kind: 'waiting' })
    if (this.timer) clearTimeout(this.timer)
    this.timer = setTimeout(() => void this.flush(), DELAY)
  }

  /** Saves what isn't saved yet. */
  async flush(): Promise<void> {
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
    if (this.running) await this.running
    if (!this.dirty || this.state.kind === 'conflict') return
    this.running ??= this.save().finally(() => { this.running = null })
    await this.running
  }

  private async save(): Promise<void> {
    while (this.dirty) {
      this.dirty = false
      try {
        const out = (await this.api.callTool(this.projectId, 'firmware_set', { ref: this.board.ref, code: this.text, revision: this.revision })) as { revision: string | null }
        this.revision = out.revision
        if (!this.dirty) this.set({ kind: 'saved' })
      } catch (e) {
        this.dirty = true
        if (e instanceof ApiError && e.code === 'Conflict') {
          try { this.set({ kind: 'conflict', theirs: await this.read() }) } catch (x) { this.set({ kind: 'failed', why: errorText(x, 'The code wasn’t saved.') }) }
        } else this.set({ kind: 'failed', why: errorText(e, 'The code wasn’t saved.') })
        return
      }
    }
  }

  private async read(): Promise<BoardCode> {
    const { boards } = (await this.api.callTool(this.projectId, 'firmware_get', { ref: this.board.ref })) as { boards: BoardCode[] }
    return boards[0]!
  }

  /** What the project holds now. Unsaved typing is never replaced by it. */
  arrive(board: BoardCode): void {
    this.board = board
    if (this.running) return // the answer may be older than what is being saved
    if (board.revision !== this.revision) {
      if (this.dirty) { this.set({ kind: 'conflict', theirs: board }); return }
      this.take(board)
    } else if (board.code === null && !this.dirty) this.take(board) // the starter follows the circuit
    else this.onChange()
  }

  take(board: BoardCode): void {
    this.board = board
    this.text = board.code ?? board.starter
    this.revision = board.revision
    this.dirty = false
    this.set({ kind: board.code === null ? 'new' : 'saved' })
  }

  /** Ends a conflict with the user's own text. */
  keepMine(theirs: BoardCode): Promise<void> {
    this.revision = theirs.revision
    this.dirty = true
    this.set({ kind: 'waiting' })
    return this.flush()
  }
}

/** Files that are open or still being saved, so that coming back to the tab can't show an older version. */
export const files = new Map<string, CodeFile>()

/** Saves what was typed a moment ago, before something reads the code of this project. */
export async function flushCode(projectId: string): Promise<void> {
  await Promise.all([...files].map(([key, f]) => (key.startsWith(`${projectId}/`) ? f.flush() : undefined)))
}
