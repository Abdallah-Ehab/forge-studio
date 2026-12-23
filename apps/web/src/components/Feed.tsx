import { memo, useEffect, useRef, useState } from 'react'
import { describeArgs, GATE, STAGE } from '@/lib/labels'
import type { FeedItem, RunView } from '@/state/reducer'
import { useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { answerText } from './QuestionCard'
import { Icon, VerdictMark, verdictText } from './ui'

const clock = (ts: string): string => new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })

const Row = memo(function Row({ item, run }: { item: FeedItem; run?: RunView }) {
  switch (item.kind) {
    case 'user':
      return (
        <div className="my-2 ml-8 rounded bg-raised px-3 py-2">
          <p className="whitespace-pre-wrap">{item.text}</p>
          {item.spot && <button className="mt-1 text-left text-sm text-soft underline underline-offset-3 hover:text-ink" title="Show this place" onClick={() => useUi.getState().showSpot(item.spot!)}>{item.spot.part_name}: {item.spot.description}</button>}
        </div>
      )
    case 'agent':
      return <p className="my-2.5 whitespace-pre-wrap">{item.text}</p>
    case 'thinking':
      return <p className="my-2 border-l-2 border-edge2 pl-3 text-sm text-soft">{item.text}</p>
    case 'tool': {
      const detail = describeArgs(item.args)
      return (
        <details className="group text-sm" data-testid="tool-call">
          <summary className="flex min-h-6 list-none items-center gap-2 rounded px-1 hover:bg-raised" title={clock(item.ts)}>
            {item.status === 'running' ? <span className="busy m-[3px] size-2.5 shrink-0 rounded-full bg-live" />
              : item.status === 'ok' ? <Icon name="check" className="text-dim" /> : <Icon name="cross" className="text-bad" />}
            <span className={item.status === 'running' ? 'text-live' : 'text-soft'}>{item.title}</span>
            <span className="truncate text-dim">{detail}</span>
            {item.by === 'user' && <span className="ml-auto shrink-0 text-dim">You</span>}
            {item.status === 'running' && item.progress !== undefined && <span className="ml-auto font-read text-xs">{Math.round(item.progress * 100)}%</span>}
          </summary>
          {item.error && <p className="ml-7 text-bad">{item.error.message}</p>}
          <pre className="screen my-1 ml-7 max-h-48 overflow-auto rounded p-2 text-xs whitespace-pre-wrap text-soft">{`${item.name}\n${JSON.stringify(item.args, null, 2)}`}</pre>
        </details>
      )
    }
    case 'stage':
      return (
        <div className="mt-4 mb-2 flex items-center gap-3 text-sm font-semibold">
          <span>{STAGE[item.to]}</span><span className="h-px flex-1 bg-edge" />
        </div>
      )
    case 'gate':
      return <p className="my-2 text-sm text-soft">Asked for your approval: {item.title}</p>
    case 'question':
      return <p className="my-2 text-sm text-soft">Asked you: {item.question.text}</p>
    case 'answer':
      return (
        <div className="my-2 flex gap-2 text-sm">
          <Icon name="check" className="mt-0.5 text-good" />
          <div><p>You answered: {answerText(item.question)}</p><p className="text-soft">{item.question.text}</p></div>
        </div>
      )
    case 'decision': {
      const d = item.decision
      const text = d.decision === 'approve' ? `You approved ${item.title || GATE[d.gate]}` : d.decision === 'reject' ? `You asked for changes to ${item.title || GATE[d.gate]}` : `You reopened ${GATE[d.gate]}`
      return (
        <div className="my-2 flex gap-2 text-sm">
          <Icon name={d.decision === 'approve' ? 'check' : 'history'} className={`mt-0.5 ${d.decision === 'approve' ? 'text-good' : 'text-warn'}`} />
          <div><p>{text}</p>{d.feedback && <p className="text-soft">“{d.feedback}”</p>}</div>
        </div>
      )
    }
    case 'sim':
      if (!run) return null
      return (
        <button onClick={() => useUi.getState().openRun(run.run)} className="my-1.5 flex w-full items-center gap-2 rounded border border-edge bg-panel px-2.5 py-1.5 text-left text-sm hover:border-edge2">
          <VerdictMark run={run.run} />
          <span className="truncate font-medium">{run.run.title || run.run.id}</span>
          <span className="ml-auto shrink-0 text-soft">{run.run.status === 'running' ? `${Math.round(run.progress * 100)}%` : verdictText(run.run)}</span>
        </button>
      )
    case 'error':
      return <p className="my-2 rounded border border-bad/60 px-2.5 py-1.5 text-sm">{item.error.message}</p>
  }
})

const PAGE = 250

export function Feed() {
  const feed = useStudio((s) => s.view.feed)
  const runs = useStudio((s) => s.view.runs)
  const box = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  const [shown, setShown] = useState(PAGE)
  useEffect(() => {
    const el = box.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [feed])
  const items = feed.slice(-shown)
  return (
    <div ref={box} role="log" aria-label="Activity" className="min-h-0 flex-1 overflow-y-auto px-4 py-2"
      onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60 }}>
      {feed.length > shown && <button className="btn my-2 w-full" onClick={() => setShown(shown + PAGE)}>Show earlier activity</button>}
      {!feed.length && <p className="py-6 text-soft">Nothing has happened yet. Everything the agent does will show up here as it works.</p>}
      {items.map((i) => <Row key={i.key} item={i} run={i.kind === 'sim' ? runs[i.runId] : undefined} />)}
    </div>
  )
}
