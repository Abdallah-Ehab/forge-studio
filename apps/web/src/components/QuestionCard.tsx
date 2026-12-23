import { useState } from 'react'
import { errorText } from '@/lib/api'
import { api, useStudio } from '@/state/studio'
import type { Question } from '@/types/forge'
import { ProsCons } from '@/views/RequirementsView'

/** The user's answer in one line: the option, their own words, or both. */
export function answerText(q: Question): string {
  const option = q.options.find((o) => o.id === q.answer?.option_id)?.title
  return [option, q.answer?.text && `“${q.answer.text}”`].filter(Boolean).join(', ')
}

/** A question from the agent. It stands apart from approvals: an answer never approves a stage. */
export function QuestionCard() {
  const questions = useStudio((s) => s.view.questions)
  const replaying = useStudio((s) => s.replay !== null)
  const gate = useStudio((s) => s.view.pending !== null)
  const open = Object.values(questions).filter((q) => q.status === 'open')
  const q = open[0]
  return q ? <Card key={q.id} q={q} more={open.length - 1} readOnly={replaying} small={gate} /> : null
}

function Card({ q, more, readOnly, small }: { q: Question; more: number; readOnly: boolean; small: boolean }) {
  const projectId = useStudio((s) => s.projectId)
  const asked = useStudio((s) => s.view.fresh[`ask:${q.id}`])
  const [live] = useState(() => !!asked && Date.now() - asked < 3000)
  const [option, setOption] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const submit = async () => {
    setBusy(true)
    setError(null)
    // The card closes when the question.answered event arrives.
    try { await api.answer(projectId!, q.id, { ...(option && { option_id: option }), ...(text.trim() && { text: text.trim() }) }) }
    catch (e) { setError(errorText(e, 'Your answer wasn’t saved.')); setBusy(false) }
  }
  return (
    <section aria-label="Question from the agent" data-testid="question-card" className={`relative z-10 shrink-0 overflow-y-auto border-t-2 border-beam bg-panel px-4 py-3 ${small ? 'max-h-[38%]' : 'max-h-[62%]'} ${live ? 'ask' : ''}`}>
      <form onSubmit={(e) => { e.preventDefault(); void submit() }}>
        <p className="text-sm text-soft">The agent asks{more > 0 && `, and has ${more} more ${more === 1 ? 'question' : 'questions'}`}</p>
        <h2 className="text-lg leading-tight font-semibold">{q.text}</h2>
        {q.context && <p className="mt-1 text-sm text-soft">{q.context}</p>}
        <fieldset disabled={busy || readOnly} className="mt-2.5 space-y-2">
          <legend className="sr-only">Your answer</legend>
          {q.options.map((o) => (
            <label key={o.id} className={`block cursor-pointer rounded border px-2.5 py-1.5 text-sm ${option === o.id ? 'border-beam' : 'border-edge2 hover:border-dim'}`}>
              <span className="flex items-center gap-2.5">
                <input type="radio" name={q.id} checked={option === o.id} onChange={() => setOption(o.id)} className="accent-beam" />
                <span className="font-medium">{o.title}</span>
                {o.id === q.recommended_option_id && <span className="ml-auto text-soft">Recommended</span>}
              </span>
              {o.summary && <span className="mt-0.5 block text-soft">{o.summary}</span>}
              {o.pros.length + o.cons.length > 0 && <ProsCons pros={o.pros} cons={o.cons} />}
              {o.id === q.recommended_option_id && q.recommendation && <span className="block text-soft">Why: {q.recommendation}</span>}
            </label>
          ))}
          <label className="block text-sm">Or answer in your own words
            <textarea rows={2} className="field mt-1" value={text} onChange={(e) => setText(e.target.value)} />
          </label>
        </fieldset>
        {error && <p role="alert" className="mt-2 rounded border border-bad/70 px-2.5 py-1.5 text-sm">{error}</p>}
        {readOnly ? <p className="mt-3 text-sm text-soft">You’re watching a replay. Go back to live to answer.</p>
          : <button className="btn btn-main mt-3 w-full" disabled={busy || (!option && !text.trim())}>Send answer</button>}
      </form>
    </section>
  )
}
