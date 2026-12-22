import type { Fetcher } from '@/lib/api'
import { PHASES } from '@/lib/labels'
import type { SocketFactory, SocketLike } from '@/lib/socket'
import type { Actor, Decision, EventType, ForgeEvent, Gate, Project, Proposal, Requirement } from '@/types/forge'
import { mockGlb } from './parts'
import { stressSteps } from './stress'
import { buildActs, PROJECT_ID, type Act, type Step } from './session'

export interface MockOptions {
  /** Playback speed of the scripted session. */
  speed?: number
  /** Start with everything up to this gate already recorded, or 'end' for the whole session. */
  until?: Gate | 'end'
  /** Instead of the session, a project at the largest size to support. */
  stress?: boolean
}

/** An in-browser stand-in for `forge serve`: the same routes and event stream, driven by a script. */
export class MockServer {
  readonly log: ForgeEvent[] = []
  private sockets = new Set<SocketLike>()
  private acts: Act[] = buildActs()
  private act = 0
  private queue: Step[] = []
  private timer: ReturnType<typeof setTimeout> | null = null
  private pending: { gate: Gate; proposal: Proposal } | null = null
  private revision = 1
  private started = false
  private readonly speed: number

  constructor(o: MockOptions = {}) {
    this.speed = o.speed ?? 1
    if (o.stress) {
      const past = Date.now() - 3_600_000
      for (const s of stressSteps()) this.append(s.type, s.data, s.actor, past + this.log.length)
      this.started = true
    } else if (o.until) {
      const past = Date.now() - 3_600_000
      for (;;) {
        for (const s of this.acts[this.act]!.steps) this.append(s.type, s.data, s.actor, past + this.log.length * 1000)
        const { gate } = this.acts[this.act]!
        if (!gate || gate === o.until) break
        this.append('gate.decided', this.decision('approve', gate, this.pending!.proposal, this.pending!.proposal.recommended_option_id), 'user', past + this.log.length * 1000)
        this.pending = null
        this.act++
      }
      this.started = true
    }
  }

  private decision(decision: Decision['decision'], gate: Gate, p: Proposal, option_id: string | null, feedback: string | null = null): Decision {
    return { id: `dec-${this.log.length + 1}`, gate, decision, proposal_id: p.id, option_id, feedback, ts: new Date().toISOString(), kind: null, actor: 'user', signature: 'demo' }
  }

  append(type: EventType, data: unknown, actor: Actor = 'agent', at = Date.now()): void {
    const e = { seq: this.log.length + 1, ts: new Date(at).toISOString(), project_id: PROJECT_ID, type, actor, data } as ForgeEvent
    this.log.push(e)
    if (e.type === 'gate.awaiting') this.pending = e.data
    const text = JSON.stringify(e)
    for (const s of this.sockets) s.onmessage?.({ data: text })
  }

  private run(steps: Step[]): void {
    this.queue.push(...steps)
    if (!this.timer) this.next()
  }
  private next = (): void => {
    const s = this.queue.shift()
    this.timer = null
    if (!s) return
    this.append(s.type, s.data, s.actor)
    this.timer = setTimeout(this.next, s.wait / this.speed)
  }

  socket: SocketFactory = (path) => {
    const since = Number(new URL(path, 'http://x').searchParams.get('since') ?? 0)
    const s: SocketLike = { onopen: null, onmessage: null, onclose: null, close: () => { this.sockets.delete(s) } }
    setTimeout(() => {
      s.onopen?.(undefined as never)
      for (const e of this.log) if (e.seq > since) s.onmessage?.({ data: JSON.stringify(e) })
      this.sockets.add(s)
      if (!this.started) { this.started = true; this.run(this.acts[0]!.steps) }
    }, 30)
    return s
  }

  /** Drop every connection, as a server restart would. */
  dropConnections(): void {
    const all = [...this.sockets]
    this.sockets.clear()
    for (const s of all) s.onclose?.({})
  }

  private project(): Project {
    const p = structuredClone(this.log.find((e) => e.type === 'project.created')?.data ?? this.acts[0]!.steps[0]!.data) as Project
    const stage = this.log.findLast((e) => e.type === 'workflow.stage_changed')
    if (stage?.type === 'workflow.stage_changed') p.stage = stage.data.to_stage
    return { ...p, pending_gate: this.pending?.gate ?? null, pending_proposal_id: this.pending?.proposal.id ?? null }
  }

