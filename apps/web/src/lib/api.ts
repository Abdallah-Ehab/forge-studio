import type { Gate, Project, QuantityVec3, ToolError, ToolSpec } from '@/types/forge'

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string, readonly details?: unknown) {
    super(message)
  }
}

/** What went wrong, including the list of problems the server found, if any. */
export function errorText(e: unknown, fallback: string): string {
  if (!(e instanceof Error) || !e.message) return fallback
  const d = e instanceof ApiError ? (e.details as { problems?: unknown; errors?: unknown } | null | undefined) : null
  const list = Array.isArray(d?.problems) ? d.problems : Array.isArray(d?.errors) ? d.errors : []
  const lines = list.flatMap((x: unknown) => {
    if (typeof x === 'string') return [x]
    const { loc, msg } = (x ?? {}) as { loc?: unknown[]; msg?: string }
    return msg ? [loc?.length ? `${loc.join('.')}: ${msg}` : msg] : []
  })
  return lines.length ? `${e.message}: ${lines.join('; ')}` : e.message
}

export type Fetcher = (path: string, init?: RequestInit) => Promise<Response>

export interface DecisionBody {
  decision: 'approve' | 'reject'; proposal_id: string; option_id?: string; feedback?: string
}

/** `notes` say what the user should know about it. */
export interface LessonInfo { id: string; title: string; teaches: string; steps: number; has_code: boolean; in_3d: boolean }
export interface MadeProject { project: Project; notes: string[] }

export class Api {
  constructor(private readonly fetcher: Fetcher = (p, i) => fetch(p, i)) {}

  private async req<T>(path: string, body?: unknown, keepalive = false): Promise<T> {
    const res = await this.send(path, body === undefined ? undefined : {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body), ...(keepalive ? { keepalive } : {}),
    })
    return (await res.json()) as T
  }

  private async send(path: string, init?: RequestInit): Promise<Response> {
    let res: Response
    try {
      res = await this.fetcher(path, init)
    } catch {
      throw new ApiError(0, 'Unreachable', 'Forge isn’t reachable. Check that `forge serve` is running.')
    }
    if (!res.ok) {
      const raw = (await res.json().catch(() => null)) as (Partial<ToolError> & { detail?: unknown }) | null
      const nested = typeof raw?.detail === 'object' && raw.detail ? (raw.detail as Partial<ToolError>) : null
      const e = nested ?? raw
      const fallback = typeof raw?.detail === 'string' ? raw.detail : `Request failed (${res.status}).`
      // A proxy answers 502 to 504 when the backend is down.
      if (res.status >= 502 && res.status <= 504 && !e?.code) {
        throw new ApiError(res.status, 'Unreachable', 'Forge isn’t reachable. Check that `forge serve` is running.')
      }
      throw new ApiError(res.status, e?.code ?? 'Error', e?.message ?? fallback, e?.details)
    }
    return res
  }

  /** True if the server is older than this page. Servers from before this question existed don't know it. */
  async outdated(): Promise<boolean> {
    try { return (await this.req<{ outdated: boolean }>('/api/web')).outdated } catch (e) { return e instanceof ApiError && e.status === 404 }
  }
  projects(): Promise<Project[]> { return this.req('/api/projects') }
  createProject(name: string, description: string): Promise<Project> {
    return this.req('/api/projects', { name, description })
  }
  /** Ready-made circuits from which a project can start. */
  async examples(): Promise<unknown[]> { return (await this.req<{ examples: unknown[] }>('/api/examples')).examples }
  startExample(id: string): Promise<Project> { return this.req(`/api/examples/${encodeURIComponent(id)}`, {}) }
  /** Short lessons, each a project of its own. */
  async lessons(): Promise<LessonInfo[]> { return (await this.req<{ lessons: LessonInfo[] }>('/api/lessons')).lessons }
  startLesson(id: string): Promise<Project> { return this.req(`/api/lessons/${encodeURIComponent(id)}`, {}) }
  project(id: string): Promise<Project> { return this.req(`/api/projects/${encodeURIComponent(id)}`) }
  /** A new project with the same design, without its approvals and history. */
  copyProject(id: string): Promise<MadeProject> { return this.req(`/api/projects/${encodeURIComponent(id)}/copy`, {}) }
  /** The whole design as one file, for `openProjectFile` here or on another computer. */
  async projectFile(id: string): Promise<Blob> { return (await this.send(`/api/projects/${encodeURIComponent(id)}/project-file`)).blob() }
  async openProjectFile(file: Blob): Promise<MadeProject> {
    const res = await this.send('/api/project-files', { method: 'POST', headers: { 'content-type': 'application/octet-stream' }, body: file })
    return (await res.json()) as MadeProject
  }
  /** Keeps a STEP model or a drawing in the project, for `cad_import_file`. */
  async keepImport(id: string, file: File): Promise<string> {
    const path = `/api/projects/${encodeURIComponent(id)}/imports?name=${encodeURIComponent(file.name.slice(-200))}`
    const res = await this.send(path, { method: 'POST', headers: { 'content-type': 'application/octet-stream' }, body: file })
    return ((await res.json()) as { file: string }).file
  }
  tools(): Promise<ToolSpec[]> { return this.req('/api/tools') }
  /** `keepalive` is for a call while the page is closing: the browser then sends it all the same. */
  callTool(id: string, name: string, args: unknown, keepalive = false): Promise<unknown> {
    return this.req(`/api/projects/${encodeURIComponent(id)}/tools/${name}`, args, keepalive)
  }
  decide(id: string, gate: Gate, body: DecisionBody): Promise<unknown> {
    return this.req(`/api/projects/${encodeURIComponent(id)}/gates/${gate}/decision`, body)
  }
  /** The user designs it without an agent, which approves their own concept. `largest` is in mm, for a 3D project. */
  startByHand(id: string, kind: 'circuit' | 'mechanical', largest?: number): Promise<unknown> {
    return this.req(`/api/projects/${encodeURIComponent(id)}/start-by-hand`, { kind, ...(largest ? { largest: { value: largest, unit: 'mm' } } : {}) })
  }
  /** Goes back to before an approved gate. Later work is kept but marked out of date. */
  reopen(id: string, gate: Gate, feedback?: string): Promise<unknown> {
    return this.req(`/api/projects/${encodeURIComponent(id)}/gates/${gate}/reopen`, { feedback: feedback || null })
  }
  /** The user's answer to a question from the agent. It never approves anything. */
  answer(id: string, questionId: string, body: { option_id?: string; text?: string }): Promise<unknown> {
    return this.req(`/api/projects/${encodeURIComponent(id)}/questions/${encodeURIComponent(questionId)}/answer`, body)
  }
  /** `spot` is the place on a part that it is about. The server measures what is there. */
  sendMessage(id: string, text: string, spot?: { part_id: string; instance_id: string | null; point: QuantityVec3 }): Promise<unknown> {
    return this.req(`/api/projects/${encodeURIComponent(id)}/messages`, spot ? { text, spot } : { text })
  }
  async file(id: string, path: string): Promise<ArrayBuffer> {
    const res = await this.fetcher(fileUrl(id, path))
    if (!res.ok) throw new ApiError(res.status, 'NotFound', `Couldn’t load ${path}.`)
    return res.arrayBuffer()
  }
}

export function fileUrl(id: string, path: string): string {
  return `/api/projects/${encodeURIComponent(id)}/files/${path.split('/').map(encodeURIComponent).join('/')}`
}

export const browserApi = new Api()
