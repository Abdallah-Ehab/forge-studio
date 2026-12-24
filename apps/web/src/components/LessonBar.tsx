import { useCallback, useEffect, useRef, useState } from 'react'
import { errorText, type LessonInfo } from '@/lib/api'
import { flushCode } from '@/lib/code'
import { api, openProject } from '@/state/studio'
import { useUi } from '@/state/ui'
import { Icon } from './ui'

interface Lesson {
  lesson: LessonInfo | null; steps: { say: string; hint: string; runs_code: boolean }[]; done: number
  missing: string | null; code: string | null; learned: string | null; next: LessonInfo | null
}

/** A new project for a lesson, on the screen where it begins. */
export async function openLesson(id: string): Promise<void> {
  const made = await api.startLesson(id)
  history.replaceState(null, '', `/?project=${encodeURIComponent(made.id)}`)
  openProject(made.id)
  useUi.getState().set({ tab: 'circuit', circuitMode: 'edit', follow: false })
}

/** The present step of a lesson, above the circuit and the code. Forge measures the circuit after every change. */
export function LessonBar({ projectId }: { projectId: string }) {
  const [state, setState] = useState<Lesson | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [hint, setHint] = useState(false)
  const [asking, setAsking] = useState(false)
  const [answer, setAnswer] = useState<string | null>(null)
  const draft = useUi((s) => s.draft)
  const turn = useRef(0)
  const call = useCallback(async (tool: string, args: object, quiet = false): Promise<Lesson | null> => {
    const mine = ++turn.current
    if (!quiet) setBusy(true)
    try {
      const got = (await api.callTool(projectId, tool, args)) as Lesson
      if (mine !== turn.current) return null
      setState(got)
      setError(null)
      return got
    } catch (e) { if (mine === turn.current && !quiet) setError(errorText(e, 'That couldn’t be checked.')) } finally { if (mine === turn.current) setBusy(false) }
    return null
  }, [projectId])
  useEffect(() => { void call('lesson_check', {}, true) }, [call])

  const learning = !!state?.lesson
  useEffect(() => { useUi.getState().set({ lesson: learning }); return () => useUi.getState().set({ lesson: false }) }, [learning])
  const step = state?.steps[state.done]
  const own = !!state?.lesson && !!step && !step.runs_code
  // Checking a program takes some seconds, so that waits for the button.
  useEffect(() => {
    if (!own || !draft) return
    const timer = setTimeout(() => void call('lesson_check', { check: true }, true), 400)
    return () => clearTimeout(timer)
  }, [own, draft, state?.done, call])
  useEffect(() => { setHint(false); setAsking(false); setAnswer(null) }, [state?.done])

  if (!state?.lesson) return null
  const over = !step
  const show = async () => {
    setAsking(false)
    const got = await call('lesson_show', {})
    if (!got) return
    setAnswer(got.code)
    useUi.getState().set({ redraw: useUi.getState().redraw + 1 }) // the circuit tab reads its draft again
  }
  return (
    <section aria-label="Lesson" className="max-h-[45%] shrink-0 overflow-y-auto border-b border-beam/50 bg-raised px-4 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="font-semibold">{state.lesson.title}</h2>
        <ol aria-label={`${state.done} of ${state.steps.length} steps done`} className="flex gap-1">
          {state.steps.map((s, n) => <li key={s.say} className={`grid size-5 place-items-center rounded-full border text-xs ${n < state.done ? 'border-good text-good' : n === state.done ? 'border-beam text-beam' : 'border-edge text-soft'}`}>{n < state.done ? <Icon name="check" /> : n + 1}</li>)}
        </ol>
        {!over && <span className="ml-auto flex gap-1.5" onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setAsking(false) }}>
          <button className="btn" aria-expanded={hint} onClick={() => setHint(!hint)}>Hint</button>
          <button className="btn" disabled={busy} title={step.runs_code ? 'Shows a program that works' : 'Puts a right circuit into your draft. Undo brings yours back'} onClick={() => { if (asking || step.runs_code) void show(); else setAsking(true) }}>{asking ? 'Replace my circuit?' : 'Show me'}</button>
          {step.runs_code && <button className="btn btn-main" disabled={busy} onClick={() => { setBusy(true); void flushCode(projectId).then(() => call('lesson_check', { check: true })) }}>{busy ? 'Running your program…' : 'Check'}</button>}
        </span>}
      </div>
      <div aria-live="polite">
        {step ? <>
          <p className="mt-1.5 max-w-[85ch] text-base">{step.say}</p>
          {state.missing && <p className="mt-1 text-warn" data-testid="missing">{state.missing}</p>}
        </> : <>
          <p className="mt-1.5 flex items-center gap-1.5 text-base font-semibold text-good"><Icon name="check" />Done! It works.</p>
          <p className="mt-1 max-w-[85ch]">{state.learned}</p>
          <p className="mt-2 flex flex-wrap items-center gap-3">
            {state.next ? <button className="btn btn-main" onClick={() => void openLesson(state.next!.id).catch((e) => setError(errorText(e, 'The lesson wasn’t opened.')))}>Next: {state.next.title}</button> : <span>That was the last lesson. Try the ready-made projects on the start page, or build something of your own.</span>}
            <span className="text-soft">Or keep playing with this one.</span>
          </p>
        </>}
      </div>
      {hint && step && <p className="mt-1 max-w-[85ch] text-soft">{step.hint}</p>}
      {answer && <div className="mt-2"><p className="text-soft">A program that works. Yours stays as it is, so copy what you need.</p><pre className="screen mt-1 max-h-48 overflow-auto rounded border border-edge p-2 text-xs">{answer}</pre></div>}
      {error && <p role="alert" className="mt-1 text-bad">{error}</p>}
    </section>
  )
}
