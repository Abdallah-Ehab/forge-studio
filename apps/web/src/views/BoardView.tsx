import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { BoardSurface } from '@/components/BoardSurface'
import { CircuitModes } from '@/components/CircuitModes'
import { Empty, Icon, Menu, Reading, Segmented } from '@/components/ui'
import { errorText } from '@/lib/api'
import { CHECKS, mm, progress, type Board, type BoardOperation, type BoardPart, type CheckRow, type RulesId, type Side } from '@/lib/board'
import { download, oneAtATime } from '@/lib/print'
import { api, useStudio } from '@/state/studio'

const CLEARANCE: Record<RulesId, number> = { board_maker: 0.3, home_etching: 0.5 }
type Work = 'making' | 'placing' | 'routing' | 'checking' | 'exporting'
const WORKING: Record<Work, string> = { making: 'Placing the parts…', placing: 'Placing the parts…', routing: 'Drawing the tracks…', checking: 'Checking the board…', exporting: 'Writing the files…' }

export function BoardView() {
  const projectId = useStudio((s) => s.projectId)
  if (!projectId) return null
  return (
    <div className="flex h-full flex-col">
      <Page key={projectId} projectId={projectId} />
    </div>
  )
}

/** The board on the server. Small changes wait for each other, so that quick key presses arrive in order. */
function useBoard(projectId: string) {
  const [board, setBoard] = useState<Board | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [work, setWork] = useState<Work | null>(null)
  const change = useStudio((s) => s.live.boardChange)
  const circuit = useStudio((s) => s.live.circuit)
  const draft = useStudio((s) => s.live.fresh.draft)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const waiting = useRef<BoardOperation[]>([])
  const load = useMemo(() => oneAtATime(async () => {
    const operations = waiting.current
    waiting.current = []
    try {
      const next = (await (operations.length ? api.callTool(projectId, 'board_edit', { operations, drawing: true }) : api.callTool(projectId, 'board_get', { drawing: true }))) as Board
      if (!alive.current || waiting.current.length) return
      setBoard(next)
      if (operations.length) setError(null)
    } catch (e) {
      if (!alive.current) return
      setError(errorText(e, operations.length ? 'That change wasn’t made.' : 'The board couldn’t be read.'))
      setBoard((b) => b && { ...b }) // puts a dragged part back
    }
  }), [projectId])
  useEffect(() => load(), [load, change, circuit, draft])
  const edit = useCallback((...operations: BoardOperation[]) => { waiting.current.push(...operations); load() }, [load])
  /** Runs a tool that takes a while. Resolves to its result, or null if it failed. */
  const run = useCallback(async (kind: Work, tool: string, args: object): Promise<unknown> => {
    setWork(kind)
    setError(null)
    try {
      const out = await api.callTool(projectId, tool, args)
      load()
      return out
    } catch (e) {
      if (alive.current) setError(errorText(e, 'That didn’t work.'))
      return null
    } finally { if (alive.current) setWork(null) }
  }, [projectId, load])
  return { board, error, work, edit, run, load }
}