  fetch: Fetcher = async (path, init) => {
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {}
    const [, , , , rest, name] = path.split('/')
    if (path === '/api/projects') return json([this.project()])
    if (path === '/api/tools') return json([])
    if (rest === undefined) return json(this.project())
    if (rest === 'files') {
      const file = decodeURIComponent(path.split('/files/')[1] ?? '')
      const glb = mockGlb(file)
      return glb ? new Response(glb) : json({ code: 'NotFound', message: `No file ${file}.`, details: {} }, 404)
    }
    if (rest === 'messages') {
      this.append('user.message', { text: body.text }, 'user')
      return json({ ok: true })
    }
    if (rest === 'tools' && name === 'requirements_set') {
      const call = { call_id: `ui-${this.log.length}`, name, title: 'Set requirements' }
      const requirements = body.requirements as Requirement[]
      this.append('agent.tool_call', { ...call, args: { count: requirements.length } }, 'user')
      this.append('requirements.changed', { requirements }, 'user')
      this.append('agent.tool_result', { ...call, ok: true, duration_s: 0.01, result: {}, error: null, truncated: false }, 'user')
      return json({ requirements })
    }
    if (rest === 'gates' && path.endsWith('/reopen')) return this.reopen(name as Gate, body, json)
    if (rest === 'gates') return this.decide(name as Gate, body, json)
    return json({ code: 'NotFound', message: 'Not available in the demo.', details: {} }, 404)
  }

  private reopen(gate: Gate, b: Record<string, unknown>, json: (x: unknown, s?: number) => Response): Response {
    const target = this.acts.findIndex((a) => a.gate === gate)
    if (target < 0 || target >= this.act) return json({ code: 'Conflict', message: `${gate} is not approved, so it can't be reopened`, details: {} }, 409)
    if (this.queue.length) return json({ code: 'Conflict', message: 'a design tool is still running; try again when it has finished', details: {} }, 409)
    const stages = PHASES.map((p) => p.stages)
    const d: Decision = { id: `dec-${this.log.length + 1}`, gate, decision: 'reopen', proposal_id: null, option_id: null, feedback: (b.feedback as string) ?? null, ts: new Date().toISOString(), kind: null, actor: 'user', signature: 'demo' }
    this.pending = null
    this.append('gate.decided', d, 'user')
    this.append('workflow.stage_changed', { from_stage: stages[this.act]!.at(-1)!, to_stage: stages[target]!.at(-1)!, reason: `${gate} reopened`, stale_stages: stages.slice(target + 1).flat() }, 'user')
    // The demo has one script, so the agent builds the same stage again.
    this.act = target
    this.run(this.acts[target]!.steps.filter((s) => s.type !== 'project.created' && s.type !== 'user.message' && s.type !== 'workflow.stage_changed'))
    return json(d)
  }

  private decide(gate: Gate, b: Record<string, unknown>, json: (x: unknown, s?: number) => Response): Response {
    const p = this.pending
    if (!p || p.gate !== gate || p.proposal.id !== b.proposal_id) {
      return json({ code: 'Conflict', message: 'that proposal is not the one waiting for a decision', details: { pending_gate: p?.gate ?? null, pending_proposal_id: p?.proposal.id ?? null } }, 409)
    }
    const approve = b.decision === 'approve'
    if (!approve && !b.feedback) return json({ code: 'ValidationFailed', message: 'Feedback is required.', details: {} }, 422)
    const d = this.decision(approve ? 'approve' : 'reject', gate, p.proposal, (b.option_id as string) ?? null, (b.feedback as string) ?? null)
    this.pending = null
    this.append('gate.decided', d, 'user')
    if (approve) {
      this.act++
      this.run(this.acts[this.act]?.steps ?? [])
    } else {
      const next: Proposal = { ...p.proposal, id: `${p.proposal.id.replace(/-r\d+$/, '')}-r${++this.revision}`, status: 'pending', summary: `Revised after your feedback: “${String(b.feedback)}” ${p.proposal.summary}` }
      this.run([
        { wait: 900, type: 'agent.message', actor: 'agent', data: { text: 'Thanks, I’ll revise the proposal with that in mind.', message_id: null, final: true } },
        { wait: 100, type: 'proposal.created', actor: 'agent', data: { ...next, status: 'draft' } },
        { wait: 100, type: 'gate.awaiting', actor: 'agent', data: { gate, proposal: next } },
      ])
    }
    return json(d)
  }
}
