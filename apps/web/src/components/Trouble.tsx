import { Component, useEffect, useState, type ReactNode } from 'react'
import { api } from '@/state/studio'

function Notice({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div role="alert" className="grid h-full place-items-center p-8">
      <div className="grid max-w-lg gap-3 rounded-md border border-edge2 bg-panel p-6"><h1 className="text-lg font-semibold">{title}</h1>{children}</div>
    </div>
  )
}

/** Shows what went wrong and a way out, where React would leave an empty page. A new `at` tries again. */
export class Catch extends Component<{ children: ReactNode; at?: string; whole?: boolean }, { error: Error | null }> {
  state: { error: Error | null } = { error: null }
  static getDerivedStateFromError(error: Error) { return { error } }
  componentDidUpdate(old: { at?: string }) { if (this.state.error && old.at !== this.props.at) this.setState({ error: null }) }
  render() {
    const { error } = this.state
    if (!error) return this.props.children
    return (
      <Notice title="Something went wrong on this page">
        <p className="text-soft">Your project is saved and nothing in it was changed. {this.props.whole ? 'Load the page again, or go back to your projects.' : 'You can open another tab, or load the page again.'}</p>
        <div className="flex gap-2"><button className="btn btn-main" onClick={() => location.reload()}>Load again</button><a className="btn" href="/">All projects</a></div>
        <details className="text-sm text-soft"><summary>Details for a bug report</summary><p className="mt-1 break-words">{error.message}</p></details>
      </Notice>
    )
  }
}

/** An older server would misread what this page and newer projects contain, so nothing opens until it's restarted. */
export function NeedsCurrentServer({ children }: { children: ReactNode }) {
  const [state, setState] = useState<'asking' | 'fine' | 'outdated'>('asking')
  useEffect(() => {
    let gone = false
    void api.outdated().then((old) => { if (!gone) setState(old ? 'outdated' : 'fine') })
    return () => { gone = true }
  }, [])
  useEffect(() => {
    if (state !== 'outdated') return
    const timer = setInterval(() => {
      // While it restarts there's no answer, which isn't a sign that it's new.
      void fetch('/api/web').then((r) => (r.ok ? r.json() : null), () => null).then((r: { outdated: boolean } | null) => { if (r && !r.outdated) location.reload() })
    }, 2000)
    return () => clearInterval(timer)
  }, [state])
  if (state === 'asking') return null
  if (state === 'fine') return children
  return (
    <Notice title="Restart Forge to continue">
      <p className="text-soft">Forge was updated while it was running. This page is new, but the program behind it is still the old one.</p>
      <ol className="list-decimal space-y-1 pl-5"><li>Go to the terminal where Forge runs and press Ctrl+C.</li><li>Start it again: <code className="font-read text-sm">uv run forge serve --port {location.port || 80}</code></li></ol>
      <p className="text-soft">This page opens by itself as soon as Forge is back. Your projects are safe.</p>
    </Notice>
  )
}