function Page({ projectId }: { projectId: string }) {
  const { board, error, work, edit, run, load } = useBoard(projectId)
  const [side, setSide] = useState<Side | 'both'>('both')
  const [selected, setSelected] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const part = board?.parts.find((p) => p.ref === selected)
  const make = (args: object = {}) => { setNote(null); void run('making', 'board_make', args) }
  const route = async () => {
    setNote(null)
    const out = (await run('routing', 'board_route', {})) as { complete: boolean; missing: unknown[]; stopped: string } | null
    if (out && !out.complete) setNote(`${out.stopped ? `It ended early, because ${out.stopped}. ` : ''}${out.missing.length} connections have no track yet. Move parts away from each other or make the board larger, and route again.`)
  }
  const stop = () => void api.callTool(projectId, 'board_stop', {}).catch(() => undefined)
  const save = async (kind: 'board_maker' | 'print', anyway = false) => {
    setNote(null)
    const out = (await run('exporting', 'board_export', { kind, even_with_problems: anyway })) as { path: string; notes: string[] } | null
    if (!out) return
    download(projectId, out.path)
    setNote(out.notes[0] ?? null)
  }
  const bar = (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-edge bg-panel px-3 py-1.5 text-sm">
      <CircuitModes />
      {board?.exists && (
        <>
          <Size key={`${board.width?.value}x${board.height?.value}`} board={board} disabled={!!work} onSize={(w, h) => edit({ op: 'size', width: mm(w), height: mm(h) })} />
          <label className="flex items-center gap-1.5 text-soft">Made by
            <select aria-label="How the board is made" className="field w-auto py-0.5" disabled={!!work} value={board.rules} onChange={(e) => make({ rules: e.target.value })}>
              <option value="board_maker">a board maker</option><option value="home_etching">me, etched at home</option>
            </select>
          </label>
          <button className="btn" disabled={!!work} onClick={() => void run('placing', 'board_arrange', {})}>Place parts again</button>
          {work === 'routing' ? <button className="btn btn-main" onClick={stop}><Icon name="cross" />Stop</button>
            : <button className="btn btn-main" disabled={!!work} onClick={() => void route()}>Route</button>}
          <button className="btn" disabled={!!work} onClick={() => void run('checking', 'board_check', {})}><Icon name="check" />Check</button>
          <Menu name="Download the board" label={<span className="inline-flex items-center gap-1.5 px-1.5 py-1 text-sm font-medium"><Icon name="download" />Download</span>}>
            <Files busy={!!work} blocked={board.problems.some((p) => p.severity === 'error') || !!board.checks?.some((c) => c.status === 'problem')} onSave={save} />
          </Menu>
        </>
      )}
      {work && <span role="status" className="text-soft">{WORKING[work]}</span>}
    </div>
  )
  if (!board) return <>{bar}<div className="min-h-0 flex-1">{error ? <Empty title="The board can’t be shown">{error} <button className="btn mt-3" onClick={load}>Try again</button></Empty> : <p className="p-8 text-soft">Opening the board…</p>}</div></>
  if (!board.exists) return <>{bar}<Start busy={!!work} error={error} onMake={(rules) => make({ rules })} /></>
  return (
    <>
      {bar}
      {board.stale && (
        <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-edge bg-raised px-3 py-1.5 text-sm">
          <Icon name="warn" className="text-warn" /><span>The circuit has changed since this board was made: {board.changes.slice(0, 3).join(', ')}{board.changes.length > 3 && ` and ${board.changes.length - 3} more changes`}.</span>
          <button className="btn" disabled={!!work} onClick={() => make()}>Update the board</button>
        </div>
      )}
      {(error || note) && <p role={error ? 'alert' : 'status'} className={`border-b border-edge px-3 py-1.5 text-sm ${error ? 'text-bad' : 'text-ink'}`}>{error ?? note}</p>}
      <div className="flex min-h-0 flex-1" data-testid="board-page" data-busy={!!work}>
        <div className="relative min-w-0 flex-1">
          <BoardSurface board={board} side={side} clearance={CLEARANCE[board.rules]} selected={selected} onSelect={setSelected}
            onMove={(ref, x, y) => edit({ op: 'move', ref, x: mm(x), y: mm(y) })}
            onTurn={(ref) => { const p = board.parts.find((q) => q.ref === ref); if (p) edit({ op: 'turn', ref, rotation: ((p.rotation + 90) % 360) as BoardPart['rotation'] }) }} />
          <div className="absolute bottom-3 left-3 flex items-center gap-3">
            <Segmented label="Sides" value={side} onChange={setSide} options={[{ value: 'both', label: 'Both sides' }, { value: 'top', label: 'Top' }, { value: 'bottom', label: 'Bottom' }]} />
          </div>
        </div>
        <aside aria-label="About the board" className="w-80 shrink-0 space-y-5 overflow-y-auto border-l border-edge bg-panel px-4 py-3 text-sm">
          {part ? <PartCard key={part.ref} part={part} busy={!!work} onEdit={edit} onClose={() => setSelected(null)} /> : (
            <p className="text-soft">Drag a part to move it, or click it to change it. With the keyboard: Tab to a part, arrow keys to move it, Shift for small steps, R to turn it.</p>
          )}
          <Status board={board} onSelect={setSelected} onEdit={edit} />
        </aside>
      </div>
    </>
  )
}

function Start({ busy, error, onMake }: { busy: boolean; error: string | null; onMake: (rules: RulesId) => void }) {
  const any = useStudio((s) => s.live.circuit.components.length > 0 || !!s.live.fresh.draft)
  return (
    <div className="min-h-0 flex-1"><Empty title="Make a circuit board">
      Forge places the parts of your circuit on a board and draws the copper tracks. You can order it from a board maker, or etch it yourself.
      Motors, supplies and other parts outside the board get a terminal for their wires.
      {!any && <span className="mt-2 block">Build a circuit first, in “Build and try”.</span>}
      <span className="mt-3 flex flex-wrap justify-center gap-2">
        <button className="btn btn-main" disabled={busy} onClick={() => onMake('board_maker')}>Make a board to order</button>
        <button className="btn" disabled={busy} onClick={() => onMake('home_etching')}>Make a board to etch at home</button>
      </span>
      {error && <span role="alert" className="mt-3 block text-bad">{error}</span>}
    </Empty></div>
  )
}

