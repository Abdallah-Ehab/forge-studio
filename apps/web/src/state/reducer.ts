import type { RecordedFloor } from '@/lib/floor'
import type { Thing } from '@/lib/things'
import type {
  Assembly, Circuit, Decision, ErrorInfo, EventPayloads, ForgeEvent, Gate, Interference, Part, PartVariants, Project, Proposal, Question,
  Requirement, SimRun, Spot, Stage,
} from '@/types/forge'

export type FeedItem = { key: string; seq: number; ts: string } & (
  | { kind: 'user'; text: string; spot: Spot | null }
  | { kind: 'agent' | 'thinking'; text: string }
  | {
      kind: 'tool'; callId: string; name: string; title: string; args: Record<string, unknown>
      status: 'running' | 'ok' | 'error'; by: 'agent' | 'user' | 'system'
      seconds?: number; error?: ErrorInfo; progress?: number; note?: string
      waited?: boolean // it waited for the user, and nothing came
    }
  | { kind: 'stage'; from: Stage; to: Stage; reason: string }
  | { kind: 'gate'; gate: Gate; proposalId: string; title: string }
  | { kind: 'decision'; decision: Decision; title: string }
  | { kind: 'question' | 'answer'; question: Question }
  | { kind: 'sim'; runId: string }
  | { kind: 'error'; error: ErrorInfo }
)

export interface RunView {
  run: SimRun
  progress: number
  message: string
  /** The design as it was when the run started, so an old run replays on the design it simulated. */
  circuit: Circuit
  assembly: Assembly | null
  /** What a machine on wheels drove over. Old recordings don't have it. */
  floor: RecordedFloor | null
  /** Loose things beside the machine, as they stood at first. */
  things: Thing[]
}

export interface StudioState {
  project: Project | null
  requirements: Requirement[]
  proposals: Record<string, Proposal>
  pending: { gate: Gate; proposalId: string } | null
  decisions: Decision[]
  questions: Record<string, Question>
  circuit: Circuit
  runs: Record<string, RunView>
  runOrder: string[]
  parts: Record<string, Part>
  partOrder: string[]
  /** Changes whenever a part is rebuilt, so its GLB is loaded again. */
  partVersion: Record<string, number>
  assembly: Assembly | null
  /** The newest versions offered for each part. */
  variants: Record<string, PartVariants>
  /** The event that last changed the printer, material, or what is printed. The print page reads the rest from the server. */
  printChange: number
  /** The event that last changed the circuit board. The board itself is read from the server. */
  boardChange: number
  breadboardChange: number
  /** Microcontrollers that have code. The code itself is read from the project. */
  code: string[]
  interference: Interference[]
  /** The last check's result was too large for its event, so it has to be read from the project's files. */
  interferenceMissing: boolean
  feed: FeedItem[]
  agent: 'none' | 'running' | 'idle' | 'stopped'
  /** Arrival time (ms) of things that appeared live; replayed history isn't listed, so it doesn't animate. */
  fresh: Record<string, number>
  lastSeq: number
}

export const emptyCircuit: Circuit = { name: 'main', components: [], nets: [], rails: [], subcircuits: [] }

export function initialState(): StudioState {
  return {
    project: null, requirements: [], proposals: {}, pending: null, decisions: [], questions: {}, circuit: emptyCircuit, runs: {},
    runOrder: [], parts: {}, partOrder: [], partVersion: {}, assembly: null, variants: {}, printChange: 0, boardChange: 0, breadboardChange: 0, code: [], interference: [], interferenceMissing: false, feed: [],
    agent: 'none', fresh: {}, lastSeq: 0,
  }
}

const upsert = <T,>(list: T[], item: T, same: (x: T) => boolean): T[] =>
  list.some(same) ? list.map((x) => (same(x) ? item : x)) : [...list, item]