function Size({ board, disabled, onSize }: { board: Board; disabled: boolean; onSize: (w: number, h: number) => void }) {
  const [w, setW] = useState(String(board.width?.value ?? ''))
  const [h, setH] = useState(String(board.height?.value ?? ''))
  const send = (e: FormEvent) => {
    e.preventDefault()
    const [a, b] = [w, h].map((v) => Number(v.replace(',', '.'))) as [number, number]
    if (a > 0 && b > 0 && (a !== board.width?.value || b !== board.height?.value)) onSize(a, b)
  }
  return (
    <form className="flex items-center gap-1.5 text-soft" onSubmit={send} onBlur={send}>Size
      <input aria-label="Board width in mm" inputMode="decimal" className="field w-16 py-0.5 text-right font-read" disabled={disabled} value={w} onChange={(e) => setW(e.target.value)} />×
      <input aria-label="Board height in mm" inputMode="decimal" className="field w-16 py-0.5 text-right font-read" disabled={disabled} value={h} onChange={(e) => setH(e.target.value)} />mm
      <button className="sr-only">Set the size</button>
    </form>
  )
}

function Files({ busy, blocked, onSave }: { busy: boolean; blocked: boolean; onSave: (kind: 'board_maker' | 'print', anyway: boolean) => void }) {
  const [sure, setSure] = useState(false)
  const off = busy || (blocked && !sure)
  return (
    <div className="space-y-3">
      {blocked && <label className="flex items-start gap-2 text-warn"><input type="checkbox" className="mt-1" checked={sure} onChange={(e) => setSure(e.target.checked)} />The board has problems. Download it anyway.</label>}
      <div><button className="btn w-full" disabled={off} onClick={() => onSave('board_maker', blocked)}>For a board maker (ZIP)</button><p className="mt-1 text-soft">Gerber and drill files. Upload the ZIP as it is. Forge orders nothing.</p></div>
      <div><button className="btn w-full" disabled={off} onClick={() => onSave('print', blocked)}>To print at real size (ZIP)</button><p className="mt-1 text-soft">Copper for etching at home, and where each part goes.</p></div>
      <p className="text-soft">Let a person who knows circuit boards look at it before you order.</p>
    </div>
  )
}

const kindOf = (id: string) => (id.startsWith('terminal') ? 'Screw terminal, for its wires' : id.startsWith('header') ? 'Pin header, for its wires' : id)