const placeholderRun = (d: EventPayloads['sim.started'], ts: string): SimRun => ({
  id: d.run_id, kind: d.kind, title: d.title, inputs_hash: '', design_hash: null, parameters: {}, status: 'running',
  verdict: null, results_ref: null, checks: [], derivation: [], markers: [], assumptions: [], error: null,
  created_at: ts, completed_at: null,
})

/** Whether a call only waited for the user, and they did nothing yet. */
function nothingYet(name: string, result: unknown): boolean {
  const r = (result ?? {}) as { waiting?: boolean; messages?: unknown[] }
  return name === 'message_list' ? r.messages?.length === 0 : (name === 'decision_wait' || name === 'question_wait') && r.waiting === true
}

/** Overlaps in the output of `assembly_check_interference`, or null when it holds none we can read. */
export function readInterference(result: unknown): Interference[] | null {
  const list = (result as { report?: { interferences?: unknown } } | null)?.report?.interferences
  return Array.isArray(list) ? (list as Interference[]) : null
}

/**
 * Applies a batch of events and returns a new state. `now` is the arrival time of live events, or null for history.
 * Collections are copied once per batch, so replaying a long log stays linear.
 */
export function applyEvents(prev: StudioState, events: ForgeEvent[], now: number | null = null): StudioState {
  const s: StudioState = {
    ...prev, feed: prev.feed.slice(), runs: { ...prev.runs }, proposals: { ...prev.proposals }, questions: { ...prev.questions },
    parts: { ...prev.parts }, partVersion: { ...prev.partVersion },
    fresh: now === null ? prev.fresh : { ...prev.fresh },
  }
  const mark = (key: string) => { if (now !== null) s.fresh[key] = now }
  const patchTool = (callId: string | null | undefined, patch: object) => {
    if (!callId) return
    for (let i = s.feed.length - 1; i >= 0; i--) {
      const item = s.feed[i]!
      if (item.kind === 'tool' && item.callId === callId) { s.feed[i] = { ...item, ...patch }; return }
    }
  }
  const setRun = (run: SimRun, seq: number, ts: string, circuit?: Circuit | null, floor?: unknown, things?: unknown) => {
    const old = s.runs[run.id]
    if (!old) {
      s.runOrder = [...s.runOrder, run.id]
      s.feed.push({ key: `e${seq}`, seq, ts, kind: 'sim', runId: run.id })
    }
    s.runs[run.id] = {
      run, message: old?.message ?? '', circuit: old?.circuit ?? circuit ?? s.circuit, assembly: old?.assembly ?? s.assembly,
      floor: old?.floor ?? (floor as RecordedFloor | null | undefined) ?? null, things: old?.things ?? (things as Thing[] | null | undefined) ?? [],
      progress: run.status === 'running' ? (old?.progress ?? 0) : 1,
    }
  }

  for (const e of events) {
    if (e.seq <= s.lastSeq) continue
    s.lastSeq = e.seq
    const base = { key: `e${e.seq}`, seq: e.seq, ts: e.ts }
    switch (e.type) {
      case 'project.created': s.project = e.data; break
      case 'project.described': if (s.project) s.project = { ...s.project, ...e.data }; break
      case 'requirements.changed': s.requirements = e.data.requirements; break
      case 'user.message': s.feed.push({ ...base, kind: 'user', text: e.data.text, spot: e.data.spot ?? null }); break
      case 'agent.message': {
        const id = e.data.message_id
        const key = id ? `m${id}` : base.key
        const i = id ? s.feed.findLastIndex((f) => f.key === key) : -1
        const old = s.feed[i]
        if (old?.kind === 'agent') s.feed[i] = { ...old, text: old.text + e.data.text }
        else s.feed.push({ ...base, key, kind: 'agent', text: e.data.text })
        break
      }
      case 'agent.thinking_summary': s.feed.push({ ...base, kind: 'thinking', text: e.data.text }); break
      case 'agent.status': s.agent = e.data.state; break
      case 'agent.tool_call': {
        // An agent that waits for the user asks again and again. That stays one line, without the earlier tries.
        const last = s.feed.at(-1)
        if (last?.kind === 'tool' && last.waited && last.name === e.data.name && last.by === e.actor) s.feed.pop()
        s.feed.push({
          ...base, kind: 'tool', callId: e.data.call_id, name: e.data.name, title: e.data.title || e.data.name,
          args: e.data.args, status: 'running', by: e.actor,
        })
        break
      }
      case 'agent.tool_result': {
        patchTool(e.data.call_id, {
          status: e.data.ok ? 'ok' : 'error', seconds: e.data.duration_s, error: e.data.error ?? undefined,
          waited: e.data.ok && nothingYet(e.data.name, e.data.result),
        })
        if (e.data.ok && e.data.name === 'assembly_check_interference') {
          s.interference = readInterference(e.data.result) ?? []
          s.interferenceMissing = e.data.truncated
        }
        break
      }
      case 'workflow.stage_changed':
        if (s.project) s.project = { ...s.project, stage: e.data.to_stage, stale_stages: e.data.stale_stages }
        if (e.data.to_stage !== 'AWAITING_APPROVAL') {
          const item: FeedItem = { ...base, kind: 'stage', from: e.data.from_stage, to: e.data.to_stage, reason: e.data.reason }
          // A tool call that opens a stage belongs under its heading, though the call is logged first.
          // A simulation's own card can already be below it.
          const open = s.feed.findLastIndex((f) => f.kind === 'tool' && f.status === 'running')
          if (open >= 0) s.feed.splice(open, 0, item)
          else s.feed.push(item)
        }
        break
      case 'proposal.created': s.proposals[e.data.id] = e.data; mark(`proposal:${e.data.id}`); break
      case 'gate.awaiting': {
        const { gate, proposal } = e.data
        for (const p of Object.values(s.proposals)) {
          if (p.gate === gate && p.id !== proposal.id && p.status === 'pending') {
            s.proposals[p.id] = { ...p, status: 'superseded' }
          }
        }
        s.proposals[proposal.id] = { ...proposal, status: 'pending' }
        s.pending = { gate, proposalId: proposal.id }
        mark(`ask:${proposal.id}`)
        mark(`asked:${proposal.gate}`)
        s.feed.push({ ...base, kind: 'gate', gate, proposalId: proposal.id, title: proposal.title })
        break
      }
      case 'gate.decided': {
        const d = e.data
        s.decisions = [...s.decisions, d]
        const p = d.proposal_id ? s.proposals[d.proposal_id] : undefined
        if (p && d.decision !== 'reopen') {
          s.proposals[p.id] = { ...p, status: d.decision === 'approve' ? 'approved' : 'rejected' }
        }
        if (s.pending && (d.decision === 'reopen' ? s.pending.gate >= d.gate : s.pending.gate === d.gate)) {
          // Reopening an earlier gate also withdraws a later proposal that was waiting.
          const open = s.proposals[s.pending.proposalId]
          if (open?.status === 'pending') s.proposals[open.id] = { ...open, status: 'superseded' }
          s.pending = null
        }
        if (d.decision === 'approve') mark(`approved:${d.gate}`)
        if (s.project && d.decision !== 'reject') {
          const approved = { ...s.project.approved_gates }
          if (d.decision === 'approve') approved[d.gate] = d.id
          else for (const g of ['G1', 'G2', 'G3', 'G4'] as const) if (g >= d.gate) delete approved[g]
          s.project = { ...s.project, approved_gates: approved, kind: (d.decision === 'approve' && d.kind) || s.project.kind }
        }
        s.feed.push({ ...base, kind: 'decision', decision: d, title: p?.title ?? '' })
        break
      }
      case 'question.asked':
        s.questions[e.data.id] = e.data
        mark(`ask:${e.data.id}`)
        s.feed.push({ ...base, kind: 'question', question: e.data })
        break
      case 'question.answered':
        s.questions[e.data.id] = e.data
        s.feed.push({ ...base, kind: 'answer', question: e.data })
        break
      case 'question.withdrawn': s.questions[e.data.id] = e.data; break
      case 'print.changed': s.printChange = e.seq; break
      case 'board.changed': s.boardChange = e.seq; break
      case 'breadboard.changed': s.breadboardChange = e.seq; break
      case 'circuit.component_added':
        s.circuit = { ...s.circuit, components: upsert(s.circuit.components, e.data, (c) => c.ref === e.data.ref) }
        if (e.actor !== 'user') mark(`ref:${e.data.ref}`) // people know what they just did
        break
      case 'circuit.component_removed': {
        const { ref } = e.data
        s.circuit = {
          ...s.circuit,
          components: s.circuit.components.filter((c) => c.ref !== ref),
          nets: s.circuit.nets
            .map((n) => (n.pins.some((p) => p.ref === ref) ? { ...n, pins: n.pins.filter((p) => p.ref !== ref) } : n))
            .filter((n) => n.pins.length > 0),
        }
        break
      }
      case 'circuit.net_connected': {
        const nets = upsert(s.circuit.nets, e.data, (n) => n.name === e.data.name)
        s.circuit = { ...s.circuit, nets: nets.filter((n) => n.pins.length > 0) }
        if (e.actor !== 'user') mark(`net:${e.data.name}`)
        break
      }
      case 'firmware.changed':
        s.code = [...s.code.filter((r) => r !== e.data.ref), ...(e.data.exists ? [e.data.ref] : [])]
        if (e.actor === 'user') break
        mark(`code:${e.data.ref}`)
        s.feed.push({ ...base, kind: 'tool', callId: base.key, name: 'firmware_set', title: e.data.exists ? 'Write code' : 'Remove code', args: { ref: e.data.ref }, status: 'ok', by: e.actor })
        break
      case 'draft.changed': // the draft itself is fetched by the page that shows it
        mark('draft')
        for (const ref of e.data.refs) mark(`draft:ref:${ref}`)
        for (const net of e.data.nets) mark(`draft:net:${net}`)
        break
      case 'sim.started': setRun(placeholderRun(e.data, e.ts), e.seq, e.ts, e.data.circuit, e.data.floor, e.data.things); break
      case 'sim.progress': {
        const run = e.data.run_id ? s.runs[e.data.run_id] : undefined
        if (run) s.runs[run.run.id] = { ...run, progress: e.data.fraction, message: e.data.message }
        patchTool(e.data.call_id, { progress: e.data.fraction, note: e.data.message })
        break
      }
      case 'sim.frame_batch': break // samples go to the frame store
      case 'sim.completed':
      case 'calc.completed': setRun(e.data, e.seq, e.ts); break
      case 'cad.part_created':
      case 'cad.part_updated':
        if (!Object.hasOwn(s.parts, e.data.id)) s.partOrder = [...s.partOrder, e.data.id]
        s.parts[e.data.id] = e.data
        s.partVersion[e.data.id] = e.seq
        if (e.type === 'cad.part_updated') { s.interference = []; s.interferenceMissing = false }
        mark(`part:${e.data.id}`)
        break
      case 'variants.changed': s.variants = { ...s.variants, [e.data.part_id]: e.data }; break
      case 'assembly.changed': {
        const known = new Set(s.assembly?.instances.map((i) => i.id))
        for (const i of e.data.instances) if (!known.has(i.id)) mark(`inst:${i.id}`)
        s.assembly = e.data
        s.interference = [] // found on the previous geometry
        s.interferenceMissing = false
        break
      }
      case 'error':
        if (e.data.call_id) patchTool(e.data.call_id, { status: 'error', error: e.data })
        else s.feed.push({ ...base, kind: 'error', error: e.data })
        break
    }
  }
  return s
}