function PartCard({ part, busy, onEdit, onClose }: { part: BoardPart; busy: boolean; onEdit: (...o: BoardOperation[]) => void; onClose: () => void }) {
  return (
    <section aria-label={`Part ${part.ref}`}>
      <div className="flex items-start gap-2"><h2 className="flex-1 text-lg font-semibold">{part.ref} <span className="font-sans text-sm font-normal text-soft">{part.name}</span></h2>
        <button className="btn" aria-label="Close" onClick={onClose}><Icon name="cross" /></button></div>
      {part.for_wires && <p className="mt-1 text-soft">This part isn’t on the board. Its wires go here.</p>}
      <label className="mt-2 block text-soft">Shape on the board
        <select className="field mt-1" disabled={busy || part.choices.length < 2} value={part.footprint} onChange={(e) => onEdit({ op: 'footprint', ref: part.ref, footprint: e.target.value })}>
          {part.choices.map((c) => <option key={c} value={c}>{c === part.footprint ? part.footprint_name : kindOf(c)}</option>)}
        </select></label>
      <p className="mt-2 text-soft">At <span className="font-read text-ink">{part.x.toFixed(2)}</span>, <span className="font-read text-ink">{part.y.toFixed(2)}</span> mm from the top left corner{part.fixed && ', placed by hand'}</p>
      <div className="mt-2 flex flex-wrap gap-2">
        <button className="btn" disabled={busy} onClick={() => onEdit({ op: 'turn', ref: part.ref, rotation: ((part.rotation + 90) % 360) as BoardPart['rotation'] })}><Icon name="turn" />Turn</button>
        <button className="btn" disabled={busy} onClick={() => onEdit({ op: 'leave_out', ref: part.ref, reason: 'left out by the user' })}><Icon name="bin" />Leave out</button>
      </div>
      {part.notes.length > 0 && <ul className="mt-2 list-disc space-y-1 pl-4 text-warn">{part.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
      {part.sources.length > 0 && (
        <details className="mt-2 text-soft"><summary>Where the dimensions come from</summary>
          <ul className="mt-1 space-y-1">{part.sources.map((s) => <li key={s} className="break-all"><a className="underline" href={s} target="_blank" rel="noreferrer">{s}</a></li>)}</ul></details>
      )}
    </section>
  )
}

const MARK: Record<CheckRow['status'], { icon: 'check' | 'warn' | 'cross' | 'eye'; color: string; label: string }> = {
  ok: { icon: 'check', color: 'text-good', label: 'Fine' }, warning: { icon: 'warn', color: 'text-warn', label: 'Look at this' },
  problem: { icon: 'cross', color: 'text-bad', label: 'Problem' }, not_checked: { icon: 'eye', color: 'text-dim', label: 'Not checked' },
}

function Status({ board, onSelect, onEdit }: { board: Board; onSelect: (ref: string) => void; onEdit: (...o: BoardOperation[]) => void }) {
  const out = Object.entries(board.left_out)
  return (
    <>
      <section aria-label="Problems">
        <h2 className="font-semibold">Connections and problems</h2>
        <p className="mt-1" data-testid="board-progress">{progress(board)}{board.via_count > 0 && ` ${board.via_count} vias.`}</p>
        <ul className="mt-2 space-y-1.5">
          {board.problems.map((p) => (
            <li key={p.text} data-severity={p.severity} className="flex gap-2"><Icon name={p.severity === 'error' ? 'cross' : 'warn'} className={`mt-0.5 ${p.severity === 'error' ? 'text-bad' : 'text-warn'}`} />
              <span>{p.text}{p.refs.filter((r) => board.parts.some((q) => q.ref === r)).map((r) => <button key={r} className="ml-1.5 underline underline-offset-3" onClick={() => onSelect(r)}>{r}</button>)}</span></li>
          ))}
        </ul>
        {board.without_footprint.map((m) => (
          <div key={m.ref} className="mt-2 flex flex-wrap gap-2">
            {m.choices[0] && <button className="btn" onClick={() => onEdit({ op: 'put_on', ref: m.ref, footprint: m.choices[0] })}>Terminal for the wires of {m.ref}</button>}
            <button className="btn" onClick={() => onEdit({ op: 'leave_out', ref: m.ref, reason: 'left out by the user' })}>Leave {m.ref} out</button>
          </div>
        ))}
        {out.map(([ref, why]) => <p key={ref} className="mt-2 text-soft">{ref} isn’t on the board ({why}). <button className="underline underline-offset-3" onClick={() => onEdit({ op: 'put_on', ref })}>Put it on</button></p>)}
      </section>
      <section aria-label="Checks">
        <h2 className="font-semibold">Checks</h2>
        {!board.checks ? <p className="mt-1 text-soft">Not checked since the last change. Press Check when the tracks are there.</p> : (
          <ul className="mt-1 space-y-2">{board.checks.map((c) => {
            const m = MARK[c.status]
            return (
              <li key={c.id} data-check={c.id} data-status={c.status} className="flex gap-2"><Icon name={m.icon} className={`mt-0.5 ${m.color}`} />
                <div><b className="font-semibold">{CHECKS[c.id]}</b><p><span className={c.status === 'ok' ? 'sr-only' : m.color}>{m.label}. </span>{c.text}</p>
                  {c.details.length > 0 && <details className="text-soft"><summary>Details</summary><ul className="mt-1 list-disc space-y-1 pl-4">{c.details.map((d, i) => <li key={i}>{d}</li>)}</ul></details>}</div></li>
            )
          })}</ul>
        )}
      </section>
      <details>
        <summary className="font-semibold">Track widths</summary>
        <p className="mt-1 text-soft">For the current in each net, so that a track gets at most 10 °C warmer (IPC-2221, a rule of thumb).</p>
        <ul className="mt-1">{board.nets.map((n) => (
          <li key={n.name} className="border-b border-edge py-1"><div className="flex justify-between gap-3"><span className="break-all">{n.name}</span><Reading v={n.width} /></div>
            <p className="text-soft">{n.current ? <><Reading v={n.current} />, {n.why}</> : 'Current not known, so a thin track'}</p></li>
        ))}</ul>
      </details>
      <label className="flex items-center gap-2"><input type="checkbox" checked={board.ground_pour} onChange={(e) => onEdit({ op: 'ground_pour', on: e.target.checked })} />Fill the free area with ground</label>
      <section aria-label="Not checked"><h2 className="font-semibold">What Forge doesn’t check</h2><ul className="mt-1 list-disc space-y-1 pl-4 text-soft">{board.not_checked.map((n) => <li key={n}>{n}</li>)}</ul></section>
    </>
  )
}
